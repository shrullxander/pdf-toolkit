# pdf-toolkit

A small offline command-line tool to merge PDFs, split out a page range,
rotate pages, and extract text. One file, one dependency ([pypdf](https://pypdf.readthedocs.io/)).

## Install

Requires Python 3.10+.

```bash
pip install -r requirements.txt
```

Or just `pip install pypdf`.

## Usage

```bash
# Merge several PDFs into one
python pdf_toolkit.py merge a.pdf b.pdf c.pdf -o merged.pdf

# Split out pages 2-4 (1-based, inclusive) into a new PDF
python pdf_toolkit.py split input.pdf --pages 2-4 -o part.pdf

# A single page, or a comma list, also works
python pdf_toolkit.py split input.pdf --pages 3 -o page3.pdf
python pdf_toolkit.py split input.pdf --pages 1,3-5 -o selection.pdf

# Extract text to stdout
python pdf_toolkit.py extract-text input.pdf

# Rotate all pages 90 degrees clockwise (default angle)
python pdf_toolkit.py rotate input.pdf -o rotated.pdf

# Rotate only pages 2-3 by 180 degrees
python pdf_toolkit.py rotate input.pdf --angle 180 --pages 2-3 -o rotated.pdf

# Extract text from pages 1-2 into a file
python pdf_toolkit.py extract-text input.pdf --pages 1-2 --out text.txt
```

By default the tool refuses to overwrite an existing output file; pass
`--force` to overwrite.

Errors (missing file, invalid PDF, out-of-range pages, encrypted PDF) are
reported as a single clean `error: ...` line on stderr with a non-zero exit
code — no traceback.

## Tests

```bash
python tests/test_pdf_toolkit.py
```

The test script generates its own sample PDFs with reportlab (test-only
dependency, not needed to run the tool) and checks merge page counts, split
page ranges, extracted text content, and out-of-range error handling.

## Honest limits

- **Text extraction is only as good as the PDF.** Scanned/image-only PDFs
  contain no text layer, so `extract-text` returns nothing for them — this
  tool has no OCR. Some PDFs also store text in odd orders or with missing
  spaces, and extraction will reflect that.
- **No encrypted PDFs.** Password-protected files are rejected with a clean
  error; there is no password option.
- **No editing beyond rotation.** It does not reorder (beyond a split selection),
  compress, redact, annotate, or fill forms. It does not preserve
  interactive form fields, JavaScript, or attachments when merging/splitting/rotating
  — page content is what survives.
- **No page content changes.** Merge and split copy pages as-is; fonts and
  images are carried over, but the tool does not re-render anything.
- **Large files** are held in memory by pypdf, so very large PDFs may use a
  lot of RAM.

## License

MIT — see [LICENSE](LICENSE).
