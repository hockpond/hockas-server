import asyncio
import unittest

from server.net.opcodes import Outgoing
from server.net.protocol import Packet, PacketReader, encode_varint, frame, legacy_packet, read_frame


class VarintTest(unittest.TestCase):
    def test_round_trip(self):
        for n in (0, 1, 63, 64, -1, -64, -65, 1234567, -1234567):
            with self.subTest(n=n):
                self.assertEqual(PacketReader(encode_varint(n)).varint(), n)

    def test_small_values_take_one_byte(self):
        self.assertEqual(encode_varint(63), b'\x3f')
        self.assertEqual(encode_varint(-1), b'\x7f')
        self.assertEqual(len(encode_varint(64)), 2)


class PacketTest(unittest.TestCase):
    def test_writer_and_reader_agree(self):
        packet = Packet((8, 16)).byte(-3).byte(200).bool(True).short(-2).short(60000).int(-5).varint(300).utf('Ãé')
        reader = PacketReader(bytes(packet)[2:])
        self.assertEqual(bytes(packet)[:2], b'\x08\x10')
        self.assertEqual(reader.byte(), -3)
        self.assertEqual(reader.byte() & 0xFF, 200)
        self.assertTrue(reader.bool())
        self.assertEqual(reader.short(), -2)
        self.assertEqual(reader.short() & 0xFFFF, 60000)
        self.assertEqual(reader.int(), -5)
        self.assertEqual(reader.varint(), 300)
        self.assertEqual(reader.utf(), 'Ãé')
        self.assertEqual(reader.rest(), b'')

    def test_block_reads_whole_ints(self):
        reader = PacketReader(b'\x00\x02' + b'abcdefgh' + b'tail')
        self.assertEqual(reader.block().rest(), b'abcdefgh')
        self.assertEqual(reader.rest(), b'tail')

    def test_legacy_packet(self):
        packet = legacy_packet(Outgoing.LEGACY_PLAYER_DIED, 7, 1, 16, 0)
        self.assertEqual(bytes(packet)[:2], bytes(Outgoing.LEGACY))
        self.assertEqual(PacketReader(bytes(packet)[2:]).utf(), '\x08\x05\x017\x011\x0116\x010')


class FramingTest(unittest.TestCase):
    def test_server_frame_is_length_prefixed(self):
        self.assertEqual(frame(Packet((1, 2)).raw(b'x' * 200)), encode_varint(202) + b'\x01\x02' + b'x' * 200)

    def test_client_frame_skips_sequence_byte(self):
        async def read():
            reader = asyncio.StreamReader()
            reader.feed_data(encode_varint(3) + b'\x09' + b'abc')
            return await read_frame(reader)

        self.assertEqual(asyncio.run(read()), b'abc')

    def test_endless_varints_are_refused(self):
        async def read():
            reader = asyncio.StreamReader()
            reader.feed_data(b'\xff' * 10_000)
            return await read_frame(reader)

        with self.assertRaises(ConnectionError):
            asyncio.run(read())
        with self.assertRaises(ValueError):
            PacketReader(b'\xff' * 10_000).varint()


if __name__ == '__main__':
    unittest.main()
