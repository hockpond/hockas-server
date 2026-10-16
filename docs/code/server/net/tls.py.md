# server/net/tls.py

**What this file does.** It sets up TLS (the encryption layer behind HTTPS) for the game connection and keeps the certificate fresh without restarting the server. `ServerTLS` builds one `ssl.SSLContext` from a certificate file and a private-key file, requires TLS 1.2 or newer, and can reload the files when they change on disk; `watch()` checks every 30 seconds. `is_loopback()` tells `server/app.py` whether a host is local-only, which is the only case where plaintext (unencrypted) connections are allowed without an explicit flag.

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | stdlib: `asyncio`, `ipaddress`, `logging`, `os`, `ssl` |
| Used by | `server/app.py`: `ServerTLS` (built in `main`, `watch()` started in `serve`), `HANDSHAKE_TIMEOUT` (passed to `asyncio.start_server` in `start`), `is_loopback` (plaintext policy in `main`) |
| Produces files for it | `tools/certs.py` (`renew` writes `certs/server.pem` + `certs/server.key`) |
| Tests | `tests/test_tls.py` (TLS 1.3 game login, TLS 1.2 minimum, wrong CA / wrong name refused, plaintext client gets nothing, renewed cert served without restart, mismatched pair keeps the old cert, loopback policy) |

```mermaid
flowchart LR
    Certs[tools/certs.py renew] -->|server.pem / server.key| Files[(files on disk)]
    Main[app.main] -->|"ServerTLS(cert, key)"| TLS[ServerTLS]
    TLS -->|reload| Files
    Serve[app.serve] -->|"ensure_future(tls.watch())"| TLS
    Start[app.start] -->|"ssl=tls.context"| Listener[asyncio server]
```

## Key ideas

| Term | Meaning |
|---|---|
| TLS | Transport Layer Security: encrypts a TCP connection and proves the server's identity with a certificate. 1.2 and 1.3 are the current safe versions. |
| Certificate / private key | The certificate (`.pem`) is public: it says "this key belongs to host `localhost`", signed by a CA. The private key proves the server owns it. They must match each other. |
| CA (certificate authority) | Whoever signs certificates. Here it is the project's own root CA; the client *pins* it (trusts only it). |
| `ssl.SSLContext` | Python's bundle of TLS settings and loaded certificates. One context serves every connection. |
| Handshake | The opening exchange of a TLS connection (versions, keys, certificate check) before any game data flows. |
| Loopback | The "this machine only" addresses: `127.0.0.0/8`, `::1`, and the name `localhost`. Nobody else on the network can reach them. |
| `mtime_ns` | A file's last-modified time in nanoseconds, from `os.stat`. |
| asyncio task / `await asyncio.sleep` | A coroutine running in the background on the event loop; `sleep` pauses only this task, not the server. |

## Walkthrough

### Lines 1–10 — docstring and imports

```python
"""TLS for the game connection: the server certificate is reloaded when its files change."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import ssl
from typing import Optional, Tuple
```

- Docstring: TLS for the game connection, with automatic reload.
- `asyncio` for the background watch loop; `ipaddress` for loopback detection; `logging` for messages; `os.stat` to see file changes; `ssl` for the TLS context; `Optional`/`Tuple` are type hints.

### Lines 12–15 — logger and timings

```python
log = logging.getLogger(__name__)

RELOAD_EVERY = 30.0
HANDSHAKE_TIMEOUT = 10.0
```

- `log` is the module logger (`server.net.tls`).
- `RELOAD_EVERY = 30.0`: seconds between file checks.
- `HANDSHAKE_TIMEOUT = 10.0`: a client must finish the TLS handshake within 10 s. `server/app.py` passes it as `ssl_handshake_timeout`, so a client that opens a socket and stays silent cannot hold it forever.

### Lines 18–24 — `is_loopback`

```python
def is_loopback(host: str) -> bool:
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
```

- `'localhost'` is accepted by name (it cannot be parsed as an IP address).
- Otherwise parse the text as an IPv4/IPv6 address and ask `is_loopback` (`127.0.0.1`, `127.x.y.z`, `::1`).
- Any other host name or `0.0.0.0` (which means "all interfaces") returns `False`. A host name like `tfm.example.com` is not resolved; it is simply "not loopback".
- Used in `server/app.py` `main`: plaintext is refused on a non-loopback `--host` unless `--plaintext` is given.

### Lines 27–34 — `ServerTLS.__init__`

```python
class ServerTLS:
    def __init__(self, cert: str, key: str):
        self.cert, self.key = cert, key
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.options |= ssl.OP_NO_COMPRESSION | ssl.OP_CIPHER_SERVER_PREFERENCE
        self._loaded: Optional[Tuple] = None
        self.reload()
```

