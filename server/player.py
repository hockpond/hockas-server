"""A connected client: login, gameplay packets, chat and commands (shop handlers come from ShopPlayer)."""
import asyncio, itertools, struct, time

import account, progress, shop
from account import AccountPlayer
from protocol import Packet, PacketReader, encode_varint, legacy_packet
from room import Room, rooms
from shop import ShopPlayer

GUEST_NAME = '*Souris'
HOLE_POINTS = {1: 16, 2: 14, 3: 12}
OTHER_PLACE_POINTS = 10
CHEESE_PER_HOLE = 1

# Packets the client sends (category, code) -> handler method.
FROM_CLIENT = {
    (28, 1): 'on_handshake',
    (176, 1): 'on_language',
    (28, 4): 'on_client_error',
    (26, 8): 'on_login',
    (149, 26): 'on_movement',
    (4, 5): 'on_died',
    (5, 19): 'on_got_cheese',
    (5, 18): 'on_entered_hole',
    (5, 20): 'on_shaman_summon',
    (6, 6): 'on_chat',
    (6, 26): 'on_command',
    (5, 38): 'on_join_room_request',
    (8, 1): 'on_emote',
    (4, 9): 'on_crouch',
    (8, 21): 'on_upgrade_skill',
    (8, 22): 'on_reset_skills',
    **shop.FROM_CLIENT,
    **account.FROM_CLIENT,
}
NOT_LOGGED = {(26, 26), (149, 26), (8, 30), (26, 13), (100, 2),  # keep-alives and per-frame spam
              (26, 8), (26, 7)}  # carry password hashes

# Packets the server sends (category, code).
HANDSHAKE_OK = (26, 3)
LANGUAGE_OK = (176, 5)
LOGIN_OK = (26, 2)
PLAYER_MOVEMENT = (144, 48)
PLAYER_GOT_CHEESE = (144, 6)
PLAYER_FINISHED = (8, 6)
SHAMAN_SUMMON = (5, 20)
CHAT_MESSAGE = (6, 6)
PLAYER_EMOTE = (8, 1)
PLAYER_CROUCH = (4, 9)
LEGACY_PLAYER_DIED = (8, 5)
PROFILE = (8, 16)
CURRENCY_GAIN = (8, 2)
LEVEL = (8, 8)
XP_GAIN = (8, 9)
TITLE_CHANGED = (100, 72)
SKILLS = (8, 22)
UNLOCKED_EMOJIS = (144, 44)
LEGACY_TITLE_UNLOCKED = (8, 14)

next_player_id = itertools.count(1)


