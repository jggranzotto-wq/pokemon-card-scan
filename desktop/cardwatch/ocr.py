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
_PROMO = re.compile(r"\b(SVP|SWSH|TG|GG|SV)\s*0*(\d{1,3})\b", re.I)
_WORD = re.compile(r"[A-Za-z][A-Za-z'’-]{2,}")
# Whatnot banners. "seller" fuzzy-matches Shellder and "will" is the trainer Will.
_OVERLAY_STOP = {
    "seller",
    "will",
    "shipping",
    "tariffs",
    "tariff",
    "country",
    "fees",
    "fee",
    "deliver",
    "delivery",
    "because",
    "additional",
    "prior",
    "expensive",
    "ships",
    "another",
    "apply",
}
_OVERLAY_PHRASES = (
    "ships from another country",
    "additional tariffs",
    "fees will apply",
    "shipping will be more expensive",
    "prior to delivery",
)

# Printed set codes that are not the catalog id. Used only when the bottom strip is legible.
SET_CODES = {
    "SVI": "sv1",
    "PAL": "sv2",
    "OBF": "sv3",
    "MEW": "sv3pt5",
    "PAR": "sv4",
    "PAF": "sv4pt5",
    "TEF": "sv5",
    "TWM": "sv6",
    "SFA": "sv6pt5",
    "SCR": "sv7",
    "SSP": "sv8",
    "PRE": "sv8pt5",
    "JTG": "sv9",
    "SVP": "svp",
}


@dataclass
class OcrRead:
    text: str
    number: str
    total: str
    name_guess: str
    available: bool
    set_code: str = ""


def ocr_engine_status() -> tuple[bool, str]:
    """Return whether OCR can run, and a short engine label for the log."""
    command = tesseract_command()
    if not command:
        return False, "ocr engine=none missing tesseract"
    try:
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = command
        langs = pytesseract.get_languages(config="")
    except Exception as exc:
        return False, f"ocr engine=tesseract failed ({exc})"
    if "eng" not in langs:
        return False, "ocr engine=tesseract missing eng"
    return True, "ocr engine=tesseract ok"


def tesseract_command() -> str | None:
    os.environ.setdefault("OMP_THREAD_LIMIT", "2")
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


def _fold_card_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").casefold())


def _overlay_text(text: str) -> bool:
    folded = re.sub(r"[^a-z0-9]+", " ", (text or "").casefold())
    return any(phrase in folded for phrase in _OVERLAY_PHRASES)


def catalog_name_in_text(text: str, names: list[str], strict: bool = False) -> str | None:
    """Longest catalog name that the OCR text actually contains, with a one-edit fallback."""
    folded = re.sub(r"[^a-z0-9]+", " ", (text or "").casefold()).strip()
    if not folded:
        return None
    overlay = _overlay_text(text)
    words = folded.split()
    # Drop banner words only when the read is the shipping notice, not a card named Will.
    if overlay or len(words) > 6:
        words = [word for word in words if word not in _OVERLAY_STOP]
    folded = " ".join(words)
    if not folded:
        return None
    padded = f" {folded} "
    compact = re.sub(r"[^a-z0-9]", "", folded)
    best: str | None = None
    for name in names:
        token = re.sub(r"[^a-z0-9]+", " ", name.casefold()).strip()
        compact_token = re.sub(r"[^a-z0-9]", "", token)
        if len(token) < 4:
            continue
        # "will" and "seller" are banner words unless the read is just the card name.
        if compact_token in _OVERLAY_STOP and overlay:
            continue
        if compact_token in _OVERLAY_STOP and folded != token and not folded.startswith(token + " "):
            continue
        # A banner sentence is not a card name. Short names must stand alone.
        if len(compact_token) <= 4 and overlay:
            continue
        if len(compact_token) <= 4 and len(words) > 3 and f" {token} " in padded:
            line_hit = any(re.sub(r"[^a-z0-9]+", " ", line.casefold()).strip() == token for line in (text or "").splitlines())
            if not line_hit:
                continue
        if f" {token} " in padded and (best is None or len(token) > len(best)):
            best = name
    if best is None:
        # Stream OCR often glues the name to the previous word ("SvecdgNinetales").
        for name in sorted(names, key=len, reverse=True):
            token = re.sub(r"[^a-z0-9]", "", name.casefold())
            if len(token) >= 6 and token in compact:
                best = name
                break
    # "Mewtwo" is inside a misread "MewtworGx". Prefer the longer GX name when it fits.
    ocr_tokens = [part for part in folded.split() if len(part) >= 6]
    for name in names:
        token = re.sub(r"[^a-z0-9]+", "", name.casefold())
        if len(token) < 6:
            continue
        for word in ocr_tokens:
            if _edit_distance(word, token) <= 1 and (best is None or len(token) > len(_fold_card_name(best))):
                best = name
    if strict:
        return best
    # Holo and GX banners often drop a letter or glue the suffix on.
    from difflib import SequenceMatcher

    words = folded.split()
    chunks = words + [words[i] + words[i + 1] for i in range(len(words) - 1)]
    chunks = [chunk for chunk in chunks if chunk not in _OVERLAY_STOP and not any(stop in chunk and len(chunk) <= len(stop) + 2 for stop in _OVERLAY_STOP)]
    fuzzy = None
    fuzzy_len = 0
    fuzzy_score = 0.0
    scored: list[tuple[float, str]] = []
    for name in names:
        target = _fold_card_name(name)
        if len(target) < 5:
            continue
        best_here = 0.0
        for chunk in chunks:
            if len(chunk) < 5:
                continue
            best_here = max(best_here, SequenceMatcher(None, chunk, target).ratio())
        if best_here >= 0.74:
            scored.append((best_here, name))
        if best_here >= 0.84 and len(target) > fuzzy_len:
            fuzzy = name
            fuzzy_len = len(target)
            fuzzy_score = best_here
    if fuzzy is None and scored:
        scored.sort(reverse=True)
        lead = scored[0][0] - (scored[1][0] if len(scored) > 1 else 0.0)
        if lead >= 0.12:
            fuzzy = scored[0][1]
            fuzzy_len = len(_fold_card_name(fuzzy))
    if fuzzy and (best is None or len(_fold_card_name(fuzzy)) > len(_fold_card_name(best))):
        suffix = _fold_card_name(fuzzy)
        base = _fold_card_name(best or "")
        extra = suffix[len(base) :] if base and suffix.startswith(base) else ""
        # Only take the longer GX/EX/V name when that suffix was actually read.
        if extra and extra not in compact and extra not in {"gx", "ex", "v", "vmax"}:
            return fuzzy
        if extra in {"gx", "ex", "v", "vmax"} and extra not in folded.split() and extra not in compact:
            return best or fuzzy
        return fuzzy
    return best


