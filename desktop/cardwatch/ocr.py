"""Read a collector number and a name line off a straightened card.

Tesseract is optional. Visual matching still runs when the binary is missing.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass

import cv2
import numpy as np

from .features import crop_frac

_NUMBER = re.compile(r"\b([A-Z]{0,4}\d{1,3})\s*/\s*(\d{1,3}|[A-Z]{1,4})\b", re.I)
_WORD = re.compile(r"[A-Za-z][A-Za-z'’-]{2,}")


@dataclass
class OcrRead:
    text: str
    number: str
    total: str
    name_guess: str
    available: bool


def tesseract_command() -> str | None:
    override = os.environ.get("TESSERACT_CMD", "").strip()
    candidates = [
        override,
        shutil.which("tesseract") or "",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "tesseract", "tesseract.exe"),
    ]
    frozen = getattr(__import__("sys"), "frozen", False)
    if frozen:
        base = getattr(__import__("sys"), "_MEIPASS", "")
        candidates.insert(0, os.path.join(base, "tesseract", "tesseract.exe"))
        tessdata = os.path.join(base, "tessdata")
        if os.path.isdir(tessdata):
            os.environ["TESSDATA_PREFIX"] = tessdata + os.sep
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def _prepare(image: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    gray = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    return cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]


def read_card(bgr: np.ndarray) -> OcrRead:
    command = tesseract_command()
    if not command:
        return OcrRead("", "", "", "", False)
    try:
        import pytesseract
    except ImportError:
        return OcrRead("", "", "", "", False)
    pytesseract.pytesseract.tesseract_cmd = command
    name_img = _prepare(crop_frac(bgr, (0.08, 0.02, 0.78, 0.12)))
    number_img = _prepare(crop_frac(bgr, (0.45, 0.86, 0.50, 0.12)))
    try:
        name_text = pytesseract.image_to_string(name_img, config="--psm 7")
        number_text = pytesseract.image_to_string(
            number_img,
            config="--psm 7 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/",
        )
    except Exception:
        return OcrRead("", "", "", "", False)
    text = f"{name_text}\n{number_text}"
    match = _NUMBER.search(number_text) or _NUMBER.search(name_text)
    number = ""
    total = ""
    if match:
        number = match.group(1).upper()
        total = match.group(2).upper()
        if number.isdigit():
            number = str(int(number))
    words = _WORD.findall(name_text)
    name_guess = " ".join(words[:4])
    return OcrRead(text=text.strip(), number=number, total=total, name_guess=name_guess, available=True)


def numbers_match(card_number: str, ocr_number: str) -> bool:
    left = _number_keys(card_number)
    right = _number_keys(ocr_number)
    return bool(left and right and left & right)


def _number_keys(value: str) -> set[str]:
    raw = (value or "").strip().upper().replace(" ", "")
    if not raw:
        return set()
    keys = {raw}
    if raw.isdigit():
        keys.add(str(int(raw)))
    else:
        match = re.match(r"([A-Z]+?)0*(\d+)$", raw)
        if match:
            keys.add(f"{match.group(1)}{int(match.group(2))}")
            keys.add(str(int(match.group(2))))
    return keys
