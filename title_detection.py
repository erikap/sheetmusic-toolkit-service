"""Detects the title of a score from a PDF document.

Printed scores come in two flavours: typeset PDFs carry a text layer but
seldom metadata, while scans carry neither. The title is read, in order, from:

1. the PDF metadata,
2. the embedded text layer of the first page (typeset scores),
3. OCR of the top of the first page (scanned scores).
"""

import csv
import io
import shutil
import statistics
import subprocess
import tempfile
from pathlib import Path

from helpers import log

TITLE_HEADER_FRACTION = 0.22
TITLE_MIN_CONFIDENCE = 80.0
TITLE_OCR_DPI = 300

_TITLE_SMALL_WORDS = {
    "a",
    "an",
    "and",
    "as",
    "at",
    "but",
    "by",
    "for",
    "from",
    "in",
    "into",
    "nor",
    "of",
    "on",
    "or",
    "over",
    "the",
    "to",
    "up",
    "with",
}


def extract_title(pdf_path):
    """Reads the score title from PDF metadata, the text layer or OCR.

    The text layer is preferred when present, otherwise the top of the first
    page is rasterised and read with Tesseract.
    """
    try:
        import pymupdf
    except ImportError:  # pragma: no cover - optional dependency
        log("pymupdf is not installed, skipping title extraction")
        return None

    try:
        document = pymupdf.open(str(pdf_path))
    except Exception as exc:
        log("Could not open %s to read its title: %s", pdf_path, exc)
        return None

    with document:
        metadata_title = ((document.metadata or {}).get("title") or "").strip()
        if metadata_title:
            return _clean_title(metadata_title)

        if document.page_count == 0:
            return None

        page = document[0]
        title = _title_from_text_layer(page)
        if title:
            return title

        return _title_from_ocr(page)


def _title_from_text_layer(page):
    """Picks the title from the embedded text of a typeset first page.

    Candidates are the words in the header band that use a non-notation font
    and are at least as tall as the median word, which keeps instrument labels
    and tempo marks out. The line nearest the horizontal centre wins, because
    titles are centred and credits are ranged left or right.
    """
    try:
        blocks = page.get_text("dict").get("blocks", [])
    except Exception:  # pragma: no cover - malformed PDF
        return None

    page_width = page.rect.width or 1
    best = None
    for block in blocks:
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                text = span.get("text", "").strip()
                if not text or _looks_like_notation(span.get("font", "")):
                    continue
                if _is_urnoise(text):
                    continue
                bbox = span.get("bbox") or (0, 0, 0, 0)
                height = bbox[3] - bbox[1]
                if height <= 0:
                    continue
                centre = (bbox[0] + bbox[2]) / 2
                offset = abs(centre - page_width / 2) / page_width
                score = height - offset * page_width * 0.35
                if best is None or score > best[0]:
                    best = (score, text, page_width, bbox)

    if best is None:
        return None

    _, text, page_width, bbox = best
    # Grow the winning line sideways so multi-word titles keep every word.
    line_words = _words_on_line(page, bbox, page_width)
    if line_words:
        text = " ".join(word for word, _ in line_words)
    return _clean_title(text)


def _words_on_line(page, bbox, page_width):
    """Returns the header words sharing a baseline with the given bbox."""
    baseline = (bbox[1] + bbox[3]) / 2
    tolerance = max(4.0, (bbox[3] - bbox[1]) * 0.45)
    words = []
    for block in page.get_text("dict").get("blocks", []):
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                text = span.get("text", "").strip()
                if not text or _looks_like_notation(span.get("font", "")):
                    continue
                if _is_urnoise(text):
                    continue
                span_bbox = span.get("bbox") or (0, 0, 0, 0)
                centre = (span_bbox[1] + span_bbox[3]) / 2
                if abs(centre - baseline) > tolerance:
                    continue
                if (span_bbox[3] - span_bbox[1]) < (bbox[3] - bbox[1]) * 0.6:
                    continue
                words.append((text, span_bbox[0]))
    words.sort(key=lambda item: item[1])
    return words


