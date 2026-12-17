#!/usr/bin/env python3
"""
Рисует палитровые записи (compression = 3) выбранной прошивки в PNG и склеивает кадры в GIF.

Запуск (из корня репозитория):
  python tools/render_palette_records.py --offsets-csv international_dumps/diff/redrawn_palette.csv \
      --offset-column offset_international --out international_dumps/diff/eyes/4_palette_international

Берёт склеенный образ из международных дампов international_dumps/U17|U18/01.bin.
Зависимости: numpy, Pillow.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from PIL import Image  # noqa: E402
from build_catalog import find_candidate_offsets  # noqa: E402
from geely_cluster.catalog import find_chains  # noqa: E402
from geely_cluster.nor_merge import merge_files  # noqa: E402
from geely_cluster.palette_decoder import to_pillow_image  # noqa: E402


def save_gif(frames, path: Path, duration_ms: int) -> None:
    rgb_frames = [frame.convert("RGB") for frame in frames]
    sample = rgb_frames[:: max(1, len(rgb_frames) // 12)][:12]
    sheet = Image.new("RGB", (sample[0].width, sample[0].height * len(sample)))
    for index, frame in enumerate(sample):
        sheet.paste(frame, (0, index * frame.height))
    shared = sheet.quantize(colors=255)
    quantized = [frame.quantize(palette=shared, dither=0) for frame in rgb_frames]
    quantized[0].save(path, save_all=True, append_images=quantized[1:], duration=duration_ms,
                      loop=0, optimize=True, disposal=1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dump-dir", default=str(ROOT / "international_dumps"))
    parser.add_argument("--offsets-csv", action="append", required=True,
                        help="CSV со смещениями; можно несколько раз")
    parser.add_argument("--offset-column", action="append", required=True,
                        help="имя столбца смещений для соответствующего CSV")
    parser.add_argument("--out", required=True)
    parser.add_argument("--duration-ms", type=int, default=60)
    parser.add_argument("--gif-name", action="append", default=[],
                        help="имя GIF для каждого CSV (кадры одного размера по порядку смещений)")
    arguments = parser.parse_args()

    memory = merge_files(os.path.join(arguments.dump_dir, "U17", "01.bin"),
                         os.path.join(arguments.dump_dir, "U18", "01.bin"))
    records = {record.offset: record
               for chain in find_chains(memory, (int(o) for o in find_candidate_offsets(memory)))
               for record in chain if record.compression == 3}
    output_directory = Path(arguments.out)
    output_directory.mkdir(parents=True, exist_ok=True)

    for csv_index, (csv_path, column) in enumerate(zip(arguments.offsets_csv, arguments.offset_column)):
        with open(csv_path, newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        if "compression" in rows[0]:
            rows = [row for row in rows if row["compression"] == "3"]
        offsets = sorted(int(row[column], 16) for row in rows)
        frames = []
        for offset in offsets:
            image = to_pillow_image(memory, records[offset])
            image.save(output_directory / f"0x{offset:08X}_{image.width}x{image.height}.png", optimize=True)
            # крупный фон (не кадр анимации) в GIF не включаем
            if records[offset].size < 100_000:
                frames.append(image)
        if csv_index < len(arguments.gif_name) and frames:
            save_gif(frames, output_directory / arguments.gif_name[csv_index], arguments.duration_ms)
        print(f"{csv_path}: {len(offsets)} PNG, {len(frames)} кадров в GIF")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