def read_holo_name(bgr: np.ndarray, fast: bool = False) -> str:
    """Read a shiny name banner with several binarizations and a 3x upscale."""
    command = tesseract_command()
    if not command or bgr is None or bgr.size == 0:
        return ""
    import pytesseract

    pytesseract.pytesseract.tesseract_cmd = command
    up = cv2.resize(bgr, None, fx=4.0, fy=4.0, interpolation=cv2.INTER_CUBIC)
    gray = cv2.cvtColor(up, cv2.COLOR_BGR2GRAY) if up.ndim == 3 else up
    gray = cv2.addWeighted(gray, 1.7, cv2.GaussianBlur(gray, (0, 0), 1.1), -0.7, 0)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    adaptive = cv2.adaptiveThreshold(clahe, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 7)
    variants = [gray, clahe, adaptive, cv2.bitwise_not(adaptive), cv2.bitwise_not(clahe)]
    if up.ndim == 3:
        variants.extend(cv2.split(up))
    if fast:
        variants = [gray, clahe, up[:, :, 0] if up.ndim == 3 else gray]
    texts = []
    for image in variants:
        try:
            texts.append(pytesseract.image_to_string(image, config="--psm 6" if fast else "--psm 7"))
            if not fast:
                texts.append(pytesseract.image_to_string(image, config="--psm 6"))
        except Exception:
            continue
    return "\n".join(texts)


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
    scale = 1400 / max(width, 1)
    small = cv2.resize(bgr, (max(1, int(width * scale)), max(1, int(height * scale))), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    try:
        text = pytesseract.image_to_string(gray, config="--psm 6")
    except Exception:
        return OcrRead("", "", "", "", False)
    return _pack_ocr(text, text)


def exercise_ocr() -> None:
    """The packaged self-test must read the name with no system Tesseract on PATH."""
    ok, label = ocr_engine_status()
    if not ok:
        raise RuntimeError(label)
    import cv2

    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(here, "..", "tests", "fixtures", "ninetales_base_stream.png"),
        os.path.join(getattr(__import__("sys"), "_MEIPASS", ""), "fixtures", "ninetales_base_stream.png"),
    ]
    frame = None
    for path in candidates:
        if path and os.path.isfile(path):
            frame = cv2.imread(path)
            break
    if frame is None:
        raise RuntimeError("ocr fixture missing")
    text = read_scene(frame).text
    if "ninetales" not in text.casefold() and catalog_name_in_text(text, ["Ninetales"]) != "Ninetales":
        raise RuntimeError(f"ocr did not read Ninetales: {text[:180]!r}")


