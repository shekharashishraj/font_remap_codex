#!/usr/bin/env python3
import argparse
import hashlib
import io
import os
import re
import secrets
import string
import sys
from dataclasses import dataclass
from typing import Dict, List, Tuple

from PyPDF2 import PdfReader, PdfWriter
from PyPDF2.generic import (
    ArrayObject,
    ByteStringObject,
    ContentStream,
    DictionaryObject,
    NameObject,
    NumberObject,
    StreamObject,
    TextStringObject,
)
from fontTools.ttLib import TTFont

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "font_cache")


@dataclass
class FontContext:
    name: NameObject
    size: float


def _ensure_cache_dir():
    os.makedirs(CACHE_DIR, exist_ok=True)


def _random_tag():
    # 6 uppercase letters like PDF subset tags
    return "".join([secrets.choice(string.ascii_uppercase) for _ in range(6)])


def _text_from_tokens(tokens: List):
    out = []
    for t in tokens:
        if isinstance(t, str):
            out.append(t)
        elif isinstance(t, (bytes, ByteStringObject)):
            out.append(bytes(t).decode("latin-1"))
    return "".join(out)


def _tokens_from_segments(segments: List[Tuple[str, List[NumberObject], str]]):
    tokens = []
    for text, nums, kind in segments:
        if text:
            if kind == "bytes":
                tokens.append(ByteStringObject(text.encode("latin-1")))
            else:
                tokens.append(TextStringObject(text))
        for n in nums:
            tokens.append(n)
    return tokens


def _segments_from_tokens(tokens: List):
    segments = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if isinstance(tok, str):
            nums = []
            j = i + 1
            while j < len(tokens) and isinstance(tokens[j], NumberObject):
                nums.append(tokens[j])
                j += 1
            segments.append((tok, nums, "str"))
            i = j
        elif isinstance(tok, (bytes, ByteStringObject)):
            nums = []
            j = i + 1
            while j < len(tokens) and isinstance(tokens[j], NumberObject):
                nums.append(tokens[j])
                j += 1
            segments.append((bytes(tok).decode("latin-1"), nums, "bytes"))
            i = j
        else:
            # If array starts with a number, attach it to empty text.
            segments.append(("", [tok], "str"))
            i += 1
    return segments


def _slice_segments(
    segments: List[Tuple[str, List[NumberObject], str]], start: int, end: int
):
    before: List[Tuple[str, List[NumberObject], str]] = []
    mid: List[Tuple[str, List[NumberObject], str]] = []
    after: List[Tuple[str, List[NumberObject], str]] = []
    pos = 0
    for text, nums, kind in segments:
        seg_len = len(text)
        seg_start = pos
        seg_end = pos + seg_len
        if seg_end <= start:
            before.append((text, nums, kind))
        elif seg_start >= end:
            after.append((text, nums, kind))
        else:
            before_text = ""
            mid_text = ""
            after_text = ""
            if start > seg_start:
                before_text = text[: start - seg_start]
            if end < seg_end:
                after_text = text[end - seg_start :]
            mid_start = max(start, seg_start) - seg_start
            mid_end = min(end, seg_end) - seg_start
            mid_text = text[mid_start:mid_end]

            parts = []
            if before_text:
                parts.append(("before", before_text))
            if mid_text:
                parts.append(("mid", mid_text))
            if after_text:
                parts.append(("after", after_text))

            for idx, (kind_label, part_text) in enumerate(parts):
                part_nums = nums if idx == len(parts) - 1 else []
                if kind_label == "before":
                    before.append((part_text, part_nums, kind))
                elif kind_label == "mid":
                    mid.append((part_text, part_nums, kind))
                else:
                    after.append((part_text, part_nums, kind))
        pos += seg_len
    return before, mid, after


def _replace_segments_text(
    segments: List[Tuple[str, List[NumberObject], str]], new_text: str
):
    out = []
    idx = 0
    for text, nums, kind in segments:
        seg_len = len(text)
        seg_new = new_text[idx : idx + seg_len]
        out.append((seg_new, nums, kind))
        idx += seg_len
    return out


def _find_occurrences(text: str, target: str):
    starts = []
    idx = 0
    while True:
        idx = text.find(target, idx)
        if idx == -1:
            break
        starts.append(idx)
        idx += len(target)
    return starts


def _operation_text(operands, operator):
    if operator == b"Tj":
        if isinstance(operands[0], str):
            return operands[0]
        if isinstance(operands[0], bytes):
            return operands[0].decode("latin-1")
        return ""
    if operator == b"TJ":
        return _text_from_tokens(operands[0])
    return ""


def _tokens_from_operation(operands, operator):
    if operator == b"Tj":
        return [operands[0]]
    if operator == b"TJ":
        return operands[0]
    raise ValueError("Not a text-show operator")


def _operation_from_tokens(tokens: List):
    if len(tokens) == 1 and isinstance(tokens[0], (str, bytes, ByteStringObject)):
        return [tokens[0]], b"Tj"
    return [ArrayObject(tokens)], b"TJ"


