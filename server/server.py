#!/usr/bin/env python3
import asyncio, itertools, random, struct, time, zlib

HOST, PORT = '127.0.0.1', 11801
ROUND_SECONDS = 120
VANILLA_MAPS = range(0, 211)  # ponytail: assumes every code in this range is a built-in map; prune if one fails to load


def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        done = (n == 0 and not b & 0x40) or (n == -1 and b & 0x40)
        out.append(b | (0 if done else 0x80))
        if done:
            return bytes(out)


class R:
    def __init__(self, d): self.d, self.i = d, 0
    def take(self, n): v = self.d[self.i:self.i + n]; self.i += n; return v
    def byte(self): return struct.unpack('>b', self.take(1))[0]
    def bool(self): return self.take(1) != b'\x00'
    def short(self): return struct.unpack('>h', self.take(2))[0]
    def int(self): return struct.unpack('>i', self.take(4))[0]
    def utf(self): return self.take(struct.unpack('>H', self.take(2))[0]).decode('utf8', 'replace')
    def var(self):
        n = sh = 0
        while True:
            b = self.take(1)[0]
            n |= (b & 0x7F) << sh
            sh += 7
            if not b & 0x80:
                return n - (1 << sh) if b & 0x40 else n
    def block(self):
        # payload of class_2.method_119 (XXTEA disabled in the run build): short count + count ints
        return R(self.take(self.short() * 4))


class W:
    def __init__(self, c, cc): self.b = bytearray([c, cc])
    def byte(self, v): self.b += struct.pack('>b' if v < 0 else '>B', v); return self
    def bool(self, v): self.b += b'\x01' if v else b'\x00'; return self
    def short(self, v): self.b += struct.pack('>h' if v < 0 else '>H', v); return self
    def int(self, v): self.b += struct.pack('>i', v); return self
    def var(self, v): self.b += varint(int(v)); return self
    def utf(self, s): e = s.encode('utf8'); self.b += struct.pack('>H', len(e)) + e; return self
    def raw(self, d): self.b += d; return self


def old(*fields):
    """Legacy protocol: 1,1 + UTF of \\x01-separated fields, first field = 2 code chars (class_162)."""
    return W(1, 1).utf('\x01'.join([chr(fields[0]) + chr(fields[1])] + [str(f) for f in fields[2:]]))


ids = itertools.count(1)
rooms = {}


class Room:
    def __init__(self, name):
        self.name, self.players, self.round, self.next_map = name, [], 0, None
        self.done = asyncio.Event()
        self.task = asyncio.create_task(self.loop())

    def send(self, p, skip=None):
        for c in self.players:
            if c is not skip:
                c.send(p)

    async def loop(self):
        while self.players:
            self.new_round()
            try:
                await asyncio.wait_for(self.done.wait(), ROUND_SECONDS)
                await asyncio.sleep(3)
            except asyncio.TimeoutError:
                pass
        rooms.pop(self.name, None)

    def new_round(self):
        self.round = (self.round + 1) % 128
        self.map = self.next_map if self.next_map is not None else random.choice(VANILLA_MAPS)
        self.next_map = None
        self.started, self.place = time.monotonic(), 0
        self.done.clear()
        for c in self.players:
            c.dead = c.won = c.cheese = False
            c.shaman = False
        if len(self.players) > 1:
            max(self.players, key=lambda c: (c.score, random.random())).shaman = True
        for c in self.players:
            self.enter(c)

    def enter(self, c):
        left = max(1, int(ROUND_SECONDS - (time.monotonic() - self.started)))
        c.send(W(5, 2).int(self.map).short(len(self.players)).byte(self.round).int(0).utf('').byte(0)
               .bool(False).bool(False).bool(False).bool(False).int(0))
        c.send(W(144, 1).short(len(self.players)).raw(b''.join(p.info() for p in self.players)))
        sham = next((p.id for p in self.players if p.shaman), 0)
        c.send(W(8, 11).int(sham).int(0).byte(0).byte(0).short(0).short(0).short(0).short(0).bool(False).bool(False))
        c.send(W(5, 22).short(left))
        c.send(W(5, 10).bool(False))

    def join(self, c):
        self.players.append(c)
        c.room = self
        c.dead = len(self.players) > 1  # ponytail: mid-round joiners spectate until next round
        c.won = c.cheese = c.shaman = False
        c.send(W(5, 21).bool(False).utf(self.name).utf(''))
        if len(self.players) == 1:
            if self.task.done():
                self.task = asyncio.create_task(self.loop())
            return
        self.enter(c)
        self.send(W(144, 2).raw(c.info()).bool(False).bool(True), skip=c)

    def leave(self, c):
        self.players.remove(c)
        self.send(old(8, 7, c.id))
        self.check()

    def check(self):
        # ponytail: round ends when no non-shaman mouse is still playing; shaman alone never blocks it
        if not any(not p.dead and not p.won and not p.shaman for p in self.players):
            self.done.set()


