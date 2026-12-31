package main

import (
	"context"
	"os"
	"path/filepath"
	"time"

	"golang.org/x/sys/windows"
)

// lockFolder makes sure that only one helper uses the identity in dir. A helper that is just
// ending gets some time. Windows releases the lock by itself when the helper ends.
func lockFolder(ctx context.Context, dir string) (unlock func(), err error) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	file, err := os.OpenFile(filepath.Join(dir, "helper.lock"), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, err
	}
	const flags = windows.LOCKFILE_EXCLUSIVE_LOCK | windows.LOCKFILE_FAIL_IMMEDIATELY
	for giveUp := time.Now().Add(stopLimit + 2*time.Second); ; {
		err = windows.LockFileEx(windows.Handle(file.Fd()), flags, 0, 1, 0, new(windows.Overlapped))
		if err == nil {
			return func() { file.Close() }, nil
		}
		if time.Now().After(giveUp) || ctx.Err() != nil {
			file.Close()
			return nil, errInUse
		}
		time.Sleep(250 * time.Millisecond)
	}
}
