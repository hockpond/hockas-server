# tools/certs.py

What this file does: manages a small private certificate authority (CA) and short-lived TLS certificates for the game server, by driving the `openssl` command-line program (version 3.4 or newer). `init` creates a root CA once on your PC; `issuer` creates a second, restricted signing CA that can be copied to a server machine and can only sign certificates for given host names; `renew` issues (or re-issues when needed) the server's certificate and key, valid at most 7 days. The server then runs with `--tls-cert certs/server.pem --tls-key certs/server.key` and reloads the files when they change.

## Where it fits

| Direction | File | Why |
|---|---|---|
| Called by | a human / scripts | `python tools/certs.py init`, `renew --name localhost` (README "TLS"); `tfm-client/run.sh` runs `renew` before each start; a Docker `certs` service runs it on a timer (README) |
| Tested by | `tests/test_tls.py` | `CertsToolTest` calls `certs.main([...])` and `certs.openssl(...)`; `TlsServerTest` uses the produced files to start a TLS server |
| Output used by | `server/net/tls.py` (`ServerTLS`) | loads `server.pem` + `server.key` and reloads them when their mtime/size change |
| Output used by | `server/app.py` | `--tls-cert` / `--tls-key` options |
| Depends on | `openssl` CLI on `PATH` | all crypto is done by openssl |

It imports nothing from `server/`.

```mermaid
flowchart TD
    init[certs.py init] --> root[(~/.tfm/ca: key.pem, cert.pem, root.pem, cert.der)]
    root -->|issuer --name host DIR| iss[(DIR: key.pem, cert.pem, root.pem)]
    root -->|renew, no --issuer| out[(certs/: server.key, server.pem, ca.pem)]
    iss -->|renew --issuer DIR| out
    out --> tls[server/net/tls.py ServerTLS]
    root -->|cert.der pinned| client[game client]
```

## Key ideas

- **TLS**: the encryption used by HTTPS; here it wraps the game's TCP connection.
- **Certificate**: a signed document saying "this public key belongs to name X", valid between two dates. Stored as **PEM** (base64 text with `-----BEGIN CERTIFICATE-----`) or **DER** (the same data in binary).
- **Private key**: the secret half of a key pair. Whoever holds the CA's private key can create trusted certificates, so it must stay private.
- **CA (certificate authority)**: a certificate allowed to sign other certificates (`CA:TRUE`).
  - **Root CA**: self-signed; clients trust it directly.
  - **Intermediate / issuer CA**: signed by the root; can sign server certificates.
- **Chain**: server certificate + intermediate(s), so the client can link the server cert to the trusted root.
- **CSR (certificate signing request)**: a request containing the public key and the subject name, signed with the new private key.
- **Extensions** (X.509 v3 fields):

  | Extension | Meaning |
  |---|---|
  | `basicConstraints=CA:TRUE/FALSE` | may this certificate sign others? `pathlen:0` = it may sign only end certificates, not more CAs |
  | `keyUsage` | what the key may do: `keyCertSign`/`cRLSign` (CA work), `digitalSignature` (TLS handshake) |
  | `extendedKeyUsage=serverAuth` | valid only for TLS servers |
  | `subjectAltName` (SAN) | the host names the certificate is valid for, e.g. `DNS:localhost` |
  | `nameConstraints=permitted;DNS:x` | a CA may only sign names equal to `x` or under it (`*.x`) |
  | `subjectKeyIdentifier` / `authorityKeyIdentifier` | hashes that link a certificate to its signer |
  | `critical` | a client that does not understand this extension must reject the certificate |

- **Serial number**: unique id of a certificate within its CA; here 16 random bytes.
- **EC P-256**: an elliptic-curve key type; small keys, fast, widely supported.
- **Atomic write**: write to a temporary file, then rename it over the target in one step, so a reader (the server reloading the cert) never sees a half-written file.
- **File mode**: Unix permissions. `0o600` = only the owner can read/write; `0o666` = everyone can read/write, reduced by the process **umask** (usually to `0o644`).

## Walkthrough

### Lines 1–7 — shebang and docstring

