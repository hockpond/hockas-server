import asyncio
import time
import unittest

from server.accounts.roles import Role
from server.accounts.store import Accounts
from server.app import start
from server.game.translations import translate
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog

import support
from support import Client, client_hash, utf

CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'


def login_body(name: str, password: str = '') -> bytes:
    return support.block(utf(name) + b'\x2e' + utf(client_hash(password) if password else '') + utf('') + utf(''))


def join_body(room: str, password: str = '') -> bytes:
    return utf('') + utf(room) + utf(password) + b'\x00'


class CommandTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.world = World(self.accounts, CATALOG)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.__aexit__()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()

    async def connect(self, name: str, room: str = '', roles=()) -> Client:
        if not self.accounts.get(name):
            self.accounts.create(name, '', client_hash(PASSWORD))
        self.accounts.set_roles(name, list(roles))
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LOGIN, login_body(name, PASSWORD))
        await client.wait_for(Outgoing.JOINED_ROOM)
        if room:
            await client.send(Incoming.JOIN_ROOM, join_body(room))
            await client.wait_for(Outgoing.JOINED_ROOM)
        return client

    async def command(self, client: Client, text: str) -> None:
        await client.send(Incoming.COMMAND, utf(text))
        await client.settle()

    def room_of(self, name: str):
        return self.world.find_player(name).room

    async def test_np_needs_staff(self):
        for name, room in (('Mouse', 'plain'), ('Owner', '*strm_owner')):
            player = await self.connect(name, room=room)
            before = self.room_of(name).round_code
            await self.command(player, 'np 7')
            await self.command(player, 'npp 7')
            self.assertIsNone(self.room_of(name).forced_next_map)
            self.assertIsNone(self.room_of(name).queued_map)
            self.assertEqual(self.room_of(name).round_code, before)
        modo = await self.connect('Modo', room='modo', roles=[Role.MODERATOR])
        await self.command(modo, 'np @7')
        self.assertEqual(self.room_of('Modo').map_code, 7)
        crew = await self.connect('Crew', room='other', roles=[Role.MAPCREW])
        await self.command(crew, 'np 8')
        self.assertEqual(self.room_of('Crew').map_code, 8)

    async def test_npp_and_ch_apply_to_the_next_round(self):
        owner = await self.connect('Owner', room='*strm_owner', roles=[Role.MODERATOR])
        await self.connect('Other', room='*strm_owner')
        room = self.room_of('Owner')
        await self.command(owner, 'npp 999')
        await self.command(owner, 'ch other')
        self.assertNotEqual(room.map_code, 999)
        room.round_over.set()
        await owner.settle()
        self.assertEqual(room.map_code, 999)
        self.assertTrue(self.world.find_player('Other').is_shaman)

    async def test_room_password(self):
        creator = await self.connect('Creator', room='secret')
        await self.command(creator, 'pw cheese')
        other = await self.connect('Other')
        await other.send(Incoming.JOIN_ROOM, join_body('secret'))
        self.assertEqual((await other.wait_for(Outgoing.ROOM_PASSWORD)).utf(), 'en-secret')
        await other.send(Incoming.JOIN_ROOM, join_body('secret', 'cheese'))
        await other.wait_for(Outgoing.JOINED_ROOM)
        self.assertEqual(self.room_of('Other').name, 'en-secret')

    async def test_no_password_on_official_rooms(self):
        player = await self.connect('Mouse', room='vanilla1')
        await self.command(player, 'pw cheese')
        self.assertEqual(self.room_of('Mouse').password, '')

    async def test_owner_bans_from_strm_room(self):
        owner = await self.connect('Owner', room='*strm_owner')
        target = await self.connect('Target', room='*strm_owner')
        await self.command(owner, 'ban target')
        message = await owner.wait_for(Outgoing.MESSAGE)
        self.assertIn('Target#1234 o/', message.utf())
        self.assertNotEqual(self.room_of('Target').name, '*strm_owner')
        await target.send(Incoming.JOIN_ROOM, join_body('*strm_owner'))
        await target.settle()
        self.assertNotEqual(self.room_of('Target').name, '*strm_owner')

    async def test_vote_ban_needs_eight_votes(self):
        await self.connect('Target', room='room')
        voters = [await self.connect(f'Voter{i}', room='room') for i in range(8)]
        for voter in voters[:7]:
            await self.command(voter, 'ban target')
        self.assertEqual(self.room_of('Target').name, 'en-room')
        await self.command(voters[7], 'ban target')
        self.assertNotEqual(self.room_of('Target').name, 'en-room')

    async def test_ch_sy_and_neige_need_a_moderator(self):
        crew = await self.connect('Crew', room='room', roles=[Role.MAPCREW])
        await self.connect('Other', room='room')
        sync = self.room_of('Crew').sync_player
        await self.command(crew, 'ch other')
        await self.command(crew, 'sy other')
        await self.command(crew, 'sy?')
        await self.command(crew, 'neige')
        self.assertIsNone(self.room_of('Crew').next_shaman)
        self.assertIs(self.room_of('Crew').sync_player, sync)
        self.assertFalse([p for p in crew.received if (p[0], p[1]) in (Outgoing.MESSAGE, Outgoing.SNOW)])

    async def test_sync(self):
        owner = await self.connect('Owner', room='*strm_owner', roles=[Role.MODERATOR])
        await self.connect('Other', room='*strm_owner')
        await self.command(owner, 'sy other')
        other_id = self.world.find_player('Other').id
        self.assertIs(self.room_of('Owner').sync_player, self.world.find_player('Other'))
        legacy = [PacketReader(p[2:]).utf() for p in owner.received if (p[0], p[1]) == Outgoing.LEGACY]
        self.assertIn(f'\x08\x15\x01{other_id}', legacy)
        owner.received.clear()
        await self.command(owner, 'sy?')
        self.assertEqual((await owner.wait_for(Outgoing.MESSAGE)).utf(), '<BL>Current synchronizer:</BL>')
        self.assertIn('Other', (await owner.wait_for(Outgoing.MESSAGE)).utf())

    async def test_profile_carries_the_staff_role_for_the_name_colour(self):
        self.accounts.create('Offline', '', client_hash(PASSWORD))
        self.accounts.set_roles('Offline', [Role.FUNCORP, Role.MAPCREW])
        viewer = await self.connect('Viewer')
        await self.connect('Admin', roles=[Role.MODERATOR, Role.ADMIN])
        for name, role in (('Admin', Role.ADMIN), ('Offline', Role.MAPCREW), ('Viewer', 0)):
            await self.command(viewer, f'profil {name}')
            profile = await viewer.wait_for(Outgoing.PROFILE)
            profile.utf(), profile.int(), profile.int()
            self.assertEqual(profile.byte(), role, name)

    async def test_commands_confirm_in_chat(self):
        modo = await self.connect('Modo', room='mine', roles=[Role.MODERATOR])
        other = await self.connect('Other', room='mine')

        async def last_translated(client):
            return (await client.wait_for(Outgoing.MESSAGE)).utf()

        await self.command(modo, 'np @7')
        self.assertIn('@7', (await modo.wait_for(Outgoing.MESSAGE)).utf())
        await self.command(modo, 'npp @9')
        self.assertEqual(
            await last_translated(other), '<BL>' + translate('en', 'ProchaineCarteAvecInfo', '@9') + '</BL>'
        )
        await self.command(modo, 'npp')
        self.assertEqual(await last_translated(other), '<BL>' + translate('en', 'ProchaineCarteAleatoire') + '</BL>')
        await self.command(modo, 'ch other')
        self.assertEqual(
            await last_translated(other), '<BL>' + translate('en', 'ProchaineChamane', 'Other#1234') + '</BL>'
        )
        await self.command(modo, 'ch other')
        self.assertEqual(
            await last_translated(other), '<BL>' + translate('en', 'PasProchaineChamane', 'Other#1234') + '</BL>'
        )
        modo.received.clear()
        await self.command(modo, 'neige')
        self.assertIn('Snow', (await modo.wait_for(Outgoing.MESSAGE)).utf())
        await self.command(modo, 'pw cheese')
        self.assertIn('password set', (await modo.wait_for(Outgoing.MESSAGE)).utf())
        await self.command(modo, 'pw')
        self.assertIn('password removed', (await modo.wait_for(Outgoing.MESSAGE)).utf())
        await self.command(other, 'ban modo')
        await other.settle()
        self.assertIn('<J>Vote to ban <V>Modo#0010</V>: 1/8.', self.messages(other))

    async def test_funcorp_needs_the_role_and_the_mode(self):
        player = await self.connect('Mouse', room='fun')
        await self.command(player, 'funcorp')
        self.assertFalse(self.room_of('Mouse').funcorp.active)
        fc = await self.connect('Fc', room='fun', roles=[Role.FUNCORP])
        await self.command(fc, 'changesize mouse 2')
        self.assertIn('<R>Turn on the FunCorp mode first with /funcorp.', self.messages(fc))
        await self.command(fc, 'funcorp')
        self.assertTrue(self.room_of('Fc').funcorp.active)
        self.assertIn('<BL>' + translate('en', 'FunCorpActiveAvecMembres', 'Fc#1234') + '</BL>', self.messages(player))

    async def test_funcorp_effects(self):
        fc = await self.connect('Fc', room='fun', roles=[Role.FUNCORP])
        mouse = await self.connect('Mouse', room='fun')
        await self.command(fc, 'funcorp')
        room = self.room_of('Fc')
        mouse_id = self.world.find_player('Mouse').id
        fc_id = self.world.find_player('Fc').id

        await self.command(fc, 'changesize mouse 2.5')
        size = await mouse.wait_for(Outgoing.PLAYER_SIZE)
        self.assertEqual((size.int(), size.short()), (mouse_id, 250))
        self.assertIn('<J>Size of <V>Mouse#1234</V> set to <BL>2.5</BL>.', self.messages(fc))

        await self.command(fc, 'colornick * ff0000')
        colors = {(c.int(), c.int()) for c in [await mouse.wait_for(Outgoing.NAME_COLOR) for _ in range(2)]}
        self.assertEqual(colors, {(mouse_id, 0xFF0000), (fc_id, 0xFF0000)})

        await self.command(fc, 'colormouse mouse 00ff00')
        self.assertEqual(room.funcorp.get(self.world.find_player('Mouse')).fur_color, 0x00FF00)

        await self.command(fc, 'changenick mouse Cheese')
        self.assertEqual(self.world.find_player('Mouse').display_name, 'Cheese')
        await mouse.send(Incoming.CHAT, utf('hi'))
        self.assertEqual((await fc.wait_for(Outgoing.CHAT_MESSAGE)).utf(), 'Cheese')

        await self.command(fc, 'linkmice fc mouse')
        link = await mouse.wait_for(Outgoing.LINK_MICE)
        while not link.bool():
            link = await mouse.wait_for(Outgoing.LINK_MICE)
        self.assertEqual({link.int(), link.int()}, {mouse_id, fc_id})

        await self.command(fc, 'meep mouse')
        self.assertTrue((await mouse.wait_for(Outgoing.MEEP)).bool())
        await self.command(fc, 'transformation mouse')
        self.assertTrue((await mouse.wait_for(Outgoing.TRANSFORMATIONS)).bool())

        await self.command(fc, 'funcorp')
        self.assertFalse(room.funcorp.active)
        self.assertFalse(room.funcorp.effects)
        self.assertEqual(self.world.find_player('Mouse').display_name, 'Mouse#1234')
        self.assertFalse((await mouse.wait_for(Outgoing.MEEP)).bool())

    async def test_meep_and_transform_only_when_given(self):
        fc = await self.connect('Fc', room='solo', roles=[Role.FUNCORP])
        watcher = await self.connect('Watcher', room='solo')
        await self.command(fc, 'funcorp')
        fc_id = self.world.find_player('Fc').id
        await fc.send(Incoming.MEEP, b'\x0a\x14')
        await fc.send(Incoming.TRANSFORM, b'\x00\x05')
        await watcher.settle()
        self.assertFalse([p for p in watcher.received if (p[0], p[1]) in (Outgoing.MEEP_EXPLOSION, Outgoing.TRANSFORM)])
        await self.command(fc, 'meep fc')
        await self.command(fc, 'transformation fc')
        await fc.send(Incoming.MEEP, b'\x0a\x14')
        explosion = await watcher.wait_for(Outgoing.MEEP_EXPLOSION)
        self.assertEqual((explosion.int(), explosion.short(), explosion.short(), explosion.int()), (fc_id, 10, 20, 5))
        await fc.send(Incoming.TRANSFORM, b'\x00\x05')
        transform = await watcher.wait_for(Outgoing.TRANSFORM)
        self.assertEqual((transform.int(), transform.short()), (fc_id, 5))

    async def test_admin_commands_need_admin(self):
        modo = await self.connect('Modo', roles=[Role.MODERATOR])
        await self.command(modo, 'givecheese modo 50')
        await self.command(modo, 'setrole modo admin')
        await self.command(modo, 'shutdown 1s')
        self.assertEqual(self.accounts.get('Modo').roles, [Role.MODERATOR])
        self.assertIsNone(self.world.shutdown_task)

    async def test_ping_measures_the_round_trip(self):
        mouse = await self.connect('Mouse', room='pinged')
        await self.command(mouse, 'ping')
        request = await mouse.wait_for(Outgoing.PING)
        sequence = request.byte()
        self.assertTrue(request.bool())
        await mouse.send(Incoming.PING_ECHO, bytes([(sequence + 1) % 128]))
        await mouse.send(Incoming.PING_ECHO, bytes([sequence]))
        await mouse.settle()
        replies = [m for m in self.messages(mouse) if m.startswith('<BL>Ping : <V>')]
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0].endswith('</V> ms'))

    async def test_set_round_time_and_respawn(self):
        admin = await self.connect('Admin', room='timed', roles=[Role.ADMIN])
        await self.connect('Other', room='timed')
        admin.received.clear()
        await self.command(admin, 'setroundtime 30')
        self.assertEqual((await admin.wait_for(Outgoing.ROUND_TIME)).short(), 30)
        self.assertAlmostEqual(self.room_of('Admin').round_ends_at - time.monotonic(), 30, delta=1)
        other = self.world.find_player('Other')
        self.assertTrue(other.is_dead)
        await self.command(admin, 'respawn other')
        self.assertFalse(other.is_dead)
        joined = await admin.wait_for(Outgoing.PLAYER_JOINED)
        self.assertEqual(joined.utf(), 'Other#1234')

    async def test_set_role_and_give_currency(self):
        admin = await self.connect('Admin', roles=[Role.ADMIN])
        target = await self.connect('Target')
        self.accounts.create('Offline', '', client_hash(PASSWORD))
        await self.command(admin, 'setrole target funcorp mapcrew')
        self.assertEqual(self.accounts.get('Target').roles, [Role.MAPCREW, Role.FUNCORP])
        self.assertEqual(self.world.find_player('Target').roles, [Role.MAPCREW, Role.FUNCORP])
        await self.command(admin, 'setrole target wizard')
        self.assertIn('<R>Unknown role wizard.', self.messages(admin))
        await self.command(admin, 'givecheese target 40')
        popup = await target.wait_for(Outgoing.CURRENCY_RECEIVED)
        self.assertEqual((popup.byte(), popup.int()), (0, 40))
        self.assertEqual(self.accounts.get('Target').shop_cheese, 40)
        await self.command(admin, 'givefraises offline 7')
        await self.command(admin, 'givefraises offline -10')
        self.assertEqual(self.accounts.get('Offline').shop_fraise, 0)
        self.assertIn('<V>Offline</V> <J>now has <BL>7</BL> fraises.', self.messages(admin))

    async def test_shutdown_warns_and_stops(self):
        admin = await self.connect('Admin', roles=[Role.ADMIN])
        await self.command(admin, 'shutdown 1s')
        self.assertEqual((await admin.wait_for(Outgoing.SERVER_SHUTDOWN)).int(), 1000)
        await asyncio.wait_for(self.world.stopped.wait(), 3)
        await asyncio.sleep(0.2)
        self.assertIsNone(self.world.find_player('Admin'))
        self.world.stopped.clear()
        admin = await self.connect('Admin2', roles=[Role.ADMIN])
        await self.command(admin, 'shutdown 5')
        task = self.world.shutdown_task
        await self.command(admin, 'shutdown off')
        self.assertTrue(task.cancelled())
        self.assertIn('<J>Shutdown cancelled.', self.messages(admin))

    async def test_tab_completes_only_allowed_commands(self):
        player = await self.connect('Mouse')
        modo = await self.connect('Modo', roles=[Role.MODERATOR])
        await player.send(Incoming.COMPLETE_COMMAND, utf('/frie'))
        self.assertEqual((await player.wait_for(Outgoing.COMPLETED_COMMAND)).utf(), 'friend')
        await player.send(Incoming.COMPLETE_COMMAND, utf('/casi'))
        await player.settle()
        self.assertFalse([p for p in player.received if (p[0], p[1]) == Outgoing.COMPLETED_COMMAND])
        await modo.send(Incoming.COMPLETE_COMMAND, utf('/casi'))
        self.assertEqual((await modo.wait_for(Outgoing.COMPLETED_COMMAND)).utf(), 'casier')
        await modo.send(Incoming.COMPLETE_COMMAND, utf('/ban'))
        await modo.settle()
        self.assertIn('<BL>/ban  /bandef', self.messages(modo))
        player.received.clear()
        await player.send(Incoming.COMPLETE_COMMAND, utf('/'))
        await player.settle()
        listed = self.messages(player)[-1]
        self.assertIn('/profil', listed)
        self.assertNotIn('/kick', listed)

    async def test_game_mode_rooms(self):
        player = await self.connect('Mouse')
        await self.command(player, 'racing')
        self.assertEqual(self.room_of('Mouse').name, 'en-racing1')

    def legacy(self, client: Client):
        return [PacketReader(p[2:]).utf() for p in client.received if (p[0], p[1]) == Outgoing.LEGACY]

    async def test_ban_kicks_blocks_login_and_unban(self):
        modo = await self.connect('Modo', roles=[Role.MODERATOR])
        target = await self.connect('Target')
        await self.command(modo, 'ban target 2 spam')
        self.assertIn('\x1a\x11\x01' + str(2 * 3600 * 1000) + '\x01spam', self.legacy(target))
        self.assertIsNone(self.world.find_player('Target'))
        async with Client(self.port) as again:
            await again.send(Incoming.LOGIN, login_body('Target', PASSWORD))
            fields = (await again.wait_for(Outgoing.LEGACY)).utf().split('\x01')
            self.assertEqual((fields[0], fields[2]), ('\x1a\x12', 'spam'))
            self.assertGreater(int(fields[1]), 7000 * 1000)
        await self.command(modo, 'unban target')
        await self.connect('Target')
        self.assertIsNotNone(self.world.find_player('Target'))

    def messages(self, client: Client):
        return [PacketReader(p[2:]).utf() for p in client.received if (p[0], p[1]) == Outgoing.MESSAGE]

    async def test_ban_is_pink_for_the_room(self):
        modo = await self.connect('Modo', room='a', roles=[Role.MODERATOR])
        watcher = await self.connect('Watcher', room='b')
        await self.connect('Target', room='b')
        await self.command(modo, 'ban target 2 spam')
        await watcher.settle()
        pink = '<ROSE>Target was banned for 2 hour(s). Reason: spam</ROSE>'
        self.assertIn(pink, self.messages(watcher))
        self.assertIn(pink, self.messages(modo))

    async def test_casier_opens_the_sanction_window(self):
        modo = await self.connect('Modo', roles=[Role.MODERATOR])
        self.accounts.create('Target', '', client_hash(PASSWORD))
        await self.command(modo, 'mute target 3 insulting')
        await self.command(modo, 'unmute target')
        await self.command(modo, 'bandef target hack')
        modo.received.clear()
        await self.command(modo, 'casier target')
        window = await modo.wait_for(Outgoing.INFO_WINDOW)
        self.assertEqual((window.byte(), window.utf()), (0, 'casier'))
        html = window.rest()[3:].decode()
        self.assertIn('Sanction logs for <V>Target</V>', html)
        running, past = html.split('Currently running sanctions:')[1].split('<br><br>', 1)
        self.assertIn('BAN DEF</V></b> (offline) by <N>Modo#0010</N> : <BL>hack', running)
        self.assertIn('<G>- <b>MUTE 3h</b> (offline) by Modo#0010 : insulting<br>    Cancelled by Modo#0010', past)

    async def test_permanent_ban(self):
        self.accounts.create('Target', '', client_hash(PASSWORD))
        modo = await self.connect('Modo', roles=[Role.MODERATOR])
        await self.command(modo, 'bandef target hack')
        async with Client(self.port) as again:
            await again.send(Incoming.LOGIN, login_body('Target', PASSWORD))
            self.assertEqual((await again.wait_for(Outgoing.LEGACY)).utf(), '\x1a\x12\x01hack')

    async def test_mute_blocks_chat_until_unmute(self):
        modo = await self.connect('Modo', room='room', roles=[Role.MODERATOR])
        target = await self.connect('Target', room='room')
        await self.command(modo, 'mute target 1 flood')
        self.assertEqual(
            (await target.wait_for(Outgoing.MESSAGE)).utf(), '<ROSE>You can not talk for 1 hours. Reason: flood</ROSE>'
        )
        self.assertEqual(
            (await modo.wait_for(Outgoing.MESSAGE)).utf(),
            '<ROSE>Target can not speak for 1 hours. Reason: flood</ROSE>',
        )
        modo.received.clear()
        target.received.clear()
        await target.send(Incoming.CHAT, utf('hello'))
        self.assertEqual((await target.wait_for(Outgoing.MESSAGE)).utf(), '<ROSE>You have been muted.</ROSE>')
        self.assertFalse([p for p in modo.received if (p[0], p[1]) in (Outgoing.CHAT_MESSAGE, Outgoing.MESSAGE)])
        await self.command(modo, 'unmute target')
        await target.send(Incoming.CHAT, utf('hello'))
        await modo.wait_for(Outgoing.CHAT_MESSAGE)
        self.assertEqual([s.kind for s in self.accounts.sanctions('Target')], ['mute'])

    async def test_lookups_and_kick(self):
        modo = await self.connect('Modo', room='here', roles=[Role.ARBITRE])
        await self.connect('Target', room='there')
        await self.command(modo, 'chercher target')
        self.assertIn('there', (await modo.wait_for(Outgoing.MESSAGE)).utf())
        await self.command(modo, 'join target')
        self.assertEqual(self.room_of('Modo').name, 'en-there')
        await self.command(modo, 'lsroom')
        self.assertIn('Target', (await modo.wait_for(Outgoing.MESSAGE)).utf())
        await self.command(modo, 'kick target')
        self.assertIsNone(self.world.find_player('Target'))

    async def test_players_cant_use_staff_commands(self):
        player = await self.connect('Mouse')
        await self.connect('Target')
        await self.command(player, 'kick target')
        await self.command(player, 'mute target 1 x')
        self.assertIsNotNone(self.world.find_player('Target'))
        self.assertIsNone(self.accounts.active_sanction('Target', 'mute'))


if __name__ == '__main__':
    unittest.main()