class Player(ShopPlayer, AccountPlayer):
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.id, self.name, self.room, self.score, self.title = next(next_player_id), GUEST_NAME, None, 0, 0
        self.xp, self.skills = 0, {}
        self.is_dead = self.has_finished = self.has_cheese = self.is_shaman = False
        self.init_shop()

    def send(self, packet):
        data = bytes(packet.data)
        self.writer.write(encode_varint(len(data)) + data)

    def player_info(self):
        """One entry of the player list (client: PlayerInfo)."""
        return bytes(Packet(b'').utf(self.name).int(self.id).bool(self.is_shaman)
                     .byte(int(self.is_dead or self.has_finished)).short(self.score).byte(int(self.has_cheese))
                     .short(self.title)
                     .byte(1)                        # title stars
                     .byte(0)                        # gender
                     .utf('')                        # avatar
                     .utf(self.look_string())
                     .bool(False)
                     .int(0x78583A)                  # fur color
                     .int(0x95D9D6)                  # shaman color
                     .int(0).int(0).raw(b'\x00').data)

    async def read_packet(self):
        length = shift = 0
        while True:
            byte = (await self.reader.readexactly(1))[0]
            length |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                break
        await self.reader.readexactly(1)  # packet sequence byte, unused
        return await self.reader.readexactly(length)

    async def run(self):
        try:
            while True:
                data = await self.read_packet()
                code = (data[0], data[1])
                if code not in NOT_LOGGED:
                    print(f'<- {self.name} {code[0]},{code[1]} {data[2:50].hex()}', flush=True)
                handler = FROM_CLIENT.get(code)
                if handler:
                    try:
                        getattr(self, handler)(PacketReader(data[2:]))
                        if code in shop.FROM_CLIENT:
                            self.save_shop()
                    except Exception as e:
                        print(f'   {handler} failed: {e!r}', flush=True)
                await self.writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            print(f'{self.name} disconnected', flush=True)
            if self.room:
                self.room.remove_player(self)

    def is_current_round(self, packet):
        return self.room and packet.int() == self.room.round_code

    def join_room(self, name):
        if self.room:
            self.room.remove_player(self)
        (rooms.get(name) or rooms.setdefault(name, Room(name))).add_player(self)

    # login

    def on_handshake(self, packet):
        self.send(Packet(HANDSHAKE_OK).int(1).utf('en').utf('en').int(0).bool(False))

    def on_language(self, packet):
        language = packet.utf()
        self.send(Packet(LANGUAGE_OK).utf(language).utf(language).bool(False).bool(True).utf(''))

    def on_client_error(self, packet):
        data = packet.data
        print(f'   client error after {data[0]},{data[1]}: {data[data.find(b"__"):].decode("utf8", "replace")}', flush=True)

    def on_login(self, packet):
        if self.room:
            return
        login = packet.block()
        requested_name = login.utf()
        login.byte()
        client_hash = login.utf()
        login.utf()  # client url
        room = login.utf() or '1'
        if client_hash:
            name = account.check(requested_name.strip(), client_hash)
            if not name:
                print(f'   login failed: {requested_name}', flush=True)
                return self.send_login_result(account.WRONG_LOGIN)
            if name in self.online_names():
                return self.send_login_result(account.ALREADY_CONNECTED)
            return self.finish_login(name, registered=True, room=room)
        taken = self.online_names()
        base = '*' + requested_name.lstrip('*') if requested_name.strip('*') else GUEST_NAME
        self.finish_login(next(n for n in [base] + [f'{base}_{i}' for i in range(2, 999)] if n not in taken), False, room)

    def save_shop(self):
        if not self.name.startswith('*'):
            account.save_shop(self.name, self.cheese_coins, self.strawberries, self.shop_items())

    def online_names(self):
        return {p.name for r in rooms.values() for p in r.players}

    def finish_login(self, name, registered, room):
        print(f'   logged in: {name}' + ('' if registered else ' (guest)'), flush=True)
        self.name = name
        if registered:
            self.cheese_coins, self.strawberries, items = account.load_shop(name)
            self.load_shop_items(items)
            _, _, cheese, firsts, self.xp, self.title, _ = account.profile(name)
            self.skills = account.load_skills(name)
        self.send(Packet(LOGIN_OK).int(self.id).utf(self.name).int(0).byte(0).int(self.id).bool(registered)
                  .byte(0).bool(False).short(0).short(0))
        self.send(Packet(UNLOCKED_EMOJIS).varint(0))
        self.send_fur_preload()
        if registered:
            self.send_level(self.xp, 0)
            self.send_skills(False)
        self.join_room(room)

    def send_skills(self, open_tree):
        p = Packet(SKILLS).byte(len(self.skills))
        for skill_id, level in self.skills.items():
            p.byte(skill_id).byte(level)
        self.send(p.bool(open_tree))

    def on_upgrade_skill(self, packet):
        skill_id = packet.byte()
        if not self.name.startswith('*') and progress.can_upgrade_skill(self.skills, skill_id, progress.level_progress(self.xp)[0]):
            self.skills[skill_id] = self.skills.get(skill_id, 0) + 1
            account.save_skills(self.name, self.skills)
        self.send_skills(True)

    def on_reset_skills(self, packet):
        if not self.name.startswith('*'):
            self.skills = {}
            account.save_skills(self.name, self.skills)
        self.send_skills(True)

    def send_level(self, total_xp, gained):
        level, xp, needed = progress.level_progress(total_xp)
        self.send(Packet(LEVEL).short(level - 1).int(max(0, xp - gained)).int(needed))
        if gained:
            self.send(Packet(XP_GAIN).int(gained))

    def add_progress(self, first):
        cheese, firsts, self.xp = account.add_stats(self.name, CHEESE_PER_HOLE, int(first), progress.XP_PER_CHEESE)
        old = progress.unlocked_titles(cheese - CHEESE_PER_HOLE, firsts - int(first))
        for title in progress.unlocked_titles(cheese, firsts):
            if title not in old:
                self.room.broadcast(legacy_packet(LEGACY_TITLE_UNLOCKED, self.id, title, 1, 0))
        self.send_level(self.xp, progress.XP_PER_CHEESE)

    # gameplay

    def on_movement(self, packet):
        round_code = packet.varint()
        if self.room and round_code == self.room.round_code:
            # same fields the client sent (direction, position, speed...), prefixed with who moved
            self.room.broadcast(Packet(PLAYER_MOVEMENT).varint(self.id).raw(packet.rest()), except_player=self)

    def on_died(self, packet):
        if self.is_current_round(packet) and not self.is_dead and not self.has_finished:
            self.is_dead = True
            alive = sum(not p.is_dead and not p.has_finished for p in self.room.players)
            death_type = packet.byte()
            self.room.broadcast(legacy_packet(LEGACY_PLAYER_DIED, self.id, alive, self.score, death_type))
            self.room.end_round_if_everyone_done()

    def on_got_cheese(self, packet):
        if self.is_current_round(packet) and not self.has_cheese:
            self.has_cheese = True
            self.room.broadcast(Packet(PLAYER_GOT_CHEESE).int(self.id).byte(1))

    def on_entered_hole(self, packet):
        hole_type = packet.byte()
        if self.is_current_round(packet) and (self.has_cheese or self.is_shaman) and not self.is_dead and not self.has_finished:
            room = self.room
            self.has_finished, room.finished_count = True, room.finished_count + 1
            place = room.finished_count
            if self.has_cheese:
                self.cheese_coins += CHEESE_PER_HOLE
                self.save_shop()
                self.send(Packet(CURRENCY_GAIN).byte(0).byte(CHEESE_PER_HOLE))
                if not self.name.startswith('*'):
                    self.add_progress(place == 1)
            self.score += HOLE_POINTS.get(place, OTHER_PLACE_POINTS)
            centiseconds = int((time.monotonic() - room.round_started_at) * 100)
            room.broadcast(Packet(PLAYER_FINISHED).byte(hole_type).int(self.id).short(self.score).byte(place)
                           .short(min(centiseconds, 65535)))
            room.end_round_if_everyone_done()

    def on_shaman_summon(self, packet):
        summon = packet.block()
        if not self.room or summon.byte() != self.room.round_code:
            return
        object_id, object_type, x, y = summon.varint(), summon.varint(), summon.varint(), summon.varint()
        angle, speed_x, speed_y, is_ghost = summon.varint(), summon.varint(), summon.varint(), summon.bool()
        self.room.broadcast(Packet(SHAMAN_SUMMON).int(object_id).varint(object_type).varint(x).varint(y)
                            .varint(angle * 100).varint(speed_x * 100).varint(speed_y * 100)
                            .bool(False).byte(int(is_ghost)).byte(0), except_player=self)

    def on_chat(self, packet):
        message = packet.utf().strip()[:255]
        if message and self.room:
            self.room.broadcast(Packet(CHAT_MESSAGE).utf(self.name).utf(message).bool(False))

    def on_command(self, packet):
        command, _, argument = packet.utf().strip().lstrip('/').partition(' ')
        command, argument = command.lower(), argument.strip()
        if command in ('room', 'salon') and argument:
            self.join_room(argument[:30])
        elif command in ('mort', 'kill', 'die') and self.room:
            self.on_died(PacketReader(struct.pack('>ib', self.room.round_code, 0)))
        elif command == 'np' and argument.lstrip('@').isdigit() and self.room:
            self.room.forced_next_map = int(argument.lstrip('@'))
            self.room.round_over.set()
        elif command == 'profil':
            self.send_profile(argument or self.name)
        elif command == 'titre' and argument.isdigit() and not self.name.startswith('*'):
            _, _, cheese, firsts, *_ = account.profile(self.name)
            if int(argument) in progress.unlocked_titles(cheese, firsts):
                self.title = int(argument)
                account.set_title(self.name, self.title)
                self.send(Packet(TITLE_CHANGED).byte(0).short(self.title))

    def send_profile(self, name):
        row = account.profile(name)
        if not row:
            return
        name, created, cheese, firsts, xp, title, items = row
        titles = progress.unlocked_titles(cheese, firsts)
        online = next((p for r in rooms.values() for p in r.players if p.name == name), None)
        p = Packet(PROFILE).utf(name).int(0).int(created).byte(0).byte(0).utf('').utf('')
        for stat in (0, 0, firsts, cheese, 0, 0, 0, 0, 0, 0):  # client: ProfileWindow.showPlayerProfile statValuePairs
            p.int(stat)
        p.short(title).short(len(titles))
        for t in titles:
            p.short(t).byte(1)
        p.utf(online.look_string() if online else items.get('look', '1;0')).short(progress.level_progress(xp)[0])
        badges = online.badges() if online else items.get('badges', [])
        banner = online.banner if online else items.get('banner', 0)
        p.short(len(badges) * 2)
        for badge in badges:
            p.short(badge).short(1)
        p.byte(0).byte(0).byte(0)
        self.send(p.bool(banner != 0).int(0).short(banner))

    def on_join_room_request(self, packet):
        packet.utf()  # community
        name = packet.utf().strip()[:30]
        if name:
            self.join_room(name)

    def on_emote(self, packet):
        emote, _, emote_argument = packet.byte(), packet.int(), packet.utf()
        if self.room:
            reply = Packet(PLAYER_EMOTE).int(self.id).byte(emote)
            if emote == 10:  # flag emote carries the flag name
                reply.utf(emote_argument)
            self.room.broadcast(reply.bool(False), except_player=self)

    def on_crouch(self, packet):
        if self.room:
            self.room.broadcast(Packet(PLAYER_CROUCH).int(self.id).byte(packet.byte()).byte(0), except_player=self)

