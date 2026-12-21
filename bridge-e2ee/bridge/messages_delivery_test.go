package bridge

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"go.mau.fi/mautrix-meta/pkg/messagix/dgw"
	"go.mau.fi/mautrix-meta/pkg/messagix/socket"
	"go.mau.fi/mautrix-meta/pkg/messagix/table"
	"go.mau.fi/whatsmeow"
	armadillo "go.mau.fi/whatsmeow/proto"
	"go.mau.fi/whatsmeow/proto/waMsgApplication"
	waTypes "go.mau.fi/whatsmeow/types"
)

func TestRegularSendResultRequiresMatchingACK(t *testing.T) {
	ack := &table.LSReplaceOptimsiticMessage{OfflineThreadingId: "42", MessageId: "mid.server"}
	other := &table.LSReplaceOptimsiticMessage{OfflineThreadingId: "43", MessageId: "mid.other"}
	failed := &table.LSMarkOptimisticMessageFailed{OTID: "42", Message: "private detail"}
	for _, test := range []struct {
		name     string
		response *table.LSTable
		err      error
		wantID   string
		rejected bool
	}{
		{name: "no table"},
		{name: "empty table", response: &table.LSTable{}},
		{name: "different OTID", response: &table.LSTable{
			LSReplaceOptimsiticMessage: []*table.LSReplaceOptimsiticMessage{other},
		}},
		{name: "nil or blank ID", response: &table.LSTable{
			LSReplaceOptimsiticMessage: []*table.LSReplaceOptimsiticMessage{nil, {OfflineThreadingId: "42", MessageId: "  "}},
		}},
		{name: "matching ACK among other tasks", wantID: ack.MessageId, response: &table.LSTable{
			LSReplaceOptimsiticMessage:    []*table.LSReplaceOptimsiticMessage{other, ack},
			LSMarkOptimisticMessageFailed: []*table.LSMarkOptimisticMessageFailed{nil, {OTID: "43"}},
			LSHandleFailedTask:            []*table.LSHandleFailedTask{nil, {OTID: "44"}},
		}},
		{name: "optimistic failure", rejected: true, response: &table.LSTable{
			LSMarkOptimisticMessageFailed: []*table.LSMarkOptimisticMessageFailed{failed},
		}},
		{name: "failed task", rejected: true, response: &table.LSTable{
			LSHandleFailedTask: []*table.LSHandleFailedTask{{OTID: "42", Message: "private detail"}},
		}},
		{name: "failed single task without OTID", rejected: true, response: &table.LSTable{
			LSHandleFailedTask: []*table.LSHandleFailedTask{{TaskID: 7}},
		}},
		{name: "unrelated failure", response: &table.LSTable{
			LSHandleFailedTask: []*table.LSHandleFailedTask{{OTID: "43"}},
		}},
		{name: "contradictory rejection wins", rejected: true, response: &table.LSTable{
			LSReplaceOptimsiticMessage:    []*table.LSReplaceOptimsiticMessage{ack},
			LSMarkOptimisticMessageFailed: []*table.LSMarkOptimisticMessageFailed{failed},
		}},
		{name: "no ACK after submit", err: fmt.Errorf("%w for init payload", dgw.ErrAckTimeout)},
		{name: "no response after ACK", err: dgw.ErrReceiveTimeout},
		{name: "closed before response", err: dgw.ErrClosedBeforeTimeout},
	} {
		t.Run(test.name, func(t *testing.T) {
			got, err := regularSendResult(42, test.response, test.err)
			if test.rejected {
				if got != nil || err == nil || strings.Contains(err.Error(), "private detail") {
					t.Fatalf("expected a safe rejection, got %+v, %v", got, err)
				}
				return
			}
			wantStatus := DeliveryStatusUnknown
			if test.wantID != "" {
				wantStatus = DeliveryStatusAcknowledged
			}
			if err != nil || got == nil || got.MessageID != test.wantID || got.DeliveryStatus != wantStatus {
				t.Fatalf("got %+v, %v, want ID %q and status %q", got, err, test.wantID, wantStatus)
			}
		})
	}
	if got, err := regularSendResult(42, nil, dgw.ErrSocketNotOpen); got != nil || !errors.Is(err, dgw.ErrSocketNotOpen) {
		t.Fatalf("lost pre-submission failure: %+v, %v", got, err)
	}
}