def sharpness(bgr: np.ndarray) -> float:
    """Variance of the Laplacian. A moving, blurry frame scores low."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    small = cv2.resize(gray, (160, 220), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(small, cv2.CV_64F).var())


def upscale_for_ocr(bgr: np.ndarray, min_height: int = 600) -> np.ndarray:
    """Small stream quads need more pixels before the name and number reads."""
    if bgr is None or bgr.size == 0:
        return bgr
    height, width = bgr.shape[:2]
    if height >= min_height:
        return bgr
    scale = min_height / float(height)
    return cv2.resize(
        bgr,
        (max(1, int(round(width * scale))), min_height),
        interpolation=cv2.INTER_CUBIC,
    )


def _tighten_card(bgr: np.ndarray) -> np.ndarray:
    """Crop to the yellow or silver border when the saved warp still has table around it."""
    from .detect import outer_border_quad, warp_quad_for_ocr

    quad = outer_border_quad(bgr)
    if quad is None:
        return bgr
    height, width = bgr.shape[:2]
    xs = quad[:, 0]
    ys = quad[:, 1]
    # A border that already touches the frame is the card. Re-cropping it clips the number.
    if xs.min() <= 3 or ys.min() <= 3 or xs.max() >= width - 4 or ys.max() >= height - 4:
        return bgr
    area = max(1.0, float((xs.max() - xs.min()) * (ys.max() - ys.min())))
    if area < 0.18 * width * height or area > 0.98 * width * height:
        return bgr
    warped = warp_quad_for_ocr(bgr, quad)
    return warped if warped is not None else bgr


def _number_variants(gray: np.ndarray) -> list[np.ndarray]:
    large = gray
    if large.shape[0] < 48:
        large = cv2.resize(large, None, fx=6.0, fy=6.0, interpolation=cv2.INTER_CUBIC)
    elif large.shape[0] < 90:
        large = cv2.resize(large, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)
    large = cv2.normalize(large, None, 0, 255, cv2.NORM_MINMAX)
    variants = []
    for threshold in (70, 85, 100, 120, 140, 160):
        dark = np.where(large < threshold, 0, 255).astype(np.uint8)
        variants.append(dark)
        variants.append(cv2.bitwise_not(dark))
    binary = cv2.threshold(large, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
    variants.append(binary)
    variants.append(cv2.bitwise_not(binary))
    return variants


def read_number_strip(bgr: np.ndarray, fast: bool = False) -> OcrRead:
    """OCR the bottom corners, where cards print 040/131, 112/113, or SWSH236."""
    command = tesseract_command()
    if not command:
        return OcrRead("", "", "", "", False)
    try:
        import pytesseract
    except ImportError:
        return OcrRead("", "", "", "", False)
    pytesseract.pytesseract.tesseract_cmd = command
    card = upscale_for_ocr(_tighten_card(bgr))
    # Vintage numbers sit on the right. Modern numbers and promo codes sit on the left.
    strips = [
        crop_frac(card, (0.64, 0.915, 0.28, 0.07)),
        crop_frac(card, (0.62, 0.90, 0.34, 0.09)),
        crop_frac(card, (0.02, 0.90, 0.36, 0.09)),
        crop_frac(card, (0.02, 0.84, 0.55, 0.15)),
        crop_frac(card, (0.55, 0.84, 0.43, 0.15)),
    ]
    configs = (
        "--psm 7 -c tessedit_char_whitelist=0123456789/",
        "--psm 6 -c tessedit_char_whitelist=0123456789/",
        "--psm 7 -c tessedit_char_whitelist=0123456789/ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    )
    votes: dict[tuple[str, str, str], int] = {}
    texts = []
    saw_parse = False

    def consider(text: str) -> OcrRead | None:
        if not text or not text.strip():
            return None
        texts.append(text)
        number, total, code = parse_collector(text)
        if not number:
            return None
        if not (total.isdigit() or number[:1].isalpha()):
            return None
        nonlocal saw_parse
        saw_parse = True
        key = (number, total, code)
        votes[key] = votes.get(key, 0) + 1
        if votes[key] >= 2:
            packed = _pack_ocr("", "\n".join(texts))
            packed.number = number
            packed.total = total
            packed.set_code = code or packed.set_code
            return packed
        return None

    def scan(strip, thresholds, use_configs) -> OcrRead | None:
        if strip is None or strip.size == 0:
            return None
        gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY) if strip.ndim == 3 else strip
        large = cv2.resize(gray, None, fx=6.0, fy=6.0, interpolation=cv2.INTER_CUBIC)
        for threshold in thresholds:
            dark = np.where(large < threshold, 0, 255).astype(np.uint8)
            for image in (dark, cv2.bitwise_not(dark)):
                for config in use_configs:
                    try:
                        hit = consider(pytesseract.image_to_string(image, config=config))
                    except Exception:
                        continue
                    if hit is not None:
                        return hit
        binary = cv2.threshold(large, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
        for image in (binary, cv2.bitwise_not(binary)):
            for config in use_configs:
                try:
                    hit = consider(pytesseract.image_to_string(image, config=config))
                except Exception:
                    continue
                if hit is not None:
                    return hit
        return None

    # The thresholds that read a clean card. Both bottom corners, then stop if nothing parsed.
    proven = (configs[0], configs[1], configs[2])
    corner_thresholds = (85, 120) if fast else (70, 85, 100, 120)
    corner_configs = (configs[0], configs[2]) if fast else proven
    for strip in (strips[0], strips[1], strips[2]):
        hit = scan(strip, corner_thresholds, corner_configs)
        if hit is not None:
            return hit
    if fast or not saw_parse:
        packed = _pack_ocr("", "\n".join(texts))
        packed.number = ""
        packed.total = ""
        if votes:
            number, total, code = max(votes, key=lambda key: (votes[key], len(key[1]), len(key[0])))
            if votes[(number, total, code)] >= 2:
                packed.number = number
                packed.total = total
                packed.set_code = code or packed.set_code
        return packed
    for strip in strips:
        hit = scan(strip, (140, 160), configs)
        if hit is not None:
            return hit
    packed = _pack_ocr("", "\n".join(texts))
    packed.number = ""
    packed.total = ""
    if votes:
        number, total, code = max(votes, key=lambda key: (votes[key], len(key[1]), len(key[0])))
        if votes[(number, total, code)] >= 2:
            packed.number = number
            packed.total = total
            packed.set_code = code or packed.set_code
    return packed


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
    try:
        name_text = _read_text(name_crop, "--psm 7")
    except Exception:
        return OcrRead("", "", "", "", False)
    strip = read_number_strip(bgr)
    text = f"{name_text}\n{strip.text}"
    packed = _pack_ocr(name_text, text)
    if strip.number and not packed.number:
        packed.number = strip.number
        packed.total = strip.total
    if strip.set_code and not packed.set_code:
        packed.set_code = strip.set_code
    return packed


def _normalize_number_text(text: str) -> str:
    """Fix digit lookalikes only inside collector-like tokens."""
    raw = text or ""

    def fix(token: str) -> str:
        table = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "S": "5", "Z": "2"})
        # Leave set codes such as SWSH236 alone. Only repair mostly-numeric tokens.
        if re.fullmatch(r"[0-9OolISZ/]+", token):
            return token.translate(table)
        return token

    return " ".join(fix(part) for part in re.split(r"(\s+)", raw))


def parse_collector(text: str) -> tuple[str, str, str]:
    """Return (number, printed total, set code) from a bottom-strip reading."""
    text = _normalize_number_text(text)
    found = list(_NUMBER.finditer(text or ""))
    number = ""
    total = ""
    if found:
        counts: dict[tuple[str, str], int] = {}
        for match in found:
            key = (match.group(1).upper(), match.group(2).upper())
            counts[key] = counts.get(key, 0) + 1
        plausible = []
        for key, count in counts.items():
            total_key = key[1]
            if total_key.isdigit() and not (10 <= int(total_key) <= 400):
                continue
            if not total_key.isdigit() and not total_key.startswith(("TG", "GG")):
                continue
            plausible.append((count, len(key[1]), len(key[0]), key))
        if not plausible:
            number, total = "", ""
        else:
            number, total = max(plausible)[3]
        if number.isdigit():
            number = str(int(number))
        if total.isdigit():
            total = str(int(total))
    else:
        promo = _PROMO.search(text or "")
        if promo:
            prefix = promo.group(1).upper()
            number = f"{prefix}{int(promo.group(2))}"
    code = ""
    for found in re.findall(r"\b[A-Z]{2,4}\b", (text or "").upper()):
        if found in SET_CODES:
            code = found
            break
    return number, total, code


def _pack_ocr(name_text: str, text: str) -> OcrRead:
    number, total, code = parse_collector(f"{text}\n{name_text}")
    words = _WORD.findall(name_text)
    name_guess = " ".join(words[:4])
    return OcrRead(
        text=text.strip(),
        number=number,
        total=total,
        name_guess=name_guess,
        available=True,
        set_code=code,
    )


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
        return keys
    # Keep the letter prefix. SV44 is not card 44, and SM210 is not card 210.
    match = re.match(r"([A-Z]+)0*(\d+)$", raw)
    if match:
        keys.add(f"{match.group(1)}{int(match.group(2))}")
    return keys
