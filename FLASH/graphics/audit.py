"""Read-only cross-check of the SX11 display resources. Run with Python 3.10+."""
import base64
import unicodedata
import csv
import hashlib
import json
import math
import struct
import sys

import numpy as np
from collections import Counter
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "NOR"))
from geely_cluster.catalog import walk_chain
from geely_cluster.nor_merge import merge_files, EXPECTED_LOGICAL_SHA256
from geely_cluster.palette_decoder import to_pillow_image, read_palette
from tools.build_catalog import decode_job

OUT = Path(__file__).parent / "output"
MCU = 0x10000000
NOR = 0x80000000
SHA = "778802b967c3063151a91eadee53fa9d2ac119b1300710f8db6531aebca2af5f"
RU = "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ"
ALPHABET = set(map(ord, RU + RU.lower()))
ARITY = {0: 0, 2: 2, 4: 2, 10: 4}


def table(name, rows):
    with (OUT / name).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def raster_map(b, nor, catalog):
    internal = walk_chain(b, 0x172890)
    external = [r for chain in catalog["chains"] for r in walk_chain(nor, int(chain["start"], 16))]
    images = {MCU + r.offset: r for r in internal}
    images.update({NOR + r.offset: r for r in external})
    pointers = struct.unpack_from("<1296I", b, 0x11cd10)
    assert len(set(pointers)) == len(pointers) and set(pointers) == set(images)
    dest = OUT / "internal"
    dest.mkdir(exist_ok=True)
    external_dir = OUT / "external"
    external_dir.mkdir(exist_ok=True)
    existing = {int(f.name.split("_")[0], 16):f for f in
                (ROOT/"NOR/output/ui-review/images").glob("chain*/*.png")}
    atlas = Image.new("RGB", (12 * 110, 16 * 96), "#152538")
    draw = ImageDraw.Draw(atlas)
    rows = []
    palettes = []
    index = 0
    for slot, address in enumerate(pointers):
        r = images[address]
        local = address < NOR
        src = b if local else nor
        row = dict(slot=slot, storage="MCU" if local else "NOR", width=r.width, height=r.height,
                   bpp=r.bits_per_pixel, compression=r.compression, channels=f"{r.color_bits:08X}",
                   size=r.size, address=f"0x{address:08X}")
        if r.compression == 3:
            im = to_pillow_image(src, r)
            palette = read_palette(src, r.offset)
            assert im.getextrema()[1] < len(palette)
            palettes.append((len(palette), len(im.getcolors()), tuple(palette)))
        if local:
            path = dest / f"{slot:04}.png"
            if r.compression == 3:
                im.save(path)
            else:
                job = ((r.offset, r.size, r.width, r.height, r.bits_per_pixel, r.compression, r.color_bits, r.color_shift), 0, b[r.payload_offset:r.end_offset], path)
                result = decode_job(job)
                assert result["status"] == "ok", result
            with Image.open(path) as im:
                im = im.convert("RGBA")
                im.thumbnail((106, 72))
                x, y = index % 12 * 110, index // 12 * 96
                atlas.paste(im, (x + (110-im.width)//2, y), im)
                draw.text((x+3, y+73), f"{slot} {r.width}x{r.height}", fill="white")
            index += 1
        if not local:
            path = external_dir / f"{slot:04}.png"
            if r.compression == 3:
                im.save(path)
            else:
                image_path = existing.get(r.offset)
                if image_path is None:
                    raise ValueError("Rebuild NOR catalog with images enabled")
                path.write_bytes(image_path.read_bytes())
        with Image.open(path) as asset:
            assert asset.size == (r.width, r.height)
        rows.append(row)
    for key, expected in enumerate([0, 2, 1, 2], 664):
        white, black = [np.asarray(Image.open(dest / f"{k:04}.png")) for k in (key, key+4)]
        assert np.all(white[white[:,:,3] > 0, :3] == 255)
        assert np.all(black[black[:,:,3] > 0, :3] == 0)
        assert np.count_nonzero(white[:,:,3] != black[:,:,3]) == expected
    mask = images[pointers[1224]]
    assert mask.size == 20 + mask.width * mask.height // 2
    assert mask.payload_offset < 0x242564 < 0x24e33c < mask.end_offset
    assert set(b[0x242564:0x24e33c]) == {255}
    atlas.save(OUT / "atlas.png")
    table("surfaces.csv", rows)
    print("Internal", len(internal), Counter((r.compression, r.bits_per_pixel) for r in internal))
    print("External", len(external), "palettes", len(palettes), "distinct", len({x[2] for x in palettes}))
    print("Palette lengths", Counter(x[0] for x in palettes), "used", min(x[1] for x in palettes), max(x[1] for x in palettes))


def glyphs(b, nor, catalog):
    blocks = {NOR+int(r["start"],16): NOR+int(r["coordinates"],16) for r in catalog["vector_blocks"]}
    fonts, summaries, seen = {}, [], set()
    for pos in range(0x27e640, 0x3a426c, 4):
        if struct.unpack_from("<I", b, pos+16)[0] != MCU+pos+20:
            continue
        height, count, cmd, xy, meta = struct.unpack_from("<fIIII", b, pos)
        if not (0 < height < 100 and 0 < count < 4096):
            continue
        local = MCU <= cmd < MCU+len(b)
        if not local:
            assert blocks[cmd] == xy
            seen.add(cmd)
        src, base = (b, MCU) if local else (nor, NOR)
        glyph = {}
        end_cmd = end_xy = 0
        for i in range(count):
            step, length, start, point, code = struct.unpack_from("<fIIII", b, pos+20+i*20)
            assert start == end_cmd and point == end_xy and math.isfinite(step), (pos,i)
            stream = src[cmd-base+start:cmd-base+start+length]
            n = sum(ARITY[op] for op in stream)
            coords = struct.unpack_from(f"<{n}f", src, xy-base+4*point)
            assert all(math.isfinite(v) for v in coords)
            end_cmd += length
            end_xy += n
            glyph[code] = (step,stream,coords)
        assert 0 <= xy-cmd-end_cmd <= 3
        fonts[pos] = glyph
        summaries.append(dict(header=f"0x{pos+MCU:08X}", geometry="MCU" if local else "NOR",
                              entries=count, distinct=len(glyph), russian=len(ALPHABET & glyph.keys()),
                              cyrillic=sum(0x400<=k<0x500 for k in glyph), digits=sum(48<=k<=57 for k in glyph),
                              commands=end_cmd, coordinates=end_xy))
    assert seen == set(blocks)
    table("fonts.csv", summaries)
    print("Fonts", len(fonts), "entries",sum(r["entries"] for r in summaries))
    for k in (0x2e9b04,0x33ac5c):
        assert all(fonts[k][c][1] for c in ALPHABET)
    groups = []
    for family, start in enumerate((0x33aad4, 0x33ab7c), 1):
        coverage = set()
        ranges = struct.unpack_from("<14H", b, 0x33ac24+(family-1)*28)
        for i, limit in enumerate(ranges):
            flag, ref, scale = struct.unpack_from("<IIf", b, start+i*12)
            face = fonts[ref-MCU]
            assert min(face) > max(coverage, default=-1) and max(face) <= limit
            assert list(face) == sorted(face) and flag == 1 and scale == 5
            coverage.update(face)
        groups.append(coverage)
        print("Family", family, len(coverage))
        for name, columns in [("localization_core",["zh_core_1","zh_core_2","en_core"]),
                              ("warning_strings_zh",["zh_text"])]:
            path = ROOT / f"FLASH/results/ipk_{name}.csv"
            if not path.is_file():
                continue
            with path.open(encoding="utf-8-sig") as f:
                chars = set("".join(row[c] for row in csv.DictReader(f) for c in columns))
                assert not (set(map(ord, chars)) - coverage - {10})
    assert groups[0] == groups[1] and ALPHABET <= groups[0]
    return fonts


def pack_face(fonts, start, b):
    # Group references define the actual Unicode mapping, including fullwidth Latin.
    face = {}
    for i in range(14):
        ref = struct.unpack_from("<I", b, start + 12*i + 4)[0]
        for code, (step, commands, values) in fonts[ref-MCU].items():
            payload = commands + struct.pack(f"<{len(values)}f", *values)
            face[chr(code)] = [step, len(commands), base64.b64encode(payload).decode()]
    return face


def preview(fonts, b):
    faces = [pack_face(fonts, start, b) for start in (0x33aad4, 0x33ab7c)]
    all_codes = set().union(*(set(f) for f in fonts.values()))
    visible = {k for font in fonts.values() for k, glyph in font.items() if glyph[1]}
    table("unicode.csv", [
        dict(code=f"U+{c:04X}", name=unicodedata.name(chr(c), "unnamed"),
             outline=int(c in visible), family=int(chr(c) in faces[0]),
             blocks=" ".join(f"{h+MCU:08X}" for h,f in fonts.items() if c in f))
        for c in sorted(all_codes)
    ])
    french = "àâæçéèêëîïôœùûüÿÀÂÆÇÉÈÊËÎÏÔŒÙÛÜŸ"
    assert not set(map(ord, french)) & all_codes
    for face in faces:
        assert all(set(unicodedata.normalize("NFD", ch)) <= face.keys()
                   for ch in french if ch not in "æÆœŒ")
        assert all(face[ch][1] for ch in "’‘'«»")
    arabic_ranges = [(0x600,0x6ff), (0x750,0x77f), (0x870,0x8ff), (0xfb50,0xfdff),
                     (0xfe70,0xfeff), (0x10ec0,0x10eff), (0x1ee00,0x1eeff)]
    assert not any(a <= c <= z for c in all_codes for a,z in arabic_ranges)

    def read_csv(path):
        with path.open(encoding="utf-8-sig", newline="") as source:
            return list(csv.DictReader(source))

    records = []
    for r in read_csv(OUT / "surfaces.csv"):
        records.append(dict(id="R"+r["slot"], group=r["storage"], w=int(r["width"]),
                            h=int(r["height"]), mask=r["channels"] in {"00000004","00000008"},
                            bpp=int(r["bpp"])))
    results = ROOT / "FLASH/results"
    for group, col in [("ZH1","zh_core_1"),("ZH2","zh_core_2"),("EN","en_core"),
                       ("ZH3","zh_text")]:
        warning = group == "ZH3"
        filename = "ipk_warning_strings_zh.csv" if warning else "ipk_localization_core.csv"
        if not (results / filename).is_file():
            print("Skipping local text table", filename)
            continue
        for row in read_csv(results / filename):
            num = row["index" if warning else "ordinal"]
            records.append(dict(id=group+"-"+num, group=group, text=row[col]))
    if all((results / f"ipk_{name}.csv").is_file() for name in ("localization_core", "warning_strings_zh")):
        assert len(records) == 1877 and sum(bool(r.get("text")) for r in records) == 573
    source = Path(__file__).with_name("preview.html").read_text(encoding="utf8")
    def payload(data):
        return json.dumps(data, ensure_ascii=True, separators=(",", ":")).replace("<", r"\u003c")
    source = source.replace("/*RECORDS*/null", payload(records))
    source = source.replace("/*FACES*/null", payload(faces))
    (OUT / "panel.html").write_text(source, encoding="utf8")


def other_data(b):
    signals = []
    end = 0x818e4
    for i in range(18):
        ptr, count, attr = struct.unpack_from("<III", b, 0x112984 + i * 12)
        assert ptr == MCU+end and attr == 0x101e7
        data = np.frombuffer(b, "<i2", count, end).astype(float)
        corr = float(np.corrcoef(data[1:], data[:-1])[0,1]) if data.std() else None
        signals.append(dict(index=i, address=f"0x{ptr:08X}", samples=count,
                            lag1=round(corr,5) if corr is not None else ""))
        end += count*2
    assert end == 0x112984
    table("signals.csv", signals)
    assert b[0x11fa34:0x11fa46].decode("utf-16le") == " x1000rpm"
    assert struct.unpack_from("<f", b, 0x16fdb0)[0] == 8000
    assert struct.unpack_from("<I", b, 0x16fdc4)[0] == MCU+0x11fa34
    assert b[0x3a8de7:] == bytes([255])*422425


def main():
    if len(sys.argv)!=2 or not __debug__:
        raise SystemExit("python audit.py <Code Flash BIN> (without -O)")
    b = Path(sys.argv[1]).read_bytes()
    if hashlib.sha256(b).hexdigest() != SHA:
        raise SystemExit("Different MCU image")
    nor = merge_files(*(ROOT / "NOR" / f"Coolray_25_Dash_U{i}.bin" for i in (17,18)))
    catalog = json.loads((ROOT/"NOR/output/ui-review/catalog.json").read_text(encoding="utf8"))
    assert hashlib.sha256(nor).hexdigest() == catalog["logical_sha256"] == EXPECTED_LOGICAL_SHA256
    OUT.mkdir(exist_ok=True)
    other_data(b)
    fonts = glyphs(b, nor, catalog)
    raster_map(b, nor, catalog)
    preview(fonts, b)


if __name__ == "__main__":
    main()
