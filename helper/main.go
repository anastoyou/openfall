// Command openfall-helper gives OpenFall's phone server a permanent public address with
// Tailscale Funnel. Tailscale is built in (tsnet), so it does not have to be installed.
//
// It reports what happens as JSON lines on stdout. openfall/tailscale.py reads them. It ends
// when stdin closes. The system does that as soon as OpenFall is gone, also after a crash.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"sync"
	"sync/atomic"
	"time"

	"tailscale.com/client/local"
	"tailscale.com/ipn"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/tailcfg/nodecap"
	"tailscale.com/tsnet"
	tsversion "tailscale.com/version"
)

const (
	machinesPage = "https://console.tailscale.com/admin/machines"
	dnsPage      = "https://console.tailscale.com/admin/dns"
	policyPage   = "https://console.tailscale.com/admin/acls"

	// Closing tsnet can take 5 seconds. After this the helper ends in any case.
	stopLimit = 8 * time.Second
)

func main() {
	target := flag.String("target", "", "local server to publish, http://127.0.0.1:PORT")
	stateDir := flag.String("state-dir", "", "folder that keeps the Tailscale identity")
	hostname := flag.String("hostname", "openfall", "first part of the public address")
	version := flag.Bool("version", false, "print the version of Tailscale and end")
	flag.Parse()
	if *version {
		fmt.Println("Tailscale", tsversion.Short())
		return
	}

	ctx, cancel := context.WithCancel(context.Background())
	out := &reporter{w: os.Stdout}
	go func() {
		io.Copy(io.Discard, os.Stdin)
		time.AfterFunc(stopLimit, func() {
			out.send(event{Event: "stopped"})
			os.Exit(0)
		})
		cancel()
	}()

	if err := run(ctx, out, *target, *stateDir, *hostname); err != nil && ctx.Err() == nil {
		out.send(event{Event: "error", Text: err.Error()})
		os.Exit(1)
	}
	out.send(event{Event: "stopped"})
}

func run(ctx context.Context, out *reporter, target, stateDir, hostname string) error {
	page, err := parseTarget(target)
	if err != nil {
		return err
	}
	if stateDir == "" {
		return errors.New("-state-dir is missing")
	}
	// The user signs in with their own account, so ignore keys meant for other programs.
	for _, name := range []string{
		"TS_AUTHKEY", "TS_AUTH_KEY", "TS_CLIENT_SECRET", "TS_CLIENT_ID", "TS_ID_TOKEN",
		"TS_AUDIENCE", "TS_CONTROL_URL", "TSNET_FORCE_LOGIN",
	} {
		os.Unsetenv(name)
	}
	unlock, err := lockFolder(ctx, stateDir)
	if err != nil {
		return err
	}
	defer unlock()

	out.send(event{Event: "starting"})
	srv := &tsnet.Server{
		Dir:      stateDir,
		Hostname: hostname,
		// These lines contain sign-in links. The app gets those as events instead.
		UserLogf: func(string, ...any) {},
	}
	defer srv.Close()
	lc, err := srv.LocalClient()
	if err != nil {
		return err
	}

	conn := &connection{lc: lc, out: out, running: make(chan struct{}, 1)}
	watchEnded := make(chan error, 1)
	go func() { watchEnded <- conn.watch(ctx) }()
	select {
	case <-conn.running:
	case err := <-watchEnded:
		return err
	case <-ctx.Done():
		return nil
	}

	status, err := waitForFunnel(ctx, lc, out)
	if err != nil {
		return err
	}
	if err := keepPublicName(ctx, srv, lc, status.CertDomains[0]); err != nil {
		return err
	}
	// This is a TLS listener. The user's own Tailscale devices can use the address as well.
	listener, err := srv.ListenFunnel("tcp", ":443")
	if err != nil {
		return err
	}
	web := &http.Server{
		Handler:           newProxy(page),
		ConnContext:       withVisitor,
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       time.Minute,
		MaxHeaderBytes:    16 << 10,
		ErrorLog:          quietLog,
	}
	defer web.Close()
	webEnded := make(chan error, 1)
	go func() { webEnded <- web.Serve(listener) }()

	domain := status.CertDomains[0]
	out.send(addressEvent("certificate", domain, status))
	if err := fetchCertificate(ctx, lc, domain); err != nil {
		return err
	}
	var mu sync.Mutex
	stopCheck := func() {}
	announce := func() {
		mu.Lock()
		defer mu.Unlock()
		stopCheck()
		if st, err := lc.StatusWithoutPeers(ctx); err == nil {
			status = st // Signing in again changes the expiry date
		}
		out.send(addressEvent("online", domain, status))
		var checkCtx context.Context
		checkCtx, stopCheck = context.WithCancel(ctx)
		go checkFromInternet(checkCtx, out, domain)
	}
	conn.announce.Store(&announce)
	announce()

	select {
	case err := <-webEnded:
		return err
	case err := <-watchEnded:
		return err
	case <-ctx.Done():
		return nil
	}
}

