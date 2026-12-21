package bridge

import (
	"context"
	"errors"
	"strconv"
	"strings"
	"time"

	"go.mau.fi/whatsmeow"
	armadillo "go.mau.fi/whatsmeow/proto"
	"go.mau.fi/whatsmeow/proto/waCommon"
	"go.mau.fi/whatsmeow/proto/waConsumerApplication"
	"go.mau.fi/whatsmeow/proto/waMsgApplication"
	waTypes "go.mau.fi/whatsmeow/types"

	"go.mau.fi/mautrix-meta/pkg/messagix/dgw"
	"go.mau.fi/mautrix-meta/pkg/messagix/methods"
	"go.mau.fi/mautrix-meta/pkg/messagix/socket"
	"go.mau.fi/mautrix-meta/pkg/messagix/table"
)

// SendMessageOptions for sending messages
type SendMessageOptions struct {
	ThreadID        int64   `json:"threadId"`
	Text            string  `json:"text"`
	ReplyToID       string  `json:"replyToId,omitempty"`
	MentionIDs      []int64 `json:"mentionIds,omitempty"`
	MentionOffsets  []int   `json:"mentionOffsets,omitempty"`
	MentionLengths  []int   `json:"mentionLengths,omitempty"`
	AttachmentFbIds []int64 `json:"attachmentFbIds,omitempty"`
	StickerID       int64   `json:"stickerId,omitempty"`
	Url             string  `json:"url,omitempty"`
	IsE2EE          bool    `json:"isE2EE,omitempty"`
	E2EEChatJID     string  `json:"e2eeChatJid,omitempty"`
	// E2EE Reply fields
	E2EEReplyToID        string `json:"e2eeReplyToId,omitempty"`
	E2EEReplyToSenderJID string `json:"e2eeReplyToSenderJid,omitempty"`
	// Absolute RPC deadline includes time waiting in the bridge queue.
	DeadlineUnixMs *int64 `json:"deadlineUnixMs,omitempty"`
}

// SendMessageResult result of sending a message
type SendMessageResult struct {
	MessageID      string `json:"messageId"`
	TimestampMs    int64  `json:"timestampMs"`
	DeliveryStatus string `json:"deliveryStatus,omitempty"`
}

const (
	DeliveryStatusAcknowledged = "acknowledged"
	DeliveryStatusUnknown      = "unknown"
)

// SendMessage sends a text message
func (c *Client) SendMessage(opts *SendMessageOptions) (*SendMessageResult, error) {
	if opts.IsE2EE {
		return sendE2EEMessage(c.ctx, opts, c.Messagix.ExecuteTasks, c.snapshotE2EEClient())
	}
	return c.sendRegularMessage(opts)
}

func (c *Client) sendRegularMessage(opts *SendMessageOptions) (*SendMessageResult, error) {
	if err := c.Messagix.WaitUntilCanSendMessages(c.ctx, 10*time.Second); err != nil {
		return nil, err
	}

	otid := time.Now().UnixNano()
	sendType := table.TEXT

	if opts.StickerID > 0 {
		sendType = table.STICKER
	} else if len(opts.AttachmentFbIds) > 0 {
		sendType = table.MEDIA
	} else if opts.Url != "" {
		sendType = table.EXTERNAL_MEDIA
	}

	task := &socket.SendMessageTask{
		ThreadId:        opts.ThreadID,
		Otid:            otid,
		Text:            opts.Text,
		Source:          table.MESSENGER_INBOX_IN_THREAD,
		SendType:        sendType,
		SyncGroup:       1,
		StickerId:       opts.StickerID,
		Url:             opts.Url,
		AttachmentFBIds: opts.AttachmentFbIds,
	}

	// Handle reply
	if opts.ReplyToID != "" {
		task.ReplyMetaData = &socket.ReplyMetaData{
			ReplyMessageId:  opts.ReplyToID,
			ReplySourceType: 1,
			ReplyType:       0,
		}
	}

	// Handle mentions
	if len(opts.MentionIDs) > 0 {
		task.MentionData = buildMentionData(opts.MentionIDs, opts.MentionOffsets, opts.MentionLengths)
	}

	resp, err := c.Messagix.ExecuteTasks(c.ctx, task)
	return regularSendResult(otid, resp, err)
}

