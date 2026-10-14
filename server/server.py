#!/usr/bin/env python3
"""Local Transformice game server.

  python3 server/server.py [--host 127.0.0.1] [--port 11801] [--db server/accounts.db]
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

import handlers  # noqa: F401  (registers the packet handlers)
from catalog import Catalog
from player import Player
from accounts import DEFAULT_PATH, Accounts
from maps import DEFAULT_PATH as MAPS_PATH, Maps
from world import World

log = logging.getLogger(__name__)

HOST, PORT = '127.0.0.1', 11801


async def start(world: World, host: str = HOST, port: int = PORT) -> asyncio.AbstractServer:
    server = await asyncio.start_server(lambda reader, writer: Player(world, reader, writer).run(), host, port)
    log.info('listening %s:%d', host, server.sockets[0].getsockname()[1])
    return server


async def serve(world: World, host: str, port: int) -> None:
    async with await start(world, host, port):
        await world.stopped.wait()


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description='Local Transformice game server.')
    parser.add_argument('--host', default=HOST)
    parser.add_argument('--port', type=int, default=PORT)
    parser.add_argument('--db', default=DEFAULT_PATH, help='SQLite file for accounts (created on first use)')
    parser.add_argument('--maps', default=MAPS_PATH, help='folder of @code.xml maps (tools/extract_maps.py)')
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(message)s', stream=sys.stdout)
    asyncio.run(serve(World(Accounts(args.db), Catalog.load(), Maps.load(args.maps)), args.host, args.port))


if __name__ == '__main__':
    main()