type testTextSender struct {
	fakeE2EEConnectionState
	t    *testing.T
	send func(context.Context, whatsmeow.SendRequestExtra) (whatsmeow.SendResponse, error)
}

func fakeTextSender(t *testing.T, send func(context.Context, whatsmeow.SendRequestExtra) (whatsmeow.SendResponse, error)) *testTextSender {
	return &testTextSender{
		fakeE2EEConnectionState: fakeE2EEConnectionState{connected: true, loggedIn: true},
		t:                       t, send: send,
	}
}

func (s *testTextSender) SendFBMessage(ctx context.Context, _ waTypes.JID, _ armadillo.RealMessageApplicationSub,
	_ *waMsgApplication.MessageApplication_Metadata, extra ...whatsmeow.SendRequestExtra) (whatsmeow.SendResponse, error) {
	if len(extra) != 1 || extra[0].ID == "" {
		s.t.Fatalf("expected exactly one message ID, got %+v", extra)
	}
	return s.send(ctx, extra[0])
}

func TestE2EESendSharesDeadlineWithDMSetupAndACK(t *testing.T) {
	for _, test := range []struct {
		name   string
		rpc    time.Duration
		budget time.Duration
		late   bool
	}{
		{"lost ACK", 0, 50 * time.Second, false},
		{"late ACK despite long RPC", 180 * time.Second, 50 * time.Second, true},
		{"queued RPC", 12 * time.Second, 12 * time.Second, false},
	} {
		t.Run(test.name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				start := time.Now()
				opts := &SendMessageOptions{E2EEChatJID: "123@msgr", Text: "hello"}
				if test.rpc > 0 {
					ms := start.Add(test.rpc).UnixMilli()
					opts.DeadlineUnixMs = &ms
				}
				var setupCtx context.Context
				var setupCalls, sendCalls int
				var sentID string
				execute := func(ctx context.Context, tasks ...socket.Task) (*table.LSTable, error) {
					setupCalls++
					time.Sleep(2 * time.Second)
					if setupCalls == 1 {
						setupCtx = ctx
						return &table.LSTable{LSIssueNewTask: []*table.LSIssueNewTask{{}}}, nil
					}
					if ctx != setupCtx {
						t.Fatal("follow-up task received a different deadline context")
					}
					return nil, nil
				}
				send := fakeTextSender(t, func(ctx context.Context, extra whatsmeow.SendRequestExtra) (whatsmeow.SendResponse, error) {
					sendCalls++
					sentID = extra.ID
					if deadline, ok := ctx.Deadline(); !ok || !deadline.Equal(start.Add(test.budget)) || ctx != setupCtx {
						t.Fatalf("deadline %v does not cover setup and send within %s", deadline, test.budget)
					}
					if extra.Timeout != test.budget-4*time.Second {
						t.Fatalf("ACK timer = %s, want remaining time after setup", extra.Timeout)
					}
					select {
					case <-time.After(75 * time.Second):
						t.Fatal("send outlived the Python RPC")
					case <-ctx.Done():
					}
					if test.late {
						// A response and cancellation can become ready together.
						return whatsmeow.SendResponse{ID: extra.ID, Timestamp: time.Now()}, nil
					}
					return whatsmeow.SendResponse{}, context.Cause(ctx)
				})
				got, err := sendE2EEMessage(context.Background(), opts, execute, send)
				if err != nil || got == nil || got.DeliveryStatus != DeliveryStatusUnknown || got.MessageID != sentID {
					t.Fatalf("unconfirmed send = %+v, %v", got, err)
				}
				if elapsed := time.Since(start); elapsed != test.budget || setupCalls != 2 || sendCalls != 1 {
					t.Fatalf("elapsed %s, setup calls %d, sends %d", elapsed, setupCalls, sendCalls)
				}
			})
		})
	}
}

