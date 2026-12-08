#!/usr/bin/env python3
"""
Автономные тесты нового конвейера: склейка NOR-чипов, RLA, каталог записей, векторные блоки.

НЕ требуют дампов прошивки: все данные синтетические. Опорные значения для склейки
(первые байты U17/U18 и результат) взяты из настоящих дампов — это «золотой» пример.

Запуск:
    python -m pytest tests/
    python tests/test_nor_merge_and_catalog.py
"""
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from geely_cluster.catalog import ImageRecord, find_chains, parse_record, walk_chain  # noqa: E402
from geely_cluster.nor_merge import merge_nibbles, split_nibbles  # noqa: E402
from geely_cluster.rla_decoder import InvalidStream, decode_rla  # noqa: E402
from geely_cluster.rla_encoder import build_record, encode_rla  # noqa: E402
from geely_cluster.vector_paths import (  # noqa: E402
    CLOSE_PATH, LINE_TO, MOVE_TO, QUAD_TO, parse_block, split_contours, walk_blocks)


# --------------------------------------------------------------------------- склейка чипов

def test_merge_golden_header():
    """Первые байты настоящих дампов -> узнаваемый заголовок логической памяти."""
    u17_head = bytes.fromhex("a5a5a5a5000020e0")
    u18_head = bytes.fromhex("a5a5a5a50000e2f0")
    merged = merge_nibbles(u17_head, u18_head)
    assert merged == bytes.fromhex("55aa55aa55aa55aa" "00000000" "20e200fe"), merged.hex()


def test_merge_split_roundtrip():
    chip_a = bytes(range(256)) * 4
    chip_b = bytes((value * 7 + 3) & 0xFF for value in range(1024))
    merged = merge_nibbles(chip_a, chip_b)
    assert len(merged) == 2048
    assert split_nibbles(merged) == (chip_a, chip_b)


def test_merge_rejects_unequal_sizes():
    try:
        merge_nibbles(b"\x00" * 4, b"\x00" * 8)
    except ValueError:
        return
    raise AssertionError("ожидали ValueError")


# --------------------------------------------------------------------------- RLA

class BitWriter:
    """lsb-first запись битов (как у RLA-потока)."""

    def __init__(self):
        self.value = 0
        self.length = 0

    def write(self, value, bits):
        assert 0 <= value < (1 << bits) or bits == 0
        self.value |= value << self.length
        self.length += bits

    def to_bytes(self):
        padded = (self.length + 31) // 32 * 4
        return self.value.to_bytes(max(padded, 4), "little")


def test_rla_offset_package_rgb_7_8_8():
    """3 канала (R=7, G=8, B=8) в порядке потока; offset-пакет из 3 пикселей."""
    writer = BitWriter()
    writer.write(0, 1)                    # delta = 0
    writer.write(3 - 1, 5)                # n - 1
    writer.write(2, 3)                    # cbpc R (ширина поля = bit_length(7) = 3)
    writer.write(1, 4)                    # cbpc G (bit_length(8) = 4)
    writer.write(0, 4)                    # cbpc B
    writer.write(100, 7)                  # base R
    writer.write(50, 8)                   # base G
    writer.write(200, 8)                  # base B
    for red_offset, green_offset in ((0, 0), (1, 1), (3, 0)):
        writer.write(red_offset, 2)       # по пикселю: R, затем G, затем B
        writer.write(green_offset, 1)
    channels = decode_rla(writer.to_bytes(), 3, 1, (7, 8, 8, 0))
    assert channels[0] == [100, 101, 103]
    assert channels[1] == [50, 51, 50]
    assert channels[2] == [200, 200, 200]
    assert channels[3] == [0, 0, 0]


def test_rla_delta_package_a8():
    """Одноканальный A8 delta-пакет: p0 = start, p_i = p_(i-1) + v_i - neg."""
    writer = BitWriter()
    writer.write(1, 1)                    # delta = 1
    writer.write(4 - 1, 5)
    writer.write(2, 4)                    # cbpc = 2
    writer.write(10, 8)                   # start
    writer.write(1, 2)                    # neg
    for step in (2, 0, 1):                # v_i = 2, 0, 1  -> +1, -1, 0
        writer.write(step, 2)
    channels = decode_rla(writer.to_bytes(), 4, 1, (8,))
    assert channels[0] == [10, 11, 10, 10]