```python
#!/usr/bin/env python3
"""Private CA and short-lived TLS certificates for the game server (openssl 3.4+ CLI).

python tools/certs.py init                                  root CA in ~/.tfm/ca (TFM_CA_DIR); its key stays there
python tools/certs.py issuer --name tfm.example.com DIR     name-constrained signing CA for a server host
python tools/certs.py renew --name localhost [--out certs] [--issuer DIR]   reissue the server cert when due
"""
```

- Shebang for direct execution, then the three sub-commands. "openssl 3.4+" because `-not_before` / `-not_after` on `openssl x509` (used in `validity`) only exist from 3.4.

### Lines 9–19 — imports

```python
from __future__ import annotations

import argparse
import datetime
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Sequence
```

- `subprocess` runs `openssl`; `secrets` makes random serial numbers; `tempfile` holds key/config files during signing; `datetime` builds validity dates; `pathlib.Path` for paths.

### Lines 21–30 — settings

```python
CA_DIR = Path(os.environ.get('TFM_CA_DIR') or Path.home() / '.tfm' / 'ca')
OUT_DIR = Path(__file__).resolve().parent.parent / 'certs'
ROOT_DAYS = 3650
ISSUER_DAYS = 90
SERVER_DAYS = 7
RENEW_BEFORE_DAYS = 2
BACKDATE = datetime.timedelta(hours=1)  # tolerate clients whose clock is a bit behind
PRIVATE_MODE = 0o600
PUBLIC_MODE = 0o666
SERIAL_BYTES = 16
```

| Name | Value | Meaning |
|---|---|---|
| `CA_DIR` | `$TFM_CA_DIR` or `~/.tfm/ca` | where the root CA lives (outside the repo, so the key is never committed). An empty `TFM_CA_DIR` falls back to the default thanks to `or` |
| `OUT_DIR` | `<repo>/certs` | default output of `renew` |
| `ROOT_DAYS` | 3650 | root CA valid ~10 years |
| `ISSUER_DAYS` | 90 | default life of an issuer CA |
| `SERVER_DAYS` | 7 | default and **maximum** life of a server certificate |
| `RENEW_BEFORE_DAYS` | 2 | `renew` reissues when less than 2 days remain |
| `BACKDATE` | 1 hour | "valid from" is set 1 h in the past so clients with a slow clock accept a fresh cert |
| `PRIVATE_MODE` / `PUBLIC_MODE` | `0o600` / `0o666` | file permissions for keys / certificates |
| `SERIAL_BYTES` | 16 | 128-bit random serial numbers |

### Lines 32–34 — root CA extensions

```python
ROOT_EXTENSIONS = (
    'basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n'
)
```

- An openssl config snippet: the root is a CA, may only sign certificates and revocation lists, and gets a key identifier. No path length limit, so it can sign issuer CAs.

### Lines 35–41 — issuer CA extensions

```python
ISSUER_EXTENSIONS = (
    'basicConstraints=critical,CA:TRUE,pathlen:0\n'
    'keyUsage=critical,keyCertSign,cRLSign\n'
    'subjectKeyIdentifier=hash\n'
    'authorityKeyIdentifier=keyid\n'
    'nameConstraints=critical,{permitted}\n'
)
```

- A CA that can sign only end certificates (`pathlen:0`), linked to the root (`authorityKeyIdentifier`), and restricted by `nameConstraints`. `{permitted}` is filled by `str.format` in `issuer()` with e.g. `permitted;DNS:tfm.example.com`. If this issuer's key is stolen, the thief can only make certificates for that host, not for any name.

### Lines 42–49 — server certificate extensions

```python
SERVER_EXTENSIONS = (
    'basicConstraints=critical,CA:FALSE\n'
    'keyUsage=critical,digitalSignature\n'
    'extendedKeyUsage=serverAuth\n'
    'subjectAltName={sans}\n'
    'subjectKeyIdentifier=hash\n'
    'authorityKeyIdentifier=keyid\n'
)
```

- Not a CA, key only for signatures, only for TLS servers, valid for the names in `{sans}` (e.g. `DNS:localhost,DNS:tfm.test`).

### Lines 52–56 — `run_openssl`

```python
def run_openssl(args: Sequence[str], stdin: Optional[bytes] = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(['openssl', *args], input=stdin, capture_output=True)
    except FileNotFoundError:
        sys.exit('certs.py: openssl not found on PATH')
```

