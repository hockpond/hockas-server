#!/usr/bin/env python3
"""Private CA and short-lived TLS certificates for the game server (openssl 3.4+ CLI).

  python tools/certs.py init                                  root CA in ~/.tfm/ca (TFM_CA_DIR); its key stays there
  python tools/certs.py issuer --name tfm.example.com DIR     name-constrained signing CA for a server host
  python tools/certs.py renew --name localhost [--out certs] [--issuer DIR]   reissue the server cert when due
"""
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

ROOT_EXTENSIONS = ('basicConstraints=critical,CA:TRUE\n'
                   'keyUsage=critical,keyCertSign,cRLSign\n'
                   'subjectKeyIdentifier=hash\n')
ISSUER_EXTENSIONS = ('basicConstraints=critical,CA:TRUE,pathlen:0\n'
                     'keyUsage=critical,keyCertSign,cRLSign\n'
                     'subjectKeyIdentifier=hash\n'
                     'authorityKeyIdentifier=keyid\n'
                     'nameConstraints=critical,{permitted}\n')
SERVER_EXTENSIONS = ('basicConstraints=critical,CA:FALSE\n'
                     'keyUsage=critical,digitalSignature\n'
                     'extendedKeyUsage=serverAuth\n'
                     'subjectAltName={sans}\n'
                     'subjectKeyIdentifier=hash\n'
                     'authorityKeyIdentifier=keyid\n')


def run_openssl(args: Sequence[str], stdin: Optional[bytes] = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(['openssl', *args], input=stdin, capture_output=True)
    except FileNotFoundError:
        sys.exit('certs.py: openssl not found on PATH')


def openssl(*args: str, stdin: Optional[bytes] = None) -> bytes:
    result = run_openssl(args, stdin)
    if result.returncode != 0:
        sys.exit(f'certs.py: openssl {args[0]} failed: {result.stderr.decode(errors="replace").strip()}')
    return result.stdout


def openssl_succeeds(*args: str) -> bool:
    return run_openssl(args).returncode == 0


def stamp(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).strftime('%Y%m%d%H%M%SZ')


def validity(days: int) -> List[str]:
    now = datetime.datetime.now(datetime.timezone.utc)
    return ['-not_before', stamp(now - BACKDATE), '-not_after', stamp(now + datetime.timedelta(days=days))]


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


def new_key() -> bytes:
    return openssl('genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256')


def sign(key: bytes, subject: str, extensions: str, issuer: Optional[Path], days: int) -> bytes:
    with tempfile.TemporaryDirectory() as work_dir:
        key_file = Path(work_dir) / 'key.pem'
        extensions_file = Path(work_dir) / 'ext.cnf'
        key_file.write_bytes(key)
        extensions_file.write_text('[ext]\n' + extensions)
        csr = openssl('req', '-new', '-key', str(key_file), '-subj', subject)
        args = ['x509', '-req', '-sha256', '-set_serial', '0x' + secrets.token_hex(SERIAL_BYTES), *validity(days),
                '-extfile', str(extensions_file), '-extensions', 'ext']
        if issuer is None:
            args += ['-key', str(key_file)]
        else:
            args += ['-CA', str(issuer / 'cert.pem'), '-CAkey', str(issuer / 'key.pem')]
        return openssl(*args, stdin=csr)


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


def issuer(ca_dir: Path, out: Path, names: Sequence[str], days: int) -> None:
    key = new_key()
    permitted = ','.join(f'permitted;DNS:{name}' for name in names)
    cert = sign(key, f'/CN=TFM issuer {names[0]}', ISSUER_EXTENSIONS.format(permitted=permitted), ca_dir, days)
    write_private(out / 'key.pem', key)
    write_public(out / 'cert.pem', cert)
    write_public(out / 'root.pem', (ca_dir / 'root.pem').read_bytes())
    print(f'issuer for {", ".join(names)} in {out}, valid {days} days')


def cert_field(cert: Path, *options: str) -> bytes:
    return openssl('x509', '-in', str(cert), '-noout', *options)


def cert_dns_names(cert: Path) -> List[str]:
    san_line = ''.join(cert_field(cert, '-ext', 'subjectAltName').decode().splitlines()[1:2])
    return sorted(part.strip() for part in san_line.split(','))


def needs_renewal(out: Path, names: Sequence[str], signer: Path) -> Optional[str]:
    cert = out / 'server.pem'
    if not (cert.exists() and (out / 'server.key').exists()):
        return 'no certificate yet'
    renew_before_seconds = int(datetime.timedelta(days=RENEW_BEFORE_DAYS).total_seconds())
    if not openssl_succeeds('x509', '-in', str(cert), '-noout', '-checkend', str(renew_before_seconds)):
        return f'expires within {RENEW_BEFORE_DAYS} days'
    if cert_dns_names(cert) != sorted(f'DNS:{name}' for name in names):
        return 'names changed'
    if not openssl_succeeds('verify', '-CAfile', str(signer / 'root.pem'), '-untrusted', str(signer / 'cert.pem'),
                            str(cert)):
        return 'issued by another CA'
    issued_by = cert_field(cert, '-issuer').split(b'=', 1)[1]
    signer_name = cert_field(signer / 'cert.pem', '-subject').split(b'=', 1)[1]
    return 'issued by another CA' if issued_by != signer_name else None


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


if __name__ == '__main__':
    main()