def _title_from_ocr(page):
    """Reads the title from a rendered header when the page is a scan."""
    try:
        import pymupdf
    except ImportError:  # pragma: no cover - optional dependency
        return None

    if shutil.which("tesseract") is None:
        log("tesseract is not installed, skipping OCR title extraction")
        return None

    clip = pymupdf.Rect(
        0,
        0,
        page.rect.width,
        page.rect.height * TITLE_HEADER_FRACTION,
    )
    try:
        pixmap = page.get_pixmap(clip=clip, dpi=TITLE_OCR_DPI)
    except Exception as exc:  # pragma: no cover - rendering failure
        log("Could not rasterise the header for OCR: %s", exc)
        return None

    with tempfile.TemporaryDirectory() as directory:
        image_path = Path(directory) / "header.png"
        pixmap.save(str(image_path))
        try:
            completed = subprocess.run(
                ["tesseract", str(image_path), "stdout", "--psm", "6", "tsv"],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log("OCR of the header failed: %s", exc)
            return None

    if completed.returncode != 0:
        log("OCR of the header exited with %s", completed.returncode)
        return None

    rows = [
        row
        for row in csv.DictReader(io.StringIO(completed.stdout), delimiter="\t")
        if row.get("level") == "5" and (row.get("text") or "").strip()
    ]
    if not rows:
        return None

    scale = page.rect.width / pixmap.width
    words = []
    for row in rows:
        try:
            confidence = float(row["conf"])
            height = int(row["height"])
            left = int(row["left"]) * scale
            width = int(row["width"]) * scale
            top = int(row["top"])
        except (KeyError, TypeError, ValueError):
            continue
        if confidence < TITLE_MIN_CONFIDENCE or height < 20:
            continue
        text = row["text"].strip()
        if _is_urnoise(text):
            continue
        words.append(
            {
                "text": text,
                "height": height,
                "top": top,
                "base": top + height,
                "left": left,
                "width": width,
            }
        )

    if not words:
        return None

    median_height = statistics.median(word["height"] for word in words)
    candidates = [word for word in words if word["height"] >= median_height * 1.15]
    if not candidates:
        candidates = words

    for word in candidates:
        word["base"] = word["top"] + word["height"]

    lines = []
    for word in sorted(candidates, key=lambda item: item["base"]):
        if lines and abs(word["base"] - lines[-1]["base"]) <= word["height"] * 0.45:
            line = lines[-1]
            line["words"].append(word)
            line["base"] = (line["base"] + word["base"]) / 2
            line["top"] = min(line["top"], word["top"])
        else:
            lines.append(
                {"top": word["top"], "base": word["base"], "words": [word]}
            )

    page_width = page.rect.width or 1
    best = None
    for line in lines:
        for segment in _split_segments(line["words"]):
            title = _score_segment(segment, page_width, line["top"])
            if title is None:
                continue
            if best is None or title[0] > best[0]:
                best = title

    if best is None:
        return None
    return _clean_title(best[1])


def _split_segments(words):
    """Breaks a line into runs of words not separated by a wide gap.

    Titles are set with ordinary word spaces, while instrument labels sit a
    long way from the title on the same line, so a wide gap marks a boundary.
    """
    ordered = sorted(words, key=lambda item: item["left"])
    segments = [[ordered[0]]]
    for previous, current in zip(ordered, ordered[1:]):
        gap = current["left"] - (previous["left"] + previous["width"])
        if gap > max(25.0, current["width"] * 0.55):
            segments.append([current])
        else:
            segments[-1].append(current)
    return segments


def _score_segment(segment, page_width, line_top):
    """Scores a run of words as a title candidate.

    Tall glyphs win because titles are set larger than credits, centring wins
    because credits are ranged left or right, and text higher on the page wins
    over anything printed further down.
    """
    left = min(word["left"] for word in segment)
    right = max(word["left"] + word["width"] for word in segment)
    offset = abs((left + right) / 2 - page_width / 2) / page_width
    height = max(word["height"] for word in segment)
    text = " ".join(word["text"] for word in segment)
    score = height * 3 + (right - left) * 0.25 - offset * 300 - line_top * 0.15
    return (score, text)


def _clean_title(text):
    """Normalises a title's whitespace and casing."""
    title = " ".join((text or "").split())
    if not title:
        return None
    if title.isupper() or title.islower():
        title = title.title()
    words = title.split()
    title = " ".join(
        word.lower() if 0 < index < len(words) - 1 and word.lower() in _TITLE_SMALL_WORDS
        else word
        for index, word in enumerate(words)
    )
    return title


def _is_urnoise(text):
    """Filters out scan artefacts and legal stamps that are not the title."""
    lowered = text.lower().strip(" .:,;!?()[]")
    if not lowered:
        return True
    if any(
        marker in lowered
        for marker in (
            "perusal",
            "illegal",
            "all rights",
            "copyright",
            "photocop",
            "sample",
            "watermark",
        )
    ):
        return True
    # OCR of stems and ledger lines yields runs of punctuation or single glyphs.
    letters = sum(character.isalpha() for character in lowered)
    return letters == 0


def _looks_like_notation(font_name):
    """Filters out the music font spans that carry glyphs, not words."""
    lowered = (font_name or "").lower()
    return any(marker in lowered for marker in ("opus", "bravura", "maestro", "sonata"))