- Runs `openssl <args>`, feeding `stdin` bytes if given and capturing stdout/stderr. Arguments are passed as a list, so no shell is involved (no quoting/injection issues).
- If `openssl` is not installed, exit with a clear message (`sys.exit(str)` prints it to stderr and exits with code 1).

### Lines 59–63 — `openssl`

```python
def openssl(*args: str, stdin: Optional[bytes] = None) -> bytes:
    result = run_openssl(args, stdin)
    if result.returncode != 0:
        sys.exit(f'certs.py: openssl {args[0]} failed: {result.stderr.decode(errors="replace").strip()}')
    return result.stdout
```

- "Must succeed" wrapper: returns stdout bytes, or exits with openssl's error text (`args[0]` is the openssl sub-command, e.g. `x509`). The test uses `certs.openssl('verify', ...)` and expects `SystemExit` for a bad chain.

### Lines 66–67 — `openssl_succeeds`

```python
def openssl_succeeds(*args: str) -> bool:
    return run_openssl(args).returncode == 0
```

- "Yes/no question" wrapper for checks like `-checkend` and `verify`, where failure is a normal answer.

### Lines 70–76 — dates

```python
def stamp(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).strftime('%Y%m%d%H%M%SZ')


def validity(days: int) -> List[str]:
    now = datetime.datetime.now(datetime.timezone.utc)
    return ['-not_before', stamp(now - BACKDATE), '-not_after', stamp(now + datetime.timedelta(days=days))]
```

- `stamp`: format a time as openssl's `YYYYMMDDHHMMSSZ` in UTC (`Z` = UTC).
- `validity`: openssl options for "valid from 1 hour ago until `days` from now".

### Lines 79–93 — safe file writing

```python
def write_atomically(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, 'wb') as file:
        file.write(data)
    os.replace(temp, path)


def write_private(path: Path, data: bytes) -> None:
    write_atomically(path, data, PRIVATE_MODE)


def write_public(path: Path, data: bytes) -> None:
    write_atomically(path, data, PUBLIC_MODE)
```

- Line 80: create the folder if needed.
- Line 81: temporary file next to the target (`server.key.tmp`), on the same disk, so the rename is atomic.
- Line 82: low-level `os.open` so the file is **created with** the given permissions (a key is never briefly world-readable, which could happen with `open()` + `chmod` later).
- Lines 83–84: write the bytes and close.
- Line 85: `os.replace` renames over the target in one step (works on Windows too, unlike `os.rename` when the target exists).
- Lines 88–93: shortcuts for keys (`0o600`) and public files (`0o666` minus umask). `test_private_keys_are_not_world_readable` checks group/other bits of keys are 0.

### Lines 96–97 — `new_key`

```python
def new_key() -> bytes:
    return openssl('genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256')
```

- Generates a new EC P-256 private key and returns it as PEM bytes (unencrypted). Every certificate, including each renewal, gets a fresh key.

### Lines 100–123 — `sign`

```python
def sign(key: bytes, subject: str, extensions: str, issuer: Optional[Path], days: int) -> bytes:
    with tempfile.TemporaryDirectory() as work_dir:
        key_file = Path(work_dir) / 'key.pem'
        extensions_file = Path(work_dir) / 'ext.cnf'
        key_file.write_bytes(key)
        extensions_file.write_text('[ext]\n' + extensions)
        csr = openssl('req', '-new', '-key', str(key_file), '-subj', subject)
        args = [
            'x509',
            '-req',
            '-sha256',
            '-set_serial',
            '0x' + secrets.token_hex(SERIAL_BYTES),
            *validity(days),
            '-extfile',
            str(extensions_file),
            '-extensions',
            'ext',
        ]
        if issuer is None:
            args += ['-key', str(key_file)]
        else:
            args += ['-CA', str(issuer / 'cert.pem'), '-CAkey', str(issuer / 'key.pem')]
        return openssl(*args, stdin=csr)
```

