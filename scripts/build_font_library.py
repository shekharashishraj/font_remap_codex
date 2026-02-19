#!/usr/bin/env python3
import argparse
import io
import os
import string
from fontTools.ttLib import TTFont


def _get_glyph(font: TTFont, codepoint: int):
    for table in font["cmap"].tables:
        if codepoint in table.cmap:
            return table.cmap[codepoint]
    return None


def _set_names(font: TTFont, new_name: str):
    if "name" not in font:
        return
    name_table = font["name"]
    for rec in name_table.names:
        if rec.nameID in (1, 4, 6):
            try:
                rec.string = new_name.encode(rec.getEncoding())
            except Exception:
                rec.string = new_name.encode("ascii", errors="ignore")


def build_library(font_path: str, out_dir: str, alphabet: str):
    os.makedirs(out_dir, exist_ok=True)
    base_font = TTFont(font_path)
    base_name = os.path.splitext(os.path.basename(font_path))[0]

    for visible in alphabet:
        for encoded in alphabet:
            if visible == encoded:
                continue
            font = TTFont(font_path)
            glyph = _get_glyph(font, ord(visible))
            if glyph is None:
                continue
            for table in font["cmap"].tables:
                table.cmap[ord(encoded)] = glyph
            new_name = f"SWAP_{base_name}_{visible}_as_{encoded}"
            _set_names(font, new_name)
            out_path = os.path.join(out_dir, f"{new_name}.ttf")
            font.save(out_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build a pairwise character-swap font library")
    parser.add_argument("--font", required=True, help="Base font file (ttf/ttc)")
    parser.add_argument("--out", required=True, help="Output directory")
    parser.add_argument(
        "--alphabet",
        default=string.ascii_lowercase,
        help="Characters to prebuild (default: lowercase a-z)",
    )
    args = parser.parse_args()
    build_library(args.font, args.out, args.alphabet)