def test_rla_package_must_not_cross_row():
    writer = BitWriter()
    writer.write(0, 1)
    writer.write(8 - 1, 5)                # 8 пикселей в строке шириной 4
    writer.write(0, 4)
    writer.write(5, 8)
    try:
        decode_rla(writer.to_bytes(), 4, 1, (8,))
    except InvalidStream:
        return
    raise AssertionError("ожидали InvalidStream")


# --------------------------------------------------------------------------- каталог записей

def make_record_bytes(width, height, bits_per_pixel, compression, payload, color_bits=0x08080808, color_shift=0x18100800):
    size = 20 + len(payload)
    header = struct.pack("<IHHHBBII", size, width, height, 0, bits_per_pixel, compression, color_bits, color_shift)
    return header + payload


def test_catalog_chain_walk_and_stream_order():
    first = make_record_bytes(4, 2, 32, 4, b"\x00" * 12)
    second = make_record_bytes(8, 8, 8, 0, b"\x01" * 64, 0x00000008, 0x00000000)
    memory = b"\x00" * 16 + first + second + b"\x00" * 64
    chain = walk_chain(memory, 16)
    assert [record.offset for record in chain] == [16, 16 + len(first)]
    assert chain[0].stream_channel_names == ("R", "G", "B", "A")
    assert chain[1].stream_channel_names == ("A",)
    chains = find_chains(memory, [16, 16 + len(first)], minimum_length=2)
    assert len(chains) == 1 and len(chains[0]) == 2


def test_catalog_24bit_channel_order():
    """Реальный дескриптор записи 0x300000: R=7 бит, G=8, B=8 -> порядок потока R, G, B."""
    memory = make_record_bytes(1920, 480, 24, 4, b"\x00" * 8, 0x07080800, 0x10080000)
    record = parse_record(memory, 0)
    assert isinstance(record, ImageRecord)
    assert record.stream_channel_widths == (7, 8, 8, 0)
    assert record.stream_channel_names == ("R", "G", "B")


def test_catalog_rgb565_plus_alpha_channel_order():
    """Реальный дескриптор 900x400 (0x05060508 / 0x0B050010): RGB565 + 8 бит альфы выше.

    Поток идёт как R(5), G(6), B(5), A(8) — родной порядок RLAD, а не «ARGB по сдвигам».
    """
    memory = make_record_bytes(900, 400, 24, 4, b"\x00" * 8, 0x05060508, 0x0B050010)
    record = parse_record(memory, 0)
    assert record.stream_channel_widths == (5, 6, 5, 8)
    assert record.stream_channel_names == ("R", "G", "B", "A")


def test_catalog_rejects_garbage():
    assert parse_record(b"\xff" * 64, 0) is None
    bad_reserved = struct.pack("<IHHHBBII", 100, 10, 10, 1, 8, 4, 8, 0) + b"\x00" * 80
    assert parse_record(bad_reserved, 0) is None


# --------------------------------------------------------------------------- векторные блоки

def make_vector_block(commands, floats):
    return bytes(commands) + struct.pack(f"<{len(floats)}f", *floats)


def test_vector_block_parse_and_contours():
    commands = [MOVE_TO, LINE_TO, QUAD_TO, CLOSE_PATH]       # 2 + 2 + 4 = 8 float32
    floats = [0.0, 0.0, 1.0, 0.0, 1.5, 0.5, 1.0, 1.0]
    memory = b"\x00" * 8 + make_vector_block(commands, floats)
    block = parse_block(memory, 8)
    assert block is not None
    assert block.command_bytes == 4 and len(block.coordinates) == 8
    assert block.end == len(memory)
    contours = split_contours(block)
    assert len(contours) == 1 and [code for code, _ in contours[0]] == commands


