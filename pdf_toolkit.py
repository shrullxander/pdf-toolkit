#!/usr/bin/env python3
"""pdf-toolkit: a small offline CLI to merge, split, delete pages, reorder
pages, reverse page order, insert pages from another PDF, rotate
(uniformly or per page),
watermark, stamp, compress,
extract text from, encrypt, decrypt, list the outline of, and set metadata
on PDFs.

Usage:
    pdf_toolkit.py merge a.pdf b.pdf -o merged.pdf
    pdf_toolkit.py split input.pdf --pages 2-4 -o part.pdf
    pdf_toolkit.py delete-pages input.pdf --pages 2,4-5 -o trimmed.pdf
    pdf_toolkit.py reorder-pages input.pdf --order 3,1,2 -o reordered.pdf
    pdf_toolkit.py reverse-pages input.pdf [--pages 2-4] -o reversed.pdf
    pdf_toolkit.py insert-pages base.pdf insert.pdf --at 2 --pages 1,3-5 -o out.pdf
    pdf_toolkit.py rotate input.pdf --angle 90 -o rotated.pdf
    pdf_toolkit.py rotate-pages input.pdf --angles 1:90,2:-90,3-5:180 -o rotated.pdf
    pdf_toolkit.py watermark input.pdf --text DRAFT -o marked.pdf
    pdf_toolkit.py stamp input.pdf --text APPROVED -o stamped.pdf
    pdf_toolkit.py compress input.pdf -o smaller.pdf
    pdf_toolkit.py extract-text input.pdf [--pages 1-2] [--out text.txt]
    pdf_toolkit.py extract-text input.pdf --per-page [--out-dir pages/]
    pdf_toolkit.py extract-images input.pdf [--pages 1-2] [--out-dir images/]
    pdf_toolkit.py encrypt input.pdf --password secret -o locked.pdf
    pdf_toolkit.py decrypt locked.pdf --password secret -o plain.pdf
    pdf_toolkit.py info input.pdf
    pdf_toolkit.py toc input.pdf [--json]
    pdf_toolkit.py metadata input.pdf [--title T] [--author A] [--clear] -o out.pdf

Requires Python 3.10+, pypdf, and reportlab for the watermark/stamp commands
(see requirements.txt).
No network access, no credentials, no telemetry.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import math
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

# Keep stderr clean: pypdf logs noisy warnings (e.g. "invalid pdf header")
# for files we already report with a single clean error line.
logging.getLogger("pypdf").setLevel(logging.ERROR)

try:
    from pypdf import PdfReader, PdfWriter, Transformation
    from pypdf.errors import PdfReadError
    from pypdf.generic import FloatObject, NameObject, NumberObject
except ImportError:  # pragma: no cover
    sys.stderr.write(
        "error: pypdf is not installed. Install it with:\n"
        "    pip install -r requirements.txt\n"
    )
    raise SystemExit(2)

__version__ = "1.17.0"


class ToolkitError(Exception):
    """A user-facing error: print cleanly, exit non-zero, no traceback.

    exit_code defaults to 1; reorder-pages --order and insert-pages
    --at/--pages validation use 2 (the argparse usage-error code),
    since a bad position/selection is a bad command line rather than
    a bad input file.
    """

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def _bounded_page_number(
    digits: str, page_count: int, exit_code: int = 1
) -> int:
    """int(digits) for a page number, without converting absurd input.

    FIX: a spec like --pages 999...9 (5000 digits) used to raise
    ValueError out of int() — Python refuses int conversions longer
    than 4300 digits — escaping as an uncaught traceback instead of
    the clean "error: ... out of range" every other bad spec gets.
    A number with more than 18 significant digits is out of range for
    any real document by inspection, so reject it before converting;
    leading zeros are stripped first so "000...001" still means page 1.
    """
    stripped = digits.lstrip("0") or "0"
    if len(stripped) > 18:
        raise ToolkitError(
            f"page number out of range: document has {page_count} page(s)",
            exit_code=exit_code,
        )
    return int(stripped)


def parse_page_spec(
    spec: str, page_count: int, exit_code: int = 1
) -> list[int]:
    """Parse a 1-based page spec like "3", "2-4", or "1,3-5" into 0-based indices.

    Raises ToolkitError on bad syntax or out-of-range pages.
    """
    if not spec or not spec.strip():
        raise ToolkitError("empty --pages value", exit_code=exit_code)
    pages: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise ToolkitError(
                f"invalid page spec {spec!r}: empty element",
                exit_code=exit_code,
            )
        m = re.fullmatch(r"(\d+)-(\d+)", part)
        if m:
            start = _bounded_page_number(m.group(1), page_count, exit_code=exit_code)
            end = _bounded_page_number(m.group(2), page_count, exit_code=exit_code)
            if start < 1 or end < 1:
                raise ToolkitError(
                    f"invalid page range {part!r}: page numbers start at 1",
                    exit_code=exit_code,
                )
            if start > end:
                raise ToolkitError(
                    f"invalid page range {part!r}: start ({start}) > end ({end})",
                    exit_code=exit_code,
                )
            # Bounds-check BEFORE materialising the range: a spec like
            # "1-50000000" on a 2-page document used to allocate ~2 GB
            # and take ~13 s before the out-of-range error fired.
            if end > page_count:
                raise ToolkitError(
                    f"page {end} out of range: document has {page_count} page(s)",
                    exit_code=exit_code,
                )
            pages.extend(range(start - 1, end))
        elif re.fullmatch(r"\d+", part):
            num = _bounded_page_number(part, page_count, exit_code=exit_code)
            if num < 1:
                raise ToolkitError(
                    f"invalid page spec {spec!r}: page numbers start at 1",
                    exit_code=exit_code,
                )
            pages.append(num - 1)
        else:
            raise ToolkitError(
                f"invalid page spec {spec!r}: expected e.g. '3', '2-4', or '1,3-5'",
                exit_code=exit_code,
            )
    for idx in pages:
        if idx < 0 or idx >= page_count:
            raise ToolkitError(
                f"page {idx + 1} out of range: document has {page_count} page(s)",
                exit_code=exit_code,
            )
    # Preserve order, drop duplicates (e.g. "1,1-2").
    return list(dict.fromkeys(pages))


def load_reader(path: Path, *, allow_encrypted: bool = False) -> PdfReader:
    """Open a PDF, raising clean ToolkitErrors for common problems.

    With allow_encrypted=True (the decrypt command only) an encrypted
    file is returned still locked: the caller must decrypt it before
    touching reader.pages, so the page-tree check is skipped here and
    must be forced by the caller after decrypting.
    """
    if not path.exists():
        raise ToolkitError(f"file not found: {path}")
    if not path.is_file():
        raise ToolkitError(f"not a file: {path}")
    try:
        reader = PdfReader(str(path))
    except PdfReadError as exc:
        raise ToolkitError(f"cannot read {path}: not a valid PDF ({exc})") from exc
    except OSError as exc:
        raise ToolkitError(f"cannot read {path}: {exc}") from exc
    if reader.is_encrypted and not allow_encrypted:
        raise ToolkitError(
            f"{path} is encrypted: pdf-toolkit does not support encrypted PDFs"
        )
    if allow_encrypted:
        return reader
    # pypdf resolves the page tree lazily: PdfReader() can succeed on a file
    # whose /Pages entry points at a missing/invalid object, and the error
    # would otherwise surface later as an uncaught traceback from
    # reader.pages in the commands below. Force the resolution here so a
    # broken page tree is reported with the same clean error as a bad file.
    try:
        len(reader.pages)
    except PdfReadError as exc:
        raise ToolkitError(f"cannot read {path}: not a valid PDF ({exc})") from exc
    return reader


def check_output(path: Path, force: bool, inputs: list[Path] | None = None) -> None:
    # Identity first: overwriting an input is refused even with --force,
    # and it is the more informative error when the file also exists.
    for src in inputs or []:
        try:
            same = path.resolve() == src.resolve()
        except OSError:
            same = path.absolute() == src.absolute()
        if not same and path.exists() and src.exists():
            # A hard link has a different path but the same inode:
            # resolve() alone missed it, so e.g. split --force with
            # the output hard-linked to the input overwrote (and
            # truncated) the input file itself.
            try:
                same = os.path.samefile(path, src)
            except OSError:
                same = False
        if same:
            raise ToolkitError(
                f"output {path} is the same file as input {src}: "
                "refusing to overwrite an input file"
            )
    # FIX: a directory (or FIFO/device/broken symlink) as the output
    # used to pass this check under --force and fail only at write
    # time — for the multi-file commands (extract-text --per-page,
    # extract-images) that left partial output behind: earlier files
    # were already written when a later target turned out to be a
    # directory. Refuse a non-regular-file output up front, before
    # anything is written, --force or not.
    if path.is_dir():
        raise ToolkitError(f"output is a directory: {path}")
    if (path.exists() or path.is_symlink()) and not path.is_file():
        raise ToolkitError(f"output is not a regular file: {path}")
    if path.exists() and not force:
        raise ToolkitError(
            f"output already exists: {path} (use --force to overwrite)"
        )
    if path.parent != Path("") and not path.parent.exists():
        raise ToolkitError(f"output directory does not exist: {path.parent}")


def write_pdf(writer: PdfWriter, output: Path) -> None:
    """Write the PDF atomically: temp file in the output directory,
    then os.replace() onto the target.

    FIX: this used to open the output directly with "wb", which
    truncates it before a single byte is written — so a failure
    mid-write (disk full, a writer error on a malformed page) left
    a partial/corrupt file behind and, under --force, destroyed the
    previous output even though the command failed. Writing to a
    sibling temp file first means a failed write leaves the old
    output (or no output) untouched and no partial file behind.
    A symlinked output keeps its old meaning (the link target is
    replaced, the link itself stays), and the replaced file keeps
    the previous file's permission bits; a brand-new output gets
    the usual 0o666 & ~umask, like open("wb") gave it.
    """
    target = output.resolve() if output.is_symlink() else output
    parent = target.parent if str(target.parent) else Path(".")
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(parent), prefix=f".{target.name}.", suffix=".tmp"
        )
        with os.fdopen(fd, "wb") as fh:
            writer.write(fh)
        if target.exists():
            mode = stat.S_IMODE(target.stat().st_mode)
        else:
            current_umask = os.umask(0)
            os.umask(current_umask)
            mode = 0o666 & ~current_umask
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, target)
        tmp_name = None
    except ToolkitError:
        raise
    except Exception as exc:
        raise ToolkitError(f"cannot write {output}: {exc}") from exc
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def cmd_merge(args: argparse.Namespace) -> int:
    # Load inputs BEFORE the output check: a missing input must report
    # "file not found", not "output already exists" when the output file
    # happens to exist too (was: check_output ran first and misreported it).
    writer = PdfWriter()
    readers: list[PdfReader] = []  # keep alive: pages read lazily from them
    total = 0
    for input_path in args.inputs:
        reader = load_reader(input_path)
        readers.append(reader)
        for page in reader.pages:
            writer.add_page(page)
        total += len(reader.pages)
        print(f"added {len(reader.pages)} page(s) from {input_path}")
    check_output(args.output, args.force, args.inputs)
    if total == 0:
        raise ToolkitError("nothing to merge: all inputs are empty PDFs")
    write_pdf(writer, args.output)
    print(f"merged {len(args.inputs)} file(s), {total} page(s) -> {args.output}")
    return 0


def cmd_split(args: argparse.Namespace) -> int:
    # Load the input before the output check (see cmd_merge): a missing
    # input must report "file not found", not "output already exists".
    reader = load_reader(args.input)
    # Validate --pages BEFORE the output check: an out-of-range page is
    # the real problem, and must not be hidden behind "output already
    # exists" when the output happens to exist too (same class of bug
    # as the missing-input ordering fixed in cmd_merge).
    indices = parse_page_spec(args.pages, len(reader.pages))
    check_output(args.output, args.force, [args.input])
    writer = PdfWriter()
    for idx in indices:
        writer.add_page(reader.pages[idx])
    write_pdf(writer, args.output)
    print(
        f"split {len(indices)} page(s) ({args.pages}) from {args.input} "
        f"-> {args.output}"
    )
    return 0


def cmd_delete_pages(args: argparse.Namespace) -> int:
    """Delete selected pages, keeping the rest in original order.

    The complement of split: --pages names the pages to remove
    (same 1-based spec, duplicates dropped). Deleting every page
    is refused — it would write a 0-page PDF, which every other
    command in this tool treats as empty/useless. Document
    metadata is carried over unchanged.
    """
    # Load the input and validate --pages (including the
    # delete-everything refusal) BEFORE the output check, like
    # cmd_split: the real problem must not hide behind "output
    # already exists".
    reader = load_reader(args.input)
    if len(reader.pages) == 0:
        raise ToolkitError("nothing to delete: input is an empty PDF")
    indices = parse_page_spec(args.pages, len(reader.pages))
    if len(indices) >= len(reader.pages):
        raise ToolkitError(
            f"refusing to delete all {len(reader.pages)} page(s): "
            "the output would be an empty PDF"
        )
    check_output(args.output, args.force, [args.input])
    delete_set = set(indices)
    writer = PdfWriter()
    for i, page in enumerate(reader.pages):
        if i not in delete_set:
            writer.add_page(page)
    meta = read_raw_metadata(reader)
    if meta:
        writer.add_metadata(meta)
    write_pdf(writer, args.output)
    remaining = len(reader.pages) - len(indices)
    print(
        f"deleted {len(indices)} page(s) ({args.pages}) from {args.input}, "
        f"{remaining} page(s) remain -> {args.output}"
    )
    return 0


def parse_order_spec(spec: str, page_count: int) -> list[int]:
    """Parse a reorder-pages --order spec into 0-based page indices.

    The spec must be a strict permutation of the document's pages:
    every page exactly once. Items are single pages ("3"), inclusive
    ranges in either direction ("1-3" or "3-1"), comma-separated
    ("3,1-2"), or the shortcut "reverse" for the whole document
    back to front. Duplicates, missing pages, out-of-range pages,
    and bad syntax are all refused with exit code 2 (a usage error:
    the command line is wrong, not the input file) — silently
    dropping or duplicating a page in a reorder would corrupt the
    document's contents without the user noticing.
    """
    def fail(message: str) -> ToolkitError:
        return ToolkitError(message, exit_code=2)

    if not spec or not spec.strip():
        raise fail("empty --order value")
    if spec.strip().lower() == "reverse":
        return list(range(page_count - 1, -1, -1))
    pages: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise fail(f"invalid --order {spec!r}: empty element")
        m = re.fullmatch(r"(\d+)-(\d+)", part)
        if m:
            start = _bounded_page_number(m.group(1), page_count, exit_code=2)
            end = _bounded_page_number(m.group(2), page_count, exit_code=2)
            if start < 1 or end < 1:
                raise fail(
                    f"invalid page range {part!r}: page numbers start at 1"
                )
            # Bounds-check BEFORE materialising the range, like
            # parse_page_spec: "1-50000000" must fail fast, not
            # allocate a huge list first.
            for num in (start, end):
                if num > page_count:
                    raise fail(
                        f"page {num} out of range: "
                        f"document has {page_count} page(s)"
                    )
            step = 1 if end >= start else -1
            pages.extend(range(start - 1, end - 1 + step, step))
        elif re.fullmatch(r"\d+", part):
            num = _bounded_page_number(part, page_count, exit_code=2)
            if num < 1:
                raise fail(
                    f"invalid --order {spec!r}: page numbers start at 1"
                )
            if num > page_count:
                raise fail(
                    f"page {num} out of range: "
                    f"document has {page_count} page(s)"
                )
            pages.append(num - 1)
        else:
            raise fail(
                f"invalid --order {spec!r}: expected e.g. '3,1,2', "
                "'3,1-2', '3-1', or 'reverse'"
            )
    seen: set[int] = set()
    for idx in pages:
        if idx in seen:
            raise fail(
                f"invalid --order {spec!r}: page {idx + 1} appears "
                "more than once (every page must appear exactly once)"
            )
        seen.add(idx)
    missing = [i + 1 for i in range(page_count) if i not in seen]
    if missing:
        raise fail(
            f"invalid --order {spec!r}: missing page(s) "
            f"{','.join(str(n) for n in missing)} "
            "(every page must appear exactly once)"
        )
    return pages


def cmd_reorder_pages(args: argparse.Namespace) -> int:
    """Reorder a PDF's pages into an explicit new order.

    --order names every page exactly once, in its new position
    (see parse_order_spec); "reverse" flips the whole document.
    Document metadata is carried over unchanged, like delete-pages.
    """
    # Load the input and validate --order BEFORE the output check,
    # like cmd_delete_pages: the real problem must not hide behind
    # "output already exists".
    reader = load_reader(args.input)
    if len(reader.pages) == 0:
        raise ToolkitError("nothing to reorder: input is an empty PDF")
    indices = parse_order_spec(args.order, len(reader.pages))
    check_output(args.output, args.force, [args.input])
    writer = PdfWriter()
    for idx in indices:
        writer.add_page(reader.pages[idx])
    meta = read_raw_metadata(reader)
    if meta:
        writer.add_metadata(meta)
    write_pdf(writer, args.output)
    print(
        f"reordered {len(indices)} page(s) ({args.order}) "
        f"from {args.input} -> {args.output}"
    )
    return 0


def cmd_reverse_pages(args: argparse.Namespace) -> int:
    """Reverse a PDF's page order, whole document or a subset.

    Without --pages the whole document is flipped back to front
    (the shortcut for reorder-pages --order reverse). With
    --pages, only the selected page SLOTS change: the pages
    occupying those positions are reversed among themselves and
    every unselected page stays exactly where it was — so
    --pages 2-4 on a 5-page document gives 1,4,3,2,5 and
    --pages 1,3,5 gives 5,2,3,4,1. The slots are the selected
    positions in ascending order, so the order pages are listed
    in the spec does not matter (--pages 5,1 reverses slots 1
    and 5, like --pages 1,5); duplicates count once, as in every
    --pages spec. Reversing a single selected page is a no-op
    copy. Document metadata is carried over unchanged, like
    delete/reorder-pages. An empty PDF is refused, and a bad
    --pages (including an explicit --pages "") is rejected
    before the output check, so no partial output is left.
    """
    # Load the input and validate --pages BEFORE the output check,
    # like cmd_reorder_pages: the real problem must not hide behind
    # "output already exists".
    reader = load_reader(args.input)
    page_count = len(reader.pages)
    if page_count == 0:
        raise ToolkitError("nothing to reverse: input is an empty PDF")
    if args.pages is not None:  # --pages "" must error, not mean all (see cmd_rotate)
        slots = sorted(parse_page_spec(args.pages, page_count))
    else:
        slots = list(range(page_count))
    check_output(args.output, args.force, [args.input])
    order = list(range(page_count))
    for slot, source in zip(slots, reversed(slots)):
        order[slot] = source
    writer = PdfWriter()
    try:
        for idx in order:
            writer.add_page(reader.pages[idx])
        meta = read_raw_metadata(reader)
        if meta:
            writer.add_metadata(meta)
    except Exception as exc:
        raise ToolkitError(
            f"cannot reverse pages of {args.input}: {exc}"
        ) from exc
    write_pdf(writer, args.output)
    if args.pages is not None:
        print(
            f"reversed {len(slots)} selected page(s) ({args.pages}) "
            f"in {args.input} -> {args.output}"
        )
    else:
        print(
            f"reversed {page_count} page(s) from {args.input} "
            f"-> {args.output}"
        )
    return 0


def parse_insert_at(value: str, base_count: int) -> int:
    """Parse insert-pages --at: a 1-based insertion position.

    --at N puts the inserted pages immediately before the base
    document's current page N, so --at 1 prepends and
    --at <page count + 1> appends after the last page. Anything
    outside 1..count+1 (or not a plain integer) is refused with
    exit code 2, like a bad reorder-pages --order: the command
    line is wrong, not the input file.
    """
    def fail(message: str) -> ToolkitError:
        return ToolkitError(message, exit_code=2)

    text = value.strip()
    if not re.fullmatch(r"\d+", text):
        raise fail(
            f"invalid --at {value!r}: expected a 1-based position, "
            f"1 to {base_count + 1} for a {base_count}-page document "
            f"(--at {base_count + 1} appends at the end)"
        )
    # Bound the conversion like _bounded_page_number: a 5000-digit
    # --at must fail cleanly, not raise ValueError out of int().
    stripped = text.lstrip("0") or "0"
    if len(stripped) > 18:
        raise fail(
            f"invalid --at: position out of range: base document has "
            f"{base_count} page(s), valid positions are "
            f"1 to {base_count + 1}"
        )
    num = int(stripped)
    if num < 1 or num > base_count + 1:
        raise fail(
            f"invalid --at {num}: position out of range: base document "
            f"has {base_count} page(s), valid positions are "
            f"1 to {base_count + 1} (--at {base_count + 1} appends "
            "at the end)"
        )
    return num


def cmd_insert_pages(args: argparse.Namespace) -> int:
    """Insert pages from another PDF into a base PDF at a position.

    --at is 1-based: the inserted pages land immediately before the
    base's current page N (--at 1 prepends, --at count+1 appends).
    --pages selects which pages of the insert file to take, with
    the usual spec syntax ('1,3-5', order kept, duplicates dropped);
    without --pages every page of the insert file is inserted. A
    bad --at or --pages exits 2 and writes nothing. The base
    document's metadata is carried over, like delete/reorder-pages;
    an empty base is allowed (--at 1 is then the only position),
    but an empty insert file has nothing to insert and is refused.
    """
    # Load both inputs and validate --at/--pages BEFORE the output
    # check, like cmd_reorder_pages: the real problem must not hide
    # behind "output already exists", and no partial output is left.
    base = load_reader(args.input)
    insert = load_reader(args.insert)
    if len(insert.pages) == 0:
        raise ToolkitError(
            f"nothing to insert: {args.insert} is an empty PDF"
        )
    at = parse_insert_at(args.at, len(base.pages))
    if args.pages is not None:
        indices = parse_page_spec(
            args.pages, len(insert.pages), exit_code=2
        )
    else:
        indices = list(range(len(insert.pages)))
    check_output(args.output, args.force, [args.input, args.insert])
    writer = PdfWriter()
    try:
        for page in base.pages[:at - 1]:
            writer.add_page(page)
        for idx in indices:
            writer.add_page(insert.pages[idx])
        for page in base.pages[at - 1:]:
            writer.add_page(page)
        meta = read_raw_metadata(base)
        if meta:
            writer.add_metadata(meta)
    except Exception as exc:
        raise ToolkitError(
            f"cannot insert pages from {args.insert} into "
            f"{args.input}: {exc}"
        ) from exc
    write_pdf(writer, args.output)
    total = len(base.pages) + len(indices)
    selection = f" ({args.pages})" if args.pages is not None else ""
    print(
        f"inserted {len(indices)} page(s){selection} from {args.insert} "
        f"at position {at} into {args.input} "
        f"({total} page(s) total) -> {args.output}"
    )
    return 0


def cmd_rotate(args: argparse.Namespace) -> int:
    # Load the input before the output check (see cmd_merge): a missing
    # input must report "file not found", not "output already exists".
    reader = load_reader(args.input)
    if len(reader.pages) == 0:
        # Merge refuses an empty PDF ("nothing to merge"); rotating one
        # used to silently write a 0-page PDF and exit 0 instead.
        raise ToolkitError("nothing to rotate: input is an empty PDF")
    # FIX: `if args.pages:` treated an explicit --pages "" as "no
    # selection" and silently selected ALL pages (rotating/watermarking/
    # stamping/extracting the whole document). An empty selection must
    # reach parse_page_spec, which rejects it — same for the other
    # optional---pages commands below; insert-pages already did this.
    if args.pages is not None:
        # Validate --pages BEFORE the output check (see cmd_split).
        indices = parse_page_spec(args.pages, len(reader.pages))
    else:
        indices = list(range(len(reader.pages)))
    check_output(args.output, args.force, [args.input])
    writer = PdfWriter()
    rotate_set = set(indices)
    for i, page in enumerate(reader.pages):
        if i in rotate_set:
            page.rotate(args.angle)  # clockwise, multiple of 90
        writer.add_page(page)
    write_pdf(writer, args.output)
    print(
        f"rotated {len(indices)} page(s) by {args.angle} degrees clockwise "
        f"-> {args.output}"
    )
    return 0


def parse_angles_spec(spec: str, page_count: int) -> dict[int, int]:
    """Parse a rotate-pages --angles spec into {0-based page: angle}.

    Items are comma-separated "<pages>:<angle>" pairs, where <pages>
    is a single page ("1"), an inclusive forward range ("3-5"), or
    "all", and <angle> is a multiple of 90 degrees clockwise —
    negative and over-360 values are allowed and normalised into
    0/90/180/270 (so -90 means 270, 450 means 90, 360 means no
    turn). Unlike rotate's single uniform --angle, each page gets
    its OWN angle: "1:90,2:-90,3-5:180" turns page 1 a quarter
    clockwise, page 2 a quarter anticlockwise, and pages 3-5 half
    a turn; pages not named keep their current rotation. If a page
    is named more than once the LAST item wins (it does not
    accumulate), so "all:90,2:180" turns everything 90 except
    page 2, which turns 180. Bad syntax, a non-multiple-of-90
    angle, and out-of-range pages are refused with exit code 2
    (a usage error, like a bad reorder-pages --order).
    """
    def fail(message: str) -> ToolkitError:
        return ToolkitError(message, exit_code=2)

    if not spec or not spec.strip():
        raise fail("empty --angles value")
    angles: dict[int, int] = {}
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise fail(f"invalid --angles {spec!r}: empty element")
        pages_text, sep, angle_text = part.partition(":")
        pages_text = pages_text.strip()
        angle_text = angle_text.strip()
        if not sep or ":" in angle_text or not pages_text or not angle_text:
            raise fail(
                f"invalid --angles {spec!r}: expected e.g. "
                "'1:90', '2:-90', '3-5:180', or 'all:90'"
            )
        if not re.fullmatch(r"[+-]?\d+", angle_text):
            raise fail(
                f"invalid angle {angle_text!r} in --angles {spec!r}: "
                "expected a multiple of 90, e.g. '90', '-90', or '180'"
            )
        # Bound the conversion like _bounded_page_number: a
        # 5000-digit angle must fail cleanly, not raise ValueError
        # out of int() (Python's 4300-digit conversion limit).
        significant = angle_text.lstrip("+-").lstrip("0") or "0"
        if len(significant) > 18:
            raise fail(
                f"invalid angle in --angles {spec!r}: angle out of range"
            )
        angle = int(angle_text)
        if angle % 90 != 0:
            raise fail(
                f"invalid angle {angle} in --angles {spec!r}: "
                "must be a multiple of 90 degrees"
            )
        normalised = angle % 360
        if pages_text.lower() == "all":
            indices = list(range(page_count))
        else:
            m = re.fullmatch(r"(\d+)-(\d+)", pages_text)
            if m:
                start = _bounded_page_number(
                    m.group(1), page_count, exit_code=2)
                end = _bounded_page_number(
                    m.group(2), page_count, exit_code=2)
                if start < 1 or end < 1:
                    raise fail(
                        f"invalid page range {pages_text!r}: "
                        "page numbers start at 1"
                    )
                if start > end:
                    raise fail(
                        f"invalid page range {pages_text!r}: "
                        f"start ({start}) > end ({end})"
                    )
                # Bounds-check BEFORE materialising the range, like
                # parse_page_spec: "1-50000000:90" must fail fast.
                if end > page_count:
                    raise fail(
                        f"page {end} out of range: document has "
                        f"{page_count} page(s)"
                    )
                indices = list(range(start - 1, end))
            elif re.fullmatch(r"\d+", pages_text):
                num = _bounded_page_number(
                    pages_text, page_count, exit_code=2)
                if num < 1:
                    raise fail(
                        f"invalid --angles {spec!r}: "
                        "page numbers start at 1"
                    )
                if num > page_count:
                    raise fail(
                        f"page {num} out of range: document has "
                        f"{page_count} page(s)"
                    )
                indices = [num - 1]
            else:
                raise fail(
                    f"invalid --angles {spec!r}: expected e.g. "
                    "'1:90', '2:-90', '3-5:180', or 'all:90'"
                )
        for idx in indices:
            angles[idx] = normalised  # last item naming a page wins
    return angles


def cmd_rotate_pages(args: argparse.Namespace) -> int:
    """Rotate each named page by its own angle (see parse_angles_spec).

    The per-page counterpart of rotate's one uniform angle: pages
    not named in --angles keep their current rotation, angles are
    relative clockwise turns normalised to 0/90/180/270, and a page
    named twice takes the last angle given. Document metadata is
    carried over unchanged, like delete/reorder/insert-pages.
    """
    # Load the input and validate --angles BEFORE the output check,
    # like cmd_reorder_pages: the real problem must not hide behind
    # "output already exists", and no partial output is left.
    reader = load_reader(args.input)
    if len(reader.pages) == 0:
        raise ToolkitError("nothing to rotate: input is an empty PDF")
    angles = parse_angles_spec(args.angles, len(reader.pages))
    check_output(args.output, args.force, [args.input])
    writer = PdfWriter()
    turned = 0
    for i, page in enumerate(reader.pages):
        try:
            if i in angles:
                angle = angles[i]
                # Set /Rotate directly instead of page.rotate(angle):
                # rotate() just adds, so turning a 90-degree page by
                # -90 (normalised 270) left /Rotate 360 instead of 0.
                # The relative turn is the same, but a named page
                # always ends canonicalised into [0, 360).
                new_rotation = (float(page.rotation) + angle) % 360
                page[NameObject("/Rotate")] = (
                    NumberObject(int(new_rotation))
                    if new_rotation.is_integer()
                    else FloatObject(new_rotation)
                )
                if angle:
                    turned += 1
            writer.add_page(page)
        except Exception as exc:
            raise ToolkitError(
                f"cannot rotate page {i + 1} of {args.input}: {exc}"
            ) from exc
    meta = read_raw_metadata(reader)
    if meta:
        writer.add_metadata(meta)
    write_pdf(writer, args.output)
    print(
        f"rotated {turned} page(s) by per-page angles ({args.angles}) "
        f"-> {args.output}"
    )
    return 0


def cmd_extract_text(args: argparse.Namespace) -> int:
    if args.out and args.per_page:
        raise ToolkitError(
            "cannot combine --out with --per-page "
            "(use --out-dir to choose the per-page output directory)"
        )
    if args.out_dir is not None and not args.per_page:
        raise ToolkitError("--out-dir requires --per-page")
    if args.force and not args.out and not args.per_page:
        # --force only guards an output file; with text going to stdout
        # it used to be silently ignored.
        raise ToolkitError(
            "--force needs --out or --per-page "
            "(there is no output file to overwrite)"
        )
    reader = load_reader(args.input)
    if len(reader.pages) == 0:
        # Every other output-producing command refuses an empty PDF;
        # extract-text used to exit 0 and write a file holding just
        # a newline (or print a blank line), silently succeeding on
        # a document with nothing in it.
        raise ToolkitError("nothing to extract: input is an empty PDF")
    if args.pages is not None:  # --pages "" must error, not mean all (see cmd_rotate)
        indices = parse_page_spec(args.pages, len(reader.pages))
    else:
        indices = list(range(len(reader.pages)))
    if args.per_page:
        return extract_text_per_page(args, reader, indices)
    if args.out:
        # FIX (was: this check ran AFTER the extraction loop below, so a
        # corrupt page reported "cannot extract text" and hid the real
        # problem when the output already existed — the same error-hiding
        # class fixed for merge/split/rotate/metadata. Validate the
        # output before doing the work, like every other command does.
        check_output(args.out, args.force, [args.input])
    chunks: list[str] = []
    for idx in indices:
        try:
            page = reader.pages[idx]
            text = page.extract_text() or ""
        except Exception as exc:
            # A corrupt content stream can raise anything (e.g. ValueError
            # from base64 decoding) — report it as one clean error line,
            # never a traceback.
            raise ToolkitError(
                f"cannot extract text from page {idx + 1} of {args.input}: {exc}"
            ) from exc
        chunks.append(text)
    # Join page texts with a blank line; keep a trailing newline when writing.
    result = "\n\n".join(chunk.rstrip("\n") for chunk in chunks)
    if args.out:
        try:
            args.out.write_text(result + "\n", encoding="utf-8")
        except OSError as exc:
            raise ToolkitError(f"cannot write {args.out}: {exc}") from exc
        print(f"extracted {len(indices)} page(s) -> {args.out}")
    else:
        sys.stdout.write(result + "\n")
    return 0


def extract_text_per_page(
    args: argparse.Namespace, reader: PdfReader, indices: list[int]
) -> int:
    """Write one "<stem>-page-<N>.txt" per selected page into --out-dir."""
    out_dir = args.out_dir or Path(".")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ToolkitError(
            f"cannot create output directory {out_dir}: {exc}"
        ) from exc
    if not out_dir.is_dir():
        raise ToolkitError(f"output directory is not a directory: {out_dir}")
    targets = [
        (idx, out_dir / f"{args.input.stem}-page-{idx + 1}.txt")
        for idx in indices
    ]
    # Validate every target BEFORE extracting or writing anything, so a
    # refusal (existing file, output == input) leaves no partial output.
    for _, target in targets:
        check_output(target, args.force, [args.input])
    # Extract all pages first, then write: a corrupt page aborts before
    # any file is written, instead of leaving a half-filled directory.
    texts: list[str] = []
    for idx, _ in targets:
        try:
            text = reader.pages[idx].extract_text() or ""
        except Exception as exc:
            raise ToolkitError(
                f"cannot extract text from page {idx + 1} of {args.input}: {exc}"
            ) from exc
        texts.append(text)
    for (idx, target), text in zip(targets, texts):
        try:
            target.write_text(text.rstrip("\n") + "\n", encoding="utf-8")
        except OSError as exc:
            raise ToolkitError(f"cannot write {target}: {exc}") from exc
        print(f"extracted page {idx + 1} -> {target}")
    print(f"extracted {len(indices)} page(s) -> {out_dir}")
    return 0


def image_extension(data: bytes, name: str) -> str:
    """Detect an image file extension from the image bytes' magic number.

    pypdf hands back the image re-encoded as a standalone file (a JPEG
    stays a JPEG, a PNG is rebuilt as a PNG), so the magic bytes are
    reliable for the common formats. If they match nothing known, fall
    back to the extension pypdf recorded in the image's own name (it
    appends one from the filters it saw, e.g. ".png"); anything else is
    written as ".bin" rather than guessed at.
    """
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return ".gif"
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return ".tif"
    if data[4:8] == b"ftypjp2" or data.startswith(b"\x00\x00\x00\x0cjP  "):
        return ".jp2"
    suffix = Path(name).suffix.lower()
    if suffix and re.fullmatch(r"\.[a-z0-9]{2,5}", suffix):
        return suffix
    return ".bin"


def cmd_extract_images(args: argparse.Namespace) -> int:
    """Extract the embedded images of selected pages into separate files.

    One file per image, named "<stem>-page-<N>-img-<M><ext>" in --out-dir
    (default: the current directory, created if missing). The extension
    comes from the image data itself (see image_extension). Images are
    extracted exactly as stored in the PDF — no re-encoding, no
    downsampling — so a JPEG comes out a JPEG and a PNG a PNG. An image
    drawn twice on one page is one XObject, so it is extracted once;
    the same image on two pages is extracted once per page.

    Like extract-text --per-page, everything is read and validated
    before anything is written: a refusal (existing file, output ==
    input, unreadable image) leaves no partial output. A PDF with no
    images on the selected pages is not an error — it prints "no images
    found" and exits 0, like extract-text on a textless PDF prints
    nothing and exits 0.
    """
    reader = load_reader(args.input)
    if len(reader.pages) == 0:
        raise ToolkitError("nothing to extract images from: input is an empty PDF")
    if args.pages is not None:  # --pages "" must error, not mean all (see cmd_rotate)
        indices = parse_page_spec(args.pages, len(reader.pages))
    else:
        indices = list(range(len(reader.pages)))
    # Read all images first: listing them can raise on an exotic image
    # (e.g. an unsupported filter), and that must fail before the
    # output directory is created or any file is written.
    found: list[tuple[int, int, bytes, str]] = []
    for idx in indices:
        try:
            images = reader.pages[idx].images
        except Exception as exc:
            raise ToolkitError(
                f"cannot list images on page {idx + 1} of {args.input}: {exc}"
            ) from exc
        for num, image in enumerate(images, start=1):
            try:
                data = image.data
            except Exception as exc:
                raise ToolkitError(
                    f"cannot extract image {num} from page {idx + 1} "
                    f"of {args.input}: {exc}"
                ) from exc
            found.append((idx, num, data, image_extension(data, image.name)))
    if not found:
        print(f"no images found in {args.input}")
        return 0
    out_dir = args.out_dir or Path(".")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ToolkitError(
            f"cannot create output directory {out_dir}: {exc}"
        ) from exc
    if not out_dir.is_dir():
        raise ToolkitError(f"output directory is not a directory: {out_dir}")
    targets = [
        (idx, num, out_dir / f"{args.input.stem}-page-{idx + 1}-img-{num}{ext}")
        for idx, num, _, ext in found
    ]
    # Validate every target BEFORE writing anything, so a refusal leaves
    # no partial output (same convention as extract-text --per-page).
    for _, _, target in targets:
        check_output(target, args.force, [args.input])
    for (_, _, data, _), (idx, num, target) in zip(found, targets):
        try:
            target.write_bytes(data)
        except OSError as exc:
            raise ToolkitError(f"cannot write {target}: {exc}") from exc
        print(f"extracted page {idx + 1} image {num} -> {target}")
    print(f"extracted {len(found)} image(s) from {len(indices)} page(s) -> {out_dir}")
    return 0


def parse_hex_color(value: str) -> tuple[float, float, float]:
    """Parse an RRGGBB hex colour (with or without a leading '#')."""
    text = value.lstrip("#")
    if len(text) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in text):
        raise ToolkitError(
            f"invalid --color {value!r}: expected 6 hex digits, e.g. '808080'"
        )
    return tuple(int(text[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def build_watermark_page(
    width: float, height: float, text: str, opacity: float,
    angle: float, font_size: float,
    color: tuple[float, float, float],
):
    """Render one watermark overlay page with reportlab (imported lazily:
    only the watermark command needs it, the rest of the tool runs on
    pypdf alone)."""
    try:
        from reportlab.pdfgen import canvas
    except ImportError as exc:  # pragma: no cover - exercised by missing-dep runs
        raise ToolkitError(
            "watermark needs reportlab: pip install -r requirements.txt"
        ) from exc
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(width, height))
    c.saveState()
    c.setFillAlpha(opacity)
    c.setFillColorRGB(*color)
    c.setFont("Helvetica-Bold", font_size)
    c.translate(width / 2, height / 2)
    c.rotate(angle)
    c.drawCentredString(0, 0, text)
    c.restoreState()
    c.showPage()
    c.save()
    buf.seek(0)
    return PdfReader(buf).pages[0]


STAMP_POSITIONS = (
    "top-left", "top-center", "top-right",
    "center",
    "bottom-left", "bottom-center", "bottom-right",
)


def visible_box(page) -> tuple[float, float, float, float]:
    """(left, bottom, width, height) of the page area a viewer shows.

    That is the crop box (which defaults to the media box). Its
    origin is not always (0, 0): a page can carry e.g.
    /MediaBox [100 100 712 892], and an overlay merged at the
    default origin then lands 100 pt left/below where it should be
    — off-centre, partly outside the visible page. Callers build
    the overlay at (width, height) and translate it by
    (left, bottom) when merging. A page without a /MediaBox raises
    ValueError out of pypdf here; callers wrap it in a clean error
    naming the page.
    """
    box = page.cropbox
    left, bottom = float(box.left), float(box.bottom)
    width, height = float(box.width), float(box.height)
    if width <= 0 or height <= 0:
        raise ValueError(f"page box has no area: {width} x {height}")
    return left, bottom, width, height


def build_stamp_page(
    width: float, height: float, text: str, opacity: float,
    font_size: float, color: tuple[float, float, float],
    position: str,
):
    """Render one stamp overlay page with reportlab (imported lazily,
    like the watermark overlay: only watermark/stamp need it).

    The stamp is horizontal bold text inside a rounded rectangle
    outline, inset 36 pt (half an inch) from the page edges at the
    chosen position. Raises ToolkitError if the boxed text cannot
    fit the page width at the given font size, instead of silently
    clipping it off the edge.
    """
    try:
        from reportlab.pdfbase.pdfmetrics import stringWidth
        from reportlab.pdfgen import canvas
    except ImportError as exc:  # pragma: no cover - missing-dep runs
        raise ToolkitError(
            "stamp needs reportlab: pip install -r requirements.txt"
        ) from exc
    margin = 36.0
    pad_x = font_size * 0.6
    pad_y = font_size * 0.35
    text_w = stringWidth(text, "Helvetica-Bold", font_size)
    box_w = text_w + 2 * pad_x
    box_h = font_size + 2 * pad_y
    if box_w > width - 2 * margin or box_h > height - 2 * margin:
        raise ToolkitError(
            f"stamp text {text!r} at font size {font_size:g} does not "
            f"fit a {width:g} x {height:g} pt page: "
            "shorten --text or reduce --font-size"
        )
    if position.endswith("left"):
        x = margin
    elif position.endswith("right"):
        x = width - margin - box_w
    else:  # top-center, center, bottom-center
        x = (width - box_w) / 2
    if position.startswith("top"):
        y = height - margin - box_h
    elif position.startswith("bottom"):
        y = margin
    else:  # center
        y = (height - box_h) / 2
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(width, height))
    c.saveState()
    c.setFillAlpha(opacity)
    c.setStrokeAlpha(opacity)
    c.setFillColorRGB(*color)
    c.setStrokeColorRGB(*color)
    c.setLineWidth(max(1.0, font_size / 12))
    c.roundRect(x, y, box_w, box_h, font_size * 0.2, stroke=1, fill=0)
    c.setFont("Helvetica-Bold", font_size)
    c.drawCentredString(x + box_w / 2, y + box_h / 2 - font_size * 0.35, text)
    c.restoreState()
    c.showPage()
    c.save()
    buf.seek(0)
    return PdfReader(buf).pages[0]


def cmd_stamp(args: argparse.Namespace) -> int:
    """Stamp boxed text (e.g. APPROVED) on selected pages of a PDF.

    Unlike the diagonal, translucent watermark, a stamp is
    horizontal, opaque by default, and boxed, placed at a corner,
    edge-centre, or the centre of the visible page (36 pt inset).
    Original text and page count are preserved; only the selected
    pages are stamped.
    """
    if not args.text.strip():
        raise ToolkitError("--text must not be empty")
    if not (math.isfinite(args.opacity) and 0 < args.opacity <= 1):
        raise ToolkitError(
            f"invalid --opacity {args.opacity}: must be between 0 and 1"
        )
    if not (math.isfinite(args.font_size) and args.font_size > 0):
        raise ToolkitError(
            f"invalid --font-size {args.font_size}: must be greater than 0"
        )
    color = parse_hex_color(args.color)
    reader = load_reader(args.input)
    if len(reader.pages) == 0:
        raise ToolkitError("nothing to stamp: input is an empty PDF")
    if args.pages is not None:  # --pages "" must error, not mean all (see cmd_rotate)
        # Validate --pages BEFORE the output check (see cmd_split).
        indices = parse_page_spec(args.pages, len(reader.pages))
    else:
        indices = list(range(len(reader.pages)))
    check_output(args.output, args.force, [args.input])
    mark = set(indices)
    # One overlay per distinct visible box (see cmd_watermark).
    overlays: dict[tuple[float, float, float, float], object] = {}
    writer = PdfWriter()
    for i, page in enumerate(reader.pages):
        try:
            writer.add_page(page)
            if i in mark:
                box = visible_box(page)
                if box not in overlays:
                    overlays[box] = build_stamp_page(
                        box[2], box[3], args.text, args.opacity,
                        args.font_size, color, args.position,
                    )
                writer.pages[i].merge_transformed_page(
                    overlays[box],  # type: ignore[arg-type]
                    Transformation().translate(box[0], box[1]),
                )
        except ToolkitError:
            raise
        except Exception as exc:
            raise ToolkitError(
                f"cannot stamp page {i + 1} of {args.input}: {exc}"
            ) from exc
    write_pdf(writer, args.output)
    print(
        f"stamped {len(indices)} page(s) with {args.text!r} "
        f"at {args.position} -> {args.output}"
    )
    return 0


def cmd_watermark(args: argparse.Namespace) -> int:
    """Overlay diagonal watermark text on selected pages of a PDF.

    The text is drawn on top of the page content, centred and rotated
    (default 45 degrees, 25% opacity, grey). Original text and page
    count are preserved; only the selected pages are marked.
    """
    if not args.text.strip():
        raise ToolkitError("--text must not be empty")
    if not (math.isfinite(args.opacity) and 0 < args.opacity <= 1):
        raise ToolkitError(
            f"invalid --opacity {args.opacity}: must be between 0 and 1"
        )
    if not math.isfinite(args.angle):
        raise ToolkitError(
            f"invalid --angle {args.angle}: must be a finite number"
        )
    if not (math.isfinite(args.font_size) and args.font_size > 0):
        raise ToolkitError(
            f"invalid --font-size {args.font_size}: must be greater than 0"
        )
    color = parse_hex_color(args.color)
    reader = load_reader(args.input)
    if len(reader.pages) == 0:
        raise ToolkitError("nothing to watermark: input is an empty PDF")
    if args.pages is not None:  # --pages "" must error, not mean all (see cmd_rotate)
        # Validate --pages BEFORE the output check (see cmd_split).
        indices = parse_page_spec(args.pages, len(reader.pages))
    else:
        indices = list(range(len(reader.pages)))
    check_output(args.output, args.force, [args.input])
    mark = set(indices)
    # One overlay per distinct visible box: pages in a document
    # usually share a size, so this avoids re-rendering the same
    # overlay. The box origin is part of the key because the overlay
    # is translated by it when merging (see visible_box).
    overlays: dict[tuple[float, float, float, float], object] = {}
    writer = PdfWriter()
    for i, page in enumerate(reader.pages):
        try:
            # Attach to the writer BEFORE merging: pypdf >= 7 refuses
            # merge_page/replace_contents on a page with no writer.
            writer.add_page(page)
            if i in mark:
                # A page without a /MediaBox raises ValueError out of
                # page.cropbox (pypdf: "Expected an array of four values
                # for /MediaBox, got NullObject"); report it as one clean
                # error naming the page, not a traceback.
                # FIX: the overlay used to be merged at the default
                # (0, 0) origin, so on a page whose box does not start
                # at (0, 0) — e.g. /MediaBox [100 100 712 892] — the
                # watermark landed shifted by the origin, off-centre
                # and partly outside the visible page. Build it at
                # the visible (crop) box size and translate it to the
                # box origin instead.
                box = visible_box(page)
                if box not in overlays:
                    overlays[box] = build_watermark_page(
                        box[2], box[3], args.text, args.opacity,
                        args.angle, args.font_size, color,
                    )
                writer.pages[i].merge_transformed_page(
                    overlays[box],  # type: ignore[arg-type]
                    Transformation().translate(box[0], box[1]),
                )
        except ToolkitError:
            raise
        except Exception as exc:
            raise ToolkitError(
                f"cannot watermark page {i + 1} of {args.input}: {exc}"
            ) from exc
    write_pdf(writer, args.output)
    print(
        f"watermarked {len(indices)} page(s) with {args.text!r} "
        f"-> {args.output}"
    )
    return 0


def cmd_compress(args: argparse.Namespace) -> int:
    """Rewrite a PDF through a fresh writer to shrink it, and report the
    size change.

    pypdf's writer only writes objects reachable from the pages (and
    metadata) it is given, so objects nothing references — leftovers
    from earlier edits, unused resources — are dropped, and content
    streams are written back compressed. Document metadata is carried
    over unchanged. With --remove-images, embedded images are dropped
    too: the biggest saving for image-heavy files, at the cost of the
    images themselves. Page count and text are preserved either way.

    An already-optimized file may shrink by nothing (or, rarely, grow
    by a few bytes of writer overhead); the size report says so either
    way instead of pretending a saving happened.
    """
    # Load the input before the output check (see cmd_merge): a missing
    # input must report "file not found", not "output already exists".
    reader = load_reader(args.input)
    if len(reader.pages) == 0:
        raise ToolkitError("nothing to compress: input is an empty PDF")
    check_output(args.output, args.force, [args.input])
    try:
        in_size = args.input.stat().st_size
    except OSError as exc:
        raise ToolkitError(f"cannot stat {args.input}: {exc}") from exc
    writer = PdfWriter()
    try:
        for page in reader.pages:
            writer.add_page(page)
        if args.remove_images:
            writer.remove_images()
        meta = read_raw_metadata(reader)
        if meta:
            writer.add_metadata(meta)
    except Exception as exc:
        # A malformed page (e.g. a stream that cannot be read) must fail
        # with one clean error line, never a traceback from writer internals.
        raise ToolkitError(
            f"cannot compress {args.input}: {exc}"
        ) from exc
    write_pdf(writer, args.output)
    try:
        out_size = args.output.stat().st_size
    except OSError as exc:
        raise ToolkitError(f"cannot stat {args.output}: {exc}") from exc
    saved = in_size - out_size
    pct = (saved / in_size * 100) if in_size else 0.0
    if saved >= 0:
        change = f"saved {saved} byte(s) ({pct:.1f}%)"
    else:
        change = f"grew by {-saved} byte(s) ({-pct:.1f}%)"
    removed = " (images removed)" if args.remove_images else ""
    print(
        f"compressed {args.input} ({in_size} byte(s)) -> {args.output} "
        f"({out_size} byte(s)): {change}{removed}"
    )
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    """Print a PDF's page count, file size, and document metadata.

    Only metadata fields that are actually present are shown — a PDF
    with no title simply has no "Title:" line, rather than an empty
    one. Metadata that cannot be read (a malformed /Info dictionary)
    is reported as unreadable instead of crashing.
    """
    reader = load_reader(args.input)
    try:
        size = args.input.stat().st_size
    except OSError as exc:
        raise ToolkitError(f"cannot stat {args.input}: {exc}") from exc
    print(f"{args.input}: {len(reader.pages)} page(s), {size} byte(s)")
    try:
        meta = reader.metadata
    except Exception:  # noqa: BLE001 - any malformed /Info is "unreadable"
        print("Metadata: unreadable")
        return 0
    if meta is None:
        return 0
    # Read each field separately: one malformed value (e.g. a /CreationDate
    # that is not a valid PDF date) used to raise out of this loop as an
    # uncaught traceback, killing `info` even though the other fields were
    # fine. A bad field is now skipped and reported instead.
    unreadable = False
    for label, attr in (
        ("Title", "title"),
        ("Author", "author"),
        ("Creator", "creator"),
        ("Producer", "producer"),
        ("Subject", "subject"),
        ("Keywords", "keywords"),
        ("Created", "creation_date"),
        ("Modified", "modification_date"),
    ):
        try:
            value = getattr(meta, attr)
        except Exception:  # noqa: BLE001 - one bad field must not kill the rest
            unreadable = True
            continue
        if value is None:
            continue
        text = str(value).strip()
        if text:
            print(f"{label}: {text}")
    if unreadable:
        print("Metadata: partially unreadable")
    return 0


def read_raw_metadata(reader: PdfReader) -> dict[str, str]:
    """Read the /Info dictionary as raw strings, for carrying metadata over
    to a rewritten file (cmd_metadata, cmd_compress).

    Reads the raw /Info values, not the parsed properties: the parsed
    creation_date is a datetime, and passing that through add_metadata
    would store str(datetime) — not a valid PDF date. The raw strings
    are valid as-is. A malformed /Info dictionary yields an empty dict.
    """
    info: dict[str, str] = {}
    try:
        meta = reader.metadata
    except Exception:  # noqa: BLE001 - malformed /Info: start from empty
        return info
    if meta is None:
        return info
    for key in (
        "/Title", "/Author", "/Creator", "/Producer",
        "/Subject", "/Keywords", "/CreationDate", "/ModDate",
    ):
        try:
            value = meta.get(key)
        except Exception:  # noqa: BLE001 - one bad entry: skip it
            continue
        if value is not None:
            info[key] = str(value)
    return info


def cmd_metadata(args: argparse.Namespace) -> int:
    """Set document metadata fields (title, author, ...) on a copy of a PDF.

    Without --clear, existing metadata is preserved and only the given
    fields are replaced (creation/modification dates and producer carry
    over untouched). An empty-string value clears that one field.
    With --clear, all document metadata is stripped first; fields given
    alongside --clear are then set on the clean slate. Note pypdf always
    stamps /Producer on files it writes, so a "cleared" PDF still carries
    "Producer: pypdf" — see the README.
    """
    fields = {
        "/Title": args.title,
        "/Author": args.author,
        "/Subject": args.subject,
        "/Keywords": args.keywords,
        "/Creator": args.creator,
    }
    given = {key: value for key, value in fields.items() if value is not None}
    if not given and not args.clear:
        raise ToolkitError(
            "nothing to set: pass --title, --author, --subject, "
            "--keywords, --creator, or --clear"
        )
    # Load the input before the output check (see cmd_merge): a missing
    # input must report "file not found", not "output already exists".
    reader = load_reader(args.input)
    if len(reader.pages) == 0:
        # Merge/rotate/compress/watermark all refuse an empty PDF;
        # metadata used to silently write a 0-page PDF and exit 0.
        raise ToolkitError(
            "nothing to set metadata on: input is an empty PDF"
        )
    check_output(args.output, args.force, [args.input])
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    info: dict[str, str] = {}
    if not args.clear:
        info = read_raw_metadata(reader)
    for key, value in given.items():
        if value == "":
            info.pop(key, None)
        else:
            info[key] = value
    writer.add_metadata(info)
    write_pdf(writer, args.output)
    if args.clear and not given:
        print(
            f"cleared metadata ({len(reader.pages)} page(s)) -> {args.output} "
            "(output still carries Producer: pypdf)"
        )
    else:
        changed = ", ".join(
            f"{key[1:]}={value!r}" for key, value in given.items()
        )
        print(
            f"set {changed} ({len(reader.pages)} page(s)) -> {args.output}"
        )
    return 0


def cmd_encrypt(args: argparse.Namespace) -> int:
    """Encrypt a PDF with a user password (and optional owner password).

    Pages and metadata are carried over unchanged; only the encryption
    is new. The output is a standard 128-bit encrypted PDF: anyone
    with the user password can open it, the owner password unlocks
    full permissions (with no --owner-password it defaults to the
    user password). An empty user password is refused — it would
    encrypt the file yet let anyone open it. An encrypted input is
    refused by load_reader, like everywhere else in this tool:
    decrypt it elsewhere first, then encrypt the result.
    """
    if not args.password:
        raise ToolkitError("--password must not be empty")
    # Load the input before the output check (see cmd_merge): a missing
    # input must report "file not found", not "output already exists".
    reader = load_reader(args.input)
    if len(reader.pages) == 0:
        raise ToolkitError("nothing to encrypt: input is an empty PDF")
    check_output(args.output, args.force, [args.input])
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    meta = read_raw_metadata(reader)
    if meta:
        writer.add_metadata(meta)
    try:
        writer.encrypt(
            user_password=args.password,
            owner_password=args.owner_password,
        )
    except Exception as exc:
        # writer.encrypt can raise on an exotic input (e.g. an
        # unsupported encryption handler); report it cleanly.
        raise ToolkitError(f"cannot encrypt {args.input}: {exc}") from exc
    write_pdf(writer, args.output)
    print(
        f"encrypted {args.input} ({len(reader.pages)} page(s)) "
        f"-> {args.output}"
    )
    return 0


def cmd_decrypt(args: argparse.Namespace) -> int:
    """Remove password protection from an encrypted PDF.

    Pages and metadata are carried over unchanged; only the encryption
    is dropped. A wrong password is refused, and a file that is not
    encrypted at all is refused too — silently copying it unchanged
    would pretend a decryption happened when nothing did. An empty
    password is refused, like encrypt does.
    """
    if not args.password:
        raise ToolkitError("--password must not be empty")
    # Load the input before the output check (see cmd_merge): a missing
    # input must report "file not found", not "output already exists".
    # allow_encrypted: load_reader normally refuses encrypted files.
    reader = load_reader(args.input, allow_encrypted=True)
    if not reader.is_encrypted:
        raise ToolkitError(
            f"{args.input} is not encrypted: nothing to decrypt "
            "(refusing to copy it unchanged)"
        )
    try:
        unlocked = reader.decrypt(args.password)
    except Exception as exc:
        raise ToolkitError(
            f"cannot decrypt {args.input}: {exc}"
        ) from exc
    if unlocked == 0:
        raise ToolkitError(
            f"wrong password for {args.input}: cannot decrypt"
        )
    # Force the page-tree resolution now that the file is unlocked
    # (load_reader skips it for encrypted inputs — see its docstring).
    try:
        page_count = len(reader.pages)
    except PdfReadError as exc:
        raise ToolkitError(
            f"cannot read {args.input}: not a valid PDF ({exc})"
        ) from exc
    if page_count == 0:
        raise ToolkitError("nothing to decrypt: input is an empty PDF")
    check_output(args.output, args.force, [args.input])
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    meta = read_raw_metadata(reader)
    if meta:
        writer.add_metadata(meta)
    write_pdf(writer, args.output)
    print(
        f"decrypted {args.input} ({page_count} page(s)) "
        f"-> {args.output}"
    )
    return 0


def _outline_entries(reader: PdfReader, outline, level: int = 0) -> list[dict]:
    """Flatten pypdf's nested outline into [{title, page, level}, ...].

    pypdf represents children as a list directly after their parent
    Destination. A destination whose page cannot be resolved (broken
    or external target) gets page None instead of killing the listing.
    """
    entries: list[dict] = []
    for item in outline or []:
        if isinstance(item, list):
            entries.extend(_outline_entries(reader, item, level + 1))
            continue
        title = str(getattr(item, "title", "") or "").strip() or "(untitled)"
        try:
            page = reader.get_destination_page_number(item) + 1
        except Exception:  # noqa: BLE001 - broken/external destination
            page = None
        entries.append({"title": title, "page": page, "level": level})
    return entries


def cmd_toc(args: argparse.Namespace) -> int:
    """List the PDF outline (bookmarks): title + 1-based page, indented
    by nesting level. --json prints [{title, page, level}, ...].
    A PDF with no outline prints a plain note (or [] with --json)
    and exits 0 — having no bookmarks is not an error.
    """
    reader = load_reader(args.input)
    try:
        outline = reader.outline
    except Exception as exc:  # noqa: BLE001 - malformed /Outlines tree
        raise ToolkitError(
            f"cannot read outline of {args.input}: {exc}"
        ) from exc
    entries = _outline_entries(reader, outline)
    if args.json:
        print(json.dumps(entries, indent=2))
        return 0
    if not entries:
        print(f"no outline/bookmarks in {args.input}")
        return 0
    for entry in entries:
        page = entry["page"] if entry["page"] is not None else "?"
        print(f"{'  ' * entry['level']}{entry['title']} .... {page}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pdf_toolkit",
        description="Merge, split, delete pages, reorder pages, reverse page order, insert pages from another PDF, rotate (uniformly or per page), watermark, stamp, compress, extract text and images from, encrypt, decrypt, inspect, list the outline of, and set metadata on PDF files (offline).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_enc = sub.add_parser(
        "encrypt", help="encrypt a PDF with a password")
    p_enc.add_argument("input", type=Path, help="input PDF file")
    p_enc.add_argument("--password", required=True,
                       help="user password: anyone with it can open the PDF")
    p_enc.add_argument("--owner-password", default=None,
                       help="owner password (default: same as --password); "
                            "unlocks full permissions")
    p_enc.add_argument("-o", "--output", required=True, type=Path,
                       help="output PDF file")
    p_enc.add_argument("--force", action="store_true",
                       help="overwrite the output file if it exists")
    p_enc.set_defaults(func=cmd_encrypt)

    p_dec = sub.add_parser(
        "decrypt", help="remove password protection from an encrypted PDF")
    p_dec.add_argument("input", type=Path, help="input PDF file")
    p_dec.add_argument("--password", required=True,
                       help="password that opens the encrypted PDF")
    p_dec.add_argument("-o", "--output", required=True, type=Path,
                       help="output PDF file")
    p_dec.add_argument("--force", action="store_true",
                       help="overwrite the output file if it exists")
    p_dec.set_defaults(func=cmd_decrypt)

    p_merge = sub.add_parser("merge", help="merge multiple PDFs into one")
    p_merge.add_argument("inputs", nargs="+", type=Path, help="input PDF files")
    p_merge.add_argument("-o", "--output", required=True, type=Path,
                         help="output PDF file")
    p_merge.add_argument("--force", action="store_true",
                         help="overwrite the output file if it exists")
    p_merge.set_defaults(func=cmd_merge)

    p_split = sub.add_parser("split", help="extract a page range into a new PDF")
    p_split.add_argument("input", type=Path, help="input PDF file")
    p_split.add_argument("--pages", required=True,
                         help="page selection, 1-based: e.g. '2-4', '3', or '1,3-5'")
    p_split.add_argument("-o", "--output", required=True, type=Path,
                         help="output PDF file")
    p_split.add_argument("--force", action="store_true",
                         help="overwrite the output file if it exists")
    p_split.set_defaults(func=cmd_split)

    p_delete = sub.add_parser(
        "delete-pages", help="delete selected pages, keep the rest")
    p_delete.add_argument("input", type=Path, help="input PDF file")
    p_delete.add_argument("--pages", required=True,
                          help="pages to delete, 1-based: e.g. '2', '2-4', "
                               "or '1,3-5' (deleting every page is refused)")
    p_delete.add_argument("-o", "--output", required=True, type=Path,
                          help="output PDF file")
    p_delete.add_argument("--force", action="store_true",
                          help="overwrite the output file if it exists")
    p_delete.set_defaults(func=cmd_delete_pages)

    p_reorder = sub.add_parser(
        "reorder-pages", help="reorder pages into an explicit new order")
    p_reorder.add_argument("input", type=Path, help="input PDF file")
    p_reorder.add_argument("--order", required=True,
                           help="new page order, 1-based, every page "
                                "exactly once: e.g. '3,1,2', '3,1-2', "
                                "'3-1', or 'reverse'")
    p_reorder.add_argument("-o", "--output", required=True, type=Path,
                           help="output PDF file")
    p_reorder.add_argument("--force", action="store_true",
                           help="overwrite the output file if it exists")
    p_reorder.set_defaults(func=cmd_reorder_pages)

    p_reverse = sub.add_parser(
        "reverse-pages",
        help="reverse page order (whole document, or only the "
             "--pages slots, in place)")
    p_reverse.add_argument("input", type=Path, help="input PDF file")
    p_reverse.add_argument(
        "--pages",
        help="reverse only these page slots among themselves, "
             "1-based: e.g. '2-4' or '1,3,5' (unselected pages "
             "stay in place; default: reverse the whole document)")
    p_reverse.add_argument("-o", "--output", required=True, type=Path,
                           help="output PDF file")
    p_reverse.add_argument("--force", action="store_true",
                           help="overwrite the output file if it exists")
    p_reverse.set_defaults(func=cmd_reverse_pages)

    p_insert = sub.add_parser(
        "insert-pages",
        help="insert pages from another PDF at a given position")
    p_insert.add_argument("input", type=Path, help="base PDF file")
    p_insert.add_argument("insert", type=Path,
                          help="PDF file to take the inserted pages from")
    p_insert.add_argument("--at", required=True,
                          help="1-based position in the base document: "
                               "the inserted pages land immediately "
                               "before its current page N (--at 1 "
                               "prepends, --at <page count + 1> "
                               "appends at the end)")
    p_insert.add_argument("--pages",
                          help="pages of the insert file to take, "
                               "1-based: e.g. '1,3-5' "
                               "(default: all its pages)")
    p_insert.add_argument("-o", "--output", required=True, type=Path,
                          help="output PDF file")
    p_insert.add_argument("--force", action="store_true",
                          help="overwrite the output file if it exists")
    p_insert.set_defaults(func=cmd_insert_pages)

    p_rotate = sub.add_parser("rotate", help="rotate pages of a PDF clockwise")
    p_rotate.add_argument("input", type=Path, help="input PDF file")
    p_rotate.add_argument("--angle", type=int, choices=[90, 180, 270], default=90,
                          help="rotation in degrees clockwise (default: 90)")
    p_rotate.add_argument("--pages",
                          help="page selection, 1-based: e.g. '1,3-5' "
                               "(default: all pages)")
    p_rotate.add_argument("-o", "--output", required=True, type=Path,
                          help="output PDF file")
    p_rotate.add_argument("--force", action="store_true",
                          help="overwrite the output file if it exists")
    p_rotate.set_defaults(func=cmd_rotate)

    p_rotate_pages = sub.add_parser(
        "rotate-pages",
        help="rotate each page by its own angle")
    p_rotate_pages.add_argument("input", type=Path, help="input PDF file")
    p_rotate_pages.add_argument(
        "--angles", required=True,
        help="per-page angles, 1-based: e.g. '1:90,2:-90,3-5:180' "
             "(each angle a multiple of 90 degrees clockwise, "
             "normalised; 'all:90' names every page; a page named "
             "twice takes the last angle; unnamed pages are unchanged)")
    p_rotate_pages.add_argument("-o", "--output", required=True, type=Path,
                                help="output PDF file")
    p_rotate_pages.add_argument("--force", action="store_true",
                                help="overwrite the output file if it exists")
    p_rotate_pages.set_defaults(func=cmd_rotate_pages)

    p_text = sub.add_parser("extract-text", help="extract text from a PDF")
    p_text.add_argument("input", type=Path, help="input PDF file")
    p_text.add_argument("--pages",
                        help="page selection, 1-based: e.g. '1,3-5' "
                             "(default: all pages)")
    p_text.add_argument("--out", type=Path,
                        help="write text to this file instead of stdout")
    p_text.add_argument("--per-page", action="store_true",
                        help="write one '<stem>-page-<N>.txt' file per page "
                             "instead of a single combined file/stdout")
    p_text.add_argument("--out-dir", type=Path, default=None,
                        help="directory for --per-page files (default: current "
                             "directory; created if it does not exist)")
    p_text.add_argument("--force", action="store_true",
                        help="overwrite --out file if it exists")
    p_text.set_defaults(func=cmd_extract_text)

    p_img = sub.add_parser(
        "extract-images", help="extract embedded images into separate files")
    p_img.add_argument("input", type=Path, help="input PDF file")
    p_img.add_argument("--pages",
                       help="page selection, 1-based: e.g. '1,3-5' "
                            "(default: all pages)")
    p_img.add_argument("--out-dir", type=Path, default=None,
                       help="directory for the image files (default: current "
                            "directory; created if it does not exist)")
    p_img.add_argument("--force", action="store_true",
                       help="overwrite image files if they exist")
    p_img.set_defaults(func=cmd_extract_images)

    p_mark = sub.add_parser(
        "watermark", help="overlay watermark text on pages of a PDF")
    p_mark.add_argument("input", type=Path, help="input PDF file")
    p_mark.add_argument("--text", required=True,
                        help="watermark text, e.g. 'DRAFT'")
    p_mark.add_argument("--pages",
                        help="page selection, 1-based: e.g. '1,3-5' "
                             "(default: all pages)")
    p_mark.add_argument("--opacity", type=float, default=0.25,
                        help="watermark opacity, 0-1 (default: 0.25)")
    p_mark.add_argument("--angle", type=float, default=45,
                        help="rotation in degrees (default: 45)")
    p_mark.add_argument("--font-size", type=float, default=48,
                        help="watermark font size in points (default: 48)")
    p_mark.add_argument("--color", default="808080",
                        help="watermark colour as 6 hex digits, e.g. 'FF0000' "
                             "(default: 808080 grey)")
    p_mark.add_argument("-o", "--output", required=True, type=Path,
                        help="output PDF file")
    p_mark.add_argument("--force", action="store_true",
                        help="overwrite the output file if it exists")
    p_mark.set_defaults(func=cmd_watermark)

    p_stamp = sub.add_parser(
        "stamp", help="stamp boxed text (e.g. APPROVED) on pages of a PDF")
    p_stamp.add_argument("input", type=Path, help="input PDF file")
    p_stamp.add_argument("--text", required=True,
                         help="stamp text, e.g. 'APPROVED'")
    p_stamp.add_argument("--pages",
                         help="page selection, 1-based: e.g. '1,3-5' "
                              "(default: all pages)")
    p_stamp.add_argument("--position", choices=STAMP_POSITIONS,
                         default="top-right",
                         help="where to place the stamp (default: top-right; "
                              "36 pt inset from the page edges)")
    p_stamp.add_argument("--opacity", type=float, default=1.0,
                         help="stamp opacity, 0-1 (default: 1.0)")
    p_stamp.add_argument("--font-size", type=float, default=18,
                         help="stamp font size in points (default: 18)")
    p_stamp.add_argument("--color", default="C00000",
                         help="stamp colour as 6 hex digits, e.g. '006100' "
                              "(default: C00000 red)")
    p_stamp.add_argument("-o", "--output", required=True, type=Path,
                         help="output PDF file")
    p_stamp.add_argument("--force", action="store_true",
                         help="overwrite the output file if it exists")
    p_stamp.set_defaults(func=cmd_stamp)

    p_info = sub.add_parser("info", help="show page count and metadata for a PDF")
    p_info.add_argument("input", type=Path, help="input PDF file")
    p_info.set_defaults(func=cmd_info)

    p_toc = sub.add_parser(
        "toc", help="list the PDF outline (bookmarks) with page numbers")
    p_toc.add_argument("input", type=Path, help="input PDF file")
    p_toc.add_argument("--json", action="store_true",
                       help="print the outline as JSON "
                            "([{title, page, level}, ...]) instead of text")
    p_toc.set_defaults(func=cmd_toc)

    p_compress = sub.add_parser(
        "compress", help="shrink a PDF by dropping dead objects and "
                         "re-compressing streams")
    p_compress.add_argument("input", type=Path, help="input PDF file")
    p_compress.add_argument(
        "--remove-images", action="store_true",
        help="also drop all embedded images (biggest saving for "
             "image-heavy files, at the cost of the images themselves)")
    p_compress.add_argument("-o", "--output", required=True, type=Path,
                            help="output PDF file")
    p_compress.add_argument("--force", action="store_true",
                            help="overwrite the output file if it exists")
    p_compress.set_defaults(func=cmd_compress)

    p_meta = sub.add_parser(
        "metadata", help="set or clear document metadata (title, author, ...)")
    p_meta.add_argument("input", type=Path, help="input PDF file")
    p_meta.add_argument("--title", default=None,
                        help="set the document title (empty string clears it)")
    p_meta.add_argument("--author", default=None,
                        help="set the document author (empty string clears it)")
    p_meta.add_argument("--subject", default=None,
                        help="set the document subject (empty string clears it)")
    p_meta.add_argument("--keywords", default=None,
                        help="set the document keywords (empty string clears them)")
    p_meta.add_argument("--creator", default=None,
                        help="set the document creator (empty string clears it)")
    p_meta.add_argument("--clear", action="store_true",
                        help="strip all existing metadata first (fields given "
                             "alongside --clear are then set on the clean slate)")
    p_meta.add_argument("-o", "--output", required=True, type=Path,
                        help="output PDF file")
    p_meta.add_argument("--force", action="store_true",
                        help="overwrite the output file if it exists")
    p_meta.set_defaults(func=cmd_metadata)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ToolkitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
