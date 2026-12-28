"""Read an English grading-slab label. The card behind it may not be in the catalog."""

from __future__ import annotations

import re
from dataclasses import dataclass

COMPANIES = ("CGC", "PSA", "BGS", "TAG", "ACE")


@dataclass
class SlabRead:
    company: str
    grade: str
    name: str
    year: str
    language: str
    set_name: str
    summary: str


def parse_slab(text: str) -> SlabRead | None:
    raw = text or ""
    upper = raw.upper()
    company = next((item for item in COMPANIES if re.search(rf"\b{item}\b", upper)), "")
    if not company and "MINT" not in upper:
        return None
    grade_match = re.search(
        r"\b(?:MINT|GEM\s*MT|CGC|PSA|BGS|TAG|ACE)\s*([0-9]{1,2}(?:\.[05])?)\b",
        raw,
        re.I,
    )
    grade = grade_match.group(1) if grade_match else ""
    language = ""
    if re.search(r"japanese|\bjapan\b", raw, re.I):
        language = "ja"
    elif re.search(r"traditional|繁", raw, re.I):
        language = "zh-tw"
    elif re.search(r"chinese|simplified|简", raw, re.I):
        language = "zh-cn"
    elif re.search(r"\benglish\b", raw, re.I):
        language = "en"
    year_match = re.search(r"\b((?:19|20)\d{2})\b", raw)
    year = year_match.group(1) if year_match else ""
    set_name = ""
    name = ""
    for part in re.split(r"[/\n|]+", raw):
        piece = part.strip(" -")
        if not piece:
            continue
        if re.search(r"promo|magazine|trainers|vending", piece, re.I):
            set_name = piece
            continue
        if re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,24}", piece) and piece.upper() not in {"POKEMON", "POKÉMON", "MINT", *COMPANIES}:
            if not name:
                name = piece
    if not name and not company:
        return None
    lang = {"ja": "JP", "zh-tw": "CN", "zh-cn": "CN", "en": "EN"}.get(language, "")
    bits = [name or "Card"]
    if lang:
        bits.append(lang)
    if company or grade:
        bits.append(f"{company} {grade}".strip())
    summary = "Read: " + " · ".join(bits) + " — not in catalog"
    return SlabRead(company, grade, name, year, language, set_name, summary)
