//go:build !windows

package main

import (
	"context"
	"os"
	"path/filepath"
	"time"

	"golang.org/x/sys/unix"
)

// lockFolder does the same as in lock_windows.go.
func lockFolder(ctx context.Context, dir string) (unlock func(), err error) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	file, err := os.OpenFile(filepath.Join(dir, "helper.lock"), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, err
	}
	for giveUp := time.Now().Add(stopLimit + 2*time.Second); ; {
		if unix.Flock(int(file.Fd()), unix.LOCK_EX|unix.LOCK_NB) == nil {
			return func() { file.Close() }, nil
		}
		if time.Now().After(giveUp) || ctx.Err() != nil {
			file.Close()
			return nil, errInUse
		}
		time.Sleep(250 * time.Millisecond)
	}
}