- Creates a certificate for `key` with `subject` and `extensions`, signed by `issuer` (a CA folder) or self-signed if `issuer` is `None`. Returns the certificate PEM.
- Line 101: a temporary folder (a context manager: deleted with its files when the `with` block ends). openssl needs real files for the key and extensions.
- Lines 102–105: write the key and an extensions file with one section named `[ext]`.
- Line 106: make the CSR with subject like `/CN=localhost` (CN = common name). Output goes to stdout as bytes.
- Lines 107–118: `openssl x509 -req` turns the CSR (read from stdin) into a certificate: SHA-256 signature, random hex serial, validity dates, extensions from the `[ext]` section.
- Lines 119–120: self-signed: sign with the certificate's own key (root CA case).
- Lines 121–122: signed by a CA: its `cert.pem` and `key.pem` inside the folder.
- Line 123: run and return the certificate.
- The temporary key file is written with default permissions in a private temp folder (created `0o700` by `tempfile`), and removed right after.

### Lines 126–136 — `init`

```python
def init(ca_dir: Path) -> None:
    if (ca_dir / 'key.pem').exists():
        print(f'root CA already in {ca_dir}')
        return
    key = new_key()
    cert = sign(key, '/CN=TFM private root CA', ROOT_EXTENSIONS, None, ROOT_DAYS)
    write_private(ca_dir / 'key.pem', key)
    write_public(ca_dir / 'cert.pem', cert)
    write_public(ca_dir / 'root.pem', cert)
    write_public(ca_dir / 'cert.der', openssl('x509', '-outform', 'DER', stdin=cert))
    print(f'root CA created in {ca_dir} (keep key.pem private; clients pin cert.der)')
```

- Lines 127–129: idempotent: never overwrite an existing root (that would break every client that trusts it).
- Lines 130–131: new key, self-signed 10-year root.
- Line 132: private key, `0o600`.
- Lines 133–134: the same certificate as `cert.pem` ("the signing cert of this folder") and `root.pem` ("the trust anchor"). This gives the root folder the same layout as an issuer folder, so `renew` can use either as a signer.
- Line 135: a binary DER copy for the client, which pins (trusts exactly) this CA.

### Lines 139–146 — `issuer`

```python
def issuer(ca_dir: Path, out: Path, names: Sequence[str], days: int) -> None:
    key = new_key()
    permitted = ','.join(f'permitted;DNS:{name}' for name in names)
    cert = sign(key, f'/CN=TFM issuer {names[0]}', ISSUER_EXTENSIONS.format(permitted=permitted), ca_dir, days)
    write_private(out / 'key.pem', key)
    write_public(out / 'cert.pem', cert)
    write_public(out / 'root.pem', (ca_dir / 'root.pem').read_bytes())
    print(f'issuer for {", ".join(names)} in {out}, valid {days} days')
```

- Creates a name-constrained intermediate CA in folder `out`, signed by the root in `ca_dir`.
- Line 141: e.g. `permitted;DNS:tfm.example.com,permitted;DNS:other.example.com`.
- Line 142: subject `TFM issuer <first name>`, signed by the root, valid `days` (default 90; no maximum enforced here).
- Lines 143–145: the issuer's key, its certificate, and a copy of the root (needed later to verify and to build `ca.pem`).
- Copy `out` to the server host; the root key stays home. Note: it always overwrites an existing issuer in `out`.

### Lines 149–155 — reading certificate fields

```python
def cert_field(cert: Path, *options: str) -> bytes:
    return openssl('x509', '-in', str(cert), '-noout', *options)


def cert_dns_names(cert: Path) -> List[str]:
    san_line = ''.join(cert_field(cert, '-ext', 'subjectAltName').decode().splitlines()[1:2])
    return sorted(part.strip() for part in san_line.split(','))
```

- `cert_field`: print selected fields of a certificate (`-noout` = do not print the certificate itself).
- `cert_dns_names`: `openssl x509 -ext subjectAltName` prints two lines:

  ```
  X509v3 Subject Alternative Name:
      DNS:localhost, DNS:tfm.test
  ```

  `splitlines()[1:2]` takes the second line (or nothing if missing; `''.join` turns that into `''`), splits on commas, strips spaces and sorts: `['DNS:localhost', 'DNS:tfm.test']`.

### Lines 158–173 — `needs_renewal`

