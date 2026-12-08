#!/usr/bin/env python3
"""
Обобщённый (многоканальный) декодер RLA — Run Length Adaptive, lossless
(``CYGFX_SM_COMP_RLA``, поле compression = 4 в дескрипторе surface).

Одноканальный вариант (A8) был восстановлен раньше (см. rlad_decoder.py). Здесь формат обобщён на произвольный набор
каналов (R, G, B, A с разной разрядностью, в т.ч. 7 бит), что нужно для цветных
картинок приборки, найденных в логической памяти (см. ``nor_merge.py``).

Битовый поток: 32-битные слова little-endian, биты внутри слова lsb -> msb
(то же самое, что побайтное чтение lsb-first). Пакет содержит до 32 пикселей и НЕ
пересекает границу строки: каждая строка изображения начинается с нового пакета.

Для набора каналов с разрядностями ``bpc[c]`` (c = 0..3):
    ширина поля cbpc канала  W[c] = bpc[c].bit_length()      (4 для 8 бит, 3 для 4..7 бит)

offset-пакет (delta = 0):
    [delta:1][n-1:5][cbpc[c]:W[c] для каждого канала][base[c]:bpc[c] для каждого канала]
    затем n пикселей; в каждом пикселе по каналам:  значение = base[c] + v, v занимает cbpc[c] бит

delta-пакет (delta = 1):
    [delta:1][n-1:5][cbpc[c]:W[c]...][start[c]:bpc[c]...][neg[c]:cbpc[c]...]
    затем (n-1) пикселей с полями v по cbpc[c] бит:
    p_0 = start,  p_i = p_(i-1) + v_i - neg      (по модулю 2**bpc[c])

Канал с bpc = 0 в потоке не присутствует.
"""
from __future__ import annotations

from dataclasses import dataclass

COUNT_FIELD_BITS: int = 5
MAX_PIXELS_PER_PACKAGE: int = 32


class InvalidStream(ValueError):
    """Поток не соответствует структуре RLA (пакет пересёк строку, cbpc > bpc и т.п.)."""


class FastBitReader:
    """lsb-first чтение произвольных полей (до 64 бит) из байтового потока."""

    def __init__(self, data: bytes, bit_position: int = 0) -> None:
        self.data = data
        self.total_bits = len(data) * 8
        self.bit_position = bit_position

    def read(self, bit_count: int) -> int:
        if bit_count == 0:
            return 0
        end_position = self.bit_position + bit_count
        if end_position > self.total_bits:
            raise EOFError("конец потока")
        byte_index = self.bit_position >> 3
        bit_shift = self.bit_position & 7
        byte_count = (bit_shift + bit_count + 7) >> 3
        chunk = int.from_bytes(self.data[byte_index:byte_index + byte_count], "little")
        self.bit_position = end_position
        return (chunk >> bit_shift) & ((1 << bit_count) - 1)


@dataclass
class RlaStatistics:
    """Сводка по разобранному потоку — для отчётов и самопроверки."""

    offset_packages: int = 0
    delta_packages: int = 0
    end_bit_position: int = 0


def decode_rla(
    data: bytes,
    width: int,
    height: int,
    bits_per_channel: tuple[int, ...],
    statistics: RlaStatistics | None = None,
) -> list[list[int]]:
    """Декодирует ``width x height`` пикселей.

    ``bits_per_channel`` — разрядности каналов в порядке следования в потоке.
    Возвращает плоский список «каналов»: ``channels[c][y * width + x]``.
    Бросает ``InvalidStream`` при нарушении структуры, ``EOFError`` при обрыве.
    """
    present_channels = [index for index, bits in enumerate(bits_per_channel) if bits > 0]
    field_widths = {index: bits_per_channel[index].bit_length() for index in present_channels}
    channel_masks = {index: (1 << bits_per_channel[index]) - 1 for index in present_channels}

    reader = FastBitReader(data)
    channels: list[list[int]] = [[0] * (width * height) for _ in bits_per_channel]
    local_statistics = statistics or RlaStatistics()

    for row in range(height):
        column = 0
        row_base = row * width
        while column < width:
            is_delta = reader.read(1)
            pixel_count = reader.read(COUNT_FIELD_BITS) + 1
            if column + pixel_count > width:
                raise InvalidStream(f"пакет пересёк строку {row} (бит {reader.bit_position})")

            compressed_bits = {}
            for index in present_channels:
                value = reader.read(field_widths[index])
                if value > bits_per_channel[index]:
                    raise InvalidStream(f"cbpc={value} > bpc={bits_per_channel[index]}")
                compressed_bits[index] = value
            first_values = {index: reader.read(bits_per_channel[index]) for index in present_channels}

            if is_delta:
                local_statistics.delta_packages += 1
                negative_offsets = {index: reader.read(compressed_bits[index]) for index in present_channels}
                for index in present_channels:
                    channels[index][row_base + column] = first_values[index]
                for pixel in range(1, pixel_count):
                    for index in present_channels:
                        delta = reader.read(compressed_bits[index])
                        previous = channels[index][row_base + column + pixel - 1]
                        channels[index][row_base + column + pixel] = (
                            previous + delta - negative_offsets[index]
                        ) & channel_masks[index]
            else:
                local_statistics.offset_packages += 1
                for pixel in range(pixel_count):
                    for index in present_channels:
                        offset = reader.read(compressed_bits[index])
                        channels[index][row_base + column + pixel] = (
                            first_values[index] + offset
                        ) & channel_masks[index]
            column += pixel_count

    local_statistics.end_bit_position = reader.bit_position
    return channels
