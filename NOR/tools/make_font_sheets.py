#!/usr/bin/env python3
"""
Листы векторного шрифта: контуры рисуются НА СВОИХ МЕСТАХ в общей рамке символа.

Важно: контуры нельзя центрировать в ячейке — в файле каждый контур лежит в абсолютных координатах рамки
символа (около 5 x 4.5 em), и контуры одного символа (внешний контур, «дырки», точки, лигатуры) складываются в
символ только на своих местах. Подробности — docs/VECTOR_FONT.md.

    python tools/make_font_sheets.py --u17 U17.bin --u18 U18.bin --block 13
    python tools/make_font_sheets.py --logical logical_128M.bin --block 2 --first 0 --count 140

Блоки нумеруются с 1 (как в документации). Результат — PNG-листы в --out (по умолчанию output/font).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

try:
    from PIL import Image, ImageDraw
except ImportError:
    sys.exit("Требуется Pillow: pip install pillow")

from geely_cluster import vector_paths as vp  # noqa: E402
from geely_cluster.nor_merge import merge_files  # noqa: E402

VECTOR_AREA_START = 0x05273C9C   # сразу за последней растровой записью
VECTOR_AREA_LIMIT = 0x0688741D   # за последним блоком контуров
CELL_WIDTH_EM, CELL_HEIGHT_EM = 5.6, 5.4
BACKGROUND = (16, 24, 33)
OUTLINE = (120, 200, 255)
FRAME = (45, 55, 65)
LABEL = (255, 200, 0)


def render_sheet(contours: list, first_index: int, columns: int, scale: float) -> Image.Image:
    """Один лист: каждый контур в своей клетке на своём месте, подпись — номер контура в блоке."""
    cell_w, cell_h = int(CELL_WIDTH_EM * scale) + 4, int(CELL_HEIGHT_EM * scale) + 4
    rows = (len(contours) + columns - 1) // columns
    image = Image.new("RGB", (columns * cell_w, rows * cell_h), BACKGROUND)
    draw = ImageDraw.Draw(image)
    for position, polyline in enumerate(contours):
        origin_x, origin_y = (position % columns) * cell_w + 2, (position // columns) * cell_h + 2
        draw.rectangle([origin_x, origin_y, origin_x + 5.6 * scale, origin_y + 5.2 * scale], outline=FRAME)
        if len(polyline) > 1:
            # y в файле направлена вверх, в картинке — вниз
            points = [(origin_x + (x + 0.2) * scale, origin_y + (4.9 - y) * scale) for x, y in polyline]
            draw.line(points + [points[0]], fill=OUTLINE, width=1)
        draw.text((origin_x + 2, origin_y + 2), str(first_index + position), fill=LABEL)
    return image


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--logical", type=Path, help="склеенный образ 128 МБ")
    source.add_argument("--u17", type=Path, help="дамп U17 (вместе с --u18)")
    parser.add_argument("--u18", type=Path)
    parser.add_argument("--block", type=int, required=True, help="номер блока контуров, 1..26")
    parser.add_argument("--first", type=int, default=0, help="номер первого контура")
    parser.add_argument("--count", type=int, default=0, help="сколько контуров (0 — до конца блока)")
    parser.add_argument("--columns", type=int, default=14)
    parser.add_argument("--per-sheet", type=int, default=140)
    parser.add_argument("--scale", type=float, default=22.0, help="пикселей на 1 em")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "output" / "font")
    arguments = parser.parse_args()

    if arguments.logical:
        memory = arguments.logical.read_bytes()
    else:
        if not arguments.u18:
            parser.error("--u17 требует --u18")
        memory = merge_files(arguments.u17, arguments.u18)

    blocks = vp.walk_blocks(memory, VECTOR_AREA_START, VECTOR_AREA_LIMIT)
    if not 1 <= arguments.block <= len(blocks):
        sys.exit(f"Блоков найдено {len(blocks)}, запрошен {arguments.block}")
    polylines = [vp.contour_polyline(c) for c in vp.split_contours(blocks[arguments.block - 1])]
    end = len(polylines) if arguments.count == 0 else min(len(polylines), arguments.first + arguments.count)
    selected = polylines[arguments.first:end]

    arguments.out.mkdir(parents=True, exist_ok=True)
    for sheet_number, start in enumerate(range(0, len(selected), arguments.per_sheet), 1):
        chunk = selected[start:start + arguments.per_sheet]
        sheet = render_sheet(chunk, arguments.first + start, arguments.columns, arguments.scale)
        path = arguments.out / f"block{arguments.block:02d}_sheet{sheet_number:02d}.png"
        sheet.save(path, optimize=True)
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
