#!/usr/bin/env python3
"""Local Transformice game server. Modules:
  protocol.py  wire format (varints, packet reader/writer, legacy text packets)
  room.py      rooms and the round loop
  player.py    one connected client: login, gameplay, chat, commands
  shop.py      shop catalog, currencies, outfits, shaman object skins
  account.py   registered accounts (accounts.db), captcha, account creation
"""
import asyncio, os, sys

from player import Player
from protocol import PacketReader, encode_varint, legacy_packet

HOST, PORT = '127.0.0.1', 11801


async def main():
    server = await asyncio.start_server(lambda r, w: Player(r, w).run(), HOST, PORT)
    print(f'listening {HOST}:{PORT}', flush=True)
    async with server:
        await server.serve_forever()


def test():
    import player, shop
    for n in (0, 1, 63, 64, -1, -64, -65, 1234567, -1234567):
        assert PacketReader(encode_varint(n)).varint() == n, n
    packet = legacy_packet(player.LEGACY_PLAYER_DIED, 7, 1, 16, 0)
    assert PacketReader(bytes(packet.data[2:])).utf() == '\x08\x05\x017\x011\x0116\x010'
    assert all(hasattr(Player, h) for h in player.FROM_CLIENT.values())
    for category, index in ((0, 5), (3, 150), (22, 400)):
        assert shop.split_clothing_id(shop.clothing_id(category, index)) == (category, index)
    p = Player(None, None)
    p.owned_clothing = {shop.clothing_id(0, 5): [0xff0000, 0x00ff00]}
    p.worn[0], p.fur = 5, 7
    assert p.look_string() == '7;5_ff0000+ff00,0,0,0,0,0,0,0,0,0,0,0'

    import account, tempfile, zlib
    account.DB_FILE = tempfile.mktemp()
    try:
        assert account.create('Mouse', 'a@b.cd', 'hash') is None
        assert account.create('MOUSE', '', 'x') == account.NAME_TAKEN
        assert account.create('Other', 'A@B.CD', 'x') == account.EMAIL_TAKEN
        assert account.check('mouse', 'hash') == account.check('a@b.cd', 'hash') == 'Mouse'
        assert account.check('Mouse', 'wrong') is None
        assert account.add_stats('Mouse', 3, 1, 40) == (3, 1, 40)
        name, created, cheese, firsts, xp, title, look = account.profile('mouse')
        assert (name, cheese, firsts) == ('Mouse', 3, 1) and created > 1_700_000_000
        assert account.load_shop('Mouse') == (shop.STARTING_CHEESE, shop.STARTING_FRAISE, {}) and look == {}
        p.owned_shaman_items, p.equipped_shaman_items = {501: [1, 2]}, {501}
        account.save_shop('mouse', 12, 3, p.shop_items())
        q = Player(None, None)
        cheese, fraise, items = account.load_shop('Mouse')
        q.load_shop_items(items)
        account.save_skills('Mouse', {3: 2})
        assert account.load_skills('mouse') == {3: 2}
        assert (cheese, fraise, q.shop_items()) == (12, 3, p.shop_items()) and q.look_string() == account.profile('Mouse')[6]['look']
        p.owned_clothing[shop.clothing_id(shop.FUR_CATEGORY, 27)] = None
        assert p.badges() == [2]
    finally:
        os.remove(account.DB_FILE)

    import progress
    assert [progress.xp_to_next(n) for n in (1, 2, 29, 30, 59, 60)] == [32, 36, 900, 1200, 14250, 15150]
    assert progress.level_progress(0) == (1, 0, 32) and progress.level_progress(32 + 36 + 5) == (3, 5, 42)
    assert not progress.can_upgrade_skill({}, 0, 1) and progress.can_upgrade_skill({}, 0, 2)
    assert not progress.can_upgrade_skill({}, 2, 10) and progress.can_upgrade_skill({0: 5}, 2, 10)
    assert not progress.can_upgrade_skill({}, 86, 19) and progress.can_upgrade_skill({}, 86, 20)
    assert not progress.can_upgrade_skill({0: 5, 4: 1}, 4, 30) and not progress.can_upgrade_skill({}, 99, 30)
    assert progress.unlocked_titles(0, 0) == [0] and progress.unlocked_titles(20, 1) == [0, 5, 6, 9]
    assert [account.valid_name(n) for n in ('Ab1', 'A_b_c_d', 'Ab', '1ab', 'A__b', 'A_b_c_d_e', 'Abcdefghijklm')] == \
        [True, True, False, False, False, False, False]
    image = PacketReader(bytes(account.captcha_packet('ABCD').data[2:]))
    image = PacketReader(zlib.decompress(image.take(image.int())))
    assert image.byte() == 0 and image.short() * image.short() == image.short() == len(image.rest()) // 4


if __name__ == '__main__':
    test() if 'test' in sys.argv else asyncio.run(main())
