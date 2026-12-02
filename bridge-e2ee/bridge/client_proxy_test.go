package bridge

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestAccountProxyReceivesHTTPSConnect(t *testing.T) {
	requests := make(chan string, 1)
	proxy := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		select {
		case requests <- r.Method + " " + r.Host:
		default:
		}
		w.WriteHeader(http.StatusBadGateway)
	}))
	defer proxy.Close()

	client, err := NewClient(&ClientConfig{
		Platform: "facebook", E2EEMemoryOnly: true, LogLevel: "none", Proxy: proxy.URL,
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.cancel()
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, "https://messenger.example.invalid/", nil)
	if err != nil {
		t.Fatal(err)
	}
	response, err := client.Messagix.GetHTTP().HTTP.Do(request)
	if response != nil {
		response.Body.Close()
	}
	if err == nil {
		t.Fatal("expected the mock proxy to refuse the tunnel")
	}
	select {
	case got := <-requests:
		if got != "CONNECT messenger.example.invalid:443" {
			t.Fatalf("unexpected proxy request %q", got)
		}
	default:
		t.Fatal("proxy did not receive a CONNECT request")
	}
}

func TestProxyDiagnosticRedactsUserInfo(t *testing.T) {
	log := redactLogString("dial socks5://fixture-user:fixture-secret@proxy.example.invalid:1080")
	if strings.Contains(log, "fixture-") || !strings.Contains(log, "proxy.example.invalid") {
		t.Fatalf("proxy diagnostic did not redact userinfo: %q", log)
	}
}
