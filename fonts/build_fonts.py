#!/usr/bin/env python3
"""Build the Unicode PDF fonts that src/static/assets/tool.js loads on demand (NIK-865, NIK-866, NIK-867).

Usage: python3 fonts/build_fonts.py [--src DIR] [--keep]
  --src   folder for the downloaded variable fonts (default ~/.cache/nik-865/fonts-src; not /tmp, which is RAM here)
  --keep  keep the downloads after the build (default: delete them, each is 10-17 MB and the disk is small)
Writes src/static/assets/fonts/NotoSans{JP,KR,SC,TC,LatinExt,Arabic,Hebrew,LGC,Deva,Thai}-PDF.ttf and OFL.txt. Needs fontTools (4.63 tested) and network.

What it does, per font:
1. Download Noto Sans JP/KR/SC/TC/Latin/Arabic/Hebrew/Devanagari/Thai (SIL OFL 1.1) from github.com/google/fonts (variable TTF).
2. Pin wght=400 (and wdth=100 where present) with fontTools.varLib.instancer: tool.js reads plain glyf outlines and cannot apply gvar deltas.
3. Keep only a common character set, so each file stays small (tool.js subsets again per PDF, to the glyphs used):
   JP = JIS X 0208, KR = KS X 1001 without hanja + all 11,172 Hangul syllables, SC = GB2312, TC = Big5 symbols + common hanzi
   (0xA440-0xC67E, 5,401 characters), LatinExt = Latin Extended-A/B/Additional + TRY/ILS/EUR currency signs,
   Arabic = Arabic block + Presentation Forms-A/B (isolated/initial/medial/final & Lam-Alef ligatures) + Arabic-Indic digits,
   Hebrew = Hebrew block + Presentation Forms + ILS shekel sign, LGC = Latin-Extended + Greek + Cyrillic + Vietnamese + VND/RUB/UAH/INR/TRY,
   Deva = Devanagari + Extended + INR ₹ (retaining GSUB/GPOS/GDEF for HarfBuzz shaping),
   Thai = Thai block + THB ฿ (retaining GSUB/GPOS/GDEF for HarfBuzz shaping); all + ASCII, Latin-1, punctuation, currency signs.
   A character outside the set prints as "?" in the PDF, and the form names it in the pdf_lost warning.
4. Drop hinting and (for non-shaped fonts) layout tables (GSUB, GPOS, vertical metrics): tool.js shapes Arabic into
   Presentation Forms-B with bidi visual reordering, and shapes Devanagari/Thai via vendored HarfBuzz WASM (hb.wasm).
"""
from __future__ import annotations

import argparse
import shutil
import urllib.request
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "src/static/assets/fonts"
BASE = "https://raw.githubusercontent.com/google/fonts/main/ofl"


def two_byte(codec: str, leads: range, trails: list[range]) -> set[int]:
    """Every character that a 2-byte legacy encoding can hold: the standard 'common character' lists of each country."""
    out = set()
    for a in leads:
        for r in trails:
            for b in r:
                try:
                    ch = bytes([a, b]).decode(codec)
                except UnicodeDecodeError:
                    continue
                if len(ch) == 1:
                    out.add(ord(ch))
    return out


def common() -> set[int]:
    cps = set(range(0x20, 0x7F)) | set(range(0xA0, 0x100))
    for lo, hi in ((0x2000, 0x206F), (0x20A0, 0x20CF), (0x2100, 0x214F), (0x2190, 0x21FF), (0x2460, 0x24FF),
                   (0x25A0, 0x25FF), (0x3000, 0x303F), (0xFF00, 0xFFEF)):
        cps |= set(range(lo, hi + 1))
    return cps | {0x20AC, 0x00A5, 0xFFE5, 0x20A9, 0xFFE6, 0x20AA, 0x20BA, 0x2212,
                  0x0152, 0x0153, 0x0160, 0x0161, 0x0178, 0x017D, 0x017E, 0x2122}


def latin_common() -> set[int]:
    """Minimal shared punctuation/currency set for non-CJK scripts so LGC/Deva/Thai subsets stay small."""
    cps = set(range(0x20, 0x7F)) | set(range(0xA0, 0x100))
    cps |= set(range(0x2000, 0x2070)) | set(range(0x20A0, 0x20D0))
    return cps | {0x2116, 0x2122, 0x2212, 0x0152, 0x0153, 0x0160, 0x0161, 0x0178, 0x017D, 0x017E}


