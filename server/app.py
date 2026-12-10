"""Local Transformice game server: logging, the TCP listener and the command line (python -m server --help)."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import logging
import signal
import ssl
import sys
import time
from typing import Optional

from server.accounts.store import DEFAULT_PATH, Accounts
from server.game.maps import Maps
from server.game.player import Player
from server.game.world import World
from server.net.tls import HANDSHAKE_TIMEOUT, ServerTLS, is_loopback
from server.shop.catalog import Catalog

log = logging.getLogger(__name__)

HOST, PORT = '127.0.0.1', 11801
PACKET_LOGGERS = ('server.game.player', 'server.social.handlers')
# importing these registers their packet handlers and chat commands
HANDLER_MODULES = (
    'server.accounts.login',
    'server.commands.admin',
    'server.commands.moderation',
    'server.commands.player',
    'server.commands.room',
    'server.consumables.handlers',
    'server.fashion.handlers',
    'server.funcorp.handlers',
    'server.game.gameplay',
    'server.game.room_list',
    'server.progression.handlers',
    'server.shop.handlers',
    'server.social.handlers',
    'server.tribes.house',
)
for module in HANDLER_MODULES:
    importlib.import_module(module)


def setup_logging(debug_packets: bool = False) -> None:
    handler = logging.StreamHandler(sys.stdout)
    formatter = logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s', '%Y-%m-%dT%H:%M:%SZ')
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    if debug_packets:
        for name in PACKET_LOGGERS:
            logging.getLogger(name).setLevel(logging.DEBUG)


async def start(
    world: World, host: str = HOST, port: int = PORT, tls: Optional[ssl.SSLContext] = None
) -> asyncio.AbstractServer:
    server = await asyncio.start_server(
        lambda reader, writer: Player(world, reader, writer).run(),
        host,
        port,
        ssl=tls,
        ssl_handshake_timeout=HANDSHAKE_TIMEOUT if tls else None,
    )
    log.info('listening %s:%d (%s)', host, server.sockets[0].getsockname()[1], 'tls' if tls else 'plaintext')
    return server


async def serve(world: World, host: str, port: int, tls: Optional[ServerTLS] = None) -> None:
    loop = asyncio.get_running_loop()
    for stop_signal in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(stop_signal, world.stopped.set)
        except (NotImplementedError, RuntimeError):
            pass  # Windows: Ctrl+C still ends the process
    watcher = asyncio.ensure_future(tls.watch()) if tls else None
    async with await start(world, host, port, tls.context if tls else None):
        await world.stopped.wait()
        if watcher:
            watcher.cancel()
        for player in list(world.players()):
            player.writer.close()
    log.info('stopped')


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description='Local Transformice game server.')
    parser.add_argument('--host', default=HOST)
    parser.add_argument('--port', type=int, default=PORT)
    parser.add_argument('--db', default=DEFAULT_PATH, help='SQLite file for accounts and maps (created on first use)')
    parser.add_argument('--tls-cert', help='PEM certificate chain (tools/certs.py renew); reloaded when it changes')
    parser.add_argument('--tls-key', help='PEM private key of --tls-cert')
    parser.add_argument('--plaintext', action='store_true', help='allow plaintext on a non-loopback --host')
    parser.add_argument(
        '--debug-packets',
        action='store_true',
        help='log every packet of logged-in players (includes chat text: local debugging only)',
    )
    args = parser.parse_args(argv)
    if bool(args.tls_cert) != bool(args.tls_key):
        parser.error('--tls-cert and --tls-key go together')
    if not args.tls_cert and not is_loopback(args.host) and not args.plaintext:
        parser.error(f'refusing plaintext on {args.host}: pass --tls-cert/--tls-key (or --plaintext)')
    setup_logging(args.debug_packets)
    tls = ServerTLS(args.tls_cert, args.tls_key) if args.tls_cert else None
    asyncio.run(serve(World(Accounts(args.db), Catalog.load(), Maps.load(args.db)), args.host, args.port, tls))
