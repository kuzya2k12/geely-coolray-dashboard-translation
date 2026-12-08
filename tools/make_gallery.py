#!/usr/bin/env python3
"""
Обзорные контактные листы по ВСЕМ декодированным ресурсам, которые не вошли в GIF.

Берёт результат ``tools/build_catalog.py`` (``catalog.json`` + ``images/chainN/*.png``) и собирает листы-миниатюры
с подписью «последние 6 цифр адреса записи + размер». Цель — понять, ЧТО вообще лежит в NOR,
а не воспроизвести каждый ресурс (полные PNG в репозиторий не кладём).

Не попадают в листы: серии кадров анимаций (>= 8 подряд одинаковой формы) и наборы значков
(квадраты <= 128 px) — они показаны отдельно (`results/animations`, `results/icons`).

Запуск:
  python tools/build_catalog.py --out output/catalog
  python tools/make_gallery.py --catalog output/catalog          # -> results/gallery/
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover
    sys.exit("Требуется Pillow: pip install pillow")

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKGROUND = (28, 36, 48)
TILE_GAP = 4
LABEL_HEIGHT = 12
MIN_ANIMATION_FRAMES = 8
ICON_SET_MAX_SIDE = 128

# Диапазоны адресов анимаций с кадрами разного размера (см. FREE_SIZE_RUNS в make_animations.py) — в листы не входят.
ANIMATION_OFFSET_RANGES = ((0x01CAA164, 0x022C3A6C), (0x022EDE88, 0x0260D068), (0x033D3EEC, 0x03810A00))

# (имя, условие по (w, h), ширина миниатюры, колонок, записей на лист)
CLASSES = (
    ("large", lambda w, h: max(w, h) >= 400, 300, 4, 20),
    ("medium", lambda w, h: 128 < max(w, h) < 400, 180, 6, 42),
    ("small", lambda w, h: max(w, h) <= 128, 96, 10, 100),
)


def shape_key(record: dict) -> tuple:
    return (record["width"], record["height"], record["bits_per_pixel"], record["compression"], record["color_bits"])


def collect(catalog: dict) -> list[tuple[int, dict]]:
    """Записи, не входящие в анимации и наборы значков."""
    picked = []
    for chain_index, chain in enumerate(catalog["chains"], start=1):
        records = chain["records"]
        start = 0
        while start < len(records):
            end = start
            while end + 1 < len(records) and shape_key(records[end + 1]) == shape_key(records[start]):
                end += 1
            run = records[start:end + 1]
            first = run[0]
            is_animation = len(run) >= MIN_ANIMATION_FRAMES
            is_icon_set = first["width"] == first["height"] and first["width"] <= ICON_SET_MAX_SIDE and len(run) >= 3
            if not is_animation and not is_icon_set and first["compression"] != 3:
                picked.extend((chain_index, record) for record in run
                              if not any(low <= int(record["offset"], 16) <= high for low, high in ANIMATION_OFFSET_RANGES))
            start = end + 1
    return picked


def load_tile(catalog_dir: Path, chain_index: int, record: dict, tile_width: int) -> Image.Image | None:
    matches = list((catalog_dir / "images" / f"chain{chain_index}").glob(f"{record['offset']}_*.png"))
    if not matches:
        return None
    image = Image.open(matches[0]).convert("RGBA")
    backdrop = Image.new("RGBA", image.size, BACKGROUND + (255,))
    backdrop.alpha_composite(image)
    image = backdrop.convert("RGB")
    scale = min(tile_width / image.width, 3.0 if image.width < tile_width // 3 else 1.0)
    new_size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    resample = Image.NEAREST if scale > 1 else Image.LANCZOS
    return image.resize(new_size, resample)


def render_page(tiles, labels, tile_width: int, columns: int) -> Image.Image:
    cell_width = tile_width + TILE_GAP
    rows = (len(tiles) + columns - 1) // columns
    row_heights = []
    for row in range(rows):
        chunk = tiles[row * columns:(row + 1) * columns]
        row_heights.append(max(tile.height for tile in chunk) + LABEL_HEIGHT + TILE_GAP)
    sheet = Image.new("RGB", (columns * cell_width, sum(row_heights)), (12, 16, 22))
    draw = ImageDraw.Draw(sheet)
    top = 0
    for row in range(rows):
        for column in range(columns):
            index = row * columns + column
            if index >= len(tiles):
                break
            x = column * cell_width
            draw.text((x + 1, top), labels[index], fill=(255, 220, 90))
            sheet.paste(tiles[index], (x, top + LABEL_HEIGHT))
        top += row_heights[row]
    return sheet


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--catalog", type=Path, required=True, help="папка результата build_catalog.py")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "results" / "gallery")
    parser.add_argument("--jpeg-quality", type=int, default=82)
    arguments = parser.parse_args()

    catalog = json.loads((arguments.catalog / "catalog.json").read_text(encoding="utf-8"))
    picked = collect(catalog)
    arguments.out.mkdir(parents=True, exist_ok=True)
    index_lines = []
    for name, predicate, tile_width, columns, per_page in CLASSES:
        group = [(c, r) for c, r in picked if predicate(r["width"], r["height"])]
        for page_number, start in enumerate(range(0, len(group), per_page), start=1):
            page = group[start:start + per_page]
            tiles, labels = [], []
            for chain_index, record in page:
                tile = load_tile(arguments.catalog, chain_index, record, tile_width)
                if tile is None:
                    continue
                tiles.append(tile)
                labels.append(f"{str(record['offset'])[-6:]} {record['width']}x{record['height']}")
            if not tiles:
                continue
            sheet = render_page(tiles, labels, tile_width, columns)
            path = arguments.out / f"gallery_{name}_{page_number:02d}.jpg"
            sheet.save(path, quality=arguments.jpeg_quality, optimize=True)
            first, last = page[0][1]["offset"], page[-1][1]["offset"]
            index_lines.append(f"{path.name}\t{len(tiles)}\t{first}\t{last}\t{path.stat().st_size}")
            print(index_lines[-1])
    (arguments.out / "index.tsv").write_text("файл\tплиток\tпервый\tпоследний\tбайт\n" + "\n".join(index_lines) + "\n",
                                             encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