func regularSendResult(otid int64, resp *table.LSTable, err error) (*SendMessageResult, error) {
	result := &SendMessageResult{TimestampMs: time.Now().UnixMilli(), DeliveryStatus: DeliveryStatusUnknown}
	if err != nil {
		// OneOffStream writes the task before it waits for the ACK and data.
		if errors.Is(err, dgw.ErrAckTimeout) || errors.Is(err, dgw.ErrReceiveTimeout) || errors.Is(err, dgw.ErrClosedBeforeTimeout) {
			return result, nil
		}
		return nil, err
	}
	if resp == nil {
		return result, nil
	}

	// We submit only one task. Ignore failures explicitly tied to another
	// OTID, and keep provider-supplied message text out of RPC errors.
	otidStr := strconv.FormatInt(otid, 10)
	for _, failed := range resp.LSMarkOptimisticMessageFailed {
		if failed != nil && (failed.OTID == "" || failed.OTID == otidStr) {
			return nil, errors.New("server rejected regular message")
		}
	}
	for _, failed := range resp.LSHandleFailedTask {
		if failed != nil && (failed.OTID == "" || failed.OTID == otidStr) {
			return nil, errors.New("server rejected regular message task")
		}
	}
	for _, ack := range resp.LSReplaceOptimsiticMessage {
		if ack != nil && ack.OfflineThreadingId == otidStr && strings.TrimSpace(ack.MessageId) != "" {
			result.MessageID = ack.MessageId
			result.DeliveryStatus = DeliveryStatusAcknowledged
			break
		}
	}
	return result, nil
}

// Leave time for the response on the listener's 60-second RPC.
const e2eeSendTimeout = 50 * time.Second

var errE2EESendExpired = errors.New("E2EE send deadline expired before message submission")

// A local deadline before submission is not a retryable connection failure.
func e2eeSetupError(err error) error {
	if errors.Is(err, context.DeadlineExceeded) {
		return errE2EESendExpired
	}
	return err
}

type executeMessageTasks func(context.Context, ...socket.Task) (*table.LSTable, error)

type e2eeTextSender interface {
	e2eeConnectionState
	SendFBMessage(context.Context, waTypes.JID, armadillo.RealMessageApplicationSub,
		*waMsgApplication.MessageApplication_Metadata, ...whatsmeow.SendRequestExtra) (whatsmeow.SendResponse, error)
}

