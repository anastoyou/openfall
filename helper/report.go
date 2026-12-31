package main

import (
	"encoding/json"
	"io"
	"sync"
)

// event is one JSON line on stdout. It never contains keys.
type event struct {
	// Event is one of: starting, login, device_approval, approval, certificate, online,
	// reachable, unreachable, offline, error, stopped.
	Event     string   `json:"event"`
	URL       string   `json:"url,omitempty"`
	Text      string   `json:"text,omitempty"`
	Missing   []string `json:"missing,omitempty"`
	KeyExpiry string   `json:"key_expiry,omitempty"`
}

type reporter struct {
	mu sync.Mutex
	w  io.Writer
}

func (r *reporter) send(e event) {
	line, err := json.Marshal(e)
	if err != nil {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	r.w.Write(append(line, '\n'))
}
