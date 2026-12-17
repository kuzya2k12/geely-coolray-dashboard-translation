"""Compare local artwork with MCU masks and check the compressed size."""
import argparse
import csv
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from test_resource_generator import DATA, DIGEST, HERE, verify


def compare(original, candidate):
    if original.size != candidate.size:
        raise ValueError("dimensions")
    if original.mode != candidate.mode:
        raise ValueError("mode")
    before, after = np.asarray(original), np.asarray(candidate)
    if original.mode == "L":
        old, new = before, after
        changed = before != after
    else:
        old, new = before[:, :, 3], after[:, :, 3]
        changed = np.any(before != after, axis=2)
    outside = (old == 0) & (new > 0)
    removed = (old > 0) & (new == 0)
    diff = np.zeros((*outside.shape, 3), dtype=np.uint8)
    diff[old > 0] = (90, 90, 90)
    diff[changed] = (255, 210, 0)
    diff[removed] = (0, 170, 255)
    diff[outside] = (255, 0, 0)
    return dict(changed=int(changed.sum()), outside=int(outside.sum()),
                removed=int(removed.sum()), visible=int((new > 0).sum())), Image.fromarray(diff)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("converter", type=Path)
    parser.add_argument("--edits", type=Path)
    args = parser.parse_args()
    converter = args.converter.resolve()
    if hashlib.sha256(converter.read_bytes()).hexdigest() != DIGEST:
        raise SystemExit("Expected ResourceGenerator 3.00")
    with (DATA / "surfaces.csv").open(encoding="utf-8-sig") as f:
        rows = {r["slot"].zfill(4) + ".png": r for r in csv.DictReader(f)
                if r["storage"] == "MCU" and r["compression"] == "4"}
    if len(rows) != 184:
        raise SystemExit("Incomplete reference catalogue")
    edits = (args.edits or HERE / "edits").resolve()
    if args.edits is None:
        edits.mkdir(exist_ok=True)
    if not edits.is_dir():
        raise SystemExit(f"Missing edits folder: {edits}")
    unknown = {p.name for p in edits.glob("*.png")} - rows.keys()
    if unknown:
        raise SystemExit(f"Unknown PNG files: {sorted(unknown)}")
    out = HERE / "output/masks"
    out.mkdir(parents=True, exist_ok=True)
    reports = []
    with TemporaryDirectory(dir=out) as tmp:
        for name, row in rows.items():
            ref = DATA / "internal" / name
            edited = (edits / name).is_file()
            source = edits / name if edited else ref
            result = dict(file=name, edited=edited, original=int(row["size"]))
            reports.append(result)
            try:
                with Image.open(ref) as original, Image.open(source) as candidate:
                    counts, diff = compare(original, candidate)
            except (ValueError, OSError) as error:
                result["status"] = str(error)
                continue
            result.update(counts)
            diff.save(out / name)
            generated, delta, mismatch = verify(row, converter, Path(tmp), source)[-3:]
            result.update(generated=generated, delta=delta, mismatch=mismatch)
            errors = [key for key, bad in (("overflow", counts["outside"]),
                      ("empty", not counts["visible"] and counts["changed"]),
                      ("oversize", delta > 0), ("roundtrip", mismatch)) if bad]
            result["status"] = "+".join(errors) or "OK"
    fields = "file edited original generated delta changed outside removed visible mismatch status".split()
    with (out / "report.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(reports)
    failed = [r for r in reports if r["status"] != "OK"]
    print(len(reports), "checked,", sum(r["edited"] for r in reports), "edited,", len(failed), "failed")
    if failed:
        raise SystemExit([(r["file"], r["status"]) for r in failed])


if __name__ == "__main__":
    main()
