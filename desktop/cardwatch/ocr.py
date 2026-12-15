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


def _read_text(image: np.ndarray, config: str) -> str:
    import pytesseract

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    large = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    binary = cv2.threshold(large, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
    plain = pytesseract.image_to_string(large, config=config)
    punched = pytesseract.image_to_string(binary, config=config)
    # Prefer the read that kept more letters. Otsu often wipes a holo name bar.
    def letters(value: str) -> int:
        return len(re.findall(r"[A-Za-z]", value))

    return plain if letters(plain) >= letters(punched) else punched


def _prepare(image: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    gray = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    return cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]


def _edit_distance(left: str, right: str) -> int:
    if abs(len(left) - len(right)) > 2:
        return 99
    prev = list(range(len(right) + 1))
    for i, ch in enumerate(left, start=1):
        cur = [i]
        for j, other in enumerate(right, start=1):
            cur.append(min(cur[-1] + 1, prev[j] + 1, prev[j - 1] + (ch != other)))
        prev = cur
    return prev[-1]


def catalog_name_in_text(text: str, names: list[str]) -> str | None:
    """Longest catalog name that the OCR text actually contains, with a one-edit fallback."""
    folded = re.sub(r"[^a-z0-9]+", " ", (text or "").casefold()).strip()
    if not folded:
        return None
    padded = f" {folded} "
    best: str | None = None
    for name in names:
        token = re.sub(r"[^a-z0-9]+", " ", name.casefold()).strip()
        if len(token) < 4:
            continue
        if f" {token} " in padded and (best is None or len(token) > len(best)):
            best = name
    if best:
        return best
    ocr_tokens = [part for part in folded.split() if len(part) >= 6]
    for name in names:
        token = re.sub(r"[^a-z0-9]+", "", name.casefold())
        if len(token) < 6:
            continue
        for word in ocr_tokens:
            if _edit_distance(word, token) <= 1:
                return name
    return None


def read_scene(bgr: np.ndarray) -> OcrRead:
    """OCR the whole frame. The name is often readable even when the card quad is clipped."""
    command = tesseract_command()
    if not command:
        return OcrRead("", "", "", "", False)
    try:
        import pytesseract
    except ImportError:
        return OcrRead("", "", "", "", False)
    pytesseract.pytesseract.tesseract_cmd = command
    height, width = bgr.shape[:2]
    scale = 900 / max(width, 1)
    small = cv2.resize(bgr, (max(1, int(width * scale)), max(1, int(height * scale))), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    try:
        text = pytesseract.image_to_string(gray, config="--psm 6")
    except Exception:
        return OcrRead("", "", "", "", False)
    return _pack_ocr(text, text)


def read_card(bgr: np.ndarray) -> OcrRead:
    command = tesseract_command()
    if not command:
        return OcrRead("", "", "", "", False)
    try:
        import pytesseract
    except ImportError:
        return OcrRead("", "", "", "", False)
    pytesseract.pytesseract.tesseract_cmd = command
    name_crop = crop_frac(bgr, (0.06, 0.015, 0.72, 0.16))
    number_crop = crop_frac(bgr, (0.40, 0.82, 0.56, 0.16))
    try:
        name_text = _read_text(name_crop, "--psm 7")
        number_text = _read_text(number_crop, "--psm 7 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/")
    except Exception:
        return OcrRead("", "", "", "", False)
    text = f"{name_text}\n{number_text}"
    return _pack_ocr(name_text, text)


def _pack_ocr(name_text: str, text: str) -> OcrRead:
    match = _NUMBER.search(text) or _NUMBER.search(name_text)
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
