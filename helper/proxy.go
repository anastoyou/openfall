package main

import (
	"context"
	"crypto/tls"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"

	"tailscale.com/ipn"
)

var quietLog = log.New(io.Discard, "", 0)

// parseTarget accepts only a server on this computer, so the helper can never publish
// another device in the user's network.
func parseTarget(target string) (*url.URL, error) {
	u, err := url.Parse(target)
	if err != nil || u.Scheme != "http" || u.Hostname() != "127.0.0.1" || u.Port() == "" ||
		u.Path != "" || u.RawQuery != "" || u.User != nil {
		return nil, fmt.Errorf("-target must look like http://127.0.0.1:PORT, not %q", target)
	}
	return u, nil
}

type visitorKey struct{}

// withVisitor remembers the visitor's own IP address for the requests of a connection. The
// address of a Funnel connection itself is only that of Tailscale's relay.
func withVisitor(ctx context.Context, conn net.Conn) context.Context {
	if secure, ok := conn.(*tls.Conn); ok {
		conn = secure.NetConn()
	}
	if funnel, ok := conn.(*ipn.FunnelConn); ok {
		return context.WithValue(ctx, visitorKey{}, funnel.Src.Addr().Unmap().String())
	}
	return ctx
}

// newProxy forwards everything. OpenFall itself decides who may do what.
func newProxy(target *url.URL) http.Handler {
	proxy := &httputil.ReverseProxy{
		Rewrite: func(r *httputil.ProxyRequest) {
			r.SetURL(target)
			r.Out.Host = r.In.Host // OpenFall checks it
			// Replaces what the visitor claims about their IP address.
			r.SetXForwarded()
			if ip, ok := r.In.Context().Value(visitorKey{}).(string); ok {
				r.Out.Header.Set("X-Forwarded-For", ip)
			}
		},
		ErrorLog: quietLog,
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, _ error) {
			http.Error(w, "OpenFall is not running.", http.StatusBadGateway)
		},
	}
	return proxy
}
