#!/usr/bin/env python3
"""End-to-end tests for pdf_toolkit.py.

Generates real sample PDFs with reportlab (test-only dependency), then runs
the CLI as a subprocess and checks the results. Run from the repo root:

    python tests/test_pdf_toolkit.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "pdf_toolkit.py"

try:
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas
except ImportError:
    sys.stderr.write("test dependency missing: pip install reportlab\n")
    raise SystemExit(2)

from pypdf import PdfReader  # noqa: E402  (runtime dep, already required)


def make_pdf(path: Path, page_texts: list[str]) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    for text in page_texts:
        c.drawString(72, 720, text)
        c.showPage()
    c.save()


def run(*args: str, expect_fail: bool = False) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [sys.executable, str(TOOL), *args],
        capture_output=True, text=True,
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

    print(f"\n{passed}/20 tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
