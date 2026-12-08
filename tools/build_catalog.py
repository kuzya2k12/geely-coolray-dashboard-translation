#!/usr/bin/env python3
"""
Полный каталог графики приборки из двух дампов NOR: склейка -> цепочки записей -> PNG + векторы.

Что делает (всё — только чтение дампов):
  1. Склеивает U17 + U18 в ЕДИНУЮ логическую память по тетрадам (geely_cluster/nor_merge.py).
  2. Находит ЦЕПОЧКИ записей-поверхностей (geely_cluster/catalog.py) — каталог без таблицы.
  3. Декодирует записи: RLA (compression=4) и несжатые (compression=0) -> PNG.
     Палитровые записи (compression=3) пока НЕ декодируются — только перечисляются.
  4. Разбирает блоки векторных контуров (geely_cluster/vector_paths.py) -> PNG-листы.
  5. Пишет catalog.json: карта памяти, все записи, блоки контуров, контрольные суммы.

Запуск (из корня репозитория):
  python tools/build_catalog.py
  python tools/build_catalog.py --out output/catalog --workers 4
  python tools/build_catalog.py --no-images            # только карта + векторы (быстро)

Зависимости: numpy, Pillow (см. requirements.txt).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

try:
    import numpy as np
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover
    sys.exit("Требуются numpy и Pillow: pip install numpy pillow")

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from geely_cluster.catalog import (  # noqa: E402
    COMPRESSION_NONE,
    COMPRESSION_PALETTE,
    COMPRESSION_RLA,
    ImageRecord,
    decode_raw_channels,
    find_chains,
)
from geely_cluster.nor_merge import (  # noqa: E402
    EXPECTED_LOGICAL_SHA256,
    merge_files,
    sha256_hex,
)
from geely_cluster.rla_decoder import InvalidStream, RlaStatistics, decode_rla  # noqa: E402
from geely_cluster.vector_paths import contour_polyline, split_contours, walk_blocks  # noqa: E402

DEFAULT_U17 = REPO_ROOT / "Coolray_25_Dash_U17.bin"
DEFAULT_U18 = REPO_ROOT / "Coolray_25_Dash_U18.bin"
DEFAULT_OUT = REPO_ROOT / "output" / "catalog"

SCAN_ALIGNMENT = 4  # записи начинаются на границе 4 байт


def find_candidate_offsets(memory: bytes) -> np.ndarray:
    """Быстрый предфильтр (numpy): смещения, где дескриптор surface правдоподобен."""
    array = np.frombuffer(memory, dtype=np.uint8)
    base = np.arange(0, len(array) - 20, SCAN_ALIGNMENT)
    mask = (array[base + 8] == 0) & (array[base + 9] == 0)  # reserved
    mask &= np.isin(array[base + 11], (0, 3, 4))  # compression
    mask &= np.isin(array[base + 10], (4, 8, 16, 24, 32))  # bpp
    return base[mask]


def channels_to_image(record: ImageRecord, channels: list[list[int]]) -> Image.Image:
    """Собирает PIL-изображение из каналов в порядке потока (ARGB / RGB / A)."""
    names = record.stream_channel_names
    widths = [width for width in record.stream_channel_widths if width > 0]
    shape = (record.height, record.width)
    planes: dict[str, np.ndarray] = {}
    active_index = 0
    for stream_index, width in enumerate(record.stream_channel_widths):
        if width == 0:
            continue
        maximum = (1 << width) - 1
        values = np.asarray(channels[stream_index], dtype=np.uint32).reshape(shape)
        planes[names[active_index]] = (values * 255 // maximum).astype(np.uint8)
        active_index += 1
    del widths
    if "R" in planes:
        stack = [planes["R"], planes["G"], planes["B"]]
        if "A" in planes:
            stack.append(planes["A"])
        return Image.fromarray(np.dstack(stack))
    only = next(iter(planes.values()))
    return Image.fromarray(only, mode="L")


def decode_job(job: tuple) -> dict:
    """Рабочая функция процесса: декодирует одну запись и пишет PNG. Возвращает отчёт."""
    record_fields, payload_offset_in_blob, blob, png_path = job
    record = ImageRecord(*record_fields)
    # Дополняем «память» нулями слева, чтобы смещения записи оставались настоящими.
    memory_window = blob
    outcome = {"offset": record.offset, "status": "ok", "png": str(png_path)}
    try:
        if record.compression == COMPRESSION_RLA:
            payload = memory_window[:record.size - 20]
            statistics = RlaStatistics()
            channels = decode_rla(payload, record.width, record.height, record.stream_channel_widths, statistics)
            outcome["leftover_bits"] = len(payload) * 8 - statistics.end_bit_position
            outcome["packages"] = [statistics.offset_packages, statistics.delta_packages]
        elif record.compression == COMPRESSION_NONE:
            fake_memory = bytes(20) + memory_window
            shifted = ImageRecord(0, record.size, record.width, record.height, record.bits_per_pixel,
                                  record.compression, record.color_bits, record.color_shift)
            channels = decode_raw_channels(fake_memory, shifted)
        else:
            outcome["status"] = "skipped_palette"
            return outcome
        image = channels_to_image(record, channels)
        Path(png_path).parent.mkdir(parents=True, exist_ok=True)
        image.save(png_path)
    except (InvalidStream, EOFError, ValueError) as error:
        outcome["status"] = f"error: {error}"
    return outcome


def render_vector_atlas(blocks, out_dir: Path, cell: int = 56, columns: int = 24, rows: int = 14) -> list[str]:
    """Листы контуров: каждый контур — в своей клетке, масштабируется по своему bbox."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    per_sheet = columns * rows
    for block_index, block in enumerate(blocks, start=1):
        contours = block.contours or split_contours(block)
        for sheet_index in range((len(contours) + per_sheet - 1) // per_sheet):
            sheet = Image.new("RGB", (cell * columns, cell * rows), (16, 24, 33))
            draw = ImageDraw.Draw(sheet)
            chunk = contours[sheet_index * per_sheet:(sheet_index + 1) * per_sheet]
            for slot, contour in enumerate(chunk):
                polyline = contour_polyline(contour)
                if len(polyline) < 2:
                    continue
                xs = [p[0] for p in polyline]
                ys = [p[1] for p in polyline]
                span = max(max(xs) - min(xs), max(ys) - min(ys)) or 1.0
                scale = (cell - 8) / span
                origin_x = (slot % columns) * cell + 4
                origin_y = (slot // columns) * cell + 4
                draw.line([(origin_x + (x - min(xs)) * scale, origin_y + (y - min(ys)) * scale)
                           for x, y in polyline], fill=(190, 220, 255), width=1)
            name = out_dir / f"block-{block_index:02d}-sheet-{sheet_index + 1:02d}.png"
            sheet.save(name)
            written.append(name.name)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--u17", type=Path, default=DEFAULT_U17)
    parser.add_argument("--u18", type=Path, default=DEFAULT_U18)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument("--no-images", action="store_true", help="не декодировать растры (только карта и векторы)")
    parser.add_argument("--save-logical", action="store_true", help="сохранить склеенные 128 МБ в out/logical_128M.bin")
    arguments = parser.parse_args()

    started = time.time()
    print("[1/5] Склейка U17 + U18 по тетрадам ...")
    memory = merge_files(arguments.u17, arguments.u18)
    logical_sha = sha256_hex(memory)
    print(f"      {len(memory)} байт, sha256={logical_sha}")
    print(f"      совпадает с контрольным хешем: {logical_sha == EXPECTED_LOGICAL_SHA256}")
    arguments.out.mkdir(parents=True, exist_ok=True)
    if arguments.save_logical:
        (arguments.out / "logical_128M.bin").write_bytes(memory)

    print("[2/5] Поиск цепочек записей ...")
    chains = find_chains(memory, (int(offset) for offset in find_candidate_offsets(memory)))
    for index, chain in enumerate(chains, start=1):
        print(f"      цепочка {index}: 0x{chain[0].offset:08X}..0x{chain[-1].end_offset:08X}, записей: {len(chain)}")

    print("[3/5] Блоки векторных контуров ...")
    vector_start = chains[-1][-1].end_offset if chains else 0
    blocks = walk_blocks(memory, vector_start)
    for block in blocks:
        split_contours(block)
    print(f"      блоков: {len(blocks)}, контуров: {sum(len(b.contours) for b in blocks)}")
    atlas = render_vector_atlas(blocks, arguments.out / "vector_atlas")
    print(f"      листов атласа: {len(atlas)}")

    outcomes: list[dict] = []
    if not arguments.no_images:
        print(f"[4/5] Декодирование растров ({arguments.workers} процессов) ...")
        jobs = []
        for chain_index, chain in enumerate(chains, start=1):
            for record in chain:
                png = (arguments.out / "images" / f"chain{chain_index}" /
                       f"0x{record.offset:08X}_{record.width}x{record.height}_{record.bits_per_pixel}bpp_c{record.compression}.png")
                fields = (record.offset, record.size, record.width, record.height, record.bits_per_pixel,
                          record.compression, record.color_bits, record.color_shift)
                jobs.append((fields, 0, memory[record.payload_offset:record.end_offset], png))
        with ProcessPoolExecutor(max_workers=arguments.workers) as pool:
            outcomes = list(pool.map(decode_job, jobs, chunksize=8))
    else:
        print("[4/5] Пропущено (--no-images)")

    print("[5/5] Запись catalog.json ...")
    outcome_by_offset = {item["offset"]: item for item in outcomes}
    catalog = {
        "logical_sha256": logical_sha,
        "logical_bytes": len(memory),
        "chains": [
            {
                "start": f"0x{chain[0].offset:08X}",
                "end": f"0x{chain[-1].end_offset:08X}",
                "records": [
                    {
                        "offset": f"0x{record.offset:08X}",
                        "size": record.size,
                        "width": record.width,
                        "height": record.height,
                        "bits_per_pixel": record.bits_per_pixel,
                        "compression": record.compression,
                        "color_bits": f"0x{record.color_bits:08X}",
                        "color_shift": f"0x{record.color_shift:08X}",
                        "status": outcome_by_offset.get(record.offset, {}).get("status", "not_decoded"),
                        "payload_sha256": hashlib.sha256(memory[record.payload_offset:record.end_offset]).hexdigest(),
                    }
                    for record in chain
                ],
            }
            for chain in chains
        ],
        "vector_blocks": [
            {
                "start": f"0x{block.start:08X}",
                "coordinates": f"0x{block.coordinates_offset:08X}",
                "end": f"0x{block.end:08X}",
                "command_bytes": block.command_bytes,
                "float32_coordinates": len(block.coordinates),
                "contours": len(block.contours),
            }
            for block in blocks
        ],
    }
    (arguments.out / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=1), encoding="utf-8")

    statuses: dict[str, int] = {}
    for item in outcomes:
        key = item["status"].split(":")[0]
        statuses[key] = statuses.get(key, 0) + 1
    print("Итог декодирования:", statuses or "—")
    print(f"Готово за {time.time() - started:.0f} с -> {arguments.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
