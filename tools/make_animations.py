#!/usr/bin/env python3
"""
Анимации приборки: находит в каталоге серии кадров и склеивает их в GIF.

Признак анимации: несколько ПОДРЯД идущих записей каталога с одинаковым размером,
глубиной и раскладкой каналов (например, 63 кадра 248x230 или 75 кадров 820x480).
Кадры лежат в памяти в порядке воспроизведения; реальная частота кадров в дампе не
хранится, поэтому длительность кадра задаётся параметром (по умолчанию 60 мс).

Прозрачность: ресурсы с альфой (иконки, подсветки) кладутся на тёмный фон приборки,
чтобы белые маски были видны на светлой странице GitHub.

Запуск (из корня репозитория, дампы лежат рядом):
  python tools/make_animations.py                       # -> results/animations/
  python tools/make_animations.py --min-frames 20 --duration-ms 40
  python tools/make_animations.py --out output/anim --max-width 360

Зависимости: numpy, Pillow.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

try:
    import numpy as np
    from PIL import Image
except ImportError:  # pragma: no cover
    sys.exit("Требуются numpy и Pillow: pip install numpy pillow")

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_catalog import channels_to_image, find_candidate_offsets  # noqa: E402
from geely_cluster.catalog import (  # noqa: E402
    COMPRESSION_NONE, COMPRESSION_RLA, ImageRecord, decode_raw_channels, find_chains)
from geely_cluster.nor_merge import merge_files  # noqa: E402
from geely_cluster.rla_decoder import decode_rla  # noqa: E402

DEFAULT_OUT = REPO_ROOT / "results" / "animations"
BACKGROUND_COLOR = (16, 24, 33)  # тёмный фон, как в ночной теме приборки
PALETTE_SAMPLE_FRAMES = 12


def find_frame_runs(chains, minimum_frames: int):
    """Серии подряд идущих записей с одинаковой формой (кандидаты в анимации)."""
    runs = []
    for chain_index, chain in enumerate(chains, start=1):
        current: list[ImageRecord] = []
        previous_key = None
        for record in chain:
            key = (record.width, record.height, record.bits_per_pixel, record.compression, record.color_bits)
            if key == previous_key:
                current.append(record)
            else:
                if len(current) >= minimum_frames:
                    runs.append((chain_index, current))
                current, previous_key = [record], key
        if len(current) >= minimum_frames:
            runs.append((chain_index, current))
    return runs


ICON_SET_MAX_SIDE = 128


def looks_like_icon_set(record: ImageRecord) -> bool:
    """Подряд идущие маленькие КВАДРАТНЫЕ картинки (40x40, 48x48, 96x96) — это не кадры, а
    набор разных иконок телльтейлов (велосипед, чашка, фары …). Эвристика, проверена глазами."""
    return record.width == record.height and record.width <= ICON_SET_MAX_SIDE


# Ручная курация по результатам визуального аудита (см. docs/ANIMATIONS.md).
# Автоматический признак «одинаковая форма подряд» даёт и НЕ анимации, поэтому каждую серию проверили глазами.
#
# STATE_SETS — наборы СОСТОЯНИЙ (двери/капот/багажник, ночная и дневная тема), а не плавное движение:
#   кадры 0..N-1 отличаются темой оформления и положением открытых элементов. Их показываем
#   контактным листом (PNG), а не GIF — иначе получается «мигание» тёмный/светлый фон.
STATE_SETS = {0x01230158, 0x0187773C, 0x01145600, 0x0178922C, 0x04E45440}
# DUPLICATE_VARIANTS — серия почти повторяет другую (то же содержимое в другой теме / зеркало).
DUPLICATE_VARIANTS = {0x03838C34: 0x026229D0, 0x03BEC434: 0x02978C2C,
                      0x04E34CD8: 0x04DBD760, 0x04E3FCE8: 0x04DB811C, 0x051DC1D4: 0x051D2A3C}
# DROP_LAST_FRAME — в 9-кадровых наборах линий разметки последний кадр — статичная полная кривая,
#   а не часть движения штрихов.
DROP_LAST_FRAME_WIDTHS = {(81, 360), (220, 360), (160, 360)}
# SPLIT_CYCLES — серия состоит из нескольких одинаковых по длине циклов (шевроны: 3 x 8 кадров).
SPLIT_CYCLES = {0x04D1AC28: 8}
# KEEP_CYCLES — из разбитой серии берём только первые N циклов: остальные — варианты того же движения
#   (кадры 0 и 7 совпадают, а середина сдвинута по фазе), отдельными GIF они только повторяются.
KEEP_CYCLES = {0x04D1AC28: 1}


# FREE_SIZE_RUNS — анимации, кадры которых обрезаны по содержимому и поэтому отличаются размером на несколько
#   пикселей (потому автоматический признак «одинаковая форма» их не находит). Заданы диапазонами адресов;
#   кадры привязываются по колёсам (непрозрачные пиксели), центрирование давало дрожание.
FREE_SIZE_RUNS = (
    ("outline_grid", 0x01CAA164, 0x022C3A6C),   # контур-сетка вокруг автомобиля (бело-голубой)
    ("blue_glow", 0x022EDE88, 0x0260D068),      # синее свечение
    ("green_glow", 0x033D3EEC, 0x03810A00),     # зелёное свечение
)


ANCHOR_ALPHA_THRESHOLD = 200  # непрозрачные тёмные пиксели (колёса) — неподвижный «якорь» сцены
ANCHOR_MAX_BRIGHTNESS = 60


def decode_rgba(job):
    """Как decode_frame, но без наложения на фон: нужен альфа-канал для привязки кадров."""
    fields, payload = job
    record = ImageRecord(*fields)
    channels = decode_rla(payload, record.width, record.height, record.stream_channel_widths)
    return channels_to_image(record, channels).convert("RGBA")


def anchor_point(image: Image.Image) -> tuple[int, int]:
    """Левый верхний угол рамки непрозрачных пикселей (колёса стоят на месте во всех кадрах серии)."""
    pixels = np.asarray(image).astype(int)
    # тёмные непрозрачные пиксели: колёса; светлые непрозрачные линии контура-сетки в якорь не входят
    mask = (pixels[..., 3] > ANCHOR_ALPHA_THRESHOLD) & (pixels[..., :3].max(axis=-1) < ANCHOR_MAX_BRIGHTNESS)
    rows, columns = np.nonzero(mask)
    if len(rows) == 0:
        return 0, 0
    return int(columns.min()), int(rows.min())


def build_free_size_run(pool, memory, chains, label, first_offset, last_offset, arguments):
    """Склеивает диапазон записей разного размера в один GIF.

    Кадры обрезаны по содержимому, поэтому центрировать их нельзя (картинка «трясётся»).
    Привязываем по колёсам: их непрозрачная рамка одна и та же во всех кадрах серии.
    """
    records = [r for chain in chains for r in chain
               if first_offset <= r.offset <= last_offset and r.compression == COMPRESSION_RLA and r.bits_per_pixel == 24]
    if len(records) < 2:
        return None
    jobs = [((r.offset, r.size, r.width, r.height, r.bits_per_pixel, r.compression, r.color_bits, r.color_shift),
             memory[r.payload_offset:r.end_offset]) for r in records]
    images = list(pool.map(decode_rgba, jobs, chunksize=4))
    anchors = [anchor_point(image) for image in images]
    anchor_x = max(x for x, _ in anchors)
    anchor_y = max(y for _, y in anchors)
    canvas_width = max(anchor_x - x + image.width for (x, _), image in zip(anchors, images))
    canvas_height = max(anchor_y - y + image.height for (_, y), image in zip(anchors, images))
    aligned = []
    for (x, y), image in zip(anchors, images):
        canvas = Image.new("RGBA", (canvas_width, canvas_height), BACKGROUND_COLOR + (255,))
        canvas.alpha_composite(image, (anchor_x - x, anchor_y - y))
        frame = canvas.convert("RGB")
        scale = arguments.max_width / canvas_width
        aligned.append(frame.resize((arguments.max_width, round(canvas_height * scale)), Image.LANCZOS))
    name = f"anim_0x{records[0].offset:08X}_{canvas_width}x{canvas_height}_24bpp_x{len(records)}_{label}.gif"
    size = save_gif(aligned, arguments.out / name, arguments.duration_ms, arguments.colors)
    print(f"  {name}: {len(records)} кадров, {size / 1048576:.2f} МБ")
    return {"file": name, "first_offset": f"0x{records[0].offset:08X}", "last_offset": f"0x{records[-1].offset:08X}",
            "frames": len(records), "source_size": f"{canvas_width}x{canvas_height} (кадры разного размера)",
            "gif_bytes": size}


def decode_frame(job):
    """Декодирует одну запись в RGB-кадр на тёмном фоне (для процесса-исполнителя)."""
    fields, payload, max_width = job
    record = ImageRecord(*fields)
    if record.compression == COMPRESSION_RLA:
        channels = decode_rla(payload, record.width, record.height, record.stream_channel_widths)
    else:
        channels = decode_raw_channels(bytes(20) + payload,
                                       ImageRecord(0, record.size, *fields[2:]))
    image = channels_to_image(record, channels)
    rgba = image.convert("RGBA")
    background = Image.new("RGBA", rgba.size, BACKGROUND_COLOR + (255,))
    background.alpha_composite(rgba)
    frame = background.convert("RGB")
    if frame.width > max_width:
        height = max(1, round(frame.height * max_width / frame.width))
        frame = frame.resize((max_width, height), Image.LANCZOS)
    return frame


def write_state_sheet(frames: list[Image.Image], run, directory: Path, tile_width: int = 330, columns: int = 4) -> Path:
    """Контактный лист с подписями: для наборов состояний вместо GIF."""
    from PIL import ImageDraw
    tiles = []
    for index, frame in enumerate(frames):
        tile = frame.resize((tile_width, max(1, round(frame.height * tile_width / frame.width))), Image.LANCZOS)
        draw = ImageDraw.Draw(tile)
        draw.rectangle((0, 0, 34, 12), fill=(0, 0, 0))
        draw.text((2, 0), f"#{index}", fill=(255, 255, 0))
        tiles.append(tile)
    rows = (len(tiles) + columns - 1) // columns
    tile_height = max(tile.height for tile in tiles)
    sheet = Image.new("RGB", (columns * (tile_width + 3), rows * (tile_height + 3)), (90, 90, 100))
    for position, tile in enumerate(tiles):
        sheet.paste(tile, ((position % columns) * (tile_width + 3), (position // columns) * (tile_height + 3)))
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"states_0x{run[0].offset:08X}_{run[0].width}x{run[0].height}_x{len(run)}.png"
    sheet.save(path, optimize=True)
    return path


def shared_palette(frames: list[Image.Image], colors: int) -> Image.Image:
    """Одна палитра на все кадры — иначе цвета «мигают» между кадрами."""
    step = max(1, len(frames) // PALETTE_SAMPLE_FRAMES)
    sample = frames[::step][:PALETTE_SAMPLE_FRAMES]
    sheet = Image.new("RGB", (sample[0].width, sample[0].height * len(sample)))
    for index, frame in enumerate(sample):
        sheet.paste(frame, (0, index * frame.height))
    return sheet.quantize(colors=colors, method=Image.MEDIANCUT, dither=Image.Dither.NONE)


def save_gif(frames: list[Image.Image], path: Path, duration_ms: int, colors: int) -> int:
    palette = shared_palette(frames, colors)
    quantized = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
    path.parent.mkdir(parents=True, exist_ok=True)
    quantized[0].save(path, save_all=True, append_images=quantized[1:], duration=duration_ms,
                      loop=0, optimize=True, disposal=1)
    return path.stat().st_size


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--u17", type=Path, default=REPO_ROOT / "Coolray_25_Dash_U17.bin")
    parser.add_argument("--u18", type=Path, default=REPO_ROOT / "Coolray_25_Dash_U18.bin")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--min-frames", type=int, default=8, help="минимальная длина серии (по умолчанию 8)")
    parser.add_argument("--max-width", type=int, default=480, help="уменьшать кадры шире N пикселей")
    parser.add_argument("--upscale-below", type=int, default=160,
                        help="увеличивать (целым кратным) кадры уже N пикселей, чтобы GIF был виден")
    parser.add_argument("--duration-ms", type=int, default=60)
    parser.add_argument("--colors", type=int, default=128)
    parser.add_argument("--include-icon-sets", action="store_true",
                        help="не отсеивать наборы квадратных иконок (по умолчанию они не анимации)")
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument("--max-size-mb", type=float, default=9.0, help="предупреждать о GIF больше N МБ")
    arguments = parser.parse_args()

    started = time.time()
    print("Склейка чипов и поиск каталога ...")
    memory = merge_files(arguments.u17, arguments.u18)
    chains = find_chains(memory, (int(offset) for offset in find_candidate_offsets(memory)))
    runs = [item for item in find_frame_runs(chains, arguments.min_frames)
            if item[1][0].compression in (COMPRESSION_NONE, COMPRESSION_RLA)]
    if not arguments.include_icon_sets:
        before = len(runs)
        runs = [item for item in runs if not looks_like_icon_set(item[1][0])]
        print(f"Отсеяно наборов иконок (квадрат ≤ {ICON_SET_MAX_SIDE} px): {before - len(runs)}")
    print(f"Серий от {arguments.min_frames} кадров (без палитровых): {len(runs)}")

    index_entries = []
    state_sheet_dir = arguments.out.parent / "state_sheets"
    with ProcessPoolExecutor(max_workers=arguments.workers) as pool:
        for chain_index, run in runs:
            first = run[0]
            if first.offset in DUPLICATE_VARIANTS:
                print(f"  0x{first.offset:08X}: вариант серии 0x{DUPLICATE_VARIANTS[first.offset]:08X} — пропущено")
                continue
            is_state_set = first.offset in STATE_SETS
            if (first.width, first.height) in DROP_LAST_FRAME_WIDTHS and len(run) == 9:
                run = run[:-1]
            jobs = [((r.offset, r.size, r.width, r.height, r.bits_per_pixel, r.compression, r.color_bits,
                      r.color_shift), memory[r.payload_offset:r.end_offset], arguments.max_width) for r in run]
            frames = list(pool.map(decode_frame, jobs, chunksize=4))
            if is_state_set:
                write_state_sheet(frames, run, state_sheet_dir)
                print(f"  0x{first.offset:08X}: набор состояний ({len(run)}) -> контактный лист")
                continue
            if frames[0].width < arguments.upscale_below:
                factor = max(2, arguments.upscale_below // frames[0].width)
                frames = [frame.resize((frame.width * factor, frame.height * factor), Image.NEAREST) for frame in frames]
            cycle = SPLIT_CYCLES.get(first.offset)
            parts = [(run[i:i + cycle], frames[i:i + cycle]) for i in range(0, len(run), cycle)] if cycle else [(run, frames)]
            parts = parts[:KEEP_CYCLES.get(first.offset, len(parts))]
            for part_index, (part_run, part_frames) in enumerate(parts):
                part_first = part_run[0]
                name = (f"anim_0x{part_first.offset:08X}_{first.width}x{first.height}_"
                        f"{first.bits_per_pixel}bpp_x{len(part_run)}.gif")
                size = save_gif(part_frames, arguments.out / name, arguments.duration_ms, arguments.colors)
                flag = "  ⚠ большой файл" if size > arguments.max_size_mb * 1048576 else ""
                print(f"  {name}: {len(part_run)} кадров, {size / 1048576:.2f} МБ{flag}")
                index_entries.append({
                    "file": name, "chain": chain_index, "first_offset": f"0x{part_first.offset:08X}",
                    "last_offset": f"0x{part_run[-1].offset:08X}", "frames": len(part_run),
                    "source_size": f"{first.width}x{first.height}", "bits_per_pixel": first.bits_per_pixel,
                    "compression": first.compression, "gif_size": f"{part_frames[0].width}x{part_frames[0].height}",
                    "gif_bytes": size,
                })

        for label, first_offset, last_offset in FREE_SIZE_RUNS:
            entry = build_free_size_run(pool, memory, chains, label, first_offset, last_offset, arguments)
            if entry:
                index_entries.append(entry)

    (arguments.out / "animations.json").write_text(json.dumps(index_entries, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Готово за {time.time() - started:.0f} с: {len(index_entries)} GIF -> {arguments.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
