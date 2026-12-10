# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end encryption between the client and the gateway (shared by both).

Envelope format (JSON, same on both ends):
    {"v": 1, "id": "<message id>", "iv": "<b64 12-byte nonce>", "ct": "<b64 AES-GCM ciphertext>"}

- Key: HKDF-SHA256(shared_secret, salt="studiohand-v1", info="e2e", 32 bytes)
- Cipher: AES-256-GCM, AAD = the message id (binds ciphertext to its id — a
  captured envelope cannot be replayed under a different id)
- Replay protection: the receiver checks freshness (ts inside the plaintext)
  and the gateway never runs an id twice.
- The broker only ever routes these envelopes as opaque
  strings; it has no key material.
"""

import base64
import json
import os
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_SALT = b"studiohand-v1"
_INFO = b"e2e"
MAX_AGE_S = 300  # envelopes older than this are rejected (replay window)


def derive_key(secret: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=_SALT, info=_INFO,
    ).derive(secret.encode("utf-8"))


def seal(key: bytes, obj: dict, msg_id: str) -> dict:
    iv = os.urandom(12)
    ct = AESGCM(key).encrypt(iv, json.dumps(obj).encode("utf-8"),
                             msg_id.encode("utf-8"))
    return {"v": 1, "id": msg_id,
            "iv": base64.b64encode(iv).decode(),
            "ct": base64.b64encode(ct).decode()}


def open_env(key: bytes, env: dict) -> dict:
    """Decrypt + verify an envelope. Raises on tamper (AAD/GCM failure),
    bad version, or a stale plaintext ts (replay window)."""
    if env.get("v") != 1:
        raise ValueError("unknown envelope version")
    msg_id = env["id"]
    pt = AESGCM(key).decrypt(
        base64.b64decode(env["iv"]),
        base64.b64decode(env["ct"]),
        msg_id.encode("utf-8"))
    obj = json.loads(pt.decode("utf-8"))
    ts = obj.get("ts")
    if isinstance(ts, (int, float)):
        if abs(time.time() - ts) > MAX_AGE_S:
            raise ValueError("stale envelope (outside replay window)")
    return obj


def new_secret(nbytes: int = 32) -> str:
    return base64.urlsafe_b64encode(os.urandom(nbytes)).decode().rstrip("=")
