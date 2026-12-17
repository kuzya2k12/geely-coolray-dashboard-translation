#!/usr/bin/env python3
"""
Сравнение двух образцов NOR приборки (например, китайского и международного): что совпало, что изменилось, что новое.

Каждый образец задаётся либо парой дампов чипов (``--a-u17/--a-u18``), либо готовым образом (``--a-image``:
склеенные 128 МБ или один файл). Скрипт склеивает, проверяет заголовок, ищет цепочки растровых записей и блоки
векторных контуров и сравнивает:

* карту памяти (заголовок, нули в начале, пустое место в конце, границы областей);
* цепочки записей: какие записи байт-в-байт совпадают (по хешу данных), какие изменились при тех же размерах,
  какие есть только в одном образце — это и есть кандидаты на локализуемые ресурсы;
* блоки контуров (шрифт): число блоков и контуров, совпадение по блокам, новые блоки (например, другие письменности).

    python tools/compare_nor.py --a-u17 CN_U17.bin --a-u18 CN_U18.bin --b-u17 INT_U17.bin --b-u18 INT_U18.bin
    python tools/compare_nor.py --a-image logical_128M.bin --b-image international.bin --out output/compare

Результат: report.md и report.json в --out. Образцы читаются только на чтение.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "tools"))

from build_catalog import find_candidate_offsets  # noqa: E402
from geely_cluster.catalog import find_chains  # noqa: E402
from geely_cluster.nor_merge import merge_files  # noqa: E402
from geely_cluster.vector_paths import split_contours, walk_blocks  # noqa: E402

HEADER_MAGIC = bytes.fromhex("55AA55AA55AA55AA")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_side(name: str, u17: Path | None, u18: Path | None, image: Path | None) -> bytes:
    """Склеенный образ образца. Предупреждает о нестандартных размерах и о заголовке."""
    if image:
        memory = image.read_bytes()
        print(f"[{name}] образ {image}: {len(memory)} байт")
    elif u17 and u18:
        memory = merge_files(u17, u18)
        print(f"[{name}] склейка {u17.name} + {u18.name}: {len(memory)} байт")
    else:
        sys.exit(f"[{name}] нужен либо --{name.lower()}-image, либо оба --{name.lower()}-u17/--{name.lower()}-u18")
    if memory[:8] != HEADER_MAGIC:
        print(f"[{name}] ВНИМАНИЕ: заголовок {memory[:8].hex()} не 55AA55AA55AA55AA — возможно, другая раскладка "
              f"(порядок тетрад, один чип, другой размер). Результат сравнения может быть бессмысленным.")
    return memory


def describe(memory: bytes) -> dict:
    """Карта памяти, цепочки записей и блоки контуров одного образца."""
    import numpy as np
    chains = find_chains(memory, (int(o) for o in find_candidate_offsets(memory)))
    vector_start = chains[-1][-1].end_offset if chains else 0
    blocks = walk_blocks(memory, vector_start) if chains else []
    for block in blocks:
        split_contours(block)
    last_end = blocks[-1].end if blocks else vector_start
    array = np.frombuffer(memory, dtype=np.uint8)
    non_ff_after = np.nonzero(array[last_end:] != 0xFF)[0]
    records = []
    for chain_index, chain in enumerate(chains, 1):
        for record in chain:
            records.append({
                "chain": chain_index, "offset": record.offset, "size": record.size, "width": record.width,
                "height": record.height, "bpp": record.bits_per_pixel, "compression": record.compression,
                "color_bits": record.color_bits,
                "payload_sha": sha(memory[record.payload_offset:record.end_offset]),
            })
    return {
        "bytes": len(memory), "sha256": sha(memory), "header": memory[:16].hex(),
        "chains": [{"start": c[0].offset, "end": c[-1].end_offset, "records": len(c)} for c in chains],
        "vector_start": vector_start, "vector_end": last_end,
        "tail_non_ff_bytes": int(len(non_ff_after)),
        "records": records,
        "blocks": [{"start": b.start, "end": b.end, "contours": len(b.contours),
                    "sha": sha(memory[b.start:b.end])} for b in blocks],
    }


def compare(a: dict, b: dict) -> dict:
    """Сопоставление записей по хешу данных, затем по форме (размер, глубина, сжатие, порядок)."""
    by_hash_b: dict[str, list[dict]] = {}
    for record in b["records"]:
        by_hash_b.setdefault(record["payload_sha"], []).append(record)
    identical, only_a = [], []
    used_b: set[int] = set()
    for record in a["records"]:
        candidates = [r for r in by_hash_b.get(record["payload_sha"], []) if r["offset"] not in used_b]
        if candidates:
            match = candidates[0]
            used_b.add(match["offset"])
            identical.append((record, match))
        else:
            only_a.append(record)
    only_b = [r for r in b["records"] if r["offset"] not in used_b]

    # из оставшихся: та же форма (ширина, высота, глубина) на том же месте цепочки — вероятно, перерисованный ресурс
    def shape(r):
        return (r["width"], r["height"], r["bpp"], r["compression"])

    redrawn = []
    remaining_b = list(only_b)
    for record in list(only_a):
        for candidate in remaining_b:
            if shape(candidate) == shape(record) and candidate["chain"] == record["chain"]:
                redrawn.append((record, candidate))
                remaining_b.remove(candidate)
                only_a.remove(record)
                break
    only_b = remaining_b

    blocks_a, blocks_b = a["blocks"], b["blocks"]
    same_blocks = [(i + 1, j + 1) for i, x in enumerate(blocks_a) for j, y in enumerate(blocks_b) if x["sha"] == y["sha"]]
    return {"identical": identical, "redrawn_same_shape": redrawn, "only_a": only_a, "only_b": only_b,
            "same_blocks": same_blocks}


def fmt_record(record: dict) -> str:
    return (f"0x{record['offset']:08X} {record['width']}x{record['height']} {record['bpp']}bpp "
            f"c{record['compression']} ({record['size']} Б)")


def write_report(a: dict, b: dict, result: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    lines = ["# Сравнение NOR: A и B", ""]
    lines += ["| | A | B |", "|---|---|---|",
              f"| размер | {a['bytes']} | {b['bytes']} |",
              f"| заголовок | `{a['header']}` | `{b['header']}` |",
              f"| цепочек | {len(a['chains'])} | {len(b['chains'])} |",
              f"| записей | {len(a['records'])} | {len(b['records'])} |",
              f"| блоков контуров | {len(a['blocks'])} | {len(b['blocks'])} |",
              f"| контуров | {sum(x['contours'] for x in a['blocks'])} | {sum(x['contours'] for x in b['blocks'])} |",
              f"| область векторов | 0x{a['vector_start']:08X}–0x{a['vector_end']:08X} | "
              f"0x{b['vector_start']:08X}–0x{b['vector_end']:08X} |",
              f"| не-0xFF байт после векторов | {a['tail_non_ff_bytes']} | {b['tail_non_ff_bytes']} |", ""]
    for name, side in (("A", a), ("B", b)):
        if side["tail_non_ff_bytes"]:
            lines.append(f"> ⚠️ **{name}:** после области векторов осталось {side['tail_non_ff_bytes']} байт, не равных 0xFF — "
                         f"разбор остановился раньше конца данных (другая раскладка, новый тип блока или повреждённый блок). "
                         f"Сравнение этой части неполное, смотрите карту областей вручную.")
    lines.append("")
    lines += ["## Записи", "",
              f"- байт-в-байт одинаковых: **{len(result['identical'])}**",
              f"- та же форма, другие данные (перерисованы/переведены?): **{len(result['redrawn_same_shape'])}**",
              f"- только в A: **{len(result['only_a'])}**, только в B: **{len(result['only_b'])}**", ""]
    for title, items in (("Перерисованные (A → B)", result["redrawn_same_shape"]),):
        lines += [f"### {title}", ""]
        lines += [f"- {fmt_record(x)} → {fmt_record(y)}" for x, y in items[:300]] or ["- нет"]
        lines.append("")
    for title, items in (("Только в A", result["only_a"]), ("Только в B", result["only_b"])):
        lines += [f"### {title}", ""]
        lines += [f"- {fmt_record(x)}" for x in items[:300]] or ["- нет"]
        lines.append("")
    lines += ["## Шрифт (блоки контуров)", "",
              f"- совпадающих блоков: **{len(result['same_blocks'])}** из {len(a['blocks'])} (A) и {len(b['blocks'])} (B)",
              "- контуры по блокам, A: " + ", ".join(str(x["contours"]) for x in a["blocks"]),
              "- контуры по блокам, B: " + ", ".join(str(x["contours"]) for x in b["blocks"]), ""]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    serializable = {"a": {k: v for k, v in a.items() if k != "records"},
                    "b": {k: v for k, v in b.items() if k != "records"},
                    "summary": {k: len(v) for k, v in result.items()}}
    (out / "report.json").write_text(json.dumps(serializable, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for side in ("a", "b"):
        parser.add_argument(f"--{side}-u17", type=Path)
        parser.add_argument(f"--{side}-u18", type=Path)
        parser.add_argument(f"--{side}-image", type=Path)
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "output" / "compare")
    arguments = parser.parse_args()
    memory_a = load_side("A", arguments.a_u17, arguments.a_u18, arguments.a_image)
    memory_b = load_side("B", arguments.b_u17, arguments.b_u18, arguments.b_image)
    description_a, description_b = describe(memory_a), describe(memory_b)
    result = compare(description_a, description_b)
    write_report(description_a, description_b, result, arguments.out)
    print(f"Одинаковых записей: {len(result['identical'])}; перерисованных: {len(result['redrawn_same_shape'])}; "
          f"только A: {len(result['only_a'])}; только B: {len(result['only_b'])}; "
          f"совпавших блоков контуров: {len(result['same_blocks'])}")
    print(f"Отчёт: {arguments.out / 'report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
