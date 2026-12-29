#!/usr/bin/env python3
"""End-to-end tests for pdf_toolkit.py.

Generates real sample PDFs with reportlab (test-only dependency), then runs
the CLI as a subprocess and checks the results. Run from the repo root:

    python tests/test_pdf_toolkit.py
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "pdf_toolkit.py"

try:
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas
except ImportError:
    sys.stderr.write("test dependency missing: pip install reportlab\n")
    raise SystemExit(2)

from pypdf import PdfReader, PdfWriter  # noqa: E402  (runtime dep, already required)


def make_pdf(path: Path, page_texts: list[str]) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    for text in page_texts:
        c.drawString(72, 720, text)
        c.showPage()
    c.save()


def make_png(path: Path, width: int = 64, height: int = 64) -> None:
    """Write a small solid-red RGB PNG, hand-built with zlib (no PIL)."""
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return (
            struct.pack(">I", len(data)) + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw))
    png += chunk(b"IEND", b"")
    path.write_bytes(png)


def run(*args: str, expect_fail: bool = False,
        cwd: Path | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [sys.executable, str(TOOL), *args],
        capture_output=True, text=True, cwd=str(cwd) if cwd else None,
    )
    if expect_fail:
        assert proc.returncode != 0, f"expected failure, got success: {args}\n{proc.stdout}"
    else:
        assert proc.returncode == 0, (
            f"command failed: {args}\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
        )
    return proc


def page_count(path: Path) -> int:
    return len(PdfReader(str(path)).pages)


def page_text(path: Path, index: int = 0) -> str:
    return PdfReader(str(path)).pages[index].extract_text() or ""


def main() -> int:
    passed = 0
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        a = d / "a.pdf"
        b = d / "b.pdf"
        make_pdf(a, ["Alpha page one", "Alpha page two"])
        make_pdf(b, ["Beta page one", "Beta page two", "Beta page three"])

        # 1. merge: 2 + 3 pages = 5, content preserved in order
        merged = d / "merged.pdf"
        run("merge", str(a), str(b), "-o", str(merged))
        assert page_count(merged) == 5, f"merge page count: {page_count(merged)}"
        assert "Alpha page one" in page_text(merged, 0)
        assert "Beta page three" in page_text(merged, 4)
        print("PASS merge: 2 + 3 pages -> 5 pages, order and text preserved")
        passed += 1

        # 2. split: pages 2-4 of merged -> 3 pages (Alpha two, Beta one, Beta two)
        part = d / "part.pdf"
        run("split", str(merged), "--pages", "2-4", "-o", str(part))
        assert page_count(part) == 3, f"split page count: {page_count(part)}"
        assert "Alpha page two" in page_text(part, 0)
        assert "Beta page two" in page_text(part, 2)
        print("PASS split: --pages 2-4 -> 3 pages with correct content")
        passed += 1

        # 3. extract-text to stdout, all pages
        proc = run("extract-text", str(a))
        assert "Alpha page one" in proc.stdout and "Alpha page two" in proc.stdout
        print("PASS extract-text (stdout): both pages' text present")
        passed += 1

        # 4. extract-text with --pages and --out
        out_txt = d / "out.txt"
        run("extract-text", str(b), "--pages", "2-3", "--out", str(out_txt))
        text = out_txt.read_text(encoding="utf-8")
        assert "Beta page two" in text and "Beta page three" in text
        assert "Beta page one" not in text
        print("PASS extract-text --pages 2-3 --out: only requested pages in file")
        passed += 1

        # 5. out-of-range pages -> clean error, non-zero exit, no traceback
        proc = run("split", str(a), "--pages", "2-9", "-o", str(d / "bad.pdf"),
                   expect_fail=True)
        assert "out of range" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr, proc.stderr
        assert not (d / "bad.pdf").exists()
        print("PASS split out-of-range: clean 'error: ... out of range', exit != 0, no file written")
        passed += 1

        # 6. missing input file -> clean error
        proc = run("merge", str(d / "nope.pdf"), "-o", str(d / "x.pdf"),
                   expect_fail=True)
        assert "file not found" in proc.stderr and "Traceback" not in proc.stderr
        print("PASS missing input: clean error, no traceback")
        passed += 1

        # 7. refuse to overwrite without --force; allow with --force
        proc = run("merge", str(a), str(b), "-o", str(merged), expect_fail=True)
        assert "already exists" in proc.stderr
        run("merge", str(a), str(b), "-o", str(merged), "--force")
        assert page_count(merged) == 5
        print("PASS overwrite guard: refuses without --force, works with --force")
        passed += 1

        # 8. REGRESSION: --pages 0 must be rejected, not silently return last page
        proc = run("split", str(a), "--pages", "0", "-o", str(d / "zero.pdf"),
                   expect_fail=True)
        assert "start at 1" in proc.stderr, proc.stderr
        assert not (d / "zero.pdf").exists()
        print("PASS --pages 0 rejected with clean error (was: silently returned last page)")
        passed += 1

        # 9. REGRESSION: output must never be the same file as an input
        proc = run("split", str(a), "--pages", "1", "-o", str(a),
                   expect_fail=True)
        assert "same file as input" in proc.stderr, proc.stderr
        assert page_count(a) == 2  # input untouched
        proc = run("extract-text", str(a), "--out", str(a), "--force",
                   expect_fail=True)
        assert "same file as input" in proc.stderr, proc.stderr
        print("PASS output==input refused for split and extract-text --out; input intact")
        passed += 1

        # 10. REGRESSION: non-PDF input -> one clean error line, no pypdf noise
        bad = d / "notpdf.pdf"
        bad.write_text("hello\n", encoding="utf-8")
        proc = run("extract-text", str(bad), expect_fail=True)
        assert proc.stderr.strip().startswith("error: cannot read"), proc.stderr
        assert "Traceback" not in proc.stderr and "EOF marker" not in proc.stderr
        print("PASS non-PDF input: single clean error line, no pypdf warnings")
        passed += 1

        # 11. rotate: all pages 90 degrees clockwise by default
        rotated = d / "rotated.pdf"
        run("rotate", str(b), "-o", str(rotated))
        assert page_count(rotated) == 3
        assert [PdfReader(str(rotated)).pages[i].rotation for i in range(3)] == [90, 90, 90]
        assert "Beta page one" in page_text(rotated, 0)
        print("PASS rotate (default 90): all 3 pages /Rotate 90, text preserved")
        passed += 1

        # 12. rotate: only page 2 by 180 degrees; other pages untouched
        rotated2 = d / "rotated2.pdf"
        run("rotate", str(b), "--angle", "180", "--pages", "2",
            "-o", str(rotated2))
        rots = [PdfReader(str(rotated2)).pages[i].rotation for i in range(3)]
        assert rots == [0, 180, 0], f"rotations: {rots}"
        print("PASS rotate --angle 180 --pages 2: only page 2 rotated")
        passed += 1

        # 13. rotate: angle not a multiple of 90 is rejected by the CLI
        proc = run("rotate", str(b), "--angle", "45", "-o", str(d / "r45.pdf"),
                   expect_fail=True)
        assert "invalid choice" in proc.stderr, proc.stderr
        assert not (d / "r45.pdf").exists()
        print("PASS rotate --angle 45 rejected, no file written")
        passed += 1

        # 14. REGRESSION: absurd page range must fail fast, not eat RAM
        # (was: "1-50000000" allocated ~2 GB and took ~13 s before erroring)
        import time
        t0 = time.monotonic()
        proc = run("split", str(a), "--pages", "1-50000000",
                   "-o", str(d / "huge.pdf"), expect_fail=True)
        elapsed = time.monotonic() - t0
        assert "out of range" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "huge.pdf").exists()
        assert elapsed < 5, f"huge range took {elapsed:.1f}s (memory blowup?)"
        print(f"PASS huge page range rejected in {elapsed:.2f}s, no file written")
        passed += 1

        # 15. comma-list page selection: split --pages 1,3 (non-contiguous)
        sel = d / "sel.pdf"
        run("split", str(merged), "--pages", "1,3", "-o", str(sel))
        assert page_count(sel) == 2, f"comma-list split page count: {page_count(sel)}"
        assert "Alpha page one" in page_text(sel, 0)
        assert "Beta page one" in page_text(sel, 1)
        print("PASS split --pages 1,3: non-contiguous selection, correct content")
        passed += 1

        # 16. comma-list page selection: rotate --pages 1,3 (mixed list+range form)
        rotated3 = d / "rotated3.pdf"
        run("rotate", str(b), "--angle", "90", "--pages", "1,3",
            "-o", str(rotated3))
        rots = [PdfReader(str(rotated3)).pages[i].rotation for i in range(3)]
        assert rots == [90, 0, 90], f"rotations: {rots}"
        print("PASS rotate --pages 1,3: only pages 1 and 3 rotated")
        passed += 1

        # 17. comma-list page selection: extract-text keeps the given order
        proc = run("extract-text", str(b), "--pages", "3,1")
        assert proc.stdout.index("Beta page three") < proc.stdout.index("Beta page one")
        assert "Beta page two" not in proc.stdout
        print("PASS extract-text --pages 3,1: pages in requested order, page 2 excluded")
        passed += 1

        # 18. reversed range is rejected cleanly
        proc = run("split", str(a), "--pages", "3-1", "-o", str(d / "rev.pdf"),
                   expect_fail=True)
        assert "start (3) > end (1)" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "rev.pdf").exists()
        print("PASS split --pages 3-1 rejected: clean error, no file written")
        passed += 1

        # 19. duplicates are dropped; a single out-of-range page is rejected
        dup = d / "dup.pdf"
        run("split", str(a), "--pages", "1,1-2", "-o", str(dup))
        assert page_count(dup) == 2, f"dedup split page count: {page_count(dup)}"
        proc = run("split", str(a), "--pages", "9", "-o", str(d / "oob.pdf"),
                   expect_fail=True)
        assert "out of range" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "oob.pdf").exists()
        print("PASS split --pages 1,1-2 deduped to 2 pages; --pages 9 rejected")
        passed += 1

        # 20. REGRESSION: corrupt content stream must fail cleanly, no traceback
        # (was: extract_text() raised ValueError straight out of main())
        import re
        bad_stream = d / "badstream.pdf"
        raw = bytearray(b.read_bytes())
        m = re.search(rb"stream\r?\n", bytes(raw))
        assert m, "no content stream found in sample PDF"
        raw[m.end():m.end() + 40] = b"\xff" * 40
        bad_stream.write_bytes(bytes(raw))
        proc = run("extract-text", str(bad_stream), expect_fail=True)
        assert proc.stderr.strip().startswith("error: cannot extract text"), proc.stderr
        assert "Traceback" not in proc.stderr, proc.stderr
        print("PASS corrupt content stream: single clean error line, no traceback")
        passed += 1

        # 21. --per-page: one file per page, named after the 1-based page
        # number; --out-dir is created when missing
        pages_dir = d / "pages"
        run("extract-text", str(b), "--per-page", "--out-dir", str(pages_dir))
        assert not pages_dir.joinpath("b.txt").exists()
        for n, expect in ((1, "Beta page one"), (2, "Beta page two"),
                          (3, "Beta page three")):
            f = pages_dir / f"b-page-{n}.txt"
            assert f.is_file(), f"missing {f}"
            assert expect in f.read_text(encoding="utf-8"), f.read_text(encoding="utf-8")
        # each file holds only its own page's text
        assert "Beta page two" not in (pages_dir / "b-page-1.txt").read_text(encoding="utf-8")
        assert "Beta page one" not in (pages_dir / "b-page-3.txt").read_text(encoding="utf-8")
        print("PASS extract-text --per-page --out-dir: 3 files, one per page, correct content, dir created")
        passed += 1

        # 22. --per-page composes with --pages: only selected pages, files
        # named by page number; default --out-dir is the current directory
        run("extract-text", str(b), "--pages", "3,1", "--per-page", cwd=d)
        assert (d / "b-page-1.txt").is_file()
        assert (d / "b-page-3.txt").is_file()
        assert not (d / "b-page-2.txt").exists()
        assert "Beta page one" in (d / "b-page-1.txt").read_text(encoding="utf-8")
        assert "Beta page three" in (d / "b-page-3.txt").read_text(encoding="utf-8")
        print("PASS extract-text --per-page --pages 3,1: only pages 1 and 3, default out-dir is cwd")
        passed += 1

        # 23. --per-page overwrite guard: an existing target blocks the whole
        # run (no partial output); --force overwrites
        guard_dir = d / "guard"
        guard_dir.mkdir()
        sentinel = guard_dir / "b-page-2.txt"
        sentinel.write_text("keep me\n", encoding="utf-8")
        proc = run("extract-text", str(b), "--per-page", "--out-dir",
                   str(guard_dir), expect_fail=True)
        assert "already exists" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert sentinel.read_text(encoding="utf-8") == "keep me\n"
        assert not (guard_dir / "b-page-1.txt").exists()
        assert not (guard_dir / "b-page-3.txt").exists()
        run("extract-text", str(b), "--per-page", "--out-dir", str(guard_dir),
            "--force")
        assert "Beta page two" in sentinel.read_text(encoding="utf-8")
        assert (guard_dir / "b-page-1.txt").is_file()
        print("PASS --per-page overwrite guard: refuses without --force (no partial output), works with --force")
        passed += 1

        # 24. --out and --per-page cannot be combined; --out-dir needs --per-page
        proc = run("extract-text", str(b), "--per-page", "--out", str(d / "x.txt"),
                   expect_fail=True)
        assert "cannot combine --out with --per-page" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        proc = run("extract-text", str(b), "--out-dir", str(d / "pages2"),
                   expect_fail=True)
        assert "--out-dir requires --per-page" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "pages2").exists()
        print("PASS --per-page/--out conflict and --out-dir without --per-page rejected cleanly")
        passed += 1

        # 25. REGRESSION: a PDF whose catalog /Pages points at a missing
        # object must fail with one clean error line, not a traceback
        # (was: pypdf resolved the page tree lazily, so PdfReadError escaped
        # from reader.pages inside the commands)
        import re as _re
        raw_b = b.read_bytes()
        m = _re.search(rb"/Pages \d+ 0 R", raw_b)
        assert m, "no /Pages reference found in sample PDF"
        broken = d / "broken-pages.pdf"
        broken.write_bytes(
            raw_b[:m.start()] + b"/Pages 99 0 R" + raw_b[m.end():]
        )
        for cmd_args in (
            ("extract-text", str(broken)),
            ("split", str(broken), "--pages", "1", "-o", str(d / "bp.pdf")),
            ("merge", str(broken), "-o", str(d / "bm.pdf")),
        ):
            proc = run(*cmd_args, expect_fail=True)
            assert proc.stderr.strip().startswith("error: cannot read"), proc.stderr
            assert "Traceback" not in proc.stderr, proc.stderr
        assert not (d / "bp.pdf").exists() and not (d / "bm.pdf").exists()
        print("PASS broken /Pages reference: clean 'error: cannot read ...' for extract-text, split, merge (was: traceback)")
        passed += 1

        # 26. info: page count, file size, and metadata when present;
        # fields that are absent are omitted, not printed empty
        meta_pdf = d / "meta.pdf"
        c = canvas.Canvas(str(meta_pdf), pagesize=letter)
        c.setTitle("Quarterly Report")
        c.setAuthor("Simple")
        c.drawString(72, 720, "Meta page one")
        c.showPage()
        c.drawString(72, 720, "Meta page two")
        c.showPage()
        c.save()
        proc = run("info", str(meta_pdf))
        assert "2 page(s)" in proc.stdout, proc.stdout
        assert "byte(s)" in proc.stdout, proc.stdout
        assert "Title: Quarterly Report" in proc.stdout, proc.stdout
        assert "Author: Simple" in proc.stdout, proc.stdout
        # reportlab leaves Keywords empty, so it must be omitted
        assert "Keywords:" not in proc.stdout, proc.stdout
        # a PDF with no /Info dictionary at all: only the summary line
        from pypdf import PdfWriter
        nometa = d / "nometa.pdf"
        w = PdfWriter()
        w.add_blank_page(612, 792)
        with nometa.open("wb") as fh:
            w.write(fh)
        proc = run("info", str(nometa))
        assert "1 page(s)" in proc.stdout, proc.stdout
        # pypdf's writer stamps Producer, but Title/Author are absent
        # and must be omitted, not printed empty
        assert "Producer: pypdf" in proc.stdout, proc.stdout
        assert "Title:" not in proc.stdout, proc.stdout
        assert "Author:" not in proc.stdout, proc.stdout
        proc = run("info", str(d / "nope.pdf"), expect_fail=True)
        assert "file not found" in proc.stderr and "Traceback" not in proc.stderr
        print("PASS info: page count + size + title/author when present, absent fields omitted")
        passed += 1

        # 27. REGRESSION: rotating an empty PDF must fail cleanly, like
        # merge does (was: silently wrote a 0-page PDF and exited 0)
        empty = d / "empty.pdf"
        _w = PdfWriter()
        with empty.open("wb") as fh:
            _w.write(fh)
        proc = run("rotate", str(empty), "-o", str(d / "r-empty.pdf"),
                   expect_fail=True)
        assert "nothing to rotate" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr, proc.stderr
        assert not (d / "r-empty.pdf").exists()
        print("PASS rotate empty PDF: clean 'nothing to rotate' error, no file written")
        passed += 1

        # 28. metadata: set title + author; other fields preserved,
        # pages and text intact; --clear strips title/author
        tagged = d / "tagged.pdf"
        run("metadata", str(meta_pdf), "--title", "Annual Report",
            "--author", "Someone Else", "-o", str(tagged))
        assert page_count(tagged) == 2
        assert "Meta page one" in page_text(tagged, 0)
        m = PdfReader(str(tagged)).metadata
        assert m.title == "Annual Report", m.title
        assert m.author == "Someone Else", m.author
        # producer and creation date carried over from the original
        assert m.producer == "ReportLab PDF Library - (opensource)", m.producer
        assert m.creation_date is not None
        proc = run("info", str(tagged))
        assert "Title: Annual Report" in proc.stdout, proc.stdout
        assert "Author: Someone Else" in proc.stdout, proc.stdout
        print("PASS metadata --title/--author: fields set, producer + dates + pages preserved")
        passed += 1

        # 29. metadata --clear strips title/author; empty string clears
        # one field only; pypdf still stamps Producer on its output
        clean = d / "clean.pdf"
        run("metadata", str(meta_pdf), "--clear", "-o", str(clean))
        m = PdfReader(str(clean)).metadata
        assert m.title is None and m.author is None, dict(m) if m else None
        assert m.producer == "pypdf", m.producer
        assert page_count(clean) == 2
        proc = run("info", str(clean))
        assert "Title:" not in proc.stdout and "Author:" not in proc.stdout
        cleared_one = d / "cleared-one.pdf"
        run("metadata", str(meta_pdf), "--author", "", "-o", str(cleared_one))
        m = PdfReader(str(cleared_one)).metadata
        assert m.title == "Quarterly Report", m.title
        assert m.author in (None, ""), m.author
        # --clear composes with field options: clean slate, then set title
        reclean = d / "reclean.pdf"
        run("metadata", str(meta_pdf), "--clear", "--title", "Fresh",
            "-o", str(reclean))
        m = PdfReader(str(reclean)).metadata
        assert m.title == "Fresh" and m.author is None, dict(m) if m else None
        print("PASS metadata --clear strips all (Producer: pypdf remains); --author '' clears one field; --clear + --title composes")
        passed += 1

        # 30. metadata with no fields and no --clear is rejected cleanly
        proc = run("metadata", str(meta_pdf), "-o", str(d / "m-none.pdf"),
                   expect_fail=True)
        assert "nothing to set" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "m-none.pdf").exists()
        proc = run("metadata", str(meta_pdf), "--title", "T",
                   "-o", str(meta_pdf), expect_fail=True)
        assert "same file as input" in proc.stderr, proc.stderr
        print("PASS metadata with nothing to set rejected; output==input refused")
        passed += 1

        # 31. REGRESSION: `info` on a PDF whose /CreationDate is not a
        # valid PDF date must not traceback (was: uncaught exception from
        # meta.creation_date, since only reader.metadata was guarded)
        raw_meta = meta_pdf.read_bytes()
        mm = re.search(rb"/CreationDate \(D:[^)]*\)", raw_meta)
        assert mm, "no /CreationDate found in sample PDF"
        baddate = d / "baddate.pdf"
        baddate.write_bytes(
            raw_meta[:mm.start()] + b"/CreationDate (garbage-not-a-date)"
            + raw_meta[mm.end():]
        )
        proc = run("info", str(baddate))
        assert "Traceback" not in proc.stderr, proc.stderr
        assert "Title: Quarterly Report" in proc.stdout, proc.stdout
        assert "Author: Simple" in proc.stdout, proc.stdout
        assert "Metadata: partially unreadable" in proc.stdout, proc.stdout
        # metadata command on the same file still works (raw dates pass through)
        retagged = d / "retagged.pdf"
        run("metadata", str(baddate), "--title", "Fixed", "-o", str(retagged))
        assert PdfReader(str(retagged)).metadata.title == "Fixed"
        print("PASS info with malformed /CreationDate: readable fields shown + 'partially unreadable', no traceback; metadata still works")
        passed += 1

        # 32. metadata preserves creation date as a valid, parseable PDF
        # date (was a risk: passing datetime through add_metadata would
        # store str(datetime), not a PDF date; raw strings pass through)
        # NOTE: raw bytes are not matched — pypdf octal-escapes :, +, '
        # inside literal strings, so the check goes through the parser.
        orig_date = PdfReader(str(meta_pdf)).metadata.creation_date
        kept_date = PdfReader(str(tagged)).metadata.creation_date
        assert orig_date is not None and kept_date == orig_date, (
            f"creation date changed: {orig_date!r} -> {kept_date!r}"
        )
        print("PASS metadata preserves a valid /CreationDate")
        passed += 1

        # 33. watermark: text overlaid on all pages by default, original
        # text and page count preserved
        marked = d / "marked.pdf"
        run("watermark", str(b), "--text", "DRAFT", "-o", str(marked))
        assert page_count(marked) == 3
        for i in range(3):
            assert "DRAFT" in page_text(marked, i), page_text(marked, i)
        assert "Beta page one" in page_text(marked, 0)
        assert "Beta page three" in page_text(marked, 2)
        print("PASS watermark: 'DRAFT' on all 3 pages, original text + page count preserved")
        passed += 1

        # 34. watermark --pages: only the selected page is marked
        marked2 = d / "marked2.pdf"
        run("watermark", str(b), "--text", "CONFIDENTIAL", "--pages", "2",
            "--opacity", "0.5", "--angle", "30", "--color", "FF0000",
            "-o", str(marked2))
        assert page_count(marked2) == 3
        assert "CONFIDENTIAL" not in page_text(marked2, 0)
        assert "CONFIDENTIAL" in page_text(marked2, 1)
        assert "CONFIDENTIAL" not in page_text(marked2, 2)
        assert "Beta page two" in page_text(marked2, 1)
        print("PASS watermark --pages 2 --opacity 0.5 --angle 30 --color FF0000: only page 2 marked")
        passed += 1

        # 35. watermark rejects bad --opacity / --color cleanly, no file written
        for bad_args in (
            ("--opacity", "1.5"), ("--opacity", "0"), ("--color", "ZZZZZZ"),
            ("--color", "12345"), ("--font-size", "0"),
        ):
            proc = run("watermark", str(b), "--text", "X", *bad_args,
                       "-o", str(d / "badmark.pdf"), expect_fail=True)
            assert proc.stderr.strip().startswith("error: invalid"), proc.stderr
            assert "Traceback" not in proc.stderr
            assert not (d / "badmark.pdf").exists()
        proc = run("watermark", str(b), "--text", "   ",
                   "-o", str(d / "badmark.pdf"), expect_fail=True)
        assert "must not be empty" in proc.stderr, proc.stderr
        assert not (d / "badmark.pdf").exists()
        # ... and the overwrite guard still applies to watermark output
        proc = run("watermark", str(b), "--text", "X", "-o", str(marked),
                   expect_fail=True)
        assert "already exists" in proc.stderr, proc.stderr
        print("PASS watermark bad --opacity/--color/--font-size/empty --text rejected cleanly; overwrite guard applies")
        passed += 1

        # 36. REGRESSION: missing input + existing output must report
        # "file not found", not "output already exists" (was: the output
        # check ran before the input was loaded in merge/split/rotate/
        # metadata, so the wrong error fired and the real problem hid)
        sentinel = d / "sentinel.pdf"
        sentinel.write_bytes(merged.read_bytes())
        for cmd_args in (
            ("merge", str(d / "nope.pdf"), "-o", str(sentinel)),
            ("split", str(d / "nope.pdf"), "--pages", "1", "-o", str(sentinel)),
            ("rotate", str(d / "nope.pdf"), "-o", str(sentinel)),
            ("metadata", str(d / "nope.pdf"), "--title", "T", "-o", str(sentinel)),
        ):
            proc = run(*cmd_args, expect_fail=True)
            assert "file not found" in proc.stderr, proc.stderr
            assert "already exists" not in proc.stderr, proc.stderr
            assert "Traceback" not in proc.stderr, proc.stderr
        assert sentinel.read_bytes() == merged.read_bytes()  # output untouched
        print("PASS missing input + existing output: 'file not found' for merge/split/rotate/metadata, output untouched")
        passed += 1

        # 37. watermark on an empty PDF fails cleanly, like rotate does
        proc = run("watermark", str(empty), "--text", "X",
                   "-o", str(d / "w-empty.pdf"), expect_fail=True)
        assert "nothing to watermark" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "w-empty.pdf").exists()
        print("PASS watermark empty PDF: clean 'nothing to watermark' error, no file written")
        passed += 1

        # 38. compress: an uncompressed PDF (pageCompression=0) shrinks;
        # pages, text, and metadata survive; the size report is printed
        raw_pdf = d / "raw.pdf"
        c = canvas.Canvas(str(raw_pdf), pagesize=letter, pageCompression=0)
        c.setTitle("Raw Report")
        c.setAuthor("Simple")
        for i in range(3):
            c.drawString(72, 720, "Hello world " * 40 + f"page {i}")
            c.showPage()
        c.save()
        in_size = raw_pdf.stat().st_size
        small = d / "small.pdf"
        proc = run("compress", str(raw_pdf), "-o", str(small))
        out_size = small.stat().st_size
        assert out_size < in_size, f"no shrink: {in_size} -> {out_size}"
        assert page_count(small) == 3
        assert "Hello world" in page_text(small, 0)
        assert "page 2" in page_text(small, 2)
        m = PdfReader(str(small)).metadata
        assert m.title == "Raw Report", m.title
        assert m.author == "Simple", m.author
        assert "saved" in proc.stdout and "byte(s)" in proc.stdout, proc.stdout
        assert f"({in_size} byte(s))" in proc.stdout, proc.stdout
        assert f"({out_size} byte(s))" in proc.stdout, proc.stdout
        print(f"PASS compress: uncompressed {in_size} -> {out_size} bytes, pages/text/metadata preserved, size report printed")
        passed += 1

        # 39. compress drops objects nothing references (dead-object
        # pruning): a 10 KB unused object disappears on rewrite
        from pypdf.generic import DictionaryObject, NameObject, TextStringObject
        dead_pdf = d / "dead.pdf"
        w = PdfWriter()
        w.add_blank_page(612, 792)
        dead = DictionaryObject()
        dead.update({NameObject("/Type"): NameObject("/Dead"),
                     NameObject("/Data"): TextStringObject("x" * 10000)})
        w._add_object(dead)  # test-only scaffolding: unreferenced object
        with dead_pdf.open("wb") as fh:
            w.write(fh)
        assert dead_pdf.stat().st_size > 10000
        dead_small = d / "dead-small.pdf"
        proc = run("compress", str(dead_pdf), "-o", str(dead_small))
        assert dead_small.stat().st_size < dead_pdf.stat().st_size // 2, (
            f"dead object not dropped: {dead_pdf.stat().st_size} -> "
            f"{dead_small.stat().st_size}"
        )
        assert page_count(dead_small) == 1
        assert "saved" in proc.stdout, proc.stdout
        print(f"PASS compress: dead 10 KB object dropped ({dead_pdf.stat().st_size} -> {dead_small.stat().st_size} bytes)")
        passed += 1

        # 40. compress --remove-images drops embedded images (and only
        # then); plain compress keeps them; text survives either way
        png = d / "red.png"
        make_png(png)
        img_pdf = d / "img.pdf"
        c = canvas.Canvas(str(img_pdf), pagesize=letter)
        c.drawString(72, 720, "Image page one")
        c.drawImage(str(png), 72, 400, width=200, height=200)
        c.showPage()
        c.drawString(72, 720, "Image page two")
        c.showPage()
        c.save()
        assert len(PdfReader(str(img_pdf)).pages[0].images) == 1
        kept = d / "img-kept.pdf"
        run("compress", str(img_pdf), "-o", str(kept))
        assert len(PdfReader(str(kept)).pages[0].images) == 1
        assert "Image page one" in page_text(kept, 0)
        stripped = d / "img-stripped.pdf"
        proc = run("compress", str(img_pdf), "--remove-images",
                   "-o", str(stripped))
        assert len(PdfReader(str(stripped)).pages[0].images) == 0
        assert "Image page one" in page_text(stripped, 0)
        assert "Image page two" in page_text(stripped, 1)
        assert page_count(stripped) == 2
        assert stripped.stat().st_size < kept.stat().st_size
        assert "images removed" in proc.stdout, proc.stdout
        print("PASS compress --remove-images: images dropped (text kept, file smaller); plain compress keeps images")
        passed += 1

        # 41. compress refuses an empty PDF and the overwrite guard applies
        proc = run("compress", str(empty), "-o", str(d / "c-empty.pdf"),
                   expect_fail=True)
        assert "nothing to compress" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "c-empty.pdf").exists()
        proc = run("compress", str(a), "-o", str(small), expect_fail=True)
        assert "already exists" in proc.stderr, proc.stderr
        run("compress", str(a), "-o", str(small), "--force")
        assert page_count(small) == 2
        proc = run("compress", str(a), "-o", str(a), expect_fail=True)
        assert "same file as input" in proc.stderr, proc.stderr
        print("PASS compress empty PDF refused; overwrite guard + output==input refusal apply")
        passed += 1

        # 42. REGRESSION: watermarking a PDF whose page has no /MediaBox
        # must fail with one clean error line, not a traceback (was:
        # ValueError "Expected an array of four values for /MediaBox"
        # escaped from pypdf's _get_rectangle out of cmd_watermark)
        import re as _re2
        raw_b2 = b.read_bytes()
        mm2 = _re2.search(rb"/MediaBox \[[^\]]*\]", raw_b2)
        assert mm2, "no /MediaBox found in sample PDF"
        no_mbox = d / "no-mediabox.pdf"
        no_mbox.write_bytes(raw_b2[:mm2.start()] + raw_b2[mm2.end():])
        proc = run("watermark", str(no_mbox), "--text", "X",
                   "-o", str(d / "w-nombox.pdf"), expect_fail=True)
        assert "cannot watermark page 1" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr, proc.stderr
        assert "ValueError" not in proc.stderr, proc.stderr
        assert not (d / "w-nombox.pdf").exists()
        # ... but watermarking only an unaffected page still works
        run("watermark", str(no_mbox), "--text", "X", "--pages", "2",
            "-o", str(d / "w-nombox2.pdf"))
        assert "X" in page_text(d / "w-nombox2.pdf", 1)
        print("PASS watermark page without /MediaBox: clean 'cannot watermark page 1' error, no traceback, no file written")
        passed += 1

        # 43. REGRESSION: out-of-range --pages + an existing output must
        # report the page error, not "output already exists" (was: the
        # output check ran before page validation in split/rotate/
        # watermark, so the real problem hid — same class as test 36)
        existing2 = d / "existing2.pdf"
        existing2.write_bytes(merged.read_bytes())
        for cmd_args in (
            ("split", str(b), "--pages", "9", "-o", str(existing2)),
            ("rotate", str(b), "--pages", "9", "-o", str(existing2)),
            ("watermark", str(b), "--text", "X", "--pages", "9",
             "-o", str(existing2)),
        ):
            proc = run(*cmd_args, expect_fail=True)
            assert "out of range" in proc.stderr, proc.stderr
            assert "already exists" not in proc.stderr, proc.stderr
            assert "Traceback" not in proc.stderr, proc.stderr
        assert existing2.read_bytes() == merged.read_bytes()  # untouched
        print("PASS out-of-range --pages + existing output: 'out of range' for split/rotate/watermark, output untouched")
        passed += 1

        # 44. encrypt: output is encrypted, opens with the user
        # password (content and page count preserved), and a wrong
        # password does not open it
        enc = d / "enc.pdf"
        run("encrypt", str(a), "--password", "secret", "-o", str(enc))
        locked = PdfReader(str(enc))
        assert locked.is_encrypted, "encrypted output is not encrypted"
        assert locked.decrypt("wrong") == 0, "wrong password opened the PDF"
        assert locked.decrypt("secret") != 0, "user password did not open it"
        assert len(locked.pages) == 2, f"page count: {len(locked.pages)}"
        assert "Alpha page one" in (locked.pages[0].extract_text() or "")
        print("PASS encrypt: 128-bit encrypted, user password opens it, wrong password does not, content preserved")
        passed += 1

        # 45. encrypt --owner-password: the owner password opens it
        # too (as owner), and metadata carries over
        titled = d / "titled.pdf"
        run("metadata", str(a), "--title", "Secret Doc",
            "-o", str(titled))
        enc2 = d / "enc2.pdf"
        run("encrypt", str(titled), "--password", "user-pw",
            "--owner-password", "owner-pw", "-o", str(enc2))
        locked2 = PdfReader(str(enc2))
        assert locked2.is_encrypted
        from pypdf import PasswordType
        assert locked2.decrypt("owner-pw") == PasswordType.OWNER_PASSWORD
        assert locked2.metadata is not None
        assert locked2.metadata.title == "Secret Doc", locked2.metadata
        locked3 = PdfReader(str(enc2))
        assert locked3.decrypt("user-pw") == PasswordType.USER_PASSWORD
        assert len(locked3.pages) == 2
        print("PASS encrypt --owner-password: owner password opens as owner, user password as user, metadata preserved")
        passed += 1

        # 46. encrypt validation: an empty password, an empty PDF, and
        # an already-encrypted input are all refused cleanly, and no
        # output file is left behind
        proc = run("encrypt", str(a), "--password", "",
                   "-o", str(d / "enc-empty-pw.pdf"), expect_fail=True)
        assert "must not be empty" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "enc-empty-pw.pdf").exists()
        proc = run("encrypt", str(empty), "--password", "secret",
                   "-o", str(d / "enc-empty.pdf"), expect_fail=True)
        assert "nothing to encrypt" in proc.stderr, proc.stderr
        assert not (d / "enc-empty.pdf").exists()
        proc = run("encrypt", str(enc), "--password", "other",
                   "-o", str(d / "enc-enc.pdf"), expect_fail=True)
        assert "is encrypted" in proc.stderr, proc.stderr
        assert not (d / "enc-enc.pdf").exists()
        print("PASS encrypt validation: empty password, empty PDF, and encrypted input refused, no output written")
        passed += 1

        # 47. REGRESSION: metadata on an empty PDF must fail cleanly,
        # like merge/rotate/compress/watermark do (was: it silently
        # wrote a 0-page PDF and exited 0)
        proc = run("metadata", str(empty), "--title", "X",
                   "-o", str(d / "meta-empty.pdf"), expect_fail=True)
        assert "nothing to set metadata on" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "meta-empty.pdf").exists()
        print("PASS metadata empty PDF refused; no 0-page output written")
        passed += 1

        # 48. decrypt: round-trip through the tool's own encrypt —
        # output opens without a password, pages/text preserved, and
        # the output is no longer encrypted
        plain = d / "plain.pdf"
        run("decrypt", str(enc), "--password", "secret", "-o", str(plain))
        unlocked = PdfReader(str(plain))
        assert not unlocked.is_encrypted, "decrypted output is still encrypted"
        assert len(unlocked.pages) == 2
        assert "Alpha page one" in (unlocked.pages[0].extract_text() or "")
        assert "Alpha page two" in (unlocked.pages[1].extract_text() or "")
        # decrypting with the owner password works too
        plain2 = d / "plain2.pdf"
        run("decrypt", str(enc2), "--password", "owner-pw", "-o", str(plain2))
        assert not PdfReader(str(plain2)).is_encrypted
        assert len(PdfReader(str(plain2)).pages) == 2
        print("PASS decrypt: encrypt->decrypt round-trip, output unencrypted, pages/text preserved (user + owner password)")
        passed += 1

        # 49. decrypt: wrong password and empty password refused cleanly;
        # no output file left behind
        proc = run("decrypt", str(enc), "--password", "wrong",
                   "-o", str(d / "wrongpw.pdf"), expect_fail=True)
        assert "wrong password" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "wrongpw.pdf").exists()
        proc = run("decrypt", str(enc), "--password", "",
                   "-o", str(d / "emptypw.pdf"), expect_fail=True)
        assert "must not be empty" in proc.stderr, proc.stderr
        assert not (d / "emptypw.pdf").exists()
        print("PASS decrypt wrong/empty password refused cleanly, no file written")
        passed += 1

        # 50. decrypt: a file that is NOT encrypted is refused, not
        # silently copied unchanged; missing input reports "file not found"
        proc = run("decrypt", str(a), "--password", "secret",
                   "-o", str(d / "copy.pdf"), expect_fail=True)
        assert "not encrypted" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "copy.pdf").exists()
        proc = run("decrypt", str(d / "nope.pdf"), "--password", "secret",
                   "-o", str(d / "x.pdf"), expect_fail=True)
        assert "file not found" in proc.stderr, proc.stderr
        assert not (d / "x.pdf").exists()
        print("PASS decrypt not-encrypted input refused (no silent copy); missing input reports 'file not found'")
        passed += 1

        # 51. decrypt: metadata and page count preserved; overwrite guard
        # applies (refuses without --force, works with it); output==input
        # refused even with --force
        locked_titled = d / "locked-titled.pdf"
        run("encrypt", str(titled), "--password", "pw",
            "-o", str(locked_titled))
        detitled = d / "detitled.pdf"
        run("decrypt", str(locked_titled), "--password", "pw",
            "-o", str(detitled))
        m = PdfReader(str(detitled)).metadata
        assert m.title == "Secret Doc", m.title
        assert page_count(detitled) == 2
        proc = run("decrypt", str(locked_titled), "--password", "pw",
                   "-o", str(detitled), expect_fail=True)
        assert "already exists" in proc.stderr, proc.stderr
        run("decrypt", str(locked_titled), "--password", "pw",
            "-o", str(detitled), "--force")
        assert page_count(detitled) == 2
        proc = run("decrypt", str(locked_titled), "--password", "pw",
                   "-o", str(locked_titled), "--force", expect_fail=True)
        assert "same file as input" in proc.stderr, proc.stderr
        print("PASS decrypt metadata preserved; overwrite guard + output==input refusal apply")
        passed += 1

        # 52. decrypt: an encrypted empty PDF is refused, like encrypt
        # refuses to encrypt one (encrypt cannot make one, so build it
        # directly with pypdf)
        empty_enc = d / "empty-enc.pdf"
        _we = PdfWriter()
        _we.encrypt(user_password="pw")
        with empty_enc.open("wb") as fh:
            _we.write(fh)
        assert PdfReader(str(empty_enc)).is_encrypted
        proc = run("decrypt", str(empty_enc), "--password", "pw",
                   "-o", str(d / "empty-dec.pdf"), expect_fail=True)
        assert "nothing to decrypt" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "empty-dec.pdf").exists()
        print("PASS decrypt encrypted empty PDF refused; no 0-page output written")
        passed += 1

        # 53. REGRESSION: extract-text on an empty PDF must fail cleanly,
        # like merge/rotate/compress/watermark/metadata/encrypt do (was:
        # it exited 0 and wrote a file holding just a newline — or
        # printed a blank line — silently succeeding on a document
        # with nothing in it)
        proc = run("extract-text", str(empty), "--out",
                   str(d / "empty-text.txt"), expect_fail=True)
        assert "nothing to extract" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "empty-text.txt").exists()
        proc = run("extract-text", str(empty), expect_fail=True)
        assert "nothing to extract" in proc.stderr, proc.stderr
        assert proc.stdout == "", proc.stdout
        print("PASS extract-text empty PDF: clean 'nothing to extract' error, no file written, no blank stdout")
        passed += 1

        # 54. extract-images: one file per embedded image, named
        # "<stem>-page-<N>-img-<M>.png"; the same image drawn twice on a
        # page is one XObject, so it is extracted once; files are valid
        # PNGs with the right dimensions
        img2_pdf = d / "img2.pdf"
        png64 = d / "red64.png"
        png32 = d / "red32.png"
        make_png(png64, 64, 64)
        make_png(png32, 32, 32)
        c = canvas.Canvas(str(img2_pdf), pagesize=letter)
        c.drawString(72, 720, "Images page one")
        c.drawImage(str(png64), 72, 400, width=200, height=200)
        c.drawImage(str(png64), 300, 400, width=100, height=100)
        c.showPage()
        c.drawString(72, 720, "Images page two")
        c.drawImage(str(png32), 72, 400, width=150, height=150)
        c.showPage()
        c.save()
        assert len(PdfReader(str(img2_pdf)).pages[0].images) == 1
        assert len(PdfReader(str(img2_pdf)).pages[1].images) == 1
        imgs_dir = d / "imgs"
        proc = run("extract-images", str(img2_pdf), "--out-dir", str(imgs_dir))
        assert "extracted 2 image(s) from 2 page(s)" in proc.stdout, proc.stdout
        f1 = imgs_dir / "img2-page-1-img-1.png"
        f2 = imgs_dir / "img2-page-2-img-1.png"
        assert f1.is_file() and f2.is_file()
        # no second file for the twice-drawn image on page 1
        assert not (imgs_dir / "img2-page-1-img-2.png").exists()
        for f, (w, h) in ((f1, (64, 64)), (f2, (32, 32))):
            data = f.read_bytes()
            assert data.startswith(b"\x89PNG\r\n\x1a\n"), data[:8]
            assert struct.unpack(">II", data[16:24]) == (w, h), (f, data[16:24])
        print("PASS extract-images: 2 images -> 2 valid PNG files (right dimensions), twice-drawn image extracted once")
        passed += 1

        # 55. extract-images --pages: only the selected page's images;
        # --out-dir is created when missing
        imgs_sel = d / "imgs-sel"
        assert not imgs_sel.exists()
        proc = run("extract-images", str(img2_pdf), "--pages", "2",
                   "--out-dir", str(imgs_sel))
        assert imgs_sel.is_dir()
        assert (imgs_sel / "img2-page-2-img-1.png").is_file()
        assert not (imgs_sel / "img2-page-1-img-1.png").exists()
        assert "extracted 1 image(s) from 1 page(s)" in proc.stdout, proc.stdout
        print("PASS extract-images --pages 2: only page 2's image extracted, --out-dir created")
        passed += 1

        # 56. extract-images on a PDF with no images: exit 0, "no images
        # found", and the output directory is NOT created (nothing to write)
        imgs_none = d / "imgs-none"
        proc = run("extract-images", str(a), "--out-dir", str(imgs_none))
        assert "no images found" in proc.stdout, proc.stdout
        assert not imgs_none.exists()
        assert not list(d.glob("a-page-*-img-*"))
        print("PASS extract-images with no images: exit 0, 'no images found', no directory created")
        passed += 1

        # 57. extract-images guards: an existing target blocks the whole
        # run (no partial output); --force overwrites; empty and
        # encrypted PDFs are refused like the other subcommands
        guard_imgs = d / "imgs-guard"
        guard_imgs.mkdir()
        sentinel_img = guard_imgs / "img2-page-1-img-1.png"
        sentinel_img.write_bytes(b"keep me")
        proc = run("extract-images", str(img2_pdf), "--out-dir",
                   str(guard_imgs), expect_fail=True)
        assert "already exists" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert sentinel_img.read_bytes() == b"keep me"
        assert not (guard_imgs / "img2-page-2-img-1.png").exists()
        run("extract-images", str(img2_pdf), "--out-dir", str(guard_imgs),
            "--force")
        assert (guard_imgs / "img2-page-2-img-1.png").is_file()
        assert sentinel_img.read_bytes().startswith(b"\x89PNG")
        proc = run("extract-images", str(empty), "--out-dir",
                   str(d / "imgs-empty"), expect_fail=True)
        assert "nothing to extract images from" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (d / "imgs-empty").exists()
        proc = run("extract-images", str(enc), "--out-dir",
                   str(d / "imgs-enc"), expect_fail=True)
        assert "is encrypted" in proc.stderr, proc.stderr
        assert not (d / "imgs-enc").exists()
        print("PASS extract-images guards: existing target blocks run (no partial output), --force works, empty + encrypted PDFs refused")
        passed += 1

        # 58. REGRESSION: extract-text --out must validate the output
        # BEFORE extracting (was: the output check ran after the
        # extraction loop, so a corrupt page reported "cannot extract
        # text" and hid the real problem when the output already
        # existed — same error-hiding class as tests 36 and 43)
        sentinel_txt = d / "sentinel.txt"
        sentinel_txt.write_text("keep me\n", encoding="utf-8")
        proc = run("extract-text", str(bad_stream), "--out",
                   str(sentinel_txt), expect_fail=True)
        assert "already exists" in proc.stderr, proc.stderr
        assert "cannot extract text" not in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert sentinel_txt.read_text(encoding="utf-8") == "keep me\n"
        proc = run("extract-text", str(a), "--out",
                   str(d / "no-such-dir" / "out.txt"), expect_fail=True)
        assert "output directory does not exist" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        print("PASS extract-text --out validates output before extracting: corrupt input + existing output reports 'already exists', output untouched")
        passed += 1


        # 59. toc: nested outline listed with 1-based pages + indent
        toc_pdf = d / "toc.pdf"
        writer = PdfWriter()
        for i in range(4):
            writer.add_blank_page(width=612, height=792)
        writer.add_outline_item("Chapter 1", 0)
        parent = writer.add_outline_item("Chapter 2", 1)
        writer.add_outline_item("Section 2.1", 2, parent=parent)
        writer.add_outline_item("Chapter 3", 3)
        with toc_pdf.open("wb") as fh:
            writer.write(fh)
        proc = run("toc", str(toc_pdf))
        lines = proc.stdout.strip().splitlines()
        assert lines == ["Chapter 1 .... 1", "Chapter 2 .... 2",
                         "  Section 2.1 .... 3", "Chapter 3 .... 4"], lines
        print("PASS toc: nested outline with pages and indentation")
        passed += 1

        # 60. toc --json + no-outline PDF is a plain note / [], exit 0
        proc = run("toc", str(toc_pdf), "--json")
        data = json.loads(proc.stdout)
        assert data == [
            {"title": "Chapter 1", "page": 1, "level": 0},
            {"title": "Chapter 2", "page": 2, "level": 0},
            {"title": "Section 2.1", "page": 3, "level": 1},
            {"title": "Chapter 3", "page": 4, "level": 0},
        ], data
        proc = run("toc", str(a))
        assert "no outline/bookmarks" in proc.stdout, proc.stdout
        proc = run("toc", str(a), "--json")
        assert json.loads(proc.stdout) == []
        proc = run("toc", str(d / "nope.pdf"), expect_fail=True)
        assert "file not found" in proc.stderr and "Traceback" not in proc.stderr
        print("PASS toc --json; no outline -> note/[] exit 0; missing file clean error")
        passed += 1

        # 61. REGRESSION: extract-text --force without --out/--per-page
        # used to be silently ignored (text went to stdout, exit 0)
        proc = run("extract-text", str(a), "--force", expect_fail=True)
        assert "--force needs --out or --per-page" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        print("PASS extract-text --force without an output file is refused, not ignored")
        passed += 1

        # 62. stamp: boxed text on all pages by default, top-right,
        # original text + page count preserved
        def text_positions(path, needle):
            """[(x, y, cm)] of needle's text runs, per page."""
            reader = PdfReader(str(path))
            per_page = []
            for page in reader.pages:
                hits = []

                def visitor(text, cm, tm, font, size, hits=hits):
                    if needle in text:
                        hits.append((cm[4] + tm[4], cm[5] + tm[5], cm))

                page.extract_text(visitor_text=visitor)
                per_page.append(hits)
            return per_page

        stamped = d / "stamped.pdf"
        proc = run("stamp", str(b), "--text", "APPROVED", "-o", str(stamped))
        assert "stamped 3 page(s) with 'APPROVED' at top-right" in proc.stdout, proc.stdout
        assert page_count(stamped) == 3
        for i in range(3):
            assert "APPROVED" in page_text(stamped, i), page_text(stamped, i)
        assert "Beta page one" in page_text(stamped, 0)
        # letter page is 612x792: top-right stamp starts right of
        # centre and near the top (36 pt inset)
        sx, sy, _ = text_positions(stamped, "APPROVED")[0][0]
        assert sx > 306 and sy > 700, (sx, sy)
        print("PASS stamp: 'APPROVED' top-right on all 3 pages, original text + page count preserved")
        passed += 1

        # 63. stamp --pages/--position/--opacity/--color/--font-size:
        # only the selected page, bottom-left
        stamped2 = d / "stamped2.pdf"
        run("stamp", str(b), "--text", "PAID", "--pages", "2",
            "--position", "bottom-left", "--opacity", "0.5",
            "--color", "006100", "--font-size", "24",
            "-o", str(stamped2))
        assert "PAID" not in page_text(stamped2, 0)
        assert "PAID" in page_text(stamped2, 1)
        assert "PAID" not in page_text(stamped2, 2)
        positions = text_positions(stamped2, "PAID")
        assert positions[0] == [] and positions[2] == [], positions
        sx, sy, _ = positions[1][0]
        assert sx < 100 and sy < 100, (sx, sy)  # bottom-left, 36 pt inset
        print("PASS stamp --pages 2 --position bottom-left --opacity/--color/--font-size: only page 2 stamped, bottom-left")
        passed += 1

        # 64. stamp rejects bad options cleanly, no file written;
        # overwrite guard and empty-PDF refusal apply too
        for bad_args in (
            ("--opacity", "0"), ("--opacity", "1.5"), ("--opacity", "nan"),
            ("--font-size", "0"), ("--font-size", "nan"),
            ("--font-size", "inf"), ("--color", "ZZZZZZ"),
            ("--position", "middle"), ("--pages", "9"),
        ):
            proc = run("stamp", str(b), "--text", "X", *bad_args,
                       "-o", str(d / "badstamp.pdf"), expect_fail=True)
            assert "Traceback" not in proc.stderr, proc.stderr
            assert not (d / "badstamp.pdf").exists()
        proc = run("stamp", str(b), "--text", "   ",
                   "-o", str(d / "badstamp.pdf"), expect_fail=True)
        assert "must not be empty" in proc.stderr, proc.stderr
        # text too wide for the page at the given size: clean refusal
        # instead of a stamp clipped off the edge
        proc = run("stamp", str(b), "--text", "X" * 80,
                   "-o", str(d / "badstamp.pdf"), expect_fail=True)
        assert "does not fit" in proc.stderr, proc.stderr
        assert not (d / "badstamp.pdf").exists()
        proc = run("stamp", str(b), "--text", "X", "-o", str(stamped),
                   expect_fail=True)
        assert "already exists" in proc.stderr, proc.stderr
        proc = run("stamp", str(empty), "--text", "X",
                   "-o", str(d / "s-empty.pdf"), expect_fail=True)
        assert "nothing to stamp" in proc.stderr, proc.stderr
        assert not (d / "s-empty.pdf").exists()
        print("PASS stamp bad --opacity/--font-size/--color/--position/--pages/empty/too-wide rejected cleanly; overwrite + empty guards apply")
        passed += 1

        # 65. REGRESSION: watermark/stamp on a page whose box origin is
        # not (0, 0). The overlay used to merge at the default origin,
        # so on /MediaBox [100 100 712 892] the watermark centre sat
        # at (306, 396) — the un-shifted letter centre — instead of
        # the visible centre (406, 496), off-centre and partly
        # outside the visible page.
        from pypdf.generic import RectangleObject

        offset_src = d / "offset.pdf"
        reader = PdfReader(str(b))
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        for page in writer.pages:
            box = RectangleObject((100, 100, 712, 892))  # letter, shifted
            page.mediabox = box
            page.cropbox = box
        with offset_src.open("wb") as fh:
            writer.write(fh)
        offset_marked = d / "offset-marked.pdf"
        run("watermark", str(offset_src), "--text", "DRAFT",
            "-o", str(offset_marked))
        _, _, cm = text_positions(offset_marked, "DRAFT")[0][0]
        # cm translation is the watermark centre (text is centred on it)
        assert abs(cm[4] - 406) < 1 and abs(cm[5] - 496) < 1, cm
        offset_stamped = d / "offset-stamped.pdf"
        run("stamp", str(offset_src), "--text", "APPROVED",
            "-o", str(offset_stamped))
        sx, sy, _ = text_positions(offset_stamped, "APPROVED")[0][0]
        # top-right inside the shifted box: x past the visible centre
        # (406), baseline near the visible top (892 - 36 - box height)
        assert sx > 406 and sy > 800, (sx, sy)
        print("PASS watermark/stamp honour a non-(0,0) page box origin (centred/placed in the visible box)")
        passed += 1

        # 66. REGRESSION: watermark --angle/--font-size nan/inf used to
        # reach reportlab and fail with a cryptic "cannot convert
        # float NaN to integer" page error; now a clean invalid-option
        # error, no file written
        for bad_args in (("--angle", "nan"), ("--angle", "inf"),
                         ("--font-size", "nan"), ("--font-size", "inf")):
            proc = run("watermark", str(b), "--text", "X", *bad_args,
                       "-o", str(d / "badmark2.pdf"), expect_fail=True)
            assert proc.stderr.strip().startswith("error: invalid"), proc.stderr
            assert "Traceback" not in proc.stderr
            assert not (d / "badmark2.pdf").exists()
        print("PASS watermark --angle/--font-size nan/inf rejected as invalid options, no file written")
        passed += 1

        # 67. delete-pages: remove 1,3 of 5, rest kept in order,
        # metadata preserved
        del_src = d / "del-src.pdf"
        writer = PdfWriter()
        for page in PdfReader(str(merged)).pages:
            writer.add_page(page)
        writer.add_metadata({"/Title": "Keep Me", "/Author": "Simple"})
        with del_src.open("wb") as fh:
            writer.write(fh)
        trimmed = d / "trimmed.pdf"
        proc = run("delete-pages", str(del_src), "--pages", "1,3",
                   "-o", str(trimmed))
        assert page_count(trimmed) == 3, page_count(trimmed)
        assert "Alpha page two" in page_text(trimmed, 0)
        assert "Beta page two" in page_text(trimmed, 1)
        assert "Beta page three" in page_text(trimmed, 2)
        meta = PdfReader(str(trimmed)).metadata
        assert meta.title == "Keep Me" and meta.author == "Simple", meta
        assert "deleted 2 page(s) (1,3)" in proc.stdout, proc.stdout
        assert "3 page(s) remain" in proc.stdout, proc.stdout
        print("PASS delete-pages --pages 1,3: remaining pages in order, metadata preserved")
        passed += 1

        # 68. delete-pages guards: delete-all refused (also when the
        # output exists — input validation runs before the output
        # check), out-of-range, empty, missing input, overwrite/--force,
        # output == input; duplicates in the spec count once
        proc = run("delete-pages", str(b), "--pages", "1-3",
                   "-o", str(d / "none-left.pdf"), expect_fail=True)
        assert "refusing to delete all" in proc.stderr, proc.stderr
        assert not (d / "none-left.pdf").exists()
        proc = run("delete-pages", str(b), "--pages", "1,1-3",
                   "-o", str(trimmed), expect_fail=True)
        assert "refusing to delete all" in proc.stderr, proc.stderr
        proc = run("delete-pages", str(b), "--pages", "9",
                   "-o", str(d / "bad-del.pdf"), expect_fail=True)
        assert "out of range" in proc.stderr, proc.stderr
        assert not (d / "bad-del.pdf").exists()
        proc = run("delete-pages", str(empty), "--pages", "1",
                   "-o", str(d / "bad-del.pdf"), expect_fail=True)
        assert "nothing to delete" in proc.stderr, proc.stderr
        proc = run("delete-pages", str(d / "nope.pdf"), "--pages", "1",
                   "-o", str(trimmed), expect_fail=True)
        assert "file not found" in proc.stderr, proc.stderr
        proc = run("delete-pages", str(b), "--pages", "2",
                   "-o", str(trimmed), expect_fail=True)
        assert "already exists" in proc.stderr, proc.stderr
        run("delete-pages", str(b), "--pages", "2,2", "-o", str(trimmed),
            "--force")
        assert page_count(trimmed) == 2
        assert "Beta page one" in page_text(trimmed, 0)
        assert "Beta page three" in page_text(trimmed, 1)
        proc = run("delete-pages", str(b), "--pages", "1",
                   "-o", str(b), "--force", expect_fail=True)
        assert "same file as input" in proc.stderr, proc.stderr
        assert page_count(b) == 3
        print("PASS delete-pages guards: delete-all/out-of-range/empty/missing/overwrite/output==input refused cleanly, --force + duplicate spec ok")
        passed += 1

        # 69. REGRESSION: an output hard-linked to the input has a
        # different path but the same inode, so the path-identity
        # check missed it and split --force overwrote/truncated the
        # input file itself. Now refused like output == input.
        hard_src = d / "hard-src.pdf"
        make_pdf(hard_src, ["Hard one", "Hard two"])
        hard_out = d / "hard-out.pdf"
        os.link(hard_src, hard_out)
        proc = run("split", str(hard_src), "--pages", "1",
                   "-o", str(hard_out), "--force", expect_fail=True)
        assert "same file as input" in proc.stderr, proc.stderr
        assert page_count(hard_src) == 2
        assert "Hard two" in page_text(hard_src, 1)
        print("PASS fix: output hard-linked to input refused, input untouched")
        passed += 1

        # 70. reorder-pages: explicit order, ranges in both
        # directions, and the reverse shortcut; metadata preserved
        reordered = d / "reordered.pdf"
        proc = run("reorder-pages", str(del_src), "--order", "5,1,3,2,4",
                   "-o", str(reordered))
        assert page_count(reordered) == 5, page_count(reordered)
        for idx, text in enumerate(
                ("Beta page three", "Alpha page one", "Beta page one",
                 "Alpha page two", "Beta page two")):
            assert text in page_text(reordered, idx), (idx, page_text(reordered, idx))
        meta = PdfReader(str(reordered)).metadata
        assert meta.title == "Keep Me" and meta.author == "Simple", meta
        assert "reordered 5 page(s) (5,1,3,2,4)" in proc.stdout, proc.stdout
        run("reorder-pages", str(b), "--order", "3,1-2",
            "-o", str(reordered), "--force")
        assert "Beta page three" in page_text(reordered, 0)
        assert "Beta page one" in page_text(reordered, 1)
        assert "Beta page two" in page_text(reordered, 2)
        run("reorder-pages", str(b), "--order", "3-1",
            "-o", str(reordered), "--force")
        assert "Beta page three" in page_text(reordered, 0)
        assert "Beta page one" in page_text(reordered, 2)
        run("reorder-pages", str(b), "--order", "reverse",
            "-o", str(reordered), "--force")
        assert "Beta page three" in page_text(reordered, 0)
        assert "Beta page two" in page_text(reordered, 1)
        assert "Beta page one" in page_text(reordered, 2)
        print("PASS reorder-pages: explicit order, mixed/descending ranges, reverse, metadata preserved")
        passed += 1

        # 71. reorder-pages guards: --order must be a strict
        # permutation — missing, duplicate, out-of-range, and bad
        # syntax all exit 2 with no file written (also when the
        # output exists: validation runs before the output check);
        # empty/missing input, overwrite/--force, output == input,
        # and hard-linked output refused like delete-pages
        bad_order = d / "bad-order.pdf"
        for order, needle in (
                ("1,3", "missing page(s) 2"),
                ("1,1,2", "page 1 appears more than once"),
                ("1,2,4", "out of range"),
                ("1,2,0", "page numbers start at 1"),
                ("1,,2", "empty element"),
                ("abc", "invalid --order"),
                ("", "empty --order")):
            proc = run("reorder-pages", str(b), "--order", order,
                       "-o", str(bad_order), expect_fail=True)
            assert proc.returncode == 2, (order, proc.returncode, proc.stderr)
            assert needle in proc.stderr, (order, proc.stderr)
            assert "Traceback" not in proc.stderr
            assert not bad_order.exists()
        proc = run("reorder-pages", str(b), "--order", "1,1,2",
                   "-o", str(reordered), expect_fail=True)
        assert proc.returncode == 2 and "more than once" in proc.stderr, proc.stderr
        proc = run("reorder-pages", str(empty), "--order", "reverse",
                   "-o", str(bad_order), expect_fail=True)
        assert "nothing to reorder" in proc.stderr, proc.stderr
        assert not bad_order.exists()
        proc = run("reorder-pages", str(d / "nope.pdf"), "--order", "1",
                   "-o", str(reordered), expect_fail=True)
        assert "file not found" in proc.stderr, proc.stderr
        proc = run("reorder-pages", str(b), "--order", "2,1,3",
                   "-o", str(reordered), expect_fail=True)
        assert "already exists" in proc.stderr, proc.stderr
        proc = run("reorder-pages", str(b), "--order", "2,1,3",
                   "-o", str(b), "--force", expect_fail=True)
        assert "same file as input" in proc.stderr, proc.stderr
        assert page_count(b) == 3
        proc = run("reorder-pages", str(hard_src), "--order", "2,1",
                   "-o", str(hard_out), "--force", expect_fail=True)
        assert "same file as input" in proc.stderr, proc.stderr
        assert "Hard two" in page_text(hard_src, 1)
        print("PASS reorder-pages guards: missing/duplicate/out-of-range/syntax exit 2, empty/missing/overwrite/output==input/hardlink refused")
        passed += 1

        # 72. REGRESSION: a page number with thousands of digits
        # (--pages 999...9) used to raise ValueError out of int()
        # (Python's 4300-digit conversion limit) as an uncaught
        # traceback. Now a clean out-of-range error, no file written.
        huge = "9" * 5000
        for args in (("split", str(b), "--pages", huge),
                     ("split", str(b), "--pages", f"1-{huge}"),
                     ("delete-pages", str(b), "--pages", huge)):
            proc = run(*args, "-o", str(bad_order), expect_fail=True)
            assert "out of range" in proc.stderr, proc.stderr[:200]
            assert "Traceback" not in proc.stderr
            assert not bad_order.exists()
        proc = run("reorder-pages", str(b), "--order", f"1,2,{huge}",
                   "-o", str(bad_order), expect_fail=True)
        assert proc.returncode == 2, (proc.returncode, proc.stderr[:200])
        assert "out of range" in proc.stderr, proc.stderr[:200]
        assert "Traceback" not in proc.stderr
        assert not bad_order.exists()
        print("PASS fix: 5000-digit page number rejected cleanly (was: ValueError traceback)")
        passed += 1

        # 73. insert-pages: selected pages of the insert file land
        # before the base's page --at, in the order given; the base
        # document's metadata is preserved
        inserted = d / "inserted.pdf"
        proc = run("insert-pages", str(titled), str(b), "--at", "2",
                   "--pages", "3,1", "-o", str(inserted))
        assert page_count(inserted) == 4, page_count(inserted)
        for idx, text in enumerate(
                ("Alpha page one", "Beta page three", "Beta page one",
                 "Alpha page two")):
            assert text in page_text(inserted, idx), (
                idx, page_text(inserted, idx))
        meta = PdfReader(str(inserted)).metadata
        assert meta.title == "Secret Doc", meta
        assert "inserted 2 page(s) (3,1)" in proc.stdout, proc.stdout
        assert "at position 2" in proc.stdout, proc.stdout
        assert "4 page(s) total" in proc.stdout, proc.stdout
        print("PASS insert-pages --at 2 --pages 3,1: pages inserted in order before base page 2, base metadata preserved")
        passed += 1

        # 74. insert-pages: --at 1 prepends, --at count+1 appends,
        # and without --pages every page of the insert file is taken;
        # an empty base accepts --at 1 (its only position)
        run("insert-pages", str(a), str(b), "--at", "1", "--pages", "2",
            "-o", str(inserted), "--force")
        assert page_count(inserted) == 3
        assert "Beta page two" in page_text(inserted, 0)
        assert "Alpha page one" in page_text(inserted, 1)
        run("insert-pages", str(a), str(b), "--at", "3",
            "-o", str(inserted), "--force")
        assert page_count(inserted) == 5
        assert "Alpha page two" in page_text(inserted, 1)
        assert "Beta page one" in page_text(inserted, 2)
        assert "Beta page three" in page_text(inserted, 4)
        run("insert-pages", str(empty), str(b), "--at", "1",
            "-o", str(inserted), "--force")
        assert page_count(inserted) == 3
        assert "Beta page one" in page_text(inserted, 0)
        print("PASS insert-pages: --at 1 prepends, --at count+1 appends all pages by default, empty base accepts --at 1")
        passed += 1

        # 75. insert-pages guards: a bad --at or --pages exits 2 and
        # writes nothing (also when the output exists: validation
        # runs before the output check, leaving it untouched);
        # missing/empty insert file, overwrite/--force, and
        # output == base or insert file refused
        bad_insert = d / "bad-insert.pdf"
        for extra, needle in (
                (("--at", "0"), "position out of range"),
                (("--at", "4"), "position out of range"),
                (("--at", "-1"), "invalid --at"),
                (("--at", "abc"), "invalid --at"),
                (("--at", "1.5"), "invalid --at"),
                (("--at", "9" * 5000), "position out of range"),
                (("--at", "2", "--pages", "9"), "out of range"),
                (("--at", "2", "--pages", "3-1"), "start (3) > end (1)"),
                (("--at", "2", "--pages", ""), "empty --pages")):
            proc = run("insert-pages", str(a), str(b), *extra,
                       "-o", str(bad_insert), expect_fail=True)
            assert proc.returncode == 2, (extra, proc.returncode, proc.stderr)
            assert needle in proc.stderr, (extra, proc.stderr[:200])
            assert "Traceback" not in proc.stderr
            assert not bad_insert.exists()
        sentinel_bytes = reordered.read_bytes()
        proc = run("insert-pages", str(a), str(b), "--at", "9",
                   "-o", str(reordered), expect_fail=True)
        assert proc.returncode == 2 and "out of range" in proc.stderr
        assert reordered.read_bytes() == sentinel_bytes  # untouched
        proc = run("insert-pages", str(empty), str(b), "--at", "2",
                   "-o", str(bad_insert), expect_fail=True)
        assert proc.returncode == 2 and "out of range" in proc.stderr
        assert not bad_insert.exists()
        proc = run("insert-pages", str(a), str(d / "nope.pdf"),
                   "--at", "1", "-o", str(bad_insert), expect_fail=True)
        assert "file not found" in proc.stderr, proc.stderr
        assert not bad_insert.exists()
        proc = run("insert-pages", str(a), str(empty), "--at", "1",
                   "-o", str(bad_insert), expect_fail=True)
        assert "nothing to insert" in proc.stderr, proc.stderr
        assert not bad_insert.exists()
        proc = run("insert-pages", str(a), str(b), "--at", "2",
                   "-o", str(inserted), expect_fail=True)
        assert "already exists" in proc.stderr, proc.stderr
        for target in (a, b):
            proc = run("insert-pages", str(a), str(b), "--at", "2",
                       "-o", str(target), "--force", expect_fail=True)
            assert "same file as input" in proc.stderr, proc.stderr
        assert page_count(a) == 2 and page_count(b) == 3
        print("PASS insert-pages guards: bad --at/--pages exit 2 no output, missing/empty insert, overwrite, output==base/insert refused")
        passed += 1

        # 76. REGRESSION: an output target that is a directory used
        # to pass the output check under --force and fail only at
        # write time, so extract-text --per-page wrote page 1's file
        # before hitting page 2's directory target (partial output).
        # Now refused up front, before anything is written.
        dir_guard = d / "dir-guard"
        dir_guard.mkdir()
        (dir_guard / "b-page-2.txt").mkdir()
        proc = run("extract-text", str(b), "--per-page", "--out-dir",
                   str(dir_guard), "--force", expect_fail=True)
        assert "output is a directory" in proc.stderr, proc.stderr
        assert "Traceback" not in proc.stderr
        assert not (dir_guard / "b-page-1.txt").exists()
        assert not (dir_guard / "b-page-3.txt").exists()
        proc = run("split", str(b), "--pages", "1", "-o", str(dir_guard),
                   "--force", expect_fail=True)
        assert "output is a directory" in proc.stderr, proc.stderr
        print("PASS fix: directory output target refused up front, no partial --per-page output (was: page 1 written, then failure)")
        passed += 1

        # 77. rotate-pages: each named page gets its OWN angle
        # (distinct from rotate's one uniform angle); a range item
        # turns every page in it; unnamed pages keep their rotation;
        # text and metadata are preserved
        per_page = d / "per-page-rotated.pdf"
        proc = run("rotate-pages", str(b), "--angles", "1:90,2:-90",
                   "-o", str(per_page))
        rots = [PdfReader(str(per_page)).pages[i].rotation for i in range(3)]
        assert rots == [90, 270, 0], f"rotations: {rots}"
        assert "rotated 2 page(s) by per-page angles (1:90,2:-90)" in proc.stdout, proc.stdout
        assert "Beta page one" in page_text(per_page, 0)
        run("rotate-pages", str(b), "--angles", "2-3:180",
            "-o", str(per_page), "--force")
        rots = [PdfReader(str(per_page)).pages[i].rotation for i in range(3)]
        assert rots == [0, 180, 180], f"rotations: {rots}"
        run("rotate-pages", str(titled), "--angles", "1:90,2:180",
            "-o", str(per_page), "--force")
        assert PdfReader(str(per_page)).metadata.title == "Secret Doc"
        rots = [PdfReader(str(per_page)).pages[i].rotation for i in range(2)]
        assert rots == [90, 180], f"rotations: {rots}"
        print("PASS rotate-pages --angles 1:90,2:-90: per-page angles, unnamed page unchanged, range item + metadata preserved")
        passed += 1

        # 78. rotate-pages normalisation + last-wins + relative turns:
        # 450 -> 90, 360 -> no turn, a page named twice takes the
        # LAST angle (all:90 then 2:450/3:360), and turning an
        # already-rotated page back lands on canonical 0, not 360
        run("rotate-pages", str(b), "--angles", "all:90,2:450,3:360",
            "-o", str(per_page), "--force")
        rots = [PdfReader(str(per_page)).pages[i].rotation for i in range(3)]
        assert rots == [90, 90, 0], f"rotations: {rots}"
        turned_back = d / "turned-back.pdf"
        run("rotate-pages", str(per_page), "--angles", "1:-90",
            "-o", str(turned_back))
        rots = [PdfReader(str(turned_back)).pages[i].rotation for i in range(3)]
        assert rots == [0, 90, 0], f"rotations: {rots}"
        print("PASS rotate-pages all:90,2:450,3:360 normalised + last-wins; relative -90 back to canonical 0")
        passed += 1

        # 79. rotate-pages guards: bad --angles exits 2 and writes
        # nothing (validation before the output check, so an existing
        # output is untouched); empty PDF, overwrite, and
        # output == input refused
        bad_angles = d / "bad-angles.pdf"
        for spec, needle in (
                ("1:45", "multiple of 90"),
                ("9:90", "out of range"),
                ("3-1:90", "start (3) > end (1)"),
                ("1-50000000:90", "out of range"),
                ("0:90", "start at 1"),
                ("1", "invalid --angles"),
                ("1:", "invalid --angles"),
                (":90", "invalid --angles"),
                ("1:90,", "empty element"),
                ("", "empty --angles"),
                ("1:abc", "invalid angle"),
                ("1:" + "9" * 5000, "angle out of range")):
            proc = run("rotate-pages", str(b), "--angles", spec,
                       "-o", str(bad_angles), expect_fail=True)
            assert proc.returncode == 2, (spec, proc.returncode, proc.stderr)
            assert needle in proc.stderr, (spec, proc.stderr[:200])
            assert "Traceback" not in proc.stderr
            assert not bad_angles.exists()
        sentinel_bytes = per_page.read_bytes()
        proc = run("rotate-pages", str(b), "--angles", "1:45",
                   "-o", str(per_page), expect_fail=True)
        assert proc.returncode == 2 and "multiple of 90" in proc.stderr
        assert per_page.read_bytes() == sentinel_bytes  # untouched
        proc = run("rotate-pages", str(empty), "--angles", "1:90",
                   "-o", str(bad_angles), expect_fail=True)
        assert "nothing to rotate" in proc.stderr, proc.stderr
        assert not bad_angles.exists()
        proc = run("rotate-pages", str(b), "--angles", "1:90",
                   "-o", str(per_page), expect_fail=True)
        assert "already exists" in proc.stderr, proc.stderr
        proc = run("rotate-pages", str(b), "--angles", "1:90",
                   "-o", str(b), "--force", expect_fail=True)
        assert "same file as input" in proc.stderr, proc.stderr
        assert page_count(b) == 3
        print("PASS rotate-pages guards: bad --angles exit 2 no output, empty/overwrite/output==input refused")
        passed += 1

        # 80. REGRESSION: an explicit --pages "" used to be treated as
        # "no selection" by the optional---pages commands (truthiness
        # check), silently selecting ALL pages — rotate turned the
        # whole document, extract-text printed everything. It must
        # reach parse_page_spec and be rejected like any empty spec.
        for cmd_args, out_name in (
                (("rotate", str(b), "--pages", ""), "empty-pages-r.pdf"),
                (("watermark", str(b), "--text", "X", "--pages", ""),
                 "empty-pages-w.pdf"),
                (("stamp", str(b), "--text", "X", "--pages", ""),
                 "empty-pages-s.pdf")):
            proc = run(*cmd_args, "-o", str(d / out_name), expect_fail=True)
            assert "empty --pages" in proc.stderr, proc.stderr
            assert "Traceback" not in proc.stderr
            assert not (d / out_name).exists()
        proc = run("extract-text", str(b), "--pages", "", expect_fail=True)
        assert "empty --pages" in proc.stderr, proc.stderr
        assert proc.stdout == "", proc.stdout
        proc = run("extract-images", str(img2_pdf), "--pages", "",
                   "--out-dir", str(d / "imgs-empty-pages"),
                   expect_fail=True)
        assert "empty --pages" in proc.stderr, proc.stderr
        assert not (d / "imgs-empty-pages").exists()
        proc = run("rotate", str(b), "--pages", " ",
                   "-o", str(d / "empty-pages-r.pdf"), expect_fail=True)
        assert "empty --pages" in proc.stderr, proc.stderr
        assert not (d / "empty-pages-r.pdf").exists()
        print("PASS fix: --pages '' rejected by rotate/watermark/stamp/extract-text/extract-images (was: silently all pages)")
        passed += 1

        # 81. reverse-pages: whole document back to front; with
        # --pages only the selected slots reverse among themselves
        # (unselected pages stay in place), spec order/duplicates
        # do not matter, a single selected page is a no-op copy,
        # and metadata is preserved
        reversed_pdf = d / "reversed.pdf"
        proc = run("reverse-pages", str(del_src), "-o", str(reversed_pdf))
        assert page_count(reversed_pdf) == 5, page_count(reversed_pdf)
        for idx, text in enumerate(
                ("Beta page three", "Beta page two", "Beta page one",
                 "Alpha page two", "Alpha page one")):
            assert text in page_text(reversed_pdf, idx), (
                idx, page_text(reversed_pdf, idx))
        meta = PdfReader(str(reversed_pdf)).metadata
        assert meta.title == "Keep Me" and meta.author == "Simple", meta
        assert "reversed 5 page(s)" in proc.stdout, proc.stdout
        # --pages 2-4: slots 2,3,4 reverse -> 1,4,3,2,5
        proc = run("reverse-pages", str(del_src), "--pages", "2-4",
                   "-o", str(reversed_pdf), "--force")
        for idx, text in enumerate(
                ("Alpha page one", "Beta page two", "Beta page one",
                 "Alpha page two", "Beta page three")):
            assert text in page_text(reversed_pdf, idx), (
                idx, page_text(reversed_pdf, idx))
        assert "reversed 3 selected page(s) (2-4)" in proc.stdout, proc.stdout
        # --pages 1,3,5: non-contiguous slots -> 5,2,3,4,1
        run("reverse-pages", str(del_src), "--pages", "1,3,5",
            "-o", str(reversed_pdf), "--force")
        for idx, text in enumerate(
                ("Beta page three", "Alpha page two", "Beta page one",
                 "Beta page two", "Alpha page one")):
            assert text in page_text(reversed_pdf, idx), (
                idx, page_text(reversed_pdf, idx))
        # spec order and duplicates do not matter: 5,1,5 == 1,5
        run("reverse-pages", str(del_src), "--pages", "5,1,5",
            "-o", str(reversed_pdf), "--force")
        assert "Beta page three" in page_text(reversed_pdf, 0)
        assert "Alpha page two" in page_text(reversed_pdf, 1)
        assert "Alpha page one" in page_text(reversed_pdf, 4)
        # a single selected page reverses to itself
        run("reverse-pages", str(del_src), "--pages", "3",
            "-o", str(reversed_pdf), "--force")
        assert "Alpha page one" in page_text(reversed_pdf, 0)
        assert "Beta page one" in page_text(reversed_pdf, 2)
        assert "Beta page three" in page_text(reversed_pdf, 4)
        print("PASS reverse-pages: full reverse, --pages slots reversed in place (contiguous/non-contiguous), metadata preserved")
        passed += 1

        # 82. reverse-pages guards: empty PDF and bad --pages
        # (including an explicit --pages "") refused with no
        # output, validation before the output check so an
        # existing output stays untouched; missing input,
        # overwrite, output == input, hard-linked and directory
        # outputs refused like the other page commands
        bad_reverse = d / "bad-reverse.pdf"
        for spec, needle in (
                ("", "empty --pages"),
                ("9", "out of range"),
                ("3-1", "start (3) > end (1)"),
                ("0", "start at 1"),
                ("abc", "invalid page spec")):
            proc = run("reverse-pages", str(b), "--pages", spec,
                       "-o", str(bad_reverse), expect_fail=True)
            assert proc.returncode == 1, (spec, proc.returncode, proc.stderr)
            assert needle in proc.stderr, (spec, proc.stderr)
            assert "Traceback" not in proc.stderr
            assert not bad_reverse.exists()
        sentinel_bytes = reversed_pdf.read_bytes()
        proc = run("reverse-pages", str(b), "--pages", "9",
                   "-o", str(reversed_pdf), expect_fail=True)
        assert "out of range" in proc.stderr, proc.stderr
        assert reversed_pdf.read_bytes() == sentinel_bytes  # untouched
        proc = run("reverse-pages", str(empty),
                   "-o", str(bad_reverse), expect_fail=True)
        assert "nothing to reverse" in proc.stderr, proc.stderr
        assert not bad_reverse.exists()
        proc = run("reverse-pages", str(d / "nope.pdf"),
                   "-o", str(reversed_pdf), expect_fail=True)
        assert "file not found" in proc.stderr, proc.stderr
        proc = run("reverse-pages", str(b),
                   "-o", str(reversed_pdf), expect_fail=True)
        assert "already exists" in proc.stderr, proc.stderr
        proc = run("reverse-pages", str(b), "-o", str(b),
                   "--force", expect_fail=True)
        assert "same file as input" in proc.stderr, proc.stderr
        assert page_count(b) == 3
        proc = run("reverse-pages", str(hard_src),
                   "-o", str(hard_out), "--force", expect_fail=True)
        assert "same file as input" in proc.stderr, proc.stderr
        assert "Hard two" in page_text(hard_src, 1)
        proc = run("reverse-pages", str(b), "-o", str(dir_guard),
                   "--force", expect_fail=True)
        assert "output is a directory" in proc.stderr, proc.stderr
        print("PASS reverse-pages guards: empty/bad --pages (exit 1, no output), missing/overwrite/output==input/hardlink/directory refused")
        passed += 1

        # 83. REGRESSION: write_pdf used to open the output with
        # "wb", truncating it before writing — a failure mid-write
        # (disk full, writer error) left a partial file behind and
        # destroyed the previous output under --force. It now
        # writes a sibling temp file and os.replace()s it, so a
        # failed write leaves the old output (or no output)
        # untouched, with no temp file left behind; a successful
        # write keeps the old file's permission bits and follows
        # a symlinked output to its target.
        sys.path.insert(0, str(ROOT))
        import pdf_toolkit

        class BoomWriter:
            def write(self, fh):
                fh.write(b"%PDF-partial-garbage")
                raise OSError("No space left on device (simulated)")

        atomic_out = d / "atomic-out.pdf"
        atomic_out.write_bytes(b"SENTINEL-ORIGINAL")
        try:
            pdf_toolkit.write_pdf(BoomWriter(), atomic_out)
            raise AssertionError("write_pdf should have raised")
        except pdf_toolkit.ToolkitError as exc:
            assert "cannot write" in str(exc), exc
        assert atomic_out.read_bytes() == b"SENTINEL-ORIGINAL"
        atomic_new = d / "atomic-new.pdf"
        try:
            pdf_toolkit.write_pdf(BoomWriter(), atomic_new)
            raise AssertionError("write_pdf should have raised")
        except pdf_toolkit.ToolkitError:
            pass
        assert not atomic_new.exists()
        assert not list(d.glob(".*.tmp")), list(d.glob(".*.tmp"))
        # successful write: valid PDF, previous mode preserved
        atomic_out.chmod(0o640)
        ok_writer = PdfWriter()
        ok_writer.add_blank_page(200, 200)
        pdf_toolkit.write_pdf(ok_writer, atomic_out)
        assert page_count(atomic_out) == 1
        assert atomic_out.stat().st_mode & 0o777 == 0o640, (
            oct(atomic_out.stat().st_mode))
        # symlinked output: the link stays, its target is replaced
        link_target = d / "link-target.pdf"
        link_target.write_bytes(b"OLD")
        link_out = d / "link-out.pdf"
        os.symlink(link_target, link_out)
        ok_writer = PdfWriter()
        ok_writer.add_blank_page(200, 200)
        pdf_toolkit.write_pdf(ok_writer, link_out)
        assert link_out.is_symlink()
        assert page_count(link_target) == 1
        print("PASS fix: write_pdf is atomic (failed write leaves old/no output, no temp left; mode + symlink preserved)")
        passed += 1

    print(f"\n{passed}/83 tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