def test_vector_two_contours_and_alignment_padding():
    """Два контура; поток команд из 6 байт добивается нулями до 8 (выравнивание float'ов)."""
    commands = [MOVE_TO, LINE_TO, CLOSE_PATH, MOVE_TO, LINE_TO, CLOSE_PATH]   # 6 байт
    padded = commands + [CLOSE_PATH, CLOSE_PATH]                             # +2 нуля -> 8
    floats = [0.0, 0.0, 1.0, 1.0, 2.0, 2.0, 3.0, 3.0]
    memory = make_vector_block(padded, floats)
    block = parse_block(memory, 0)
    assert block is not None and block.command_bytes == 8
    contours = split_contours(block)
    assert len(contours) == 2, len(contours)          # лишние нули — не контуры


def test_vector_walk_blocks_contiguous():
    first = make_vector_block([MOVE_TO, LINE_TO, CLOSE_PATH, CLOSE_PATH], [0.0, 0.0, 1.0, 1.0])
    second = make_vector_block([MOVE_TO, LINE_TO, CLOSE_PATH, CLOSE_PATH], [2.0, 2.0, 3.0, 3.0])
    memory = first + second + b"\xff" * 16
    blocks = walk_blocks(memory, 0)
    assert len(blocks) == 2 and blocks[1].start == blocks[0].end


def _random_channels(seed, width, height, bits):
    import random
    rng = random.Random(seed)
    channels = []
    for bit_count in bits:
        if bit_count == 0:
            channels.append([0] * (width * height))
            continue
        values, current = [], rng.randrange(1 << bit_count)
        for _ in range(width * height):
            mode = rng.random()
            if mode < 0.5:
                pass                                              # серия одинаковых значений
            elif mode < 0.9:
                current = (current + rng.randint(-3, 3)) % (1 << bit_count)   # плавный градиент
            else:
                current = rng.randrange(1 << bit_count)           # шум
            values.append(current)
        channels.append(values)
    return channels


def test_rla_encoder_roundtrip_various_layouts():
    for seed, (width, height, bits) in enumerate([(33, 5, (0, 0, 0, 8)), (40, 4, (4, 0, 0, 0)),
                                                   (37, 6, (5, 6, 5, 8)), (70, 3, (8, 8, 8, 8)), (1, 2, (7, 8, 8, 0))]):
        channels = _random_channels(seed, width, height, bits)
        stream = encode_rla(channels, width, height, bits)
        assert len(stream) % 4 == 0
        assert decode_rla(stream, width, height, bits) == channels, (width, height, bits)


def test_rla_encoder_is_compact_on_flat_image():
    channels = [[17] * 640 for _ in range(4)]                     # одноцветная 64x10: пакеты по 32 пикселя
    stream = encode_rla(channels, 64, 10, (8, 8, 8, 8))
    assert len(stream) < 400, len(stream)


def test_rla_encoder_extreme_deltas_wrap_around():
    values = [0, 255, 0, 255, 1, 254, 2, 253]                     # скачки через границу 8 бит
    stream = encode_rla([values], 8, 1, (8,))
    assert decode_rla(stream, 8, 1, (8,)) == [values]


def test_build_record_is_parsed_back():
    bits = (8, 8, 8, 0)
    channels = _random_channels(7, 16, 4, bits)
    payload = encode_rla(channels, 16, 4, bits)
    record_bytes = build_record(16, 4, 24, 0x08080800, 0x10080000 | 0x00, payload)
    record = parse_record(record_bytes + bytes([255]) * 32, 0)
    assert record is not None and (record.width, record.height, record.compression) == (16, 4, 4)
    assert record.size == len(record_bytes)


if __name__ == "__main__":
    tests = [(name, function) for name, function in sorted(globals().items())
             if name.startswith("test_") and callable(function)]
    passed = 0
    for name, function in tests:
        try:
            function()
            print("PASS  %s" % name)
            passed += 1
        except Exception as error:  # noqa: BLE001
            print("FAIL  %s -> %r" % (name, error))
    print("\n%d/%d passed" % (passed, len(tests)))
    sys.exit(0 if passed == len(tests) else 1)
