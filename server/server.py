#!/usr/bin/env python3
import asyncio, itertools, random, struct, sys, time

HOST, PORT = '127.0.0.1', 11801
ROUND_SECONDS = 120
VANILLA_MAPS = range(0, 211)  # ponytail: assumes every code in this range is a built-in map; prune if one fails to load
GUEST_NAME = '*Souris'
HOLE_POINTS = {1: 16, 2: 14, 3: 12}
OTHER_PLACE_POINTS = 10

# Packets the client sends (category, code).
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
}
NOT_LOGGED = {(26, 26), (149, 26), (8, 30), (26, 13), (100, 2)}  # keep-alives and per-frame spam

# Packets the server sends (category, code).
HANDSHAKE_OK = (26, 3)
LANGUAGE_OK = (176, 5)
LOGIN_OK = (26, 2)
JOINED_ROOM = (5, 21)
NEW_MAP = (5, 2)
PLAYER_LIST = (144, 1)
PLAYER_JOINED = (144, 2)
SHAMAN_INFO = (8, 11)
ROUND_TIME = (5, 22)
HIDE_LOADING_SCREEN = (5, 10)
PLAYER_MOVEMENT = (144, 48)
PLAYER_GOT_CHEESE = (144, 6)
PLAYER_FINISHED = (8, 6)
SHAMAN_SUMMON = (5, 20)
CHAT_MESSAGE = (6, 6)
PLAYER_EMOTE = (8, 1)
PLAYER_CROUCH = (4, 9)
LEGACY = (1, 1)
LEGACY_PLAYER_DIED = (8, 5)
LEGACY_PLAYER_LEFT = (8, 7)


def encode_varint(n):
    """Signed LEB128, same as the client's OutPacket.writeVarInt / VarIntReader.readVarInt."""
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        done = (n == 0 and not byte & 0x40) or (n == -1 and byte & 0x40)
        out.append(byte | (0 if done else 0x80))
        if done:
            return bytes(out)


class PacketReader:
    def __init__(self, data):
        self.data, self.pos = data, 0

    def take(self, n):
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def rest(self): return self.data[self.pos:]
    def byte(self): return struct.unpack('>b', self.take(1))[0]
    def bool(self): return self.take(1) != b'\x00'
    def short(self): return struct.unpack('>h', self.take(2))[0]
    def int(self): return struct.unpack('>i', self.take(4))[0]
    def utf(self): return self.take(struct.unpack('>H', self.take(2))[0]).decode('utf8', 'replace')

    def varint(self):
        n = shift = 0
        while True:
            byte = self.take(1)[0]
            n |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return n - (1 << shift) if byte & 0x40 else n

    def block(self):
        """Payload written by OutPacket.writeXxteaBlock: short count + count ints (XXTEA is disabled in the run build)."""
        return PacketReader(self.take(self.short() * 4))


class Packet:
    def __init__(self, code):
        self.data = bytearray(code)

    def byte(self, v): self.data += struct.pack('>b' if v < 0 else '>B', v); return self
    def bool(self, v): self.data += b'\x01' if v else b'\x00'; return self
    def short(self, v): self.data += struct.pack('>h' if v < 0 else '>H', v); return self
    def int(self, v): self.data += struct.pack('>i', v); return self
    def varint(self, v): self.data += encode_varint(int(v)); return self
    def utf(self, s): e = s.encode('utf8'); self.data += struct.pack('>H', len(e)) + e; return self
    def raw(self, d): self.data += d; return self


def legacy_packet(code, *fields):
    """Old text protocol (client: LegacyPacketHandler): packet 1,1 carrying a UTF string of \\x01-separated fields."""
    return Packet(LEGACY).utf('\x01'.join([chr(code[0]) + chr(code[1])] + [str(f) for f in fields]))


next_player_id = itertools.count(1)
rooms = {}


