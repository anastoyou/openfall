package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// pageMark is in openfall/web/phone.html.
const pageMark = "<title>OpenFall</title>"

var errNoRecord = errors.New("the address is not in the public DNS yet")

// checkFromInternet reports when the address really works through the public internet. A new
// name can take up to 10 minutes to appear in the public DNS.
func checkFromInternet(ctx context.Context, out *reporter, domain string) {
	started := time.Now()
	warned := false
	for {
		err := openPublicPage(ctx, domain)
		if ctx.Err() != nil {
			return
		}
		if err == nil {
			out.send(event{Event: "reachable", URL: "https://" + domain})
			return
		}
		if !warned && time.Since(started) > 10*time.Minute {
			warned = true
			out.send(event{Event: "unreachable", URL: "https://" + domain, Text: err.Error()})
		}
		select {
		case <-time.After(10 * time.Second):
		case <-ctx.Done():
			return
		}
	}
}

func openPublicPage(ctx context.Context, domain string) error {
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	ip, err := publicIP(ctx, domain)
	if err != nil {
		return err
	}
	transport := &http.Transport{
		DialContext: func(ctx context.Context, network, _ string) (net.Conn, error) {
			var d net.Dialer
			return d.DialContext(ctx, network, net.JoinHostPort(ip, "443"))
		},
	}
	defer transport.CloseIdleConnections()
	body, err := get(ctx, &http.Client{Transport: transport}, "https://"+domain+"/", "text/html")
	if err != nil {
		return err
	}
	if !strings.Contains(string(body), pageMark) {
		return errors.New("the address answers, but not with OpenFall")
	}
	return nil
}

// publicIP finds the address of the relay in the public DNS. It asks the DNS servers that are
// responsible for the name. Any other DNS server that is asked too early would remember for
// 5 minutes that the name does not exist, and visitors who use it would then fail as well.
func publicIP(ctx context.Context, domain string) (string, error) {
	if servers, err := net.DefaultResolver.LookupNS(ctx, "ts.net"); err == nil {
		for _, server := range servers[:min(2, len(servers))] {
			ip, err := askServer(ctx, net.JoinHostPort(strings.TrimSuffix(server.Host, "."), "53"), domain)
			if err == nil || err == errNoRecord {
				return ip, err
			}
		}
	}
	// This network blocks direct questions.
	query := "https://cloudflare-dns.com/dns-query?type=A&name=" + url.QueryEscape(domain)
	body, err := get(ctx, http.DefaultClient, query, "application/dns-json")
	if err != nil {
		return "", fmt.Errorf("could not ask the public DNS: %w", err)
	}
	return firstIPv4(body)
}

// askServer asks one DNS server over TCP, because some networks answer UDP questions themselves.
func askServer(ctx context.Context, server, domain string) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	resolver := net.Resolver{
		PreferGo: true,
		Dial: func(ctx context.Context, _, _ string) (net.Conn, error) {
			var d net.Dialer
			return d.DialContext(ctx, "tcp", server)
		},
	}
	ips, err := resolver.LookupIP(ctx, "ip4", domain+".")
	if e, ok := errors.AsType[*net.DNSError](err); ok && e.IsNotFound {
		return "", errNoRecord
	}
	if err != nil {
		return "", err
	}
	return ips[0].String(), nil
}

func firstIPv4(body []byte) (string, error) {
	var reply struct {
		Answer []struct {
			Type int    `json:"type"`
			Data string `json:"data"`
		}
	}
	if err := json.Unmarshal(body, &reply); err != nil {
		return "", fmt.Errorf("the public DNS sent an unknown answer: %w", err)
	}
	for _, record := range reply.Answer {
		if ip := net.ParseIP(record.Data); record.Type == 1 && ip != nil {
			return ip.String(), nil
		}
	}
	return "", errNoRecord
}

func get(ctx context.Context, client *http.Client, address, accept string) ([]byte, error) {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, address, nil)
	if err != nil {
		return nil, err
	}
	request.Header.Set("Accept", accept)
	response, err := client.Do(request)
	if err != nil {
		return nil, err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("%s answered %s", request.URL.Host, response.Status)
	}
	return io.ReadAll(io.LimitReader(response.Body, 1<<20))
}