```python
def needs_renewal(out: Path, names: Sequence[str], signer: Path) -> Optional[str]:
    cert = out / 'server.pem'
    if not (cert.exists() and (out / 'server.key').exists()):
        return 'no certificate yet'
    renew_before_seconds = int(datetime.timedelta(days=RENEW_BEFORE_DAYS).total_seconds())
    if not openssl_succeeds('x509', '-in', str(cert), '-noout', '-checkend', str(renew_before_seconds)):
        return f'expires within {RENEW_BEFORE_DAYS} days'
    if cert_dns_names(cert) != sorted(f'DNS:{name}' for name in names):
        return 'names changed'
    if not openssl_succeeds(
        'verify', '-CAfile', str(signer / 'root.pem'), '-untrusted', str(signer / 'cert.pem'), str(cert)
    ):
        return 'issued by another CA'
    issued_by = cert_field(cert, '-issuer').split(b'=', 1)[1]
    signer_name = cert_field(signer / 'cert.pem', '-subject').split(b'=', 1)[1]
    return 'issued by another CA' if issued_by != signer_name else None
```

- Returns a human reason to renew, or `None` if the current certificate is fine. Checks in order:
  1. Lines 160–161: certificate or key missing.
  2. Lines 162–164: `-checkend N` fails if the cert expires within N seconds (172 800 s = 2 days).
  3. Lines 165–166: the requested names differ from the cert's SAN list (order does not matter; `test_renew_only_when_due` adds `tfm.test` and expects a new serial).
  4. Lines 167–170: the cert does not chain to this signer's root (with the signer's cert as a possible intermediate). Catches "signed by a different root" and "signed by an issuer, but now the signer is the root" (the intermediate is not available, so the chain fails).
  5. Lines 171–173: the cert's issuer name is not the signer's subject. Catches the reverse case: cert signed directly by the root, now an issuer is configured. The chain still verifies (the root is trusted), but we want the issuer to "take over" (`test_issuer_is_name_constrained_and_takes_over`). `openssl -issuer` prints `issuer=CN=...`; `split(b'=', 1)[1]` drops the `issuer=` / `subject=` label.

### Lines 176–190 — `renew`

```python
def renew(signer: Path, out: Path, names: Sequence[str], days: int, force: bool) -> bool:
    reason = 'forced' if force else needs_renewal(out, names, signer)
    if reason is None:
        return False
    key = new_key()
    sans = ','.join(f'DNS:{name}' for name in names)
    cert = sign(key, f'/CN={names[0]}', SERVER_EXTENSIONS.format(sans=sans), signer, days)
    root = (signer / 'root.pem').read_bytes()
    intermediate = (signer / 'cert.pem').read_bytes()
    chain = cert + (intermediate if intermediate != root else b'')
    write_private(out / 'server.key', key)
    write_public(out / 'server.pem', chain)
    write_public(out / 'ca.pem', root)
    print(f'server certificate for {sans} in {out}, valid {days} days ({reason})')
    return True
```

- Line 177: `--force` skips the checks.
- Lines 178–179: nothing to do: return `False` (main prints "still valid").
- Lines 180–182: new key, SAN list, certificate with CN = first name, signed by the signer folder.
- Lines 183–185: build the chain: server cert, plus the intermediate if the signer is an issuer (for the root folder `cert.pem == root.pem`, so nothing is added). The test checks 2 `BEGIN CERTIFICATE` blocks with an issuer.
- Lines 186–188: write key first, then chain, then `ca.pem` (the root, for clients/tools that verify). Note the key and cert are two separate atomic writes; `server/net/tls.py` reloads when either changes, and logs a warning if a reload fails (e.g. it saw the new key with the old cert for a moment), then retries at the next check.
- Line 189: report, including the reason.

### Lines 193–207 — argument parser

```python
def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description='Private CA and short-lived TLS certificates for the game server.')
    parser.add_argument('--ca', type=Path, default=CA_DIR, help=f'root CA directory (default {CA_DIR})')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init', help='create the root CA (once)')
    issuer_command = commands.add_parser('issuer', help='create a signing CA limited to the given names')
    issuer_command.add_argument('out', type=Path)
    issuer_command.add_argument('--name', action='append', required=True)
    issuer_command.add_argument('--days', type=int, default=ISSUER_DAYS)
    renew_command = commands.add_parser('renew', help='issue the server certificate if missing, expiring or outdated')
    renew_command.add_argument('--name', action='append', required=True)
    renew_command.add_argument('--out', type=Path, default=OUT_DIR)
    renew_command.add_argument('--issuer', type=Path, help='signing CA directory (default: the root CA)')
    renew_command.add_argument('--days', type=int, default=SERVER_DAYS)
    renew_command.add_argument('--force', action='store_true')
```

