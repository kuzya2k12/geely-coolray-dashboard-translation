#!/usr/bin/env python3
"""
Декодер палитровых записей каталога (compression = 3, 8 бит на пиксель).

Формат восстановлен разбором дампов и сверен с эталонными PNG (104 из 104 записей).

РАСКЛАДКА ЗАПИСИ (смещение от начала дескриптора):
  +0   .. +19   дескриптор (см. catalog.parse_record)
  +20  u16      cnt — число цветов палитры
  +22  .. +31   служебные поля заголовка (не используются)
  +32  cnt * 3  палитра, по 3 байта B, G, R на цвет
  далее         поток пикселей; начало = (offset + 32 + cnt * 3 + 3) & ~3,
                конец = offset + size

ПОТОК ПИКСЕЛЕЙ:
  1. Поток читается 32-битными словами, а байты внутри каждого слова идут в ОБРАТНОМ
     порядке (старший байт слова — первым). Именно поэтому при чтении «подряд» пары
     выглядят как (значение, управляющий), а на деле это (управляющий, значение).
  2. После разворота слов поток — последовательность токенов с управляющим байтом c:
       c & 0x80 != 0  — серия: следующий байт v повторяется (c & 0x7F) + 1 раз (1..128);
       c & 0x80 == 0  — литерал: следующие (c & 0x7F) + 1 байт — это пиксели как есть.
  3. Токены идут, пока не набрано width * height пикселей (строки подряд, сверху вниз).
"""
from __future__ import annotations

import struct

PALETTE_HEADER_COUNT_OFFSET = 20
PALETTE_TABLE_OFFSET = 32


def read_palette(memory: bytes, record_offset: int) -> list[tuple[int, int, int]]:
    """Таблица цветов записи: список (R, G, B); в памяти цвет хранится как B, G, R."""
    color_count = struct.unpack_from("<H", memory, record_offset + PALETTE_HEADER_COUNT_OFFSET)[0]
    table_start = record_offset + PALETTE_TABLE_OFFSET
    return [
        (memory[table_start + 3 * index + 2], memory[table_start + 3 * index + 1], memory[table_start + 3 * index])
        for index in range(color_count)
    ]


def stream_bounds(memory: bytes, record_offset: int, record_size: int) -> tuple[int, int]:
    """(начало, конец) потока пикселей в памяти."""
    color_count = struct.unpack_from("<H", memory, record_offset + PALETTE_HEADER_COUNT_OFFSET)[0]
    stream_start = (record_offset + PALETTE_TABLE_OFFSET + color_count * 3 + 3) & ~3
    return stream_start, record_offset + record_size


def reverse_bytes_in_words(stream: bytes) -> bytes:
    """Разворачивает порядок байт в каждом 32-битном слове (хвост добивается нулями)."""
    padded = bytearray(stream) + bytes((-len(stream)) % 4)
    for word_start in range(0, len(padded), 4):
        padded[word_start:word_start + 4] = padded[word_start:word_start + 4][::-1]
    return bytes(padded)


def decode_indices(stream: bytes, pixel_count: int) -> bytearray:
    """Разжимает поток (в порядке хранения в памяти) в ``pixel_count`` индексов палитры.

    Бросает ``ValueError``, если поток закончился раньше, чем набраны все пиксели.
    """
    tokens = reverse_bytes_in_words(stream)
    pixels = bytearray()
    position = 0
    while len(pixels) < pixel_count:
        if position >= len(tokens):
            raise ValueError(f"поток закончился на {len(pixels)} из {pixel_count} пикселей")
        control = tokens[position]
        position += 1
        length = (control & 0x7F) + 1
        if control & 0x80:
            pixels += bytes((tokens[position],)) * length
            position += 1
        else:
            pixels += tokens[position:position + length]
            position += length
    del pixels[pixel_count:]
    return pixels


def decode_palette_record(memory: bytes, record) -> tuple[list[list[int]], list[tuple[int, int, int]]]:
    """Декодирует запись каталога (``ImageRecord``): (строки индексов, палитра)."""
    stream_start, stream_end = stream_bounds(memory, record.offset, record.size)
    indices = decode_indices(memory[stream_start:stream_end], record.width * record.height)
    rows = [list(indices[row * record.width:(row + 1) * record.width]) for row in range(record.height)]
    return rows, read_palette(memory, record.offset)


def to_pillow_image(memory: bytes, record):
    """Индексное изображение Pillow (режим P) с палитрой записи."""
    from PIL import Image

    stream_start, stream_end = stream_bounds(memory, record.offset, record.size)
    indices = decode_indices(memory[stream_start:stream_end], record.width * record.height)
    image = Image.frombytes("P", (record.width, record.height), bytes(indices))
    flat_palette: list[int] = []
    for red, green, blue in read_palette(memory, record.offset):
        flat_palette += [red, green, blue]
    image.putpalette(flat_palette)
    return image
