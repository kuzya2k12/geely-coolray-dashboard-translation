#!/usr/bin/env python3
"""
Кодер RLA (Run Length Adaptive, lossless, ``compression = 4``) — обратная операция к ``rla_decoder.decode_rla``.

Нужен для замены ресурсов: перерисованную картинку надо упаковать обратно в тот же формат записи.

Формат пакета (подробно — в ``rla_decoder.py``): до 32 пикселей, пакет не пересекает строку.

    offset-пакет: [0][n-1:5][cbpc[c]:W[c]...][base[c]:bpc[c]...] + n * (v[c]: cbpc[c])      p = base + v
    delta-пакет : [1][n-1:5][cbpc[c]:W[c]...][start[c]:bpc[c]...][neg[c]:cbpc[c]...]
                  + (n-1) * (v[c]: cbpc[c])                                              p_i = p_(i-1) + v - neg

Для каждой строки кодер находит разбиение на пакеты с МИНИМАЛЬНЫМ числом бит (динамическое программирование
по границам пакета; для каждой длины 1..32 выбирается лучший из двух типов пакета). Поток дополняется нулями
до целого 32-битного слова, как в оригинальных записях.

ВНИМАНИЕ: кодер разобран на высоком уровне и проверен только как обратная операция к нашему декодеру на
записях из дампа. Если планируется РЕАЛЬНОЕ использование (заливка в приборку) — обязательно перепроверьте:
размеры записей и границы цепочек, контрольные суммы образа и принятие результата прошивкой.

Скорость: чистый Python + numpy, порядка секунд на мегапиксель — для замены отдельных иконок и картинок
этого достаточно, для всего каталога — нет (и не нужно).
"""
from __future__ import annotations

import numpy as np

from geely_cluster.rla_decoder import COUNT_FIELD_BITS, MAX_PIXELS_PER_PACKAGE

DESCRIPTOR_FORMAT = "<IHHHBBII"


def _bits_needed(value: int) -> int:
    return int(value).bit_length()