func TestE2EESendRejectsExpiredRequestBeforeSubmission(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		for _, budget := range []time.Duration{0, time.Second} {
			ms := time.Now().Add(budget).UnixMilli()
			opts := &SendMessageOptions{E2EEChatJID: "123@msgr", DeadlineUnixMs: &ms}
			execute := func(ctx context.Context, _ ...socket.Task) (*table.LSTable, error) {
				if budget == 0 {
					t.Fatal("expired RPC started DM setup")
				}
				time.Sleep(time.Second)
				return nil, nil
			}
			send := fakeTextSender(t, func(context.Context, whatsmeow.SendRequestExtra) (whatsmeow.SendResponse, error) {
				t.Fatal("expired RPC submitted a message")
				return whatsmeow.SendResponse{}, nil
			})
			got, err := sendE2EEMessage(context.Background(), opts, execute, send)
			if got != nil || err == nil || ClassifyConnectionError(err).Retryable {
				t.Fatalf("pre-submission expiry = %+v, %v", got, err)
			}
		}
	})
}

func TestE2EESendPreservesConfirmedAndAmbiguousResults(t *testing.T) {
	serverTime := time.UnixMilli(1_700_000_000_123)
	for _, test := range []struct {
		name   string
		err    error
		status string
	}{
		{"acknowledged", nil, DeliveryStatusAcknowledged},
		{"ACK timer", fmt.Errorf("wrapped: %w", whatsmeow.ErrMessageTimedOut), DeliveryStatusUnknown},
		{"context deadline", fmt.Errorf("wrapped: %w", context.DeadlineExceeded), DeliveryStatusUnknown},
		{"disconnected waiting for ACK", &whatsmeow.DisconnectedError{Action: "message send"}, DeliveryStatusUnknown},
		{"disconnected on library retry", &whatsmeow.DisconnectedError{Action: "message send (retry)"}, DeliveryStatusUnknown},
		{"request rejected", whatsmeow.ErrServerReturnedError, ""},
		{"unrelated disconnect", whatsmeow.ErrIQDisconnected, ""},
	} {
		t.Run(test.name, func(t *testing.T) {
			var sentID string
			var usedContext context.Context
			var calls int
			send := fakeTextSender(t, func(ctx context.Context, extra whatsmeow.SendRequestExtra) (whatsmeow.SendResponse, error) {
				calls++
				usedContext, sentID = ctx, extra.ID
				return whatsmeow.SendResponse{ID: extra.ID, Timestamp: serverTime}, test.err
			})
			opts := &SendMessageOptions{E2EEChatJID: "123@g.us", Text: "hello"}
			got, err := sendE2EEMessage(context.Background(), opts, nil, send)
			if calls != 1 || !errors.Is(usedContext.Err(), context.Canceled) {
				t.Fatal("expected a single send and released context")
			}
			if test.status == "" {
				if got != nil || !errors.Is(err, test.err) {
					t.Fatalf("expected original error, got %+v, %v", got, err)
				}
				return
			}
			if err != nil || got == nil || got.DeliveryStatus != test.status || got.MessageID != sentID {
				t.Fatalf("send = %+v, %v, want status %s and original ID", got, err, test.status)
			}
			if test.status == DeliveryStatusAcknowledged && got.TimestampMs != serverTime.UnixMilli() {
				t.Fatalf("acknowledged timestamp = %d, want server timestamp", got.TimestampMs)
			}
		})
	}
}

func TestE2EESendHonorsLifecycleCancellation(t *testing.T) {
	parent, cancel := context.WithCancel(context.Background())
	defer cancel()
	opts := &SendMessageOptions{E2EEChatJID: "123@g.us"}
	calls := 0
	send := fakeTextSender(t, func(ctx context.Context, _ whatsmeow.SendRequestExtra) (whatsmeow.SendResponse, error) {
		calls++
		cancel()
		return whatsmeow.SendResponse{}, ctx.Err()
	})
	got, err := sendE2EEMessage(parent, opts, nil, send)
	if err != nil || got == nil || got.DeliveryStatus != DeliveryStatusUnknown {
		t.Fatalf("in-flight cancellation = %+v, %v", got, err)
	}
	got, err = sendE2EEMessage(parent, opts, nil, send)
	if got != nil || !errors.Is(err, context.Canceled) || calls != 1 {
		t.Fatalf("canceled send = %+v, %v with %d total calls", got, err, calls)
	}
}
