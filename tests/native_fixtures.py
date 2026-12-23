"""Real PDF fixtures for the native-text gate (Gate A), generated with reportlab.

``paper_pdf`` is a four-page, two-column paper: line-end hyphenation, a U+FB01 ligature, a table
and an image-only last page. Every line drawn is listed in ``PAGES`` (page -> column -> lines),
so a test knows what each rendered page shows. ``PRESENT`` are quotes that are on the pages
(spanning line breaks, the hyphenated word, the ligature); ``ABSENT`` are near-misses, including
negations, that are not. Output is deterministic (reportlab's invariant mode).

``python -m tests.native_fixtures OUT_DIR`` writes the fixtures to a directory for inspection.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

FONT_PATHS = (
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/dejavu/DejaVuSans.ttf"),
)
LIG = "ﬁ"  # LATIN SMALL LIGATURE FI

# page -> (left column lines, right column lines); a line ending in "-" is a line-end hyphen
PAGES: dict[int, tuple[list[str], list[str]]] = {
    1: (
        [
            "Confidence-gated retrieval stops early.",
            "We study when a reader should stop",
            "retrieving passages for long inputs.",
            "The decoder halts retrieval when the",
            "score exceeds a learned threshold.",
            "In all settings the experiments demon-",
            "strated a clear gain over fixed depth.",
            f"Our method keeps the con{LIG}dence threshold",
            "fixed after warmup on each dataset.",
        ],
        [
            "Related work used static budgets that",
            "ignore the difficulty of each query.",
            "Adaptive halting was first proposed for",
            "recurrent networks with a ponder cost.",
            "We extend it to retrieval augmented",
            "generation without extra parameters.",
        ],
    ),
    2: (
        [
            "Training uses AdamW with a cosine",
            "schedule and a peak learning rate of",
            "3e-4 for all model sizes.",
            "The gate is a two layer perceptron",
            "applied to the pooled hidden state.",
            "Gradients do not flow into the retriever",
            "during the first ten thousand steps.",
        ],
        [
            "We evaluate on four long-document",
            "question answering benchmarks.",
            "Exact match improves by 2.1 points on",
            "average while retrieval cost falls by",
            "thirty-eight percent.",
            "Ablations remove the warmup phase.",
        ],
    ),
    3: (
        [
            "Table 1: Loss after one thousand steps.",
            "Muon reaches a lower loss at equal steps",
            "in this small illustrative run.",
        ],
        [
            "Limitations: the gate is trained per",
            "dataset and does not transfer across",
            "domains without recalibration.",
        ],
    ),
}
TABLE = [("Method", "Steps", "Loss"), ("AdamW", "1000", "3.21"), ("Muon", "1000", "3.05")]
# the earlier revision (v1) of the same paper: page 3's right column says something else
V1_RIGHT_3 = ["Limitations are left to future work.", "We release no code with this draft."]
V1_ONLY = "Limitations are left to future work"
V3_ONLY = "does not transfer across domains without recalibration"
IMAGE_PAGE = 4

# (quote, physical page)
PRESENT: list[tuple[str, int]] = [
    ("Confidence-gated retrieval stops early", 1),
    ("We study when a reader should stop retrieving passages for long inputs", 1),
    ("The decoder halts retrieval when the score exceeds a learned threshold", 1),
    ("the experiments demonstrated a clear gain over fixed depth", 1),
    ("Our method keeps the confidence threshold fixed after warmup", 1),
    ("fixed after warmup on each dataset", 1),
    ("Related work used static budgets that ignore the difficulty of each query", 1),
    ("Adaptive halting was first proposed for recurrent networks with a ponder cost", 1),
    ("We extend it to retrieval augmented generation without extra parameters", 1),
    ("Training uses AdamW with a cosine schedule", 2),
    ("a peak learning rate of 3e-4 for all model sizes", 2),
    ("The gate is a two layer perceptron applied to the pooled hidden state", 2),
    ("Gradients do not flow into the retriever during the first ten thousand steps", 2),
    ("We evaluate on four long-document question answering benchmarks", 2),
    ("Exact match improves by 2.1 points on average", 2),
    ("retrieval cost falls by thirty-eight percent", 2),
    ("Ablations remove the warmup phase", 2),
    ("Table 1: Loss after one thousand steps", 3),
    ("Muon reaches a lower loss at equal steps in this small illustrative run", 3),
    ("the gate is trained per dataset and does not transfer across domains", 3),
    ("does not transfer across domains without recalibration", 3),
]
ABSENT: list[str] = [
    "The decoder never halts retrieval when the score exceeds a learned threshold",
    "the experiments did not demonstrate a clear gain over fixed depth",
    "Gradients flow into the retriever during the first ten thousand steps",
    "the gate transfers across domains without recalibration",
    "Exact match improves by 3.4 points on average",
    "Training uses SGD with a cosine schedule",
    "retrieval cost rises by thirty-eight percent",
    "We evaluate on six long-document question answering benchmarks",
    "Adaptive halting was first proposed for transformer networks",
    "a peak learning rate of 1e-3 for all model sizes",
    "the gate does not transfer across domains even with recalibration",
]


def _font() -> str:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    for path in FONT_PATHS:
        if path.is_file():
            pdfmetrics.registerFont(TTFont("FixtureSans", str(path)))
            return "FixtureSans"
    raise RuntimeError("DejaVuSans.ttf is needed for the ligature fixture")


def _canvas(buf: io.BytesIO):  # type: ignore[no-untyped-def]
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    return canvas.Canvas(buf, pagesize=letter, invariant=1, pageCompression=0)


def _picture(c, x: float, y: float, w: float, h: float) -> None:  # type: ignore[no-untyped-def]
    from PIL import Image, ImageDraw
    from reportlab.lib.utils import ImageReader

    img = Image.new("RGB", (240, 160), "white")
    d = ImageDraw.Draw(img)
    for i in range(0, 240, 12):
        d.line([(i, 0), (240 - i, 160)], fill=(30, 60, 160), width=2)
    d.ellipse([60, 30, 180, 130], outline=(200, 40, 40), width=4)
    c.drawImage(ImageReader(img), x, y, w, h)


def pages_of(version: str = "v3") -> dict[int, tuple[list[str], list[str]]]:
    if version == "v3":
        return PAGES
    return {**PAGES, 3: (PAGES[3][0], V1_RIGHT_3)}


def paper_pdf(version: str = "v3") -> bytes:
    font = _font()
    buf = io.BytesIO()
    c = _canvas(buf)
    pages = pages_of(version)
    for page in sorted(pages):
        left, right = pages[page]
        c.setFont(font, 10)
        for col, lines in ((54, left), (320, right)):  # left column first, then the right one
            y = 720.0
            for line in lines:
                c.drawString(col, y, line)
                y -= 14
        if page == 3:  # a small ruled table under the left column
            y0 = 600.0
            for r, row in enumerate(TABLE):
                for k, cell in enumerate(row):
                    c.drawString(60 + 70 * k, y0 - 16 * r, cell)
            c.line(56, y0 + 12, 270, y0 + 12)
            c.line(56, y0 - 4, 270, y0 - 4)
            c.line(56, y0 - 36, 270, y0 - 36)
        c.drawString(300, 40, str(page))  # page number
        c.showPage()
    _picture(c, 100, 300, 400, 260)  # page 4: a figure, no text
    c.showPage()
    c.save()
    return buf.getvalue()


def image_only_pdf() -> bytes:
    buf = io.BytesIO()
    c = _canvas(buf)
    _picture(c, 80, 250, 450, 300)
    c.showPage()
    c.save()
    return buf.getvalue()


def sparse_pdf() -> bytes:
    font = _font()
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont(font, 12)
    c.drawString(300, 400, "7")
    c.showPage()
    c.save()
    return buf.getvalue()


def pdf_of(*pages: str) -> bytes:
    """One page per string, each padded so that it is not a sparse (gap) page."""
    filler = "This sentence pads the page beyond the sparse-page threshold of the extractor."
    return lines_pdf([[line, filler] for line in pages])


def lines_pdf(pages: list[list[str]]) -> bytes:
    """One column of lines per page, top to bottom (an empty page list entry: an empty page)."""
    font = _font()
    buf = io.BytesIO()
    c = _canvas(buf)
    for lines in pages:
        c.setFont(font, 11)
        y = 760.0
        for line in lines:
            c.drawString(72, y, line)
            y -= 16
        c.showPage()
    c.save()
    return buf.getvalue()


# a sentence whose number a page character limit can cut ("37" -> "3")
TRUNCATION_PAGE = [
    "Results on the held out split are summarised below for every model size.",
    "The observed error rate decreased by 37 percent.",
]
# a negation whose middle part is on a sparse page: the elided quote must not join pages 1 and 3
SPARSE_GAP_PAGES = [
    ["On the training set our method"],
    ["does not"],
    ["improve the average accuracy."],
]


# two columns divided by a rule, drawn row by row (left, then right, on each baseline): the left
# column's negation must not be skipped by reading across the gutter
ROW_MAJOR_ROWS = [
    ("On the test split our method", "improves accuracy dramatically."),
    ("does not improve accuracy.", "This also reduces memory use."),
    ("We report the mean of runs.", "Each run uses a single seed."),
]


# the same with blank cells (a paragraph break in one column) and a single split row (a run-in
# heading) above the columns, which is read left to right
ROW_MAJOR_GAPPED = [
    ("Setup Our runs use one seed each", ""),
    ("On the test split our method", "improves accuracy dramatically."),
    ("does not improve accuracy.", ""),
    ("", "This also reduces memory use."),
    ("We report the mean of runs.", "Each run uses a single seed."),
]


def row_major_pdf(gutter: float = 300.0, rows: list[tuple[str, str]] | None = None) -> bytes:
    """One page, 10 pt, left column at x=45, right column at x=``gutter`` + 35, rows drawn left
    then right (PDFium joins each row into one line); an empty cell is left blank."""
    font = _font()
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont(font, 10)
    c.line(gutter, 735, gutter, 640)
    y = 720.0
    for left, right in rows or ROW_MAJOR_ROWS:
        if left:
            c.drawString(45, y, left)
        if right:
            c.drawString(gutter + 35, y, right)
        y -= 14
    c.showPage()
    c.save()
    return buf.getvalue()


RUN_IN = ("Bias Update", "In prior work the bias is updated by a fixed rule, where u is")
RUN_IN_NEXT = "the update ratio for every expert, and the rule never changes."


def run_in_pdf() -> bytes:
    """A single column with isolated split rows: a run-in heading set 1.4 em before its
    paragraph, and a display equation with its number at the right margin."""
    font = _font()
    buf = io.BytesIO()
    c = _canvas(buf)
    c.setFont(font, 10)
    c.drawString(72, 720, RUN_IN[0])
    c.drawString(72 + c.stringWidth(RUN_IN[0], font, 10) + 14, 720, RUN_IN[1])
    c.drawString(72, 706, RUN_IN_NEXT)
    c.drawString(250, 680, "M = a M + g")
    c.drawString(500, 680, "(1)")
    c.drawString(72, 656, "where a is the momentum coefficient of the optimizer.")
    c.showPage()
    c.save()
    return buf.getvalue()


def corrupt_pdf() -> bytes:
    return b"%PDF-1.7\n1 0 obj << /Type /Catalog /Pages 2 0 R >>\nendobj\n" + b"\x00garbage" * 64


FIXTURES = {
    "paper.pdf": paper_pdf,
    "image_only.pdf": image_only_pdf,
    "sparse.pdf": sparse_pdf,
    "corrupt.pdf": corrupt_pdf,
}


def main(argv: list[str]) -> int:
    out = Path(argv[0]) if argv else Path("native-fixtures")
    out.mkdir(parents=True, exist_ok=True)
    for name, make in FIXTURES.items():
        (out / name).write_bytes(make())
        print(out / name)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