class _BitWriter:
    """lsb-first запись полей в поток 32-битных слов little-endian."""

    def __init__(self) -> None:
        self.accumulator = 0
        self.bit_count = 0

    def write(self, value: int, width: int) -> None:
        if width == 0:
            return
        self.accumulator |= (value & ((1 << width) - 1)) << self.bit_count
        self.bit_count += width

    def to_bytes(self) -> bytes:
        padded_bits = (self.bit_count + 31) // 32 * 32
        return self.accumulator.to_bytes(padded_bits // 8, "little") if padded_bits else b""


def _package_costs(row: np.ndarray, bits_per_channel: tuple[int, ...], present: list[int]):
    """Стоимость лучшего пакета для каждой пары (длина n, начало).

    Обе разновидности пакета весят одинаково: заголовок + начальные значения + n * сумма(cbpc) (у delta-пакета
    n-1 значений и ещё поле neg шириной cbpc на канал). Различается только cbpc: для offset-пакета это ширина
    разброса значений, для delta-пакета — ширина разброса дельт. Возвращает (costs[n][start], kinds[n][start],
    deltas) — kinds: 0 offset, 1 delta.
    """
    width = row.shape[0]
    bpc = [bits_per_channel[c] for c in present]
    masks = np.array([(1 << b) - 1 for b in bpc])
    header_bits = 1 + COUNT_FIELD_BITS + sum(b.bit_length() for b in bpc) + sum(bpc)
    bit_length_table = np.array([v.bit_length() for v in range(max(masks) + 1)], dtype=np.int64)

    # знаковые дельты по модулю 2**bpc, приведённые к [-2**(b-1), 2**(b-1))
    deltas = np.zeros_like(row)
    deltas[1:] = (row[1:] - row[:-1]) & masks
    deltas = np.where(deltas > masks // 2, deltas - (masks + 1), deltas)

    unreachable = np.iinfo(np.int64).max // 4
    costs = np.full((MAX_PIXELS_PER_PACKAGE + 1, width), unreachable, dtype=np.int64)
    kinds = np.zeros((MAX_PIXELS_PER_PACKAGE + 1, width), dtype=np.int8)
    value_min, value_max = row.copy(), row.copy()
    delta_min = delta_max = None
    for n in range(1, min(MAX_PIXELS_PER_PACKAGE, width) + 1):
        count = width - n + 1
        if n > 1:
            value_min = np.minimum(value_min[:count], row[n - 1:])
            value_max = np.maximum(value_max[:count], row[n - 1:])
            new_deltas = deltas[n - 1:n - 1 + count]
            if n == 2:
                delta_min, delta_max = new_deltas.copy(), new_deltas.copy()
            else:
                delta_min = np.minimum(delta_min[:count], new_deltas)
                delta_max = np.maximum(delta_max[:count], new_deltas)
        offset_cbpc = bit_length_table[value_max - value_min].sum(axis=1)
        offset_cost = header_bits + n * offset_cbpc
        if n >= 2:
            negative = np.maximum(0, -delta_min)
            span = np.maximum(delta_max + negative, negative)
            delta_cbpc = bit_length_table[span].sum(axis=1)
            delta_cost = header_bits + n * delta_cbpc
            use_delta = delta_cost < offset_cost
            costs[n, :count] = np.where(use_delta, delta_cost, offset_cost)
            kinds[n, :count] = use_delta
        else:
            costs[n, :count] = offset_cost
    return costs, kinds, deltas


def encode_rla(channels: list[list[int]], width: int, height: int, bits_per_channel: tuple[int, ...]) -> bytes:
    """Кодирует каналы (как возвращает ``decode_rla``) в поток RLA. ``decode_rla(encode_rla(x)) == x``."""
    present = [index for index, bits in enumerate(bits_per_channel) if bits > 0]
    writer = _BitWriter()
    arrays = [np.asarray(channels[c], dtype=np.int64).reshape(height, width) for c in present]
    bpc = [bits_per_channel[c] for c in present]
    masks = [(1 << b) - 1 for b in bpc]

    for y in range(height):
        row = np.stack([a[y] for a in arrays], axis=1)  # (width, channels)
        costs, kinds, deltas = _package_costs(row, bits_per_channel, present)
        best = [0] + [None] * width
        choice = [0] * (width + 1)
        for end in range(1, width + 1):
            best_cost, best_n = None, 0
            for n in range(1, min(MAX_PIXELS_PER_PACKAGE, end) + 1):
                start = end - n
                total = best[start] + int(costs[n, start])
                if best_cost is None or total < best_cost:
                    best_cost, best_n = total, n
            best[end], choice[end] = best_cost, best_n
        # восстановление пакетов с конца
        pieces, end = [], width
        while end > 0:
            pieces.append((end - choice[end], choice[end]))
            end -= choice[end]
        for start, n in reversed(pieces):
            block = row[start:start + n]
            channel_count = len(present)
            use_delta = bool(kinds[n, start])
            field_widths = [b.bit_length() for b in bpc]
            if use_delta:
                block_deltas = deltas[start + 1:start + n]
                negative = [max(0, -int(block_deltas[:, k].min())) for k in range(channel_count)]
                cbpc = [_bits_needed(int(block_deltas[:, k].max()) + negative[k]) for k in range(channel_count)]
                cbpc = [max(cbpc[k], _bits_needed(negative[k])) for k in range(channel_count)]
            else:
                base = [int(block[:, k].min()) for k in range(channel_count)]
                cbpc = [_bits_needed(int(block[:, k].max()) - base[k]) for k in range(channel_count)]
            writer.write(1 if use_delta else 0, 1)
            writer.write(n - 1, COUNT_FIELD_BITS)
            for k in range(channel_count):
                writer.write(cbpc[k], field_widths[k])
            if use_delta:
                for k in range(channel_count):
                    writer.write(int(block[0, k]), bpc[k])
                for k in range(channel_count):
                    writer.write(negative[k], cbpc[k])
                for i in range(n - 1):
                    for k in range(channel_count):
                        writer.write((int(block_deltas[i, k]) + negative[k]) & ((1 << cbpc[k]) - 1), cbpc[k])
            else:
                for k in range(channel_count):
                    writer.write(base[k], bpc[k])
                for i in range(n):
                    for k in range(channel_count):
                        writer.write(int(block[i, k]) - base[k], cbpc[k])
    return writer.to_bytes()


def build_record(width: int, height: int, bits_per_pixel: int, color_bits: int, color_shift: int,
                 payload: bytes) -> bytes:
    """Собирает запись целиком: 20-байтный дескриптор (compression = 4) + поток RLA.

    ``size`` в дескрипторе — размер записи вместе с ним самим; следующая запись цепочки начинается сразу за ней.
    """
    import struct

    from geely_cluster.catalog import COMPRESSION_RLA
    size = struct.calcsize(DESCRIPTOR_FORMAT) + len(payload)
    return struct.pack(DESCRIPTOR_FORMAT, size, width, height, 0, bits_per_pixel, COMPRESSION_RLA,
                       color_bits, color_shift) + payload
