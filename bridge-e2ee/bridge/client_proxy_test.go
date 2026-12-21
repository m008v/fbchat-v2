package bridge

import (
	"context"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"testing/synctest"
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

func newMediaTestClient(t *testing.T, proxy string) *Client {
	t.Helper()
	client, err := NewClient(&ClientConfig{
		Platform: "facebook", E2EEMemoryOnly: true, LogLevel: "none", Proxy: proxy,
	})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(client.Disconnect)
	return client
}

func TestDownloadMediaUsesAccountProxy(t *testing.T) {
	requests := make(chan string, 8)
	newProxy := func(name string, useTLS bool) *httptest.Server {
		server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			requests <- name + " " + r.Method + " " + r.Host
			w.WriteHeader(http.StatusBadGateway)
		}))
		if useTLS {
			server.StartTLS()
		} else {
			server.Start()
		}
		t.Cleanup(server.Close)
		return server
	}

	// Keep the default path on loopback too, even if account routing regresses.
	fallbackURL, err := url.Parse(newProxy("default", false).URL)
	if err != nil {
		t.Fatal(err)
	}
	previous := http.DefaultTransport
	fallback := &http.Transport{Proxy: http.ProxyURL(fallbackURL)}
	http.DefaultTransport = fallback
	t.Cleanup(func() {
		http.DefaultTransport = previous
		fallback.CloseIdleConnections()
	})

	first := newMediaTestClient(t, newProxy("first", false).URL)
	secureProxy := newProxy("second", true)
	second := newMediaTestClient(t, secureProxy.URL)
	second.mediaTransport.TLSClientConfig = secureProxy.Client().Transport.(*http.Transport).TLSClientConfig.Clone()
	unconfigured := newMediaTestClient(t, "")
	for _, test := range []struct {
		client *Client
		proxy  string
	}{
		{first, "first"},
		{second, "second"},
		{unconfigured, "default"},
		{first, "first"},
	} {
		if _, err := test.client.DownloadMedia("https://media.fbcdn.net/file"); err == nil {
			t.Fatal("expected the test proxy to reject the tunnel")
		}
		select {
		case got := <-requests:
			if want := test.proxy + " CONNECT media.fbcdn.net:443"; got != want {
				t.Errorf("proxy request = %q, want %q", got, want)
			}
		default:
			t.Errorf("proxy %q did not receive CONNECT", test.proxy)
		}
	}

	first.Disconnect()
	if _, err := first.DownloadMedia("https://media.fbcdn.net/file"); !errors.Is(err, context.Canceled) {
		t.Errorf("download after disconnect returned %v, want context.Canceled", err)
	}
	t.Run("SOCKS5", func(t *testing.T) {
		_, peer, done := startSOCKS5MediaDownload(t)
		if _, err := peer.Write([]byte{5, 0xff}); err != nil {
			t.Fatal(err)
		}
		if err := <-done; err == nil {
			t.Fatal("expected the SOCKS5 proxy to reject authentication")
		}
	})
	t.Run("SOCKS5Cancel", func(t *testing.T) {
		client, peer, done := startSOCKS5MediaDownload(t)
		client.cancel()
		assertSOCKS5DownloadClosed(t, peer, done, context.Canceled)
	})
	t.Run("SOCKS5Timeout", func(t *testing.T) {
		synctest.Test(t, func(t *testing.T) {
			_, peer, done := startSOCKS5MediaDownload(t)
			if err := peer.SetDeadline(time.Now().Add(mediaDownloadTimeout + time.Second)); err != nil {
				t.Fatal(err)
			}
			assertSOCKS5DownloadClosed(t, peer, done, context.DeadlineExceeded)
		})
	})
	select {
	case got := <-requests:
		t.Errorf("unexpected extra proxy request: %q", got)
	default:
	}
}

func startSOCKS5MediaDownload(t *testing.T) (*Client, net.Conn, <-chan error) {
	t.Helper()
	client := newMediaTestClient(t, "socks5://proxy.invalid:1080")
	// Intercept the first hop in memory. No DNS lookup or upstream connection.
	local, peer := net.Pipe()
	t.Cleanup(func() {
		peer.Close()
		local.Close()
	})
	client.mediaTransport.DialContext = func(_ context.Context, _, addr string) (net.Conn, error) {
		if addr != "proxy.invalid:1080" {
			return nil, errors.New("unexpected dial target")
		}
		return local, nil
	}
	if err := peer.SetDeadline(time.Now().Add(3 * time.Second)); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() {
		_, err := client.DownloadMedia("https://media.fbcdn.net/file")
		done <- err
	}()
	var greeting [3]byte
	if _, err := io.ReadFull(peer, greeting[:]); err != nil {
		t.Fatal(err)
	}
	if greeting != [3]byte{5, 1, 0} {
		t.Fatalf("unexpected SOCKS5 greeting: %x", greeting)
	}
	return client, peer, done
}

func assertSOCKS5DownloadClosed(t *testing.T, peer net.Conn, done <-chan error, want error) {
	t.Helper()
	if err := <-done; !errors.Is(err, want) {
		t.Fatalf("download error = %v, want %v", err, want)
	}
	if _, err := peer.Read(make([]byte, 1)); !errors.Is(err, io.EOF) {
		t.Fatalf("proxy read after download returned %v, want EOF", err)
	}
}