- Line 29: remember the two file paths for later reloads.
- Line 30: `PROTOCOL_TLS_SERVER` = a server-side context that negotiates the best version both sides support. It does not ask clients for a certificate.
- Line 31: refuse anything older than TLS 1.2. TLS 1.3 is used when the client offers it (`test_game_protocol_over_tls_1_3`).
- Line 32: `|=` turns on option bits (a *bit mask*): `OP_NO_COMPRESSION` disables TLS compression (protects against the CRIME attack); `OP_CIPHER_SERVER_PREFERENCE` makes the server's cipher order win (matters for TLS 1.2).
- Line 33: `_loaded` remembers which version of the files is in the context (`None` = nothing yet).
- Line 34: load the files now. If they are missing or broken, this raises and the server does not start (better than starting without a certificate).

### Lines 36–37 — `_version`

```python
    def _version(self) -> Tuple:
        return tuple((stat.st_mtime_ns, stat.st_size) for stat in (os.stat(self.cert), os.stat(self.key)))
```

- A cheap fingerprint of both files: `(mtime_ns, size)` for the certificate and for the key. If either changes, the tuple changes. No file content is read.

### Lines 39–48 — `reload`

```python
    def reload(self) -> bool:
        version = self._version()
        if version == self._loaded:
            return False
        # a mismatched pair (renewal caught halfway) must never reach the live context
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(self.cert, self.key)
        self.context.load_cert_chain(self.cert, self.key)
        self._loaded = version
        log.info('tls certificate loaded from %s', self.cert)
        return True
```

- Lines 40–42: if the fingerprint equals the loaded one, nothing to do; return `False`.
- Lines 43–44: first load the pair into a **throw-away** context. `load_cert_chain` checks that the key matches the certificate. If renewal is half done (new key, old certificate), this raises `ssl.SSLError` here and the live context is not touched (`test_mismatched_files_keep_the_old_cert`).
- Line 45: load the pair into the live context. New handshakes use the new certificate; connections already open keep theirs.
- Line 46: remember the new fingerprint.
- Line 47: log it.
- Line 48: return `True` ("something was reloaded"); `test_renewed_cert_served_without_restart` checks both return values.

### Lines 50–56 — `watch`

```python
    async def watch(self, every: float = RELOAD_EVERY) -> None:
        while True:
            await asyncio.sleep(every)
            try:
                self.reload()
            except (OSError, ssl.SSLError) as error:
                log.warning('tls certificate not reloaded: %s', error)
```

- An endless background loop, started by `server/app.py` `serve` with `asyncio.ensure_future(tls.watch())` and cancelled when the server stops.
- Sleeps first (the files were just loaded by `__init__`), then calls `reload()`.
- Missing files (`OSError`, e.g. during a rename) or a mismatched pair (`ssl.SSLError`) only log a warning. Because `_loaded` was not updated, the next check retries. The server keeps serving the last good certificate.

## How it behaves at runtime

Renewing a certificate while players are connected:

1. `python -m server --tls-cert certs/server.pem --tls-key certs/server.key` → `main` builds `ServerTLS`, which loads the pair.
2. `serve` starts `watch()` and `start` opens the listener with `ssl=tls.context`.
3. `tools/certs.py renew` writes a new `server.key`, then a new `server.pem` (each one atomically, via a temp file and `os.replace`).
4. If the watcher wakes between the two writes, the probe load fails (mismatch) and a warning is logged; the old certificate keeps being served.
5. At the next check (≤ 30 s later) both files are new, the probe succeeds, and the live context loads them. The next client handshake gets the new certificate. Nobody is disconnected.

## Gotchas

- **Fingerprint is mtime + size**, not content. A rewrite that keeps both identical (very unlikely) would not be noticed; touching a file forces a reload.
- **Small race window**: the files could change between the probe load (line 44) and the live load (line 45). Then the live `load_cert_chain` itself could fail half-way; the comment on line 43 exists because a failed load may leave the live context with a new certificate and an old key. The probe makes this very unlikely, not impossible. `tools/certs.py` writes each file atomically, which keeps each file whole but not the pair in sync.
- **Failures repeat the warning every 30 s** until the files are fixed, because the failed version is never stored.
- **Startup is strict, reload is lenient**: bad files at start crash the server; bad files later are only logged.
- **Plaintext clients get no game data** when TLS is on; their bytes fail the handshake (`test_plaintext_client_gets_no_game_packet`).
- The client connects by host name, which must be in the certificate; IP addresses are refused by the AIR client (see README "TLS").
