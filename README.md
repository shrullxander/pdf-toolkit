# pdf-toolkit

A small offline command-line tool to merge PDFs, split out a page range,
delete selected pages, reorder pages, reverse page order,
insert pages from another PDF, rotate pages (uniformly or each by its own
angle), overlay a watermark, stamp boxed text (e.g. APPROVED),
shrink a PDF, extract text and images,
list the outline (bookmarks),
and encrypt or decrypt a PDF with a password. One file, two
dependencies ([pypdf](https://pypdf.readthedocs.io/) and
[reportlab](https://www.reportlab.com/) — reportlab is only needed for the
watermark and stamp commands).

## Install

Requires Python 3.10+.

```bash
pip install -r requirements.txt
```

Or just `pip install pypdf reportlab` (reportlab is only needed for `watermark`/`stamp`).

## Usage

```bash
# Merge several PDFs into one
python pdf_toolkit.py merge a.pdf b.pdf c.pdf -o merged.pdf

# Split out pages 2-4 (1-based, inclusive) into a new PDF
python pdf_toolkit.py split input.pdf --pages 2-4 -o part.pdf

# A single page, or a comma list, also works
python pdf_toolkit.py split input.pdf --pages 3 -o page3.pdf
python pdf_toolkit.py split input.pdf --pages 1,3-5 -o selection.pdf

# Delete pages 2 and 4-5, keeping the rest in order (metadata is
# preserved; deleting every page is refused instead of writing an
# empty PDF)
python pdf_toolkit.py delete-pages input.pdf --pages 2,4-5 -o trimmed.pdf

# Reorder pages into an explicit new order (metadata is preserved).
# --order must list every page exactly once; ranges work in both
# directions and "reverse" flips the whole document.
python pdf_toolkit.py reorder-pages input.pdf --order 3,1,2 -o reordered.pdf
python pdf_toolkit.py reorder-pages input.pdf --order 3,1-2 -o reordered.pdf
python pdf_toolkit.py reorder-pages input.pdf --order reverse -o reordered.pdf

# Reverse the whole document back to front (metadata is preserved)
python pdf_toolkit.py reverse-pages input.pdf -o reversed.pdf

# Reverse only pages 2-4 among themselves, in place: a 5-page document
# becomes 1,4,3,2,5 — unselected pages stay exactly where they were.
# Non-contiguous slots work too: --pages 1,3,5 gives 5,2,3,4,1.
python pdf_toolkit.py reverse-pages input.pdf --pages 2-4 -o reversed.pdf
python pdf_toolkit.py reverse-pages input.pdf --pages 1,3,5 -o reversed.pdf

# Insert pages 1 and 3-5 of insert.pdf into base.pdf before its page 2
# (base metadata is preserved). --at is 1-based: --at 1 prepends and
# --at <page count + 1> appends at the end. Without --pages, every page
# of the insert file is inserted.
python pdf_toolkit.py insert-pages base.pdf insert.pdf --at 2 --pages 1,3-5 -o out.pdf
python pdf_toolkit.py insert-pages base.pdf insert.pdf --at 1 -o out.pdf

# Extract text to stdout
python pdf_toolkit.py extract-text input.pdf

# Rotate all pages 90 degrees clockwise (default angle)
python pdf_toolkit.py rotate input.pdf -o rotated.pdf

# Overlay "DRAFT" diagonally on every page (25% opacity, 45 degrees, grey)
python pdf_toolkit.py watermark input.pdf --text DRAFT -o marked.pdf

# Watermark only page 2, red, half opaque, 30 degrees, larger text
python pdf_toolkit.py watermark input.pdf --text CONFIDENTIAL --pages 2 \
    --opacity 0.5 --angle 30 --color FF0000 --font-size 72 -o marked.pdf

# Stamp boxed "APPROVED" text at the top-right of every page
# (horizontal, opaque, red by default — unlike the diagonal watermark)
python pdf_toolkit.py stamp input.pdf --text APPROVED -o stamped.pdf

# Stamp only pages 1 and 3-5, bottom-left, green, half opaque, larger
python pdf_toolkit.py stamp input.pdf --text PAID --pages 1,3-5     --position bottom-left --color 006100 --opacity 0.5 --font-size 24     -o stamped.pdf

# Shrink a PDF: rewrites it dropping objects nothing references and
# re-compressing streams, and reports the size change
python pdf_toolkit.py compress input.pdf -o smaller.pdf

# Same, but also drop all embedded images (biggest saving for
# image-heavy files, at the cost of the images themselves)
python pdf_toolkit.py compress input.pdf --remove-images -o smaller.pdf

# Rotate only pages 1 and 3 by 180 degrees (comma list, same syntax)
python pdf_toolkit.py rotate input.pdf --angle 180 --pages 1,3 -o rotated.pdf

# Rotate each page by its OWN angle: page 1 by 90 clockwise, page 2 by
# 90 anticlockwise (-90), pages 3-5 by 180; unnamed pages are unchanged
# and metadata is preserved
python pdf_toolkit.py rotate-pages input.pdf --angles 1:90,2:-90,3-5:180 -o rotated.pdf

# Turn everything 90 except page 2, which turns 180 (last item wins)
python pdf_toolkit.py rotate-pages input.pdf --angles all:90,2:180 -o rotated.pdf

# Extract text from pages 1, 3-5 and 8, in that order
python pdf_toolkit.py extract-text input.pdf --pages 1,3-5,8 --out text.txt

# Extract text from pages 1-2 into a file
python pdf_toolkit.py extract-text input.pdf --pages 1-2 --out text.txt

# Extract the embedded images of every page into files named
# input-page-1-img-1.png, input-page-2-img-1.jpg, ... (extension from
# the image data; JPEG stays a JPEG, PNG stays a PNG — no re-encoding)
# into the current directory, or --out-dir images/ to choose a directory
python pdf_toolkit.py extract-images input.pdf
python pdf_toolkit.py extract-images input.pdf --pages 1,3-5 --out-dir images/

# Set the title and author (other metadata is preserved)
python pdf_toolkit.py metadata input.pdf --title "Quarterly Report" --author "Simple" -o tagged.pdf

# Clear one field with an empty string; strip all metadata with --clear
python pdf_toolkit.py metadata input.pdf --author "" -o untitled.pdf
python pdf_toolkit.py metadata input.pdf --clear -o clean.pdf

# --clear composes with field options: strip everything, then set a title
python pdf_toolkit.py metadata input.pdf --clear --title "Quarterly Report" -o clean.pdf

# Show page count, file size, and metadata (title, author, ...) —
# only fields that are actually present are printed
python pdf_toolkit.py info input.pdf

# List the outline (bookmarks) with 1-based page numbers, indented by
# nesting level; --json prints [{title, page, level}, ...]. A PDF with
# no outline prints a plain note and exits 0.
python pdf_toolkit.py toc input.pdf
python pdf_toolkit.py toc input.pdf --json

# Encrypt a PDF with a password (128-bit; pages and metadata are
# carried over unchanged). --owner-password is optional and defaults
# to the user password.
python pdf_toolkit.py encrypt input.pdf --password secret -o locked.pdf
python pdf_toolkit.py encrypt input.pdf --password secret --owner-password boss -o locked.pdf

# Remove password protection again: pages and metadata are carried
# over unchanged, only the encryption is dropped. A wrong password is
# refused, and a file that is not encrypted at all is refused too
# (rather than silently copied unchanged).
python pdf_toolkit.py decrypt locked.pdf --password secret -o plain.pdf

# Extract text to one file per page: input-page-1.txt, input-page-2.txt, ...
# (into the current directory, or --out-dir pages/ to choose a directory)
python pdf_toolkit.py extract-text input.pdf --per-page
python pdf_toolkit.py extract-text input.pdf --per-page --out-dir pages/

# Per-page mode composes with --pages: only pages 1 and 3-5, in that order,
# each in its own file named after its 1-based page number
python pdf_toolkit.py extract-text input.pdf --pages 1,3-5 --per-page --out-dir pages/
```

`--pages` accepts a comma-separated list where each item is a single page
(`3`) or an inclusive range (`2-4`), e.g. `1,3-5,8`. Pages are 1-based and
kept in the order given; duplicates are dropped (`1,1-2` selects pages 1-2).
A reversed range (`3-1`), page `0`, or a page beyond the document's page
count is rejected with a clean error and no output file is written.

`reorder-pages --order` uses the same item syntax (single pages and
inclusive ranges, comma-separated), except ranges may also run backwards
(`3-1` means pages 3, 2, 1) and the whole spec may be the shortcut
`reverse`. Unlike `--pages`, the order must be a strict permutation of
the document: every page exactly once. A missing page, a duplicate, an
out-of-range page, or bad syntax is rejected with exit code 2 and no
output file is written — pages are never silently dropped or duplicated.

`reverse-pages input.pdf [--pages 2-4] -o reversed.pdf` flips the page
order. Without `--pages` the whole document is reversed. With `--pages`,
only the selected page slots change: the pages occupying those positions
are reversed among themselves and every unselected page stays in place
(`--pages 2-4` on 5 pages gives 1,4,3,2,5; `--pages 1,3,5` gives
5,2,3,4,1). The slots are taken in ascending position order, so the order
pages are listed in the spec does not matter and duplicates count once,
as in every `--pages` spec; reversing a single selected page is a no-op
copy. Document metadata is preserved, an empty PDF is refused, and a bad
`--pages` is rejected with no output file written.

`insert-pages base.pdf insert.pdf --at N [--pages 1,3-5] -o out.pdf` inserts
pages from a second PDF into the base document. `--at N` is the 1-based
position the inserted pages occupy: they land immediately before the base's
current page `N`, so `--at 1` prepends and `--at <page count + 1>` appends
after the last page. `--pages` selects which pages of the insert file to
take (same syntax as everywhere else, order kept, duplicates dropped) and
defaults to all of them. A bad `--at` (0, beyond count + 1, or not an
integer) or a bad `--pages` is rejected with exit code 2 and no output file
is written. The base document's metadata is preserved; an empty insert file
is refused, while an empty base accepts `--at 1` (its only position).

`rotate-pages --angles` takes comma-separated `<pages>:<angle>` items,
where `<pages>` is a single page (`1`), an inclusive forward range
(`3-5`), or `all`, and `<angle>` is a multiple of 90 degrees clockwise.
Negative and over-360 angles are normalised (`-90` means 270, `450`
means 90, `360` means no turn), turns are relative to each page's
current rotation, pages not named keep their rotation, and a page named
more than once takes the last angle given (angles do not accumulate) —
so `all:90,2:180` turns everything 90 except page 2. This is the
per-page counterpart of `rotate`'s single uniform `--angle`. A bad item,
a non-multiple-of-90 angle, or an out-of-range page is rejected with
exit code 2 and no output file is written. Document metadata is
preserved.

By default the tool refuses to overwrite an existing output file; pass
`--force` to overwrite. The same guard applies to every `--per-page` file:
if any target file already exists the command fails before writing anything.
`--out-dir` is created if it does not exist; `--out` and `--per-page` cannot
be combined, and `--out-dir` requires `--per-page`.

Errors (missing file, invalid PDF, out-of-range pages, encrypted PDF) are
reported as a single clean `error: ...` line on stderr with a non-zero exit
code — no traceback. PDF outputs are written atomically (a temp file in
the output directory, then renamed over the target), so a failure mid-write
leaves the previous output — or no output — untouched instead of a partial
file; the output directory must therefore be writable, and an overwritten
file keeps its previous permission bits.

## Tests

```bash
python tests/test_pdf_toolkit.py
```

The test script generates its own sample PDFs with reportlab (test-only
dependency, not needed to run the tool) and checks merge page counts, split
page ranges, comma-list page selections (`1,3-5,8`), extracted text content
(including `--per-page` mode), rotation, the `watermark` command (all pages,
`--pages` selection, `--opacity`/`--angle`/`--color`/`--font-size` options,
bad-option rejection, empty-PDF handling, and a page without a `/MediaBox`),
the `stamp` command (all pages top-right by default, `--pages`/`--position`/
`--opacity`/`--color`/`--font-size` options, too-wide text and bad-option
rejection, empty-PDF and overwrite guards), watermark/stamp placement on a
page whose box origin is not (0, 0),
the `compress` command (uncompressed streams shrink, dead objects are
dropped, `--remove-images` drops images but keeps text, size report),
the `info` command (page count, size, title/author when present), the
`metadata` command (set, clear one field, strip all, empty-PDF refusal),
the `encrypt` command (user/owner passwords, wrong password rejected,
metadata preserved, empty password / empty PDF / encrypted input refused),
the `decrypt` command (round-trip through `encrypt`, wrong password and
not-encrypted inputs refused, metadata preserved, empty-PDF refusal,
overwrite guard), the `delete-pages` command (remaining pages in order, metadata preserved, delete-all / out-of-range / empty / overwrite guards), the `reorder-pages` command (explicit order, mixed/descending ranges, `reverse`, metadata preserved, missing/duplicate/out-of-range `--order` rejected with exit 2, empty / overwrite / output==input / hardlink guards), the `insert-pages` command (insert before a 1-based position, `--at 1` prepends, `--at count+1` appends, `--pages` selection or all pages, base metadata preserved, bad `--at`/`--pages` rejected with exit 2 and no output, empty insert / overwrite / output==base-or-insert guards), the `rotate-pages` command (per-page angles incl. ranges and `all`, negative/over-360 normalisation, last-item-wins, relative turns landing on canonical 0–270, metadata preserved, bad `--angles` rejected with exit 2 and no output, empty / overwrite / output==input guards), the `reverse-pages` command (whole-document reverse, `--pages` slots reversed in place incl. non-contiguous selections, metadata preserved, empty / bad-`--pages` / overwrite / output==input / hardlink / directory guards), atomic PDF writes (a failed write leaves the old or no output, no temp file behind; permission bits and symlinked outputs preserved), an explicit `--pages ''` rejected instead of silently selecting all pages, a directory as an output target refused up front with no partial `--per-page` output, the `toc` command (nested outline, --json, no-outline note), the `extract-images` command (one file per embedded
image, valid PNG data with the right dimensions, an image drawn twice on
a page extracted once, `--pages` selection, no-images case exits 0
without creating the output directory, overwrite guard, empty and
encrypted PDFs refused), and out-of-range /
corrupt-input / empty-PDF / missing-input-with-existing-output error handling
(including out-of-range `--pages` combined with an existing output).

## Honest limits

- **Text extraction is only as good as the PDF.** Scanned/image-only PDFs
  contain no text layer, so `extract-text` returns nothing for them — this
  tool has no OCR. Some PDFs also store text in odd orders or with missing
  spaces, and extraction will reflect that.
- **Extracted images are exactly what the PDF stores.** `extract-images`
  writes each embedded image as its own file, no re-encoding — a JPEG comes
  out a JPEG, a PNG a PNG. An image whose format cannot be recognised from
  its data is written with a `.bin` extension instead of guessed at, and an
  exotic image encoding pypdf cannot decode is refused with a clean error
  naming the page, rather than a traceback. A PDF with no images on the
  selected pages is not an error: the command prints "no images found"
  and exits 0.
- **Encrypted inputs are rejected.** Password-protected files cannot be
  read by any command except `decrypt` (there is no password option for
  opening one elsewhere); `encrypt` creates a password-protected copy of
  an unencrypted PDF instead (128-bit, user password to open, optional
  owner password for full permissions), and `decrypt` removes the
  protection again with the right password. Decrypt an encrypted file
  first, then work on the result.
- **Metadata is limited to the /Info dictionary.** `metadata` sets title,
  author, subject, keywords, and creator, and preserves the other fields
  (producer, creation/modification dates) unless `--clear` is used. Other
  /Info entries are dropped, and pypdf always stamps `Producer: pypdf` on
  files it writes — so a `--clear` output still carries that one line.
  It does not edit XMP metadata.
- **Watermark and stamp are overlays, not a flatten.** The text is drawn
  on top of the page content as a real text layer, so it stays extractable
  (and removable by another PDF tool) — a visible mark, not a burn-in.
  Both need reportlab installed; every other command runs on pypdf alone.
  The watermark is centred in the visible (crop) box and the stamp is
  placed inside it (36 pt inset; `--position` is one of `top-left`,
  `top-center`, `top-right`, `center`, `bottom-left`, `bottom-center`,
  `bottom-right`), including pages whose box origin is not (0, 0). On a
  page with a `/Rotate` entry the mark rotates with the page, like the
  page content does. A stamp whose boxed text cannot fit the page width
  at the given `--font-size` is refused instead of clipped.
- **No editing beyond rotation, watermark, stamp, page deletion,
  page reordering, page reversal, and page insertion.** It does not redact, annotate, or fill forms.
  Reordering requires listing every page exactly once (no dropping or
  duplicating pages — use `split`/`delete-pages` for that); reversing
  with `--pages` only permutes the selected slots, it never extracts
  them into a shorter document (use `split` for that). It does not
  preserve interactive form fields, JavaScript, or attachments when
  merging/splitting/rotating/deleting/reordering/reversing/inserting pages
  — page content is what survives.
- **Compress only does what a pypdf rewrite does.** It drops objects nothing
  references and re-compresses streams; it does not downsample or re-encode
  images — `--remove-images` drops them entirely instead. A file that is
  already optimized may shrink by nothing (or, rarely, grow by a few bytes
  of writer overhead); the size report tells you either way. Metadata is
  carried over unchanged.
- **No page content changes.** Merge and split copy pages as-is; fonts and
  images are carried over, but the tool does not re-render anything.
- **Large files** are held in memory by pypdf, so very large PDFs may use a
  lot of RAM.

## License

MIT — see [LICENSE](LICENSE).
