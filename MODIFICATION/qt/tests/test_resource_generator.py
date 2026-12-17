"""Validate the Infineon sample converter against local PNG data. No firmware writes."""
import csv
import hashlib
import re
import struct
import subprocess
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "NOR"))
from geely_cluster.rla_decoder import decode_rla

DATA = ROOT / "FLASH/graphics/output"
FORMATS = {"4":"A4", "16":"R4G4B4A4", "32":"R8G8B8A8"}
DIGEST = "65098047a17774c9337c56977ebbc251c268eef5b0b72ea1e74730ace4d038c8"


def verify(row, converter, folder, source=None):
    original = DATA / "internal" / (row["slot"].zfill(4)+".png")
    fmt = FORMATS[row["bpp"]]
    source = source or original
    image = Image.open(source)
    if fmt == "A4":
        # PNG is grayscale. The converter expects coverage in the alpha plane.
        rgba = Image.new("RGBA", image.size, "white")
        rgba.putalpha(image)
        source = folder / "coverage.png"
        rgba.save(source)
    out = folder / ("test"+row["slot"]+".h")
    subprocess.run([converter, source, "-o"+str(out), "-nTest", "-fo"+fmt, "-cRLA"],
                   cwd=folder, capture_output=True, check=True, timeout=20)
    body = re.sub(r"/\*.*?\*/", "", out.read_text(encoding="ascii"), flags=re.S)
    data = bytes.fromhex("".join(re.findall(r"0x([0-9a-fA-F]{2})\b", body)))
    size,w,h = struct.unpack_from("<IHH",data)
    if size!=len(data) or (w,h)!=image.size or data[11]!=4:
        raise ValueError("Unexpected surface descriptor")
    bits = tuple(v & 0x7f for v in data[12:16][::-1])
    channels = decode_rla(data[20:],w,h,bits)
    actual = np.stack([np.asarray(v)*255//((1<<n)-1) for v,n in zip(channels,bits) if n],axis=1)
    expected = np.asarray(image).reshape(w*h,-1)
    if expected.shape != actual.shape:
        raise ValueError("Channel count mismatch")
    mismatch = int(np.any(expected!=actual,axis=1).sum())
    return [row["slot"],fmt,w,h,row["size"],size,size-int(row["size"]),mismatch]


def main():
    converter = Path(sys.argv[1]).resolve()
    if hashlib.sha256(converter.read_bytes()).hexdigest()!=DIGEST:
        raise SystemExit("Expected the pinned ResourceGenerator 3.00")
    with (DATA/"surfaces.csv").open(encoding="utf-8-sig") as f:
        rows = [r for r in csv.DictReader(f) if r["storage"]=="MCU" and r["compression"]=="4"]
    if len(rows)!=184:
        raise SystemExit("Expected 184 MCU RLA surfaces")
    (HERE/"output").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=HERE/"output") as folder:
        results=[verify(row,converter,Path(folder)) for row in rows]
    with (HERE/"output/roundtrip.csv").open("w",newline="",encoding="utf-8-sig") as f:
        writer=csv.writer(f)
        writer.writerow(["slot","format","width","height","original","generated","delta","mismatched_pixels"])
        writer.writerows(results)
    print(Counter((r[1],r[-1]==0) for r in results))
    print("smaller, equal, larger:",[sum(np.sign(r[-2])==n for r in results) for n in (-1,0,1)])
    if any(r[-1] for r in results):
        raise SystemExit("See roundtrip.csv for differences")


if __name__=="__main__":
    main()
