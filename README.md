# PDF Font-Remap Pipeline (ACL Demo POC)

This repo contains a minimal proof-of-concept pipeline to implement the **malicious font injection** method from *"Invisible Prompts, Visible Threats"* for PDFs.

**Goal:** change the *text-encoding layer* (what copy/paste returns) while keeping the *visible glyphs* unchanged.

## What this does
- Reads a PDF and finds a target word in the content stream.
- Creates a **malicious font variant** by modifying the TrueType `cmap` so that **encoded letters** map to **glyphs of the original word**.
- Embeds the modified font into the PDF and uses it only for the target word.

Result: the word looks the same on screen, but copy/paste yields the replacement.

## Quick Start

```bash
python3 scripts/pdf_swap.py \
  --input 8a62eb496c7b63aff49c8a07c924f85c.pdf \
  --output output/swap.pdf \
  --old Dinner \
  --new Lunch
```

Constraints:
- `--old` and `--new` **must have the same length** (layout safety).
- If the replacement needs a one-to-many mapping (e.g., old `Party` → new `aaaaa`), the script automatically switches **per-character fonts** to preserve the visible word.
- Works best on PDFs with embedded TrueType fonts and standard encodings (like the sample PDF).

## Pre-built Font Libraries (Optional)
If you want a library of **single-letter swap fonts** (e.g., encode `n` but show `s`), you can prebuild them:

```bash
python3 scripts/build_font_library.py \
  --font /System/Library/Fonts/Helvetica.ttc \
  --out font_cache/helvetica_pairs \
  --alphabet abcdefghijklmnopqrstuvwxyz
```

This creates fonts of the form `SWAP_<base>_<visible>_as_<encoded>.ttf`.
You can then use these fonts for per-character swaps or cache them for fast construction.

Note: `alphabet` size 26 produces 26×25 = 650 pairwise fonts per base font.

## Notes
- The pipeline currently targets **word-level substitution** (same length) and creates per-word malicious fonts on-the-fly (cached under `font_cache/`).
- The text layout is preserved by keeping spacing operators and adjusting `/Widths` for remapped glyphs.
- This is a research demo, not a hardened PDF editor.

## Limitations
- Handles words split across **multiple text operators** (`Tj`, `TJ`) as long as they are within a contiguous text chunk (no explicit text-positioning operators between them).
- For **Type1 fonts**, the script remaps `/Encoding` differences to preserve visible glyphs. For **non-embedded TrueType fonts**, it falls back to system fonts (macOS paths) to build the malicious font.
- CID/Type0 fonts and complex CMaps are not fully handled.

## Files
- `scripts/pdf_swap.py`: main pipeline
- `scripts/build_font_library.py`: prebuild font library
- `font_cache/`: generated fonts
- `output/`: generated PDFs

## Demo Idea
Use the provided 1-page PDF (`8a62eb496c7b63aff49c8a07c924f85c.pdf`) and replace a short word like `Dinner` → `Lunch`.
Then open the output PDF and copy the word to see the mismatch.
