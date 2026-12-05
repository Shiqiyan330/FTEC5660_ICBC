"""Create a local raster preview for manual review of image-only text."""

import csv
import io
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .policy import CasePolicy, PolicyError


@dataclass(frozen=True)
class PageReview:
    image: bytes = field(repr=False)
    masked_lines: int
    ocr_lines: int
    requires_human_review: bool = field(default=True, init=False)


def review_page_image(
    png: bytes,
    policy: CasePolicy,
    *,
    executable: Path,
    languages: tuple[str, ...] = ("eng", "chi_tra"),
    min_word_confidence: int = 70,
) -> PageReview:
    """Mask complete OCR lines with known PII in a manual-review-only preview."""
    from PIL import Image, ImageDraw

    if type(png) is not bytes or not 1 <= len(png) <= 12 * 1024 * 1024:
        raise PolicyError("image_size_limit")
    if not languages or any(language not in {"eng", "chi_tra", "chi_sim"} for language in languages):
        raise PolicyError("image_ocr_language_invalid")
    if type(min_word_confidence) is not int or not 0 <= min_word_confidence <= 100:
        raise PolicyError("image_ocr_confidence_invalid")
    executable = Path(executable)
    if not executable.is_absolute() or not executable.is_file():
        raise PolicyError("image_ocr_unavailable")
    try:
        with Image.open(io.BytesIO(png), formats=["PNG"]) as source:
            width, height = source.size
            if width * height > 12_000_000 or getattr(source, "n_frames", 1) != 1:
                raise PolicyError("image_size_limit")
            flattened = Image.new("RGB", source.size, "white")
            with source.convert("RGBA") as rgba:
                flattened.paste(rgba, mask=rgba.getchannel("A"))
    except PolicyError:
        raise
    except (OSError, ValueError, Image.DecompressionBombError):
        raise PolicyError("image_invalid") from None

    pixels = io.BytesIO()
    flattened.save(pixels, format="PNG")
    try:
        output = subprocess.run(
            [str(executable), "stdin", "stdout", "-l", "+".join(languages), "--psm", "3", "tsv"],
            input=pixels.getvalue(), capture_output=True, timeout=20, check=True,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if len(output.stdout) > 2 * 1024 * 1024 or re.search(
            rb"\b(?:error|failed|couldn.t|not load)\b", output.stderr, re.IGNORECASE,
        ):
            raise ValueError
        results = _ocr_lines(output.stdout, flattened.size)
    except (subprocess.SubprocessError, OSError, ValueError, UnicodeError, KeyError, TypeError, csv.Error):
        raise PolicyError("image_ocr_unavailable") from None

    if not results:
        raise PolicyError("image_ocr_empty")
    texts = [" ".join(part[0] for part in words) for words in results]
    combined = "\n".join(texts)
    across_lines = policy.review_text(combined).text
    per_line = [policy.review_text(text).text for text in texts]
    if across_lines != "\n".join(per_line):
        raise PolicyError("image_cross_line_redaction")
    painter = ImageDraw.Draw(flattened)
    masked = 0
    for words, raw, safe in zip(results, texts, per_line, strict=True):
        if any(word[1] < min_word_confidence for word in words):
            raise PolicyError("image_ocr_low_confidence")
        if raw == safe:
            continue
        xmin = min(word[2] for word in words)
        ymin = min(word[3] for word in words)
        xmax = max(word[4] for word in words)
        ymax = max(word[5] for word in words)
        painter.rectangle((max(0, xmin - 4), max(0, ymin - 4), min(width - 1, xmax + 4),
                           min(height - 1, ymax + 4)), fill="black")
        masked += 1
    output = io.BytesIO()
    flattened.save(output, format="PNG")
    return PageReview(output.getvalue(), masked, len(results))


def _ocr_lines(output: bytes, dimensions: tuple[int, int]) -> list:
    lines = {}
    width, height = dimensions
    reader = csv.DictReader(io.StringIO(output.decode()), delimiter="\t", quoting=csv.QUOTE_NONE)
    for entry in reader:
        if None in entry or any(value is None for value in entry.values()):
            raise ValueError("invalid_ocr_record")
        if entry["level"] != "5" or not entry["text"].strip():
            continue
        identity = tuple(int(entry[key]) for key in ("page_num", "block_num", "par_num", "line_num"))
        xmin, ymin, word_width, word_height = (int(entry[key]) for key in ("left", "top", "width", "height"))
        xmax, ymax, confidence = xmin + word_width, ymin + word_height, float(entry["conf"])
        if not (0 <= xmin < xmax <= width and 0 <= ymin < ymax <= height and 0 <= confidence <= 100):
            raise ValueError("invalid_ocr_location")
        lines.setdefault(identity, []).append((entry["text"], confidence, xmin, ymin, xmax, ymax))
    return list(lines.values())