- Line 195: global `--ca` option; it must come **before** the sub-command (`certs.py --ca DIR renew ...`), as the tests do.
- Line 196: sub-commands (`init`, `issuer`, `renew`); one is required. `dest='command'` stores which one was chosen.
- Lines 198–201: `issuer OUT --name N [--name N2] [--days 90]`. `action='append'` makes `--name` repeatable, collecting a list.
- Lines 202–207: `renew --name N [...] [--out certs] [--issuer DIR] [--days 7] [--force]`.

### Lines 208–221 — dispatch

```python
    args = parser.parse_args(argv)
    if args.command == 'init':
        init(args.ca)
        return
    if args.command == 'issuer':
        issuer(args.ca, args.out, args.name, args.days)
        return
    if args.days > SERVER_DAYS:
        parser.error(f'server certificates are limited to {SERVER_DAYS} days')
    signer = args.issuer or args.ca
    if not (signer / 'key.pem').exists():
        sys.exit(f'certs.py: no signing key in {signer} (run: certs.py init)')
    if not renew(signer, args.out, args.name, args.days, args.force):
        print(f'server certificate in {args.out} still valid')
```

- Lines 209–214: run `init` or `issuer`.
- Lines 215–216: `renew` refuses more than 7 days (short-lived certs limit the damage of a leaked key; there is no revocation). The test passes `--days 8` and expects `SystemExit`.
- Line 217: sign with the issuer folder if given, else the root.
- Lines 218–219: friendly error if the signer has no key.
- Lines 220–221: renew, or say it is still valid.

### Lines 224–225 — entry point

```python
if __name__ == '__main__':
    main()
```

## How it behaves at runtime

Local development:

```mermaid
sequenceDiagram
    participant U as You
    participant C as certs.py
    participant O as openssl
    participant S as server (python -m server)
    U->>C: init
    C->>O: genpkey, req, x509 (self-signed), x509 -outform DER
    C-->>U: ~/.tfm/ca/{key,cert,root}.pem, cert.der
    U->>C: renew --name localhost
    C->>C: needs_renewal -> "no certificate yet"
    C->>O: genpkey, req, x509 -CA root
    C-->>U: certs/server.key, server.pem, ca.pem (7 days)
    U->>S: --tls-cert certs/server.pem --tls-key certs/server.key
    Note over U,C: next days: renew again (run.sh does it)
    U->>C: renew --name localhost
    C-->>U: "still valid" until < 2 days left, then reissue
    S->>S: ServerTLS notices new files and reloads
```

Remote host: on your PC `certs.py issuer DIR --name tfm.example.com`, copy `DIR` to the server, and there run `certs.py renew --issuer DIR --name tfm.example.com` on a timer. A `renew` for `evil.test` with that issuer produces a certificate that fails verification (name constraints), as `test_issuer_is_name_constrained_and_takes_over` proves.

## Gotchas

- **Needs openssl 3.4+** for `-not_before`/`-not_after`; older versions fail with an "unknown option" error from openssl.
- **`--ca` goes before the sub-command.**
- **`init` never overwrites**; delete the folder yourself to start over (all clients must then trust the new root).
- **`issuer` always overwrites** its output folder and does not cap `--days`.
- **Keys are unencrypted PEM**; protection relies on file permissions (`0o600`). On Windows those mode bits are mostly ignored.
- If a stale `*.tmp` file exists from a crash, `os.open` with `O_CREAT` keeps that file's **old** permissions instead of applying `mode`.
- `PUBLIC_MODE` 0o666 becomes 0o644 with the usual umask, but could be world-writable with umask 0.
- A renewed certificate also has a **new key**; anything pinning the server key (not the CA) would break. Clients pin the CA (`cert.der`).
- `cert_dns_names` depends on openssl's text output format (second line of `-ext subjectAltName`).
