#!/usr/bin/env python3
"""
Склейка дампов двух NOR-чипов (U17 + U18) в ЕДИНУЮ логическую память приборки.

КЛЮЧЕВОЕ ОТКРЫТИЕ
------------------------------------------------------
Два чипа S25HL512T подключены к MCU **параллельно, как один 8-битный канал**:
каждый чип отдаёт по 4 бита (quad-SPI) — U17 даёт МЛАДШИЕ тетрады (nibble),
U18 — СТАРШИЕ. Поэтому каждый чип по отдельности — это «половинки байтов», а
настоящие данные получаются только после объединения тетрад.

Именно поэтому всё прежнее исследование «по одному чипу» упиралось в потолок:
сжатые ресурсы (RLA/RLAD) физически разорваны пополам и выглядят как шум.

Схема (для i-го байта каждого из чипов; каждый байт чипа = 2 тетрады потока):

    out[2*i]     = (U18[i] & 0x0F) << 4 | (U17[i] & 0x0F)
    out[2*i + 1] = (U18[i] & 0xF0)      | (U17[i] >> 4)

Размер результата = 2 × размер чипа (2 × 64 МБ = 128 МБ).

Проверка: у логической памяти есть узнаваемый заголовок ``55 AA 55 AA 55 AA 55 AA``
в начале и валидные заголовки изображений начиная с 0x300000.

Нет зависимостей: используется арифметика больших целых (быстро даже на 64 МБ).
"""
from __future__ import annotations

import hashlib
from pathlib import Path

# Контрольный SHA-256 логического образа 128 МБ нашего дампа. Совпадение = склейка бит-в-бит верная.
EXPECTED_LOGICAL_SHA256 = "b99360d1350e348d6f8ea9367b0282b603d041fa74741133102e75289c658123"

LOGICAL_HEADER_MAGIC = bytes.fromhex("55aa55aa55aa55aa")


def merge_nibbles(low_chip: bytes, high_chip: bytes) -> bytes:
    """Склеивает дампы по тетрадам: ``low_chip`` (U17) — младшие, ``high_chip`` (U18) — старшие.

    Возвращает логическую память длиной ``2 * len(low_chip)``.
    """
    if len(low_chip) != len(high_chip):
        raise ValueError(
            f"размеры чипов должны совпадать: {len(low_chip)} != {len(high_chip)}"
        )
    chip_size = len(low_chip)
    # Маски, повторённые на всю длину чипа (0x0F0F0F... и 0xF0F0F0...).
    low_nibble_mask = int.from_bytes(b"\x0f" * chip_size, "little")
    high_nibble_mask = int.from_bytes(b"\xf0" * chip_size, "little")

    low_value = int.from_bytes(low_chip, "little")
    high_value = int.from_bytes(high_chip, "little")

    # Чётные выходные байты: младшая тетрада U17 | (младшая тетрада U18 << 4).
    even_value = (low_value & low_nibble_mask) | ((high_value & low_nibble_mask) << 4)
    # Нечётные выходные байты: старшая тетрада U17 (>> 4) | старшая тетрада U18 на месте.
    odd_value = ((low_value & high_nibble_mask) >> 4) | (high_value & high_nibble_mask)

    merged = bytearray(chip_size * 2)
    merged[0::2] = even_value.to_bytes(chip_size, "little")
    merged[1::2] = odd_value.to_bytes(chip_size, "little")
    return bytes(merged)


def merge_files(u17_path: str | Path, u18_path: str | Path) -> bytes:
    """Читает два файла-дампа и возвращает логическую память (128 МБ)."""
    return merge_nibbles(Path(u17_path).read_bytes(), Path(u18_path).read_bytes())


def split_nibbles(merged: bytes) -> tuple[bytes, bytes]:
    """Обратная операция: логическая память -> (U17, U18). Нужна для проверки round-trip."""
    even = int.from_bytes(merged[0::2], "little")
    odd = int.from_bytes(merged[1::2], "little")
    chip_size = len(merged) // 2
    low_nibble_mask = int.from_bytes(b"\x0f" * chip_size, "little")
    high_nibble_mask = int.from_bytes(b"\xf0" * chip_size, "little")
    low_value = (even & low_nibble_mask) | ((odd & low_nibble_mask) << 4)
    high_value = ((even & high_nibble_mask) >> 4) | (odd & high_nibble_mask)
    return (
        low_value.to_bytes(chip_size, "little"),
        high_value.to_bytes(chip_size, "little"),
    )


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
