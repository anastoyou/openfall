package main

import "errors"

var errInUse = errors.New("another OpenFall uses this Tailscale sign-in already")