def _get_font_file_bytes(font_obj):
    fd = font_obj.get("/FontDescriptor")
    if not fd:
        raise ValueError("Font has no FontDescriptor")
    fd = fd.get_object()
    for key in ("/FontFile2", "/FontFile", "/FontFile3"):
        if key in fd:
            return fd[key].get_object().get_data(), key
    raise ValueError("Font has no embedded font file")


def _get_cmap_glyph(font: TTFont, codepoint: int):
    for table in font["cmap"].tables:
        if codepoint in table.cmap:
            return table.cmap[codepoint]
    return None


def _set_font_names(font: TTFont, new_name: str):
    if "name" not in font:
        return
    name_table = font["name"]
    for rec in name_table.names:
        if rec.nameID in (1, 4, 6):
            try:
                rec.string = new_name.encode(rec.getEncoding())
            except Exception:
                rec.string = new_name.encode("ascii", errors="ignore")


def _build_malicious_font(font_bytes: bytes, mapping: Dict[int, int], new_name: str):
    font = TTFont(io.BytesIO(font_bytes))
    # Map codepoints in mapping to glyph names of old codepoints
    for new_cp, old_cp in mapping.items():
        glyph_name = _get_cmap_glyph(font, old_cp)
        if glyph_name is None:
            raise ValueError(f"Missing glyph for old codepoint {old_cp}")
        for table in font["cmap"].tables:
            table.cmap[new_cp] = glyph_name
    _set_font_names(font, new_name)
    out = io.BytesIO()
    font.save(out)
    return out.getvalue()


def _build_cache_key(font_bytes: bytes, mapping: Dict[int, int], name: str):
    m = hashlib.sha256()
    m.update(font_bytes)
    m.update(name.encode("utf-8"))
    for k in sorted(mapping.keys()):
        m.update(f"{k}:{mapping[k]}".encode("utf-8"))
    return m.hexdigest()[:16]


def _new_font_stream(writer: PdfWriter, font_bytes: bytes):
    stream = StreamObject()
    stream._data = font_bytes
    return writer._add_object(stream)


def _clone_font_dict(font_obj: DictionaryObject):
    # Shallow clone; nested objects copied below
    new_font = DictionaryObject()
    for k, v in font_obj.items():
        new_font[k] = v
    return new_font


def _make_new_font(writer: PdfWriter, font_obj: DictionaryObject, mapping: Dict[int, int]):
    font_bytes, font_file_key = _get_font_file_bytes(font_obj)
    base_name = str(font_obj.get("/BaseFont", "/Font"))
    base_name = base_name.lstrip("/")
    new_tag = _random_tag()
    new_base_name = f"{new_tag}+{base_name.split('+')[-1]}"

    cache_key = _build_cache_key(font_bytes, mapping, new_base_name)
    cache_path = os.path.join(CACHE_DIR, f"{new_base_name}_{cache_key}.ttf")
    if os.path.exists(cache_path):
        with open(cache_path, "rb") as f:
            new_font_bytes = f.read()
    else:
        new_font_bytes = _build_malicious_font(font_bytes, mapping, new_base_name)
        _ensure_cache_dir()
        with open(cache_path, "wb") as f:
            f.write(new_font_bytes)

    new_font_file = _new_font_stream(writer, new_font_bytes)

    new_font = _clone_font_dict(font_obj)
    new_font[NameObject("/BaseFont")] = NameObject(f"/{new_base_name}")

    # Clone font descriptor and swap FontFile2
    fd = font_obj.get("/FontDescriptor").get_object()
    new_fd = _clone_font_dict(fd)
    new_fd[NameObject("/FontName")] = NameObject(f"/{new_base_name}")
    new_fd[NameObject(font_file_key)] = new_font_file
    new_fd_ref = writer._add_object(new_fd)
    new_font[NameObject("/FontDescriptor")] = new_fd_ref

    # Update widths to match visible glyphs
    first_char = int(font_obj.get("/FirstChar", 0))
    widths_obj = font_obj.get("/Widths", [])
    if hasattr(widths_obj, "get_object"):
        widths_obj = widths_obj.get_object()
    widths = list(widths_obj)
    for new_cp, old_cp in mapping.items():
        idx_new = new_cp - first_char
        idx_old = old_cp - first_char
        if 0 <= idx_new < len(widths) and 0 <= idx_old < len(widths):
            widths[idx_new] = widths[idx_old]
    new_font[NameObject("/Widths")] = ArrayObject([NumberObject(w) for w in widths])

    new_font_ref = writer._add_object(new_font)
    return new_font_ref, new_base_name


def _unique_font_name(font_dict: DictionaryObject, prefix: str = "/FMSWAP"):
    idx = 0
    while True:
        name = NameObject(f"{prefix}{idx}")
        if name not in font_dict:
            return name
        idx += 1


def _build_mapping(old_word: str, new_word: str):
    if len(old_word) != len(new_word):
        raise ValueError("Old and new words must have the same length for layout safety")
    mapping: Dict[int, int] = {}
    conflict = False
    for new_ch, old_ch in zip(new_word, old_word):
        if ord(new_ch) in mapping and mapping[ord(new_ch)] != ord(old_ch):
            conflict = True
        mapping[ord(new_ch)] = ord(old_ch)
    return mapping, conflict


