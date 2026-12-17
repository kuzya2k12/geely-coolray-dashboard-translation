#!/usr/bin/env python3
"""
Тесты декодера палитровых записей (compression = 3).

1. Автономные: синтетический поток собирается прямо в тесте (токены, затем разворот
   байт в каждом 32-битном слове) — дампы не нужны.
2. Сверка с эталонными PNG по всем палитровым записям китайской прошивки. Выполняется
   только если заданы переменные окружения (иначе пропускается):
     GEELY_DUMP_ROOT          — папка с Coolray_25_Dash_U17.bin / _U18.bin
     GEELY_REFERENCE_PNG_DIR  — папка с файлами 0x<СМЕЩЕНИЕ>.png (индексные, режим P)

Запуск:
    python -m pytest tests/
    python tests/test_palette_decoder.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

from geely_cluster.palette_decoder import decode_indices, reverse_bytes_in_words  # noqa: E402


def pack_stream(tokens: bytes) -> bytes:
    """Как хранит прошивка: токены, затем байты каждого 32-битного слова в обратном порядке."""
    padded = tokens + bytes((-len(tokens)) % 4)
    return b"".join(padded[start:start + 4][::-1] for start in range(0, len(padded), 4))


def test_word_reverse_is_involution():
    data = bytes(range(16))
    assert reverse_bytes_in_words(reverse_bytes_in_words(data)) == data


def test_runs_lengths_1_to_128():
    tokens = bytes([0x80 | 0, 7, 0x80 | 127, 3, 0x80 | 58, 1])
    pixels = decode_indices(pack_stream(tokens), 1 + 128 + 59)
    assert pixels == bytes([7]) + bytes([3]) * 128 + bytes([1]) * 59


def test_literal_blocks():
    literal = bytes([1, 3] * 64)  # 128 пикселей
    tokens = bytes([0x7F]) + literal + bytes([0x3F]) + literal[:64]
    pixels = decode_indices(pack_stream(tokens), 192)
    assert pixels == literal + literal[:64]


def test_mixed_and_trailing_padding():
    tokens = bytes([0x83, 0, 0x01, 5, 6, 0x80, 2])  # 4x0, 5, 6, 1x2
    assert decode_indices(pack_stream(tokens), 7) == bytes([0, 0, 0, 0, 5, 6, 2])


def test_truncated_stream_raises():
    try:
        decode_indices(pack_stream(bytes([0x80, 1])), 5)
    except ValueError:
        return
    raise AssertionError("ожидали ValueError")


def test_matches_reference_images():
    dump_root = os.environ.get("GEELY_DUMP_ROOT")
    reference_dir = os.environ.get("GEELY_REFERENCE_PNG_DIR")
    if not dump_root or not reference_dir:
        print("пропуск: GEELY_DUMP_ROOT / GEELY_REFERENCE_PNG_DIR не заданы")
        return
    import numpy
    from PIL import Image
    from build_catalog import find_candidate_offsets
    from geely_cluster.catalog import find_chains
    from geely_cluster.nor_merge import merge_files
    from geely_cluster.palette_decoder import read_palette, to_pillow_image

    memory = merge_files(os.path.join(dump_root, "Coolray_25_Dash_U17.bin"),
                         os.path.join(dump_root, "Coolray_25_Dash_U18.bin"))
    records = [record for chain in find_chains(memory, (int(o) for o in find_candidate_offsets(memory)))
               for record in chain if record.compression == 3]
    assert len(records) == 104, len(records)
    for record in records:
        reference = Image.open(os.path.join(reference_dir, "0x%08X.png" % record.offset))
        ours = to_pillow_image(memory, record)
        assert (numpy.asarray(ours) == numpy.asarray(reference)).all(), hex(record.offset)
        color_count = len(read_palette(memory, record.offset))
        assert ours.getpalette()[:3 * color_count] == reference.getpalette()[:3 * color_count], hex(record.offset)
    print("совпало записей:", len(records))


if __name__ == "__main__":
    for name, function in list(globals().items()):
        if name.startswith("test_") and callable(function):
            function()
            print("ok", name)