func sendE2EEMessage(parent context.Context, opts *SendMessageOptions, execute executeMessageTasks, sender e2eeTextSender) (*SendMessageResult, error) {
	start := time.Now()
	timeout := e2eeSendTimeout
	if opts.DeadlineUnixMs != nil {
		timeout = min(timeout, time.UnixMilli(*opts.DeadlineUnixMs).Sub(start))
	}
	if timeout <= 0 {
		return nil, errE2EESendExpired
	}
	if !isE2EEReady(sender) {
		return nil, ErrE2EENotConnected
	}
	ctx, cancel := context.WithDeadline(parent, start.Add(timeout))
	defer cancel()
	if err := ctx.Err(); err != nil {
		return nil, e2eeSetupError(err)
	}

	chatJID, err := parseJID(opts.E2EEChatJID)
	if err != nil {
		return nil, err
	}
	if err = ensureE2EEDM(ctx, execute, chatJID); err != nil {
		return nil, e2eeSetupError(err)
	}

	waMsg := &waConsumerApplication.ConsumerApplication{
		Payload: &waConsumerApplication.ConsumerApplication_Payload{
			Payload: &waConsumerApplication.ConsumerApplication_Payload_Content{
				Content: &waConsumerApplication.ConsumerApplication_Content{
					Content: &waConsumerApplication.ConsumerApplication_Content_MessageText{
						MessageText: &waCommon.MessageText{Text: &opts.Text},
					},
				},
			},
		},
	}

	// Build metadata for reply if specified
	var metadata *waMsgApplication.MessageApplication_Metadata
	if opts.E2EEReplyToID != "" {
		metadata = &waMsgApplication.MessageApplication_Metadata{
			QuotedMessage: &waMsgApplication.MessageApplication_Metadata_QuotedMessage{
				StanzaID: &opts.E2EEReplyToID,
			},
		}
		if opts.E2EEReplyToSenderJID != "" {
			metadata.QuotedMessage.Participant = &opts.E2EEReplyToSenderJID
		}
	}

	// SendRequestExtra.Timeout starts only after encryption and submission.
	// Keep the same context for preparation, sending and waiting for the ACK.
	deadline, _ := ctx.Deadline()
	remaining := time.Until(deadline)
	if remaining <= 0 {
		return nil, errE2EESendExpired
	}
	if err := ctx.Err(); err != nil {
		return nil, e2eeSetupError(err)
	}
	msgID := strconv.FormatInt(time.Now().UnixNano(), 10)
	resp, err := sender.SendFBMessage(ctx, chatJID, waMsg, metadata, whatsmeow.SendRequestExtra{ID: msgID, Timeout: remaining})
	if err != nil && !isUnconfirmedE2EESend(err) {
		return nil, err
	}
	if err != nil || !time.Now().Before(deadline) {
		return newUnknownE2EESendResult(msgID, time.Now()), nil
	}

	return &SendMessageResult{
		MessageID:      msgID,
		TimestampMs:    resp.Timestamp.UnixMilli(),
		DeliveryStatus: DeliveryStatusAcknowledged,
	}, nil
}

func newUnknownE2EESendResult(messageID string, timestamp time.Time) *SendMessageResult {
	return &SendMessageResult{
		MessageID:      messageID,
		TimestampMs:    timestamp.UnixMilli(),
		DeliveryStatus: DeliveryStatusUnknown,
	}
}

