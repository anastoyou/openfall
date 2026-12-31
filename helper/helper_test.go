package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/binary"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"slices"
	"testing"

	"tailscale.com/ipn"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/tailcfg"
	"tailscale.com/tailcfg/nodecap"
)

func TestTargetMustBeThisComputer(t *testing.T) {
	if _, err := parseTarget("http://127.0.0.1:8765"); err != nil {
		t.Fatal(err)
	}
	for _, target := range []string{
		"", "http://127.0.0.1", "https://127.0.0.1:1", "http://192.168.1.1:80",
		"http://localhost:80", "http://127.0.0.1:80/files", "http://127.0.0.1:80@example.com",
	} {
		if _, err := parseTarget(target); err == nil {
			t.Errorf("%q was accepted", target)
		}
	}
}

func TestProxyForwardsToOpenFall(t *testing.T) {
	page := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.WriteString(w, r.Method+" "+r.Host+r.URL.Path)
	}))
	defer page.Close()
	target, err := parseTarget(page.URL)
	if err != nil {
		t.Fatal(err)
	}
	proxy := newProxy(target)
	w := httptest.NewRecorder()
	proxy.ServeHTTP(w, httptest.NewRequest("POST", "https://openfall.tail1.ts.net/mcp/x", nil))
	if got := w.Body.String(); got != "POST openfall.tail1.ts.net/mcp/x" {
		t.Errorf("got %q", got)
	}

	page.Close()
	w = httptest.NewRecorder()
	proxy.ServeHTTP(w, httptest.NewRequest("GET", "/", nil))
	if w.Code != http.StatusBadGateway {
		t.Errorf("page is gone: got %d", w.Code)
	}
}

func TestPageGetsTheAddressOfTheVisitor(t *testing.T) {
	page := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.WriteString(w, r.Header.Get("X-Forwarded-For"))
	}))
	defer page.Close()
	target, err := parseTarget(page.URL)
	if err != nil {
		t.Fatal(err)
	}
	src := netip.MustParseAddrPort("192.0.2.7:5000")
	ctx := withVisitor(t.Context(), tls.Server(&ipn.FunnelConn{Src: src}, &tls.Config{}))
	request := httptest.NewRequestWithContext(ctx, "GET", "/", nil)
	request.Header.Set("X-Forwarded-For", "1.2.3.4") // A visitor's lie
	w := httptest.NewRecorder()
	newProxy(target).ServeHTTP(w, request)
	if got := w.Body.String(); got != "192.0.2.7" {
		t.Errorf("got %q", got)
	}
}

func TestMissingFor(t *testing.T) {
	caps := func(names ...nodecap.Cap) *ipnstate.PeerStatus {
		m := tailcfg.NodeCapMap{}
		for _, name := range names {
			m[name] = nil
		}
		return &ipnstate.PeerStatus{CapMap: m}
	}
	domains := []string{"openfall.tail1234.ts.net"}
	for _, c := range []struct {
		name   string
		status *ipnstate.Status
		want   []string
	}{
		{"nothing yet", &ipnstate.Status{}, []string{"https", "funnel"}},
		{"only https", &ipnstate.Status{Self: caps(nodecap.HTTPS), CertDomains: domains}, []string{"funnel"}},
		{"no names", &ipnstate.Status{Self: caps(nodecap.HTTPS, nodecap.Funnel)}, []string{"https"}},
		{"ready", &ipnstate.Status{Self: caps(nodecap.HTTPS, nodecap.Funnel), CertDomains: domains}, nil},
	} {
		if got := missingFor(c.status); !slices.Equal(got, c.want) {
			t.Errorf("%s: got %v, want %v", c.name, got, c.want)
		}
	}
}

func TestReporterWritesOneLinePerEvent(t *testing.T) {
	var buffer bytes.Buffer
	out := &reporter{w: &buffer}
	out.send(event{Event: "approval", Text: "two\nlines", Missing: []string{"https"}})
	out.send(event{Event: "stopped"})
	want := `{"event":"approval","text":"two\nlines","missing":["https"]}` + "\n" + `{"event":"stopped"}` + "\n"
	if buffer.String() != want {
		t.Errorf("got %s", buffer.String())
	}
}

func TestFirstIPv4(t *testing.T) {
	ip, err := firstIPv4([]byte(`{"Status":0,"Answer":[{"type":5,"data":"x.ts.net."},{"type":1,"data":"192.0.2.7"}]}`))
	if err != nil || ip != "192.0.2.7" {
		t.Errorf("got %q, %v", ip, err)
	}
	if _, err := firstIPv4([]byte(`{"Status":3}`)); err != errNoRecord {
		t.Errorf("got %v", err)
	}
}

func TestAskServer(t *testing.T) {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	go func() {
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			size := make([]byte, 2)
			io.ReadFull(conn, size)
			query := make([]byte, binary.BigEndian.Uint16(size))
			io.ReadFull(conn, query)
			end := 12 + bytes.IndexByte(query[12:], 0) + 5 // Header and question, without extras
			reply := append([]byte{}, query[:end]...)
			copy(reply[2:], []byte{0x84, 3, 0, 1, 0, 0, 0, 0, 0, 0}) // "Does not exist"
			if bytes.Contains(query, []byte("exists")) {
				reply[3], reply[7] = 0, 1
				reply = append(reply, 0xc0, 12, 0, 1, 0, 1, 0, 0, 1, 44, 0, 4, 192, 0, 2, 7)
			}
			conn.Write(append(binary.BigEndian.AppendUint16(nil, uint16(len(reply))), reply...))
			conn.Close()
		}
	}()
	server := listener.Addr().String()
	if ip, err := askServer(t.Context(), server, "exists.ts.net"); err != nil || ip != "192.0.2.7" {
		t.Errorf("got %q, %v", ip, err)
	}
	if _, err := askServer(t.Context(), server, "missing.ts.net"); err != errNoRecord {
		t.Errorf("got %v", err)
	}
	listener.Close()
	if _, err := askServer(t.Context(), server, "exists.ts.net"); err == nil || err == errNoRecord {
		t.Errorf("a blocked server must not look like a missing name: %v", err)
	}
}

func TestOnlyOneHelperPerFolder(t *testing.T) {
	dir := t.TempDir()
	unlock, err := lockFolder(t.Context(), dir)
	if err != nil {
		t.Fatal(err)
	}
	ended, cancel := context.WithCancel(t.Context())
	cancel() // Do not wait for the other helper to end
	if _, err := lockFolder(ended, dir); err == nil {
		t.Fatal("two helpers got the same folder")
	}
	unlock()
	again, err := lockFolder(t.Context(), dir)
	if err != nil {
		t.Fatal(err)
	}
	again()
}
