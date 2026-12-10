"""TLS for the game connection: the server certificate is reloaded when its files change."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import ssl
from typing import Optional, Tuple

log = logging.getLogger(__name__)

RELOAD_EVERY = 30.0
HANDSHAKE_TIMEOUT = 10.0


def is_loopback(host: str) -> bool:
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class ServerTLS:
    def __init__(self, cert: str, key: str):
        self.cert, self.key = cert, key
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.options |= ssl.OP_NO_COMPRESSION | ssl.OP_CIPHER_SERVER_PREFERENCE
        self._loaded: Optional[Tuple] = None
        self.reload()

    def _version(self) -> Tuple:
        return tuple((stat.st_mtime_ns, stat.st_size) for stat in (os.stat(self.cert), os.stat(self.key)))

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

    async def watch(self, every: float = RELOAD_EVERY) -> None:
        while True:
            await asyncio.sleep(every)
            try:
                self.reload()
            except (OSError, ssl.SSLError) as error:
                log.warning('tls certificate not reloaded: %s', error)
