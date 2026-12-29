"""Tells remembered devices the computer's new address after a restart.

The tunnel has another address at every start. So the computer leaves a note with the
newest one at ntfy.sh, a free public service that needs no account. Each device has its own
place there and its own key. The service sees only random names and encrypted text, and
nobody without the key can write a note that a device believes. It keeps notes for 12 hours.
"""

from __future__ import annotations

import base64
import hmac
import json
import os

import httpx

RELAY = "https://ntfy.sh"  # Also in web/phone.js and in the rules for the phone page
NONCE_BYTES = 16
BLOCK_BYTES = 32


def seal(key: bytes, address: str) -> str:
    """Encrypt a note, then sign the result. web/phone.js checks and reads it.

    Python has no cipher of its own, and a library for this has no version for every Mac.
    So HMAC makes the key stream: one block for each number, never twice for a nonce.
    """
    nonce = os.urandom(NONCE_BYTES)
    note = json.dumps({"address": address}).encode()
    stream = b"".join(
        hmac.digest(key, b"stream" + nonce + bytes([number]), "sha256")
        for number in range(len(note) // BLOCK_BYTES + 1)
    )
    hidden = nonce + bytes(a ^ b for a, b in zip(note, stream, strict=False))
    return base64.b64encode(hidden + hmac.digest(key, b"sign" + hidden, "sha256")).decode()


def leave_note(topic: str, key: bytes, address: str) -> None:
    response = httpx.post(
        f"{RELAY}/{topic}", content=seal(key, address), timeout=20,
        headers={"Firebase": "no"},  # Not passed on to Google
    )
    response.raise_for_status()