class Client:
    def __init__(self, r, w):
        self.r, self.w = r, w
        self.id, self.name, self.room, self.score = next(ids), '*Souris', None, 0
        self.dead = self.won = self.cheese = self.shaman = False

    def send(self, p):
        data = bytes(p.b)
        self.w.write(varint(len(data)) + data)

    def info(self):
        return bytes(W(0, 0).utf(self.name).int(self.id).bool(self.shaman).byte(int(self.dead or self.won))
                     .short(self.score).byte(int(self.cheese)).short(0).byte(0).byte(0)
                     .utf('1;0,0,0,0,0,0,0,0,0,0,0').utf('').bool(False)
                     .int(0x78583A).int(0x95D9D6).int(0).int(0).raw(b'\x00').b[2:])

    async def read_packet(self):
        n = sh = 0
        while True:
            b = (await self.r.readexactly(1))[0]
            n |= (b & 0x7F) << sh
            sh += 7
            if not b & 0x80:
                break
        await self.r.readexactly(1)  # fingerprint byte
        return await self.r.readexactly(n)

    async def run(self):
        try:
            while True:
                d = await self.read_packet()
                c, cc = d[0], d[1]
                if (c, cc) not in QUIET:
                    print(f'<- {self.name} {c},{cc} {d[2:50].hex()}', flush=True)
                h = getattr(self, f'on_{c}_{cc}', None)
                if h:
                    try:
                        h(R(d[2:]))
                    except Exception as e:
                        print(f'   handler {c},{cc} failed: {e!r}', flush=True)
                await self.w.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            print(f'{self.name} disconnected', flush=True)
            if self.room:
                self.room.leave(self)

    def here(self, r):
        return self.room and r.int() == self.room.round

    # handshake / login
    def on_28_1(self, r):
        self.send(W(26, 3).int(1).utf('en').utf('en').int(0).bool(False))

    def on_176_1(self, r):
        lang = r.utf()
        self.send(W(176, 5).utf(lang).utf(lang).bool(False).bool(True).utf(''))

    def on_28_4(self, r):
        d = r.d
        print(f'   client error after {d[0]},{d[1]}: {d[d.find(b"__"):].decode("utf8", "replace")}', flush=True)

    def on_26_8(self, r):
        b = r.block()
        name, room = b.utf(), '1'
        b.byte(); b.utf(); b.utf(); room = b.utf() or room
        taken = {c.name for rm in rooms.values() for c in rm.players}
        base = name if name and not name.startswith('*') else '*Souris'
        self.name = next(n for n in [base] + [f'{base}_{i}' for i in range(2, 999)] if n not in taken)
        self.send(W(26, 2).int(self.id).utf(self.name).int(0).byte(0).int(self.id).bool(False)
                  .byte(0).bool(False).short(0).short(0))
        self.goto(room)

    def goto(self, name):
        if self.room:
            self.room.leave(self)
        (rooms.get(name) or rooms.setdefault(name, Room(name))).join(self)

    # gameplay
    def on_149_26(self, r):
        rnd = r.var()
        if self.room and rnd == self.room.round:
            self.room.send(W(144, 48).var(self.id).raw(r.d[r.i:]), skip=self)

    def on_4_5(self, r):
        if self.here(r) and not self.dead and not self.won:
            self.dead = True
            alive = sum(not p.dead and not p.won for p in self.room.players)
            self.room.send(old(8, 5, self.id, alive, self.score, r.byte()))
            self.room.check()

    def on_5_19(self, r):
        if self.here(r) and not self.cheese:
            self.cheese = True
            self.room.send(W(144, 6).int(self.id).byte(1))

    def on_5_18(self, r):
        hole = r.byte()
        if self.here(r) and (self.cheese or self.shaman) and not self.dead and not self.won:
            rm = self.room
            self.won, rm.place = True, rm.place + 1
            self.score += {1: 16, 2: 14, 3: 12}.get(rm.place, 10)
            cs = int((time.monotonic() - rm.started) * 100)
            rm.send(W(8, 6).byte(hole).int(self.id).short(self.score).byte(rm.place).short(min(cs, 65535)))
            rm.check()

    def on_5_20(self, r):
        b = r.block()
        if not self.room or b.byte() != self.room.round:
            return
        oid, kind, x, y, ang, vx, vy, ghost = b.var(), b.var(), b.var(), b.var(), b.var(), b.var(), b.var(), b.bool()
        self.room.send(W(5, 20).int(oid).var(kind).var(x).var(y).var(ang * 100).var(vx * 100).var(vy * 100)
                       .bool(False).byte(int(ghost)).byte(0), skip=self)

    def on_6_6(self, r):
        msg = r.utf().strip()[:255]
        if msg and self.room:
            self.room.send(W(6, 6).utf(self.name).utf(msg).bool(False))

    def on_6_26(self, r):
        cmd, _, arg = r.utf().strip().lstrip('/').partition(' ')
        cmd = cmd.lower()
        if cmd in ('room', 'salon') and arg:
            self.goto(arg.strip()[:30])
        elif cmd in ('mort', 'kill', 'die') and self.room:
            self.on_4_5(R(struct.pack('>ib', self.room.round, 0)))
        elif cmd == 'np' and arg.strip().lstrip('@').isdigit() and self.room:
            self.room.next_map = int(arg.strip().lstrip('@'))
            self.room.done.set()

    def on_5_38(self, r):
        r.utf()
        name = r.utf().strip()[:30]
        if name:
            self.goto(name)

    def on_8_1(self, r):
        emote, _, arg = r.byte(), r.int(), r.utf()
        if self.room:
            p = W(8, 1).int(self.id).byte(emote)
            self.room.send((p.utf(arg) if emote == 10 else p).bool(False), skip=self)

    def on_4_9(self, r):
        if self.room:
            self.room.send(W(4, 9).int(self.id).byte(r.byte()).byte(0), skip=self)


QUIET = {(26, 26), (149, 26), (8, 30), (26, 13), (100, 2)}


async def main():
    srv = await asyncio.start_server(lambda r, w: Client(r, w).run(), HOST, PORT)
    print(f'listening {HOST}:{PORT}', flush=True)
    async with srv:
        await srv.serve_forever()


def test():
    for n in (0, 1, 63, 64, -1, -64, -65, 1234567, -1234567):
        assert R(varint(n)).var() == n, n
    p = old(8, 5, 7, 1, 16, 0)
    assert R(bytes(p.b[2:])).utf() == '\x08\x05\x017\x011\x0116\x010'


if __name__ == '__main__':
    import sys
    test() if 'test' in sys.argv else asyncio.run(main())