func ensureE2EEDM(ctx context.Context, execute executeMessageTasks, chatJID waTypes.JID) error {
	if chatJID.Server != waTypes.MessengerServer || chatJID.User == "" {
		return nil
	}

	threadID, err := strconv.ParseInt(chatJID.User, 10, 64)
	if err != nil {
		return err
	}

	resp, err := execute(ctx, &socket.CreateWhatsAppThreadTask{
		WAJID:            threadID,
		OfflineThreadKey: methods.GenerateEpochID(),
		ThreadType:       table.ENCRYPTED_OVER_WA_ONE_TO_ONE,
		FolderType:       table.INBOX,
		BumpTimestampMS:  time.Now().UnixMilli(),
		TAMThreadSubtype: 0,
	})
	if err != nil {
		return err
	}

	if resp == nil || len(resp.LSIssueNewTask) == 0 {
		return nil
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	tasks := make([]socket.Task, len(resp.LSIssueNewTask))
	for idx, task := range resp.LSIssueNewTask {
		tasks[idx] = task
	}
	_, err = execute(ctx, tasks...)
	return err
}

func isUnconfirmedE2EESend(err error) bool {
	var disconnected *whatsmeow.DisconnectedError
	return errors.Is(err, whatsmeow.ErrMessageTimedOut) ||
		errors.Is(err, context.DeadlineExceeded) || errors.Is(err, context.Canceled) ||
		(errors.As(err, &disconnected) && (disconnected.Action == "message send" || disconnected.Action == "message send (retry)"))
}

// SendReaction sends a reaction to a message
func (c *Client) SendReaction(threadID int64, messageID, emoji string) error {
	task := &socket.SendReactionTask{
		ThreadKey:       threadID,
		MessageID:       messageID,
		Reaction:        emoji,
		ActorID:         c.FBID,
		SendAttribution: table.MESSENGER_INBOX_IN_THREAD,
	}
	_, err := c.Messagix.ExecuteTasks(c.ctx, task)
	return err
}

// SendE2EEReaction sends an E2EE reaction
func (c *Client) SendE2EEReaction(chatJIDStr, messageID, senderJIDStr, emoji string) error {
	e2eeClient := c.snapshotE2EEClient()
	if e2eeClient == nil || !e2eeClient.IsConnected() {
		return ErrE2EENotConnected
	}

	chatJID, err := parseJID(chatJIDStr)
	if err != nil {
		return err
	}
	senderJID, err := parseJID(senderJIDStr)
	if err != nil {
		return err
	}

	msgKey := e2eeClient.BuildMessageKey(chatJID, senderJID, messageID)
	reactionMsg := &waConsumerApplication.ConsumerApplication{
		Payload: &waConsumerApplication.ConsumerApplication_Payload{
			Payload: &waConsumerApplication.ConsumerApplication_Payload_Content{
				Content: &waConsumerApplication.ConsumerApplication_Content{
					Content: &waConsumerApplication.ConsumerApplication_Content_ReactionMessage{
						ReactionMessage: &waConsumerApplication.ConsumerApplication_ReactionMessage{
							Key:  msgKey,
							Text: &emoji,
						},
					},
				},
			},
		},
	}

	reactionID := strconv.FormatInt(time.Now().UnixNano(), 10)
	_, err = e2eeClient.SendFBMessage(c.ctx, chatJID, reactionMsg, nil, whatsmeow.SendRequestExtra{ID: reactionID})
	return err
}

// EditMessage edits a message
func (c *Client) EditMessage(messageID, newText string) error {
	task := &socket.EditMessageTask{
		MessageID: messageID,
		Text:      newText,
	}
	_, err := c.Messagix.ExecuteTasks(c.ctx, task)
	return err
}

// UnsendMessage unsends/deletes a message
func (c *Client) UnsendMessage(messageID string) error {
	task := &socket.DeleteMessageTask{
		MessageId: messageID,
	}
	_, err := c.Messagix.ExecuteTasks(c.ctx, task)
	return err
}

// SendTypingIndicator sends a typing indicator
func (c *Client) SendTypingIndicator(threadID int64, isTyping bool, isGroup bool, threadType int64) error {
	typingVal, groupVal := int64(0), int64(0)
	if isTyping {
		typingVal = 1
	}
	if isGroup {
		groupVal = 1
	}

	task := &socket.UpdatePresenceTask{
		ThreadKey:     threadID,
		IsGroupThread: groupVal,
		IsTyping:      typingVal,
		Attribution:   0,
		SyncGroup:     1,
		ThreadType:    threadType,
	}
	return c.Messagix.ExecuteStatelessTask(c.ctx, task)
}

// MarkRead marks messages as read
func (c *Client) MarkRead(threadID int64, watermarkTs int64) error {
	if watermarkTs == 0 {
		watermarkTs = time.Now().UnixMilli()
	}
	task := &socket.ThreadMarkReadTask{
		ThreadId:            threadID,
		LastReadWatermarkTs: watermarkTs,
		SyncGroup:           1,
	}
	_, err := c.Messagix.ExecuteTasks(c.ctx, task)
	return err
}

// Helper functions
func buildMentionData(ids []int64, offsets, lengths []int) *socket.MentionData {
	var idStrs, offsetStrs, lengthStrs, typeStrs []string
	for i, id := range ids {
		idStrs = append(idStrs, strconv.FormatInt(id, 10))
		if i < len(offsets) {
			offsetStrs = append(offsetStrs, strconv.Itoa(offsets[i]))
		}
		if i < len(lengths) {
			lengthStrs = append(lengthStrs, strconv.Itoa(lengths[i]))
		}
		typeStrs = append(typeStrs, "p")
	}
	return &socket.MentionData{
		MentionIDs:     joinStrings(idStrs),
		MentionOffsets: joinStrings(offsetStrs),
		MentionLengths: joinStrings(lengthStrs),
		MentionTypes:   joinStrings(typeStrs),
	}
}

func joinStrings(strs []string) string {
	result := ""
	for i, s := range strs {
		if i > 0 {
			result += ","
		}
		result += s
	}
	return result
}

func parseJID(jidStr string) (waTypes.JID, error) {
	if jidStr == "" {
		return waTypes.EmptyJID, nil
	}
	return waTypes.ParseJID(jidStr)
}

// E2EE send typing
func (c *Client) SendE2EETyping(chatJIDStr string, isTyping bool) error {
	e2eeClient := c.snapshotE2EEClient()
	if e2eeClient == nil {
		return ErrE2EENotConnected
	}
	return c.sendE2EETyping(e2eeClient, chatJIDStr, isTyping)
}

const e2eeTypingTimeout = 10 * time.Second

type e2eeTypingSender interface {
	e2eeConnectionState
	SendChatPresence(context.Context, waTypes.JID, waTypes.ChatPresence, waTypes.ChatPresenceMedia) error
}

func (c *Client) sendE2EETyping(e2eeClient e2eeTypingSender, chatJIDStr string, isTyping bool) error {
	if err := c.lifecycleError(); err != nil {
		return err
	}
	if !isE2EEReady(e2eeClient) {
		return ErrE2EENotConnected
	}

	chatJID, err := parseJID(chatJIDStr)
	if err != nil {
		return err
	}

	presence := waTypes.ChatPresencePaused
	if isTyping {
		presence = waTypes.ChatPresenceComposing
	}
	ctx, cancel := context.WithTimeout(c.ctx, e2eeTypingTimeout)
	defer cancel()
	return e2eeClient.SendChatPresence(ctx, chatJID, presence, waTypes.ChatPresenceMediaText)
}

// EditE2EEMessage edits an E2EE message
func (c *Client) EditE2EEMessage(chatJIDStr, messageID, newText string) error {
	e2eeClient := c.snapshotE2EEClient()
	if e2eeClient == nil || !e2eeClient.IsConnected() {
		return ErrE2EENotConnected
	}

	chatJID, err := parseJID(chatJIDStr)
	if err != nil {
		return err
	}

	msgKey := e2eeClient.BuildMessageKey(chatJID, waTypes.EmptyJID, messageID)
	ts := time.Now().UnixMilli()
	editMsg := &waConsumerApplication.ConsumerApplication{
		Payload: &waConsumerApplication.ConsumerApplication_Payload{
			Payload: &waConsumerApplication.ConsumerApplication_Payload_Content{
				Content: &waConsumerApplication.ConsumerApplication_Content{
					Content: &waConsumerApplication.ConsumerApplication_Content_EditMessage{
						EditMessage: &waConsumerApplication.ConsumerApplication_EditMessage{
							Key:         msgKey,
							Message:     &waCommon.MessageText{Text: &newText},
							TimestampMS: &ts,
						},
					},
				},
			},
		},
	}

	editID := strconv.FormatInt(time.Now().UnixNano(), 10)
	_, err = e2eeClient.SendFBMessage(c.ctx, chatJID, editMsg, nil, whatsmeow.SendRequestExtra{ID: editID})
	return err
}

// UnsendE2EEMessage unsends/deletes an E2EE message
func (c *Client) UnsendE2EEMessage(chatJIDStr, messageID string) error {
	e2eeClient := c.snapshotE2EEClient()
	if e2eeClient == nil || !e2eeClient.IsConnected() {
		return ErrE2EENotConnected
	}

	chatJID, err := parseJID(chatJIDStr)
	if err != nil {
		return err
	}

	msgKey := e2eeClient.BuildMessageKey(chatJID, waTypes.EmptyJID, messageID)
	revokeMsg := &waConsumerApplication.ConsumerApplication{
		Payload: &waConsumerApplication.ConsumerApplication_Payload{
			Payload: &waConsumerApplication.ConsumerApplication_Payload_ApplicationData{
				ApplicationData: &waConsumerApplication.ConsumerApplication_ApplicationData{
					ApplicationContent: &waConsumerApplication.ConsumerApplication_ApplicationData_Revoke{
						Revoke: &waConsumerApplication.ConsumerApplication_RevokeMessage{Key: msgKey},
					},
				},
			},
		},
	}

	revokeID := strconv.FormatInt(time.Now().UnixNano(), 10)
	_, err = e2eeClient.SendFBMessage(c.ctx, chatJID, revokeMsg, nil, whatsmeow.SendRequestExtra{ID: revokeID})
	return err
}