class Room:
    def __init__(self, name):
        self.name, self.players, self.round_code, self.forced_next_map = name, [], 0, None
        self.round_over = asyncio.Event()
        self.round_task = asyncio.create_task(self.run_rounds())

    def broadcast(self, packet, except_player=None):
        for player in self.players:
            if player is not except_player:
                player.send(packet)

    async def run_rounds(self):
        while self.players:
            self.start_round()
            try:
                await asyncio.wait_for(self.round_over.wait(), ROUND_SECONDS)
                await asyncio.sleep(3)
            except asyncio.TimeoutError:
                pass
        rooms.pop(self.name, None)

    def start_round(self):
        self.round_code = (self.round_code + 1) % 128
        self.map_code = self.forced_next_map if self.forced_next_map is not None else random.choice(VANILLA_MAPS)
        self.forced_next_map = None
        self.round_started_at, self.finished_count = time.monotonic(), 0
        self.round_over.clear()
        for player in self.players:
            player.is_dead = player.has_finished = player.has_cheese = player.is_shaman = False
        if len(self.players) > 1:
            max(self.players, key=lambda p: (p.score, random.random())).is_shaman = True
        for player in self.players:
            self.send_round_state(player)

    def send_round_state(self, player):
        seconds_left = max(1, int(ROUND_SECONDS - (time.monotonic() - self.round_started_at)))
        player.send(Packet(NEW_MAP).int(self.map_code).short(len(self.players)).byte(self.round_code)
                    .int(0)            # map XML length: 0 = vanilla map built into the client
                    .utf('')           # map author
                    .byte(0)           # map category
                    .bool(False).bool(False).bool(False).bool(False).int(0))
        player.send(Packet(PLAYER_LIST).short(len(self.players)).raw(b''.join(p.player_info() for p in self.players)))
        shaman_id = next((p.id for p in self.players if p.is_shaman), 0)
        player.send(Packet(SHAMAN_INFO).int(shaman_id).int(0)  # second shaman id
                    .byte(0).byte(0).short(0).short(0).short(0).short(0).bool(False).bool(False))
        player.send(Packet(ROUND_TIME).short(seconds_left))
        player.send(Packet(HIDE_LOADING_SCREEN).bool(False))

    def add_player(self, player):
        self.players.append(player)
        player.room = self
        player.is_dead = len(self.players) > 1  # ponytail: mid-round joiners spectate until next round
        player.has_finished = player.has_cheese = player.is_shaman = False
        player.send(Packet(JOINED_ROOM).bool(False).utf(self.name).utf(''))
        if len(self.players) == 1:
            if self.round_task.done():
                self.round_task = asyncio.create_task(self.run_rounds())
            return
        self.send_round_state(player)
        self.broadcast(Packet(PLAYER_JOINED).raw(player.player_info()).bool(False).bool(True), except_player=player)

    def remove_player(self, player):
        self.players.remove(player)
        self.broadcast(legacy_packet(LEGACY_PLAYER_LEFT, player.id))
        self.end_round_if_everyone_done()

    def end_round_if_everyone_done(self):
        # ponytail: round ends when no non-shaman mouse is still playing; shaman alone never blocks it
        if not any(not p.is_dead and not p.has_finished and not p.is_shaman for p in self.players):
            self.round_over.set()


class Player:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.id, self.name, self.room, self.score = next(next_player_id), GUEST_NAME, None, 0
        self.is_dead = self.has_finished = self.has_cheese = self.is_shaman = False

    def send(self, packet):
        data = bytes(packet.data)
        self.writer.write(encode_varint(len(data)) + data)

    def player_info(self):
        """One entry of the player list (client: PlayerInfo)."""
        return bytes(Packet(b'').utf(self.name).int(self.id).bool(self.is_shaman)
                     .byte(int(self.is_dead or self.has_finished)).short(self.score).byte(int(self.has_cheese))
                     .short(0)                       # title id
                     .byte(0)                        # title stars
                     .byte(0)                        # gender
                     .utf('1;0,0,0,0,0,0,0,0,0,0,0')  # outfit
                     .utf('').bool(False)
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
        login = packet.block()
        requested_name = login.utf()
        login.byte()
        login.utf()  # password hash
        login.utf()  # client url
        room = login.utf() or '1'
        taken = {p.name for r in rooms.values() for p in r.players}
        base = requested_name if requested_name and not requested_name.startswith('*') else GUEST_NAME
        self.name = next(n for n in [base] + [f'{base}_{i}' for i in range(2, 999)] if n not in taken)
        self.send(Packet(LOGIN_OK).int(self.id).utf(self.name).int(0).byte(0).int(self.id).bool(False)
                  .byte(0).bool(False).short(0).short(0))
        self.join_room(room)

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


async def main():
    server = await asyncio.start_server(lambda r, w: Player(r, w).run(), HOST, PORT)
    print(f'listening {HOST}:{PORT}', flush=True)
    async with server:
        await server.serve_forever()


def test():
    for n in (0, 1, 63, 64, -1, -64, -65, 1234567, -1234567):
        assert PacketReader(encode_varint(n)).varint() == n, n
    packet = legacy_packet(LEGACY_PLAYER_DIED, 7, 1, 16, 0)
    assert PacketReader(bytes(packet.data[2:])).utf() == '\x08\x05\x017\x011\x0116\x010'
    assert all(hasattr(Player, h) for h in FROM_CLIENT.values())


if __name__ == '__main__':
    test() if 'test' in sys.argv else asyncio.run(main())
