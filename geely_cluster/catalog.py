#!/usr/bin/env python3
"""
Каталог графических ресурсов приборки: записи-«поверхности» (surface) в логической памяти.

Логическая память получается склейкой двух NOR-чипов по тетрадам (``nor_merge.py``).
В ней с 0x300000 подряд лежат записи с 20-байтным дескриптором surface
(та же структура, что мы раньше восстановили дизассемблированием ``utSurfLoadBitmapEx``; теперь она реально читается):

    +0x00  u32  size        полный размер записи, включая 20 байт заголовка
    +0x04  u16  width
    +0x06  u16  height
    +0x08  u16  reserved    всегда 0
    +0x0A  u8   bpp         бит на пиксель в несжатом виде (4, 8, 16, 24, 32)
    +0x0B  u8   compression 0 = без сжатия, 3 = палитровое (RLC/CLUT), 4 = RLA (lossless)
    +0x0C  u32  colorbits   по байту на канал: ширина канала в битах
    +0x10  u32  colorshift  по байту на канал: сдвиг канала в пикселе
    +0x14  ...  данные

Следующая запись начинается ровно через ``size`` байт, поэтому записи образуют
ЦЕПОЧКИ — по цепочке находится каталог без какой-либо таблицы (таблица в закрытой
внутренней flash MCU нам недоступна).

Порядок каналов в потоке RLA — байт-канал №3, №2, №1, №0 из ``colorbits``, и это
РОДНОЙ порядок RLAD: R, G, B, A (канал с нулевой шириной отсутствует). Сдвиги
(``colorshift``) нужны только для несжатых записей, чтобы вырезать канал из пикселя.

Модуль без зависимостей (стандартная библиотека).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

DESCRIPTOR_SIZE = 20
_DESCRIPTOR = struct.Struct("<IHHHBBII")

COMPRESSION_NONE = 0
COMPRESSION_PALETTE = 3
COMPRESSION_RLA = 4
KNOWN_COMPRESSIONS = (COMPRESSION_NONE, COMPRESSION_PALETTE, COMPRESSION_RLA)
KNOWN_BIT_DEPTHS = (4, 8, 16, 24, 32)

MAX_RECORD_SIZE = 4_000_000
MAX_DIMENSION = 4096


@dataclass(frozen=True)
class ImageRecord:
    """Разобранный дескриптор одной записи."""

    offset: int
    size: int
    width: int
    height: int
    bits_per_pixel: int
    compression: int
    color_bits: int
    color_shift: int

    @property
    def payload_offset(self) -> int:
        return self.offset + DESCRIPTOR_SIZE

    @property
    def end_offset(self) -> int:
        return self.offset + self.size

    @property
    def channel_widths(self) -> tuple[int, int, int, int]:
        """Ширины каналов по байтам colorbits: (байт 0, 1, 2, 3)."""
        return tuple((self.color_bits >> (8 * index)) & 0xFF for index in range(4))  # type: ignore[return-value]

    @property
    def channel_shifts(self) -> tuple[int, int, int, int]:
        return tuple((self.color_shift >> (8 * index)) & 0xFF for index in range(4))  # type: ignore[return-value]

    @property
    def stream_channel_widths(self) -> tuple[int, int, int, int]:
        """Разрядности в порядке следования в потоке RLA (старший байт-канал первым)."""
        widths = self.channel_widths
        return (widths[3], widths[2], widths[1], widths[0])

    @property
    def stream_channel_names(self) -> tuple[str, ...]:
        """Имена активных каналов в порядке потока.

        Канал потока c = 0..3 — это R, G, B, A (родной порядок RLAD); канал с нулевой
        шириной отсутствует. Так 24 бит (7/8/8) -> R,G,B; 16 бит (4/4/4/4) -> R,G,B,A;
        900x400 (5/6/5 + 8 бит альфы выше) -> R,G,B,A; 4/8 бит (один канал, байт 0) -> A.
        Ошибочная версия считала 4 активных канала порядком A,R,G,B — из-за неё цвета
        картинок с альфой выглядели «жёлтыми»/инвертированными.
        """
        return tuple(
            name for name, width in zip("RGBA", self.stream_channel_widths) if width > 0
        )


def parse_record(memory: bytes, offset: int) -> ImageRecord | None:
    """Читает дескриптор по смещению; ``None`` — если это не правдоподобная запись."""
    if offset < 0 or offset + DESCRIPTOR_SIZE > len(memory):
        return None
    size, width, height, reserved, bits_per_pixel, compression, color_bits, color_shift = (
        _DESCRIPTOR.unpack_from(memory, offset)
    )
    if reserved != 0 or compression not in KNOWN_COMPRESSIONS or bits_per_pixel not in KNOWN_BIT_DEPTHS:
        return None
    if not (DESCRIPTOR_SIZE < size <= MAX_RECORD_SIZE):
        return None
    if not (1 <= width <= MAX_DIMENSION and 1 <= height <= MAX_DIMENSION):
        return None
    if offset + size > len(memory):
        return None
    return ImageRecord(offset, size, width, height, bits_per_pixel, compression, color_bits, color_shift)


def walk_chain(memory: bytes, start: int) -> list[ImageRecord]:
    """Идёт по цепочке записей от ``start`` до первой неправдоподобной."""
    records: list[ImageRecord] = []
    offset = start
    while True:
        record = parse_record(memory, offset)
        if record is None:
            break
        records.append(record)
        offset = record.end_offset
    return records


def find_chains(memory: bytes, candidate_offsets, minimum_length: int = 4) -> list[list[ImageRecord]]:
    """Собирает непересекающиеся цепочки длиной не менее ``minimum_length``.

    ``candidate_offsets`` — отсортированный итератор смещений, где дескриптор правдоподобен
    (предфильтр делает инструмент ``tools/build_catalog.py``).
    """
    chains: list[list[ImageRecord]] = []
    covered_until = 0
    for offset in candidate_offsets:
        if offset < covered_until:
            continue
        chain = walk_chain(memory, offset)
        if len(chain) >= minimum_length:
            chains.append(chain)
            covered_until = chain[-1].end_offset
    return chains


def decode_raw_channels(memory: bytes, record: ImageRecord) -> list[list[int]]:
    """Несжатая запись (compression = 0): строки подряд, пиксель = bpp бит.

    Возвращает каналы в порядке потока RLA. Субпиксельные форматы (4 бита) читаются
    младшей тетрадой вперёд (lsb-first).
    """
    payload = memory[record.payload_offset:record.end_offset]
    pixel_count = record.width * record.height
    bits_per_pixel = record.bits_per_pixel
    values: list[int] = []
    if bits_per_pixel == 4:
        for byte in payload[:(pixel_count + 1) // 2]:
            values.append(byte & 0x0F)
            values.append(byte >> 4)
        values = values[:pixel_count]
    elif bits_per_pixel == 8:
        values = list(payload[:pixel_count])
    else:
        step = bits_per_pixel // 8
        for index in range(pixel_count):
            values.append(int.from_bytes(payload[index * step:(index + 1) * step], "little"))
    widths = record.channel_widths
    shifts = record.channel_shifts
    channels: list[list[int]] = []
    for byte_index in (3, 2, 1, 0):
        if widths[byte_index] == 0:
            channels.append([0] * pixel_count)
            continue
        mask = (1 << widths[byte_index]) - 1
        shift = shifts[byte_index]
        channels.append([(value >> shift) & mask for value in values])
    return channels