// keepPublicName leaves Funnel switched on in the saved settings, also after the helper ends.
//
// ListenFunnel switches it off at every stop, unless it was already on. The name was then missing
// in the public DNS after a night offline. DNS servers remember "does not exist" for 5 minutes, so
// visitors could not reach the address right after the next start. Tailscale uses this setting to
// decide if a node needs its name (WireIngress in tailcfg.Hostinfo).
func keepPublicName(ctx context.Context, srv *tsnet.Server, lc *local.Client, domain string) error {
	// The first Up clears the saved settings, so it has to come before this.
	if _, err := srv.Up(ctx); err != nil {
		return err
	}
	return lc.SetServeConfig(ctx, &ipn.ServeConfig{
		AllowFunnel: map[ipn.HostPort]bool{ipn.HostPort(domain + ":443"): true},
	})
}

func addressEvent(kind, domain string, st *ipnstate.Status) event {
	e := event{Event: kind, URL: "https://" + domain}
	if st.Self != nil && st.Self.KeyExpiry != nil {
		e.KeyExpiry = st.Self.KeyExpiry.UTC().Format(time.RFC3339)
	}
	return e
}

// connection follows the state of the Tailscale connection.
type connection struct {
	lc       *local.Client
	out      *reporter
	running  chan struct{}
	announce atomic.Pointer[func()] // Set once the address works; called again after a break
	hasLink  atomic.Bool            // The user has a sign-in link for the current sign-in
}

func (c *connection) watch(ctx context.Context) error {
	watcher, err := c.lc.WatchIPNBus(ctx, ipn.NotifyInitialState)
	if err != nil {
		return err
	}
	defer watcher.Close()
	lastURL := ""
	lastState := ipn.NoState
	for {
		n, err := watcher.Next()
		if err != nil {
			return fmt.Errorf("lost the connection to the Tailscale library: %w", err)
		}
		if n.ErrMessage != nil {
			return errors.New(*n.ErrMessage)
		}
		if n.BrowseToURL != nil && *n.BrowseToURL != "" && *n.BrowseToURL != lastURL {
			lastURL = *n.BrowseToURL
			c.hasLink.Store(true)
			c.out.send(event{Event: "login", URL: lastURL})
		}
		if n.State == nil || *n.State == lastState {
			continue
		}
		wasRunning := lastState == ipn.Running
		lastState = *n.State
		switch lastState {
		case ipn.Running:
			c.hasLink.Store(false)
			if announce := c.announce.Load(); announce != nil {
				(*announce)()
			}
			select {
			case c.running <- struct{}{}:
			default:
			}
		case ipn.NeedsLogin:
			if wasRunning {
				c.out.send(event{Event: "offline"})
			}
			// tsnet asks for a link at the first sign-in, but not when a sign-in has expired.
			time.AfterFunc(5*time.Second, func() {
				if ctx.Err() == nil && !c.hasLink.Load() {
					c.lc.StartLoginInteractive(ctx)
				}
			})
		case ipn.NeedsMachineAuth:
			c.out.send(event{Event: "device_approval", URL: machinesPage})
		default:
			if wasRunning {
				c.out.send(event{Event: "offline"})
			}
		}
	}
}

// missingFor lists what the account still has to allow: "https", "funnel" or both.
func missingFor(st *ipnstate.Status) []string {
	var missing []string
	if st.Self == nil || !st.Self.HasCap(nodecap.HTTPS) || len(st.CertDomains) == 0 {
		missing = append(missing, "https")
	}
	if st.Self == nil || !st.Self.HasCap(nodecap.Funnel) {
		missing = append(missing, "funnel")
	}
	return missing
}

// waitForFunnel returns when the account allows Funnel. Until then it tells the user which
// page to approve. ListenFunnel only fails in this case, so this does what "tailscale funnel"
// does (enableFeatureInteractive in the Tailscale source).
func waitForFunnel(ctx context.Context, lc *local.Client, out *reporter) (*ipnstate.Status, error) {
	told := ""
	for first := true; ; first = false {
		st, err := lc.StatusWithoutPeers(ctx)
		if err != nil {
			return nil, err
		}
		missing := missingFor(st)
		if len(missing) == 0 {
			return st, nil
		}
		// Right after connecting the settings may still be on their way.
		if now := fmt.Sprint(missing); !first && now != told {
			told = now
			out.send(approvalFor(ctx, lc, missing))
		}
		select {
		case <-time.After(2 * time.Second):
		case <-ctx.Done():
			return nil, ctx.Err()
		}
	}
}

func approvalFor(ctx context.Context, lc *local.Client, missing []string) event {
	ctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	result := event{Event: "approval", Missing: missing, URL: policyPage}
	if missing[0] == "https" {
		result.URL = dnsPage
	}
	info, err := lc.QueryFeature(ctx, "funnel")
	if err == nil && !info.Complete {
		result.Text = info.Text
		if info.URL != "" {
			result.URL = info.URL
		}
	}
	return result
}

// fetchCertificate gets the HTTPS certificate now, so the first visitor does not have to wait.
// tsnet keeps it in the state folder. Tries are few because Let's Encrypt limits them.
func fetchCertificate(ctx context.Context, lc *local.Client, domain string) error {
	var err error
	for try := range 3 {
		if try > 0 {
			select {
			case <-time.After(30 * time.Second):
			case <-ctx.Done():
				return ctx.Err()
			}
		}
		limited, cancel := context.WithTimeout(ctx, 3*time.Minute)
		_, _, err = lc.CertPair(limited, domain)
		cancel()
		if err == nil {
			return nil
		}
	}
	return fmt.Errorf("could not get the HTTPS certificate for %s: %w", domain, err)
}
