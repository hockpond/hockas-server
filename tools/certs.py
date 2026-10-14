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


def openssl(*args: str, input: Optional[bytes] = None) -> bytes:
    try:
        return subprocess.run(['openssl', *args], input=input, capture_output=True, check=True).stdout
    except FileNotFoundError:
        sys.exit('certs.py: openssl not found on PATH')
    except subprocess.CalledProcessError as error:
        sys.exit(f'certs.py: openssl {args[0]} failed: {error.stderr.decode(errors="replace").strip()}')


def stamp(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).strftime('%Y%m%d%H%M%SZ')


def validity(days: int) -> List[str]:
    now = datetime.datetime.now(datetime.timezone.utc)
    return ['-not_before', stamp(now - BACKDATE), '-not_after', stamp(now + datetime.timedelta(days=days))]


def write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
    os.replace(temp, path)


def write_public(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_bytes(data)
    os.replace(temp, path)


def new_key() -> bytes:
    return openssl('genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256')


def sign(key: bytes, subject: str, extensions: str, issuer: Optional[Path], days: int) -> bytes:
    with tempfile.TemporaryDirectory() as work:
        work = Path(work)
        (work / 'key.pem').write_bytes(key)
        (work / 'ext.cnf').write_text('[ext]\n' + extensions)
        csr = openssl('req', '-new', '-key', str(work / 'key.pem'), '-subj', subject)
        args = ['x509', '-req', '-sha256', '-set_serial', '0x' + secrets.token_hex(16), *validity(days),
                '-extfile', str(work / 'ext.cnf'), '-extensions', 'ext']
        if issuer is None:
            args += ['-key', str(work / 'key.pem')]
        else:
            args += ['-CA', str(issuer / 'cert.pem'), '-CAkey', str(issuer / 'key.pem')]
        return openssl(*args, input=csr)


def init(ca_dir: Path) -> None:
    if (ca_dir / 'key.pem').exists():
        print(f'root CA already in {ca_dir}')
        return
    key = new_key()
    cert = sign(key, '/CN=TFM private root CA', 'basicConstraints=critical,CA:TRUE\n'
                'keyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n', None, ROOT_DAYS)
    write_private(ca_dir / 'key.pem', key)
    write_public(ca_dir / 'cert.pem', cert)
    write_public(ca_dir / 'root.pem', cert)
    write_public(ca_dir / 'cert.der', openssl('x509', '-outform', 'DER', input=cert))
    print(f'root CA created in {ca_dir} (keep key.pem private; clients pin cert.der)')


def issuer(ca_dir: Path, out: Path, names: Sequence[str], days: int) -> None:
    key = new_key()
    permitted = ','.join(f'permitted;DNS:{name}' for name in names)
    cert = sign(key, f'/CN=TFM issuer {names[0]}', 'basicConstraints=critical,CA:TRUE,pathlen:0\n'
                'keyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n'
                f'authorityKeyIdentifier=keyid\nnameConstraints=critical,{permitted}\n', ca_dir, days)
    write_private(out / 'key.pem', key)
    write_public(out / 'cert.pem', cert)
    write_public(out / 'root.pem', (ca_dir / 'root.pem').read_bytes())
    print(f'issuer for {", ".join(names)} in {out}, valid {days} days')


def needs_renewal(out: Path, names: Sequence[str], signer: Path) -> Optional[str]:
    cert = out / 'server.pem'
    if not (cert.exists() and (out / 'server.key').exists()):
        return 'no certificate yet'
    try:
        subprocess.run(['openssl', 'x509', '-in', str(cert), '-noout', '-checkend',
                        str(RENEW_BEFORE_DAYS * 86400)], capture_output=True, check=True)
    except subprocess.CalledProcessError:
        return f'expires within {RENEW_BEFORE_DAYS} days'
    current = openssl('x509', '-in', str(cert), '-noout', '-ext', 'subjectAltName').decode()
    if sorted(part.strip() for part in current.splitlines()[1].split(',')) != sorted(f'DNS:{n}' for n in names):
        return 'names changed'
    issued_by = openssl('x509', '-in', str(cert), '-noout', '-issuer').split(b'=', 1)[1]
    signer_name = openssl('x509', '-in', str(signer / 'cert.pem'), '-noout', '-subject').split(b'=', 1)[1]
    try:
        subprocess.run(['openssl', 'verify', '-CAfile', str(signer / 'root.pem'), '-untrusted',
                        str(signer / 'cert.pem'), str(cert)], capture_output=True, check=True)
    except subprocess.CalledProcessError:
        return 'issued by another CA'
    return 'issued by another CA' if issued_by != signer_name else None


def renew(signer: Path, out: Path, names: Sequence[str], days: int, force: bool) -> bool:
    reason = 'forced' if force else needs_renewal(out, names, signer)
    if reason is None:
        return False
    key = new_key()
    sans = ','.join(f'DNS:{name}' for name in names)
    cert = sign(key, f'/CN={names[0]}', 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n'
                f'extendedKeyUsage=serverAuth\nsubjectAltName={sans}\nsubjectKeyIdentifier=hash\n'
                'authorityKeyIdentifier=keyid\n', signer, days)
    root = (signer / 'root.pem').read_bytes()
    intermediate = (signer / 'cert.pem').read_bytes()
    write_private(out / 'server.key', key)
    write_public(out / 'server.pem', cert + (intermediate if intermediate != root else b''))
    write_public(out / 'ca.pem', root)
    print(f'server certificate for {sans} in {out}, valid {days} days ({reason})')
    return True


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description='Private CA and short-lived TLS certificates for the game server.')
    parser.add_argument('--ca', type=Path, default=CA_DIR, help=f'root CA directory (default {CA_DIR})')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init', help='create the root CA (once)')
    issuer_cmd = commands.add_parser('issuer', help='create a signing CA limited to the given names')
    issuer_cmd.add_argument('out', type=Path)
    issuer_cmd.add_argument('--name', action='append', required=True)
    issuer_cmd.add_argument('--days', type=int, default=ISSUER_DAYS)
    renew_cmd = commands.add_parser('renew', help='issue the server certificate if missing, expiring or outdated')
    renew_cmd.add_argument('--name', action='append', required=True)
    renew_cmd.add_argument('--out', type=Path, default=OUT_DIR)
    renew_cmd.add_argument('--issuer', type=Path, help='signing CA directory (default: the root CA)')
    renew_cmd.add_argument('--days', type=int, default=SERVER_DAYS)
    renew_cmd.add_argument('--force', action='store_true')
    args = parser.parse_args(argv)
    if args.command == 'init':
        init(args.ca)
    elif args.command == 'issuer':
        issuer(args.ca, args.out, args.name, args.days)
    else:
        if args.days > SERVER_DAYS:
            parser.error(f'server certificates are limited to {SERVER_DAYS} days')
        signer = args.issuer or args.ca
        if not (signer / 'key.pem').exists():
            sys.exit(f'certs.py: no signing key in {signer} (run: certs.py init)')
        if not renew(signer, args.out, args.name, args.days, args.force):
            print(f'server certificate in {args.out} still valid')


if __name__ == '__main__':
    main()