EUC = (range(0xA1, 0xFF), [range(0xA1, 0xFF)])
HAN = lambda c: 0x4E00 <= c <= 0x9FFF or 0xF900 <= c <= 0xFAFF  # KR drops the 4,888 hanja of KS X 1001: under 3 MB; tool.js then loads SC (or TC/JP by browser language) for hanja
BIG5_TRAIL = [range(0x40, 0x7F), range(0xA1, 0xFF)]  # Big5 common hanzi = 0xA440-0xC67E
# Value: (repo-relative VF file without .ttf, character-set builder). Non-CJK Noto variable fonts include both wdth and wght axes.
SETS = {
    "JP": ("notosansjp/NotoSansJP%5Bwght%5D", lambda: two_byte("euc_jp", *EUC) | set(range(0x3040, 0x3100)) | set(range(0x31F0, 0x3200))),
    "KR": ("notosanskr/NotoSansKR%5Bwght%5D", lambda: {c for c in two_byte("euc_kr", *EUC) if not HAN(c)} | set(range(0xAC00, 0xD7A4)) | set(range(0x3130, 0x3190))),
    "SC": ("notosanssc/NotoSansSC%5Bwght%5D", lambda: two_byte("gb2312", *EUC)),
    "TC": ("notosanstc/NotoSansTC%5Bwght%5D", lambda: two_byte("big5", range(0xA1, 0xA4), BIG5_TRAIL) | two_byte("big5", range(0xA4, 0xC6), BIG5_TRAIL)
           | two_byte("big5", range(0xC6, 0xC7), [range(0x40, 0x7F)])),
    # NIK-866 (2026-12-06): Wave 3 Latin-Extended (pl, tr, cs, hu, ro + Turkish Lira U+20BA), Arabic (base + Presentation Forms-B), Hebrew (+ U+20AA).
    "LatinExt": ("notosans/NotoSans%5Bwdth,wght%5D", lambda: set(range(0x0100, 0x0250)) | set(range(0x1E00, 0x1F00)) | {0x20BA, 0x20AA, 0x2212}),
    "Arabic": ("notosansarabic/NotoSansArabic%5Bwdth,wght%5D", lambda: set(range(0x0600, 0x0700)) | set(range(0x0750, 0x0780))
               | set(range(0x08A0, 0x0900)) | set(range(0xFB50, 0xFE00)) | set(range(0xFE70, 0xFEFD))),
    "Hebrew": ("notosanshebrew/NotoSansHebrew%5Bwdth,wght%5D", lambda: set(range(0x0590, 0x0600)) | set(range(0xFB1D, 0xFB50)) | {0x20AA}),
    # NIK-867 (2026-12-06): Wave 4 Latin-Extended + Greek + Cyrillic + Vietnamese (LGC), Devanagari (Deva), and Thai (Thai).
    "LGC": ("notosans/NotoSans%5Bwdth,wght%5D", lambda: set(range(0x0100, 0x0250)) | set(range(0x0370, 0x0400))
            | set(range(0x0400, 0x0530)) | set(range(0x1E00, 0x2000)) | latin_common()),
    "Deva": ("notosansdevanagari/NotoSansDevanagari%5Bwdth,wght%5D", lambda: set(range(0x0900, 0x0980))
             | set(range(0xA8E0, 0xA900)) | {0x200C, 0x200D} | latin_common()),
    "Thai": ("notosansthai/NotoSansThai%5Bwdth,wght%5D", lambda: set(range(0x0E00, 0x0E80)) | latin_common()),
}
SHAPED = {"Deva", "Thai"}  # Keep GSUB/GPOS/GDEF so HarfBuzz WASM (hb.wasm) shapes Devanagari/Thai in the browser.


def build(key: str, src: Path, keep: bool) -> Path:
    path, chars = SETS[key]
    raw = src / f"NotoSans{key}-VF.ttf"
    if not raw.exists():
        print(f"download {path}")
        with urllib.request.urlopen(f"{BASE}/{path}.ttf", timeout=300) as r, raw.open("wb") as f:
            shutil.copyfileobj(r, f)
    font = TTFont(raw)
    if "fvar" in font:
        axes = {a.axisTag: 100 if a.axisTag == "wdth" else 400 for a in font["fvar"].axes if a.axisTag in ("wght", "wdth")}
        font = instancer.instantiateVariableFont(font, axes)
    opts = subset.Options()
    if key in SHAPED:
        opts.layout_features = ["*"]
        opts.drop_tables += ["BASE", "vhea", "vmtx", "VORG", "STAT", "DSIG", "meta", "gasp"]
    else:
        opts.layout_features = []
        opts.drop_tables += ["GSUB", "GPOS", "GDEF", "BASE", "vhea", "vmtx", "VORG", "STAT", "DSIG", "meta", "gasp"]
    opts.hinting = False
    opts.notdef_outline = True
    opts.name_IDs = [0, 1, 2, 3, 4, 5, 6, 13, 14]  # keep copyright, names, license and its URL (OFL 1.1 asks for it)
    sub = subset.Subsetter(opts)
    unicodes = chars() if key in ("LGC", "Deva", "Thai") else (chars() | common())
    sub.populate(unicodes=sorted(unicodes))
    sub.subset(font)
    font["name"].setName(f"Noto Sans {key} PDF", 1, 3, 1, 0x409)
    out = OUT / f"NotoSans{key}-PDF.ttf"
    font.save(out)
    if not keep:
        raw.unlink()
    print(f"{out.relative_to(ROOT)}: {out.stat().st_size:,} bytes, {len(font.getGlyphOrder()):,} glyphs")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", type=Path, default=Path.home() / ".cache/nik-865/fonts-src")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("only", nargs="*", help="JP, KR, SC, TC, LatinExt, Arabic, Hebrew, LGC, Deva or Thai (default: all)")
    args = ap.parse_args()
    args.src.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(f"{BASE}/notosansjp/OFL.txt", timeout=60) as r:
        (OUT / "OFL.txt").write_bytes(r.read())
    for key in args.only or SETS:
        build(key, args.src, args.keep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