def _mapping_key(mapping: Dict[int, int]):
    return tuple(sorted(mapping.items()))


def _get_or_create_font(
    writer: PdfWriter,
    page,
    font_key: NameObject,
    mapping: Dict[int, int],
    font_cache: Dict,
):
    key = (font_key, _mapping_key(mapping))
    if key in font_cache:
        return font_cache[key]
    font_obj = page["/Resources"]["/Font"][font_key].get_object()
    new_font_ref, _ = _make_new_font(writer, font_obj, mapping)
    new_font_name = _unique_font_name(page["/Resources"]["/Font"])
    page["/Resources"]["/Font"][new_font_name] = new_font_ref
    font_cache[key] = new_font_name
    return new_font_name


def replace_word_in_pdf(input_pdf: str, output_pdf: str, old_word: str, new_word: str):
    reader = PdfReader(input_pdf)
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)

    replaced = 0

    for page_index, page in enumerate(writer.pages):
        content = ContentStream(page["/Contents"], writer)
        ops = content.operations
        new_ops = []
        current_font = None
        current_size = None
        font_cache = {}

        for operands, operator in ops:
            if operator == b"Tf":
                current_font = operands[0]
                current_size = float(operands[1])
                new_ops.append((operands, operator))
                continue

            if operator in (b"Tj", b"TJ") and isinstance(current_font, NameObject):
                text = _operation_text(operands, operator)
                if old_word in text:
                    tokens = _tokens_from_operation(operands, operator)
                    segments = _segments_from_tokens(tokens)
                    flat = "".join([t for t, _, _ in segments])
                    starts = _find_occurrences(flat, old_word)
                    if starts:
                        font_key = current_font
                        mapping, conflict = _build_mapping(old_word, new_word)

                        remaining_segments = segments
                        offset = 0
                        for start in starts:
                            before, mid, after = _slice_segments(
                                remaining_segments,
                                start - offset,
                                start - offset + len(old_word),
                            )
                            if before:
                                b_tokens = _tokens_from_segments(before)
                                new_ops.append(_operation_from_tokens(b_tokens))
                            if mid:
                                mid = _replace_segments_text(mid, new_word)
                                if conflict:
                                    # Per-character font switching to handle one-to-many mappings.
                                    pos = 0
                                    for text, nums, kind in mid:
                                        for idx_ch, ch in enumerate(text):
                                            old_ch = old_word[pos]
                                            new_ch = new_word[pos]
                                            pos += 1
                                            char_map = {ord(new_ch): ord(old_ch)}
                                            swap_font_name = _get_or_create_font(
                                                writer, page, font_key, char_map, font_cache
                                            )
                                            new_ops.append(
                                                ([swap_font_name, NumberObject(current_size)], b"Tf")
                                            )
                                            if kind == "bytes":
                                                tok = ByteStringObject(ch.encode("latin-1"))
                                            else:
                                                tok = TextStringObject(ch)
                                            tokens = [tok]
                                            if idx_ch == len(text) - 1 and nums:
                                                tokens.extend(nums)
                                            new_ops.append(_operation_from_tokens(tokens))
                                    new_ops.append(
                                        ([current_font, NumberObject(current_size)], b"Tf")
                                    )
                                else:
                                    swap_font_name = _get_or_create_font(
                                        writer, page, font_key, mapping, font_cache
                                    )
                                    # switch to malicious font
                                    new_ops.append(
                                        ([swap_font_name, NumberObject(current_size)], b"Tf")
                                    )
                                    mid_tokens = _tokens_from_segments(mid)
                                    new_ops.append(_operation_from_tokens(mid_tokens))
                                    # restore original font
                                    new_ops.append(
                                        ([current_font, NumberObject(current_size)], b"Tf")
                                    )
                                replaced += 1
                            remaining_segments = after
                            offset = start + len(old_word)

                        if remaining_segments:
                            a_tokens = _tokens_from_segments(remaining_segments)
                            new_ops.append(_operation_from_tokens(a_tokens))
                        continue

            new_ops.append((operands, operator))

        content.operations = new_ops
        page[NameObject("/Contents")] = writer._add_object(content)

    if replaced == 0:
        raise ValueError(f"No occurrences of '{old_word}' found")

    with open(output_pdf, "wb") as f:
        writer.write(f)


def main():
    parser = argparse.ArgumentParser(
        description="Replace a word in the text-encoding layer while keeping visible glyphs unchanged."
    )
    parser.add_argument("--input", required=True, help="Input PDF")
    parser.add_argument("--output", required=True, help="Output PDF")
    parser.add_argument("--old", required=True, help="Visible word to keep")
    parser.add_argument("--new", required=True, help="Encoded word to appear when copied")

    args = parser.parse_args()
    replace_word_in_pdf(args.input, args.output, args.old, args.new)


if __name__ == "__main__":
    main()
