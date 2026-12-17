#!/usr/bin/env python3
"""
Векторные контуры (outline) — область графики приборки после растровых записей.

Что это
-------
В логической памяти (см. ``nor_merge.py``) сразу за последней растровой записью
(~0x05273C9C) лежит ~26 подряд идущих блоков **векторных контуров**: это уже не
картинки, а геометрия — самая вероятная форма хранения ГЛИФОВ шрифта (в т.ч. для
перевода: замена контуров глифов = замена шрифта).

Структура блока (проверена на всех блоках, формат команд — как в OpenVG):

    [поток команд: 1 байт на команду][массив float32 LE: координаты x, y, x, y ...]

    код   команда        float32-значений
    0x00  CLOSE_PATH     0
    0x02  MOVE_TO        2   (x, y)           — начало нового контура
    0x04  LINE_TO        2   (x, y)
    0x0A  QUAD_TO        4   (cx, cy, x, y)   — квадратичная кривая (как в TrueType)

Число float32 строго определяется командами:
    n_float = 2 * (MOVE + LINE) + 4 * QUAD
Следующий блок начинается сразу после последнего float предыдущего.
Блок оканчивается и начинается потоком команд, поэтому границу «команды | float»
надо находить: поток команд состоит только из байтов {0, 2, 4, 10}, а float'ы (слабые
по числу) обычно сразу «ломают» это множество; на практике надёжнее всего
проверять согласованность: длина потока команд кратна 4 (выравнивание float'ов),
а число float'ов совпадает с суммой по командам.

Нет зависимостей (struct).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

CLOSE_PATH = 0x00
MOVE_TO = 0x02
LINE_TO = 0x04
QUAD_TO = 0x0A

COMMAND_FLOAT_COUNT = {CLOSE_PATH: 0, MOVE_TO: 2, LINE_TO: 2, QUAD_TO: 4}
VALID_COMMANDS = frozenset(COMMAND_FLOAT_COUNT)
# Разумные границы координат (единицы — «em», значения порядка 0..4); отсекают мусор.
MAX_ABS_COORDINATE = 64.0


@dataclass
class VectorBlock:
    """Один блок контуров."""

    start: int                  # смещение начала потока команд
    coordinates_offset: int     # смещение первого float32
    end: int                    # смещение сразу за последним float32
    commands: bytes
    coordinates: tuple[float, ...]
    contours: list[list[tuple[int, tuple[float, ...]]]] = field(default_factory=list)

    @property
    def command_bytes(self) -> int:
        return len(self.commands)


def count_floats(commands: bytes) -> int:
    return sum(COMMAND_FLOAT_COUNT[code] for code in commands)


def _coordinates_are_plausible(values: tuple[float, ...]) -> bool:
    for value in values:
        # NaN/inf не проходят сравнение; нормальные float'ы формы укладываются в диапазон.
        if not (-MAX_ABS_COORDINATE <= value <= MAX_ABS_COORDINATE):
            return False
    return True


def parse_block(memory: bytes, start: int, memory_limit: int | None = None) -> VectorBlock | None:
    """Разбирает блок контуров, начинающийся по смещению ``start``.

    Возвращает ``None``, если по ``start`` нет согласованного блока.
    """
    limit = memory_limit or len(memory)
    # Жадно берём байты из множества допустимых команд.
    cursor = start
    while cursor < limit and memory[cursor] in VALID_COMMANDS:
        cursor += 1
    greedy_length = cursor - start
    if greedy_length == 0 or memory[start] != MOVE_TO:
        return None

    # Граница «команды | float» неоднозначна: нулевые байты float'а (например, 0.0) выглядят
    # как команда CLOSE_PATH, а первый байт float'а может случайно совпасть с кодом команды.
    # Поэтому перебираем длины потока команд (кратные 4 — float'ы выровнены) от большей к
    # меньшей и берём первую, при которой выполняются ВСЕ условия согласованности:
    #   * поток заканчивается CLOSE_PATH (контур закрыт);
    #   * число float'ов, посчитанное по командам, укладывается в память;
    #   * сразу за последним float начинается следующий блок (MOVE_TO) или 0xFF-заполнение
    #     или конец памяти;
    #   * все координаты правдоподобны.
    longest_aligned = greedy_length & ~3
    for length in range(longest_aligned, 0, -4):
        commands = memory[start:start + length]
        if commands[-1] != CLOSE_PATH:
            continue
        float_count = count_floats(commands)
        coordinates_offset = start + length
        end = coordinates_offset + 4 * float_count
        if end > limit or float_count == 0:
            continue
        if not _block_is_followed_by_valid_data(memory, end, limit):
            continue
        coordinates = struct.unpack_from(f"<{float_count}f", memory, coordinates_offset)
        if not _coordinates_are_plausible(coordinates):
            continue
        return VectorBlock(start, coordinates_offset, end, commands, coordinates)
    return None


def _block_is_followed_by_valid_data(memory: bytes, end: int, limit: int) -> bool:
    """После блока: конец памяти, 0xFF-заполнение или начало следующего блока (MOVE_TO)."""
    if end >= limit or end >= len(memory):
        return True
    if memory[end] == MOVE_TO:
        return True
    return memory[end:end + 4] == b"\xff\xff\xff\xff"


def split_contours(block: VectorBlock) -> list[list[tuple[int, tuple[float, ...]]]]:
    """Разбивает блок на контуры: каждый контур — список (команда, координаты)."""
    contours: list[list[tuple[int, tuple[float, ...]]]] = []
    current: list[tuple[int, tuple[float, ...]]] = []
    float_cursor = 0
    for code in block.commands:
        count = COMMAND_FLOAT_COUNT[code]
        values = block.coordinates[float_cursor:float_cursor + count]
        float_cursor += count
        if code == CLOSE_PATH and not current:
            # Лишние нули в конце потока команд — это выравнивание до 4 байт, а не контур.
            continue
        if code == MOVE_TO and current:
            contours.append(current)
            current = []
        current.append((code, values))
        if code == CLOSE_PATH:
            contours.append(current)
            current = []
    if current:
        contours.append(current)
    block.contours = contours
    return contours


def walk_blocks(memory: bytes, start: int, limit: int | None = None) -> list[VectorBlock]:
    """Идёт по подряд лежащим блокам, пока они согласованы. Возвращает список блоков."""
    blocks: list[VectorBlock] = []
    cursor = start
    while True:
        block = parse_block(memory, cursor, limit)
        if block is None:
            break
        blocks.append(block)
        cursor = block.end
    return blocks


def quad_to_points(start_point: tuple[float, float], control: tuple[float, float],
                   end_point: tuple[float, float], steps: int = 8) -> list[tuple[float, float]]:
    """Дискретизирует квадратичную кривую Безье в ломаную (для растрового превью)."""
    points = []
    for step in range(1, steps + 1):
        t = step / steps
        inverse = 1.0 - t
        x = inverse * inverse * start_point[0] + 2 * inverse * t * control[0] + t * t * end_point[0]
        y = inverse * inverse * start_point[1] + 2 * inverse * t * control[1] + t * t * end_point[1]
        points.append((x, y))
    return points


def contour_polyline(contour: list[tuple[int, tuple[float, ...]]]) -> list[tuple[float, float]]:
    """Преобразует контур (MOVE/LINE/QUAD/CLOSE) в ломаную линию точек."""
    polyline: list[tuple[float, float]] = []
    current: tuple[float, float] | None = None
    for code, values in contour:
        if code == MOVE_TO:
            current = (values[0], values[1])
            polyline.append(current)
        elif code == LINE_TO and current is not None:
            current = (values[0], values[1])
            polyline.append(current)
        elif code == QUAD_TO and current is not None:
            end_point = (values[2], values[3])
            polyline.extend(quad_to_points(current, (values[0], values[1]), end_point))
            current = end_point
        elif code == CLOSE_PATH and polyline:
            polyline.append(polyline[0])
    return polyline
