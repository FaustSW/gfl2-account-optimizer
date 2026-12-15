"""Pure text parsing for OCR output. No image or OCR code here, so it is easy to test.

Every parser returns None (or raises ParseError) instead of guessing: a value the script is
not sure about must stop the run, never feed a decision.
"""
from __future__ import annotations

import difflib
import re
from typing import Optional, Tuple

from . import stats


class ParseError(ValueError):
    pass


# Characters OCR commonly swaps inside numbers.
# Only the swaps EasyOCR really makes in this font; anything else fails the parse (and the run
# retries or stops) instead of being guessed into a digit.
_DIGIT_FIX = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1", "!": "1"})


def squash(text: str) -> str:
    """Lowercase letters and digits only, for fuzzy comparisons."""
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def similar(a: str, b: str) -> float:
    a, b = squash(a), squash(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def contains_phrase(text: str, phrase: str, min_ratio: float = 0.8) -> bool:
    """True if `phrase` appears in `text`, allowing a few OCR errors.

    Slides a window of the phrase's length over the squashed text and takes the best ratio.
    """
    t, p = squash(text), squash(phrase)
    if not p:
        return True
    if p in t:
        return True
    if len(t) < len(p) * min_ratio:
        return False
    best = 0.0
    n = len(p)
    for start in range(0, max(1, len(t) - n + 1)):
        for width in (n - 1, n, n + 1):
            if width <= 0:
                continue
            seg = t[start:start + width]
            if not seg:
                continue
            r = difflib.SequenceMatcher(None, seg, p).ratio()
            if r > best:
                best = r
    return best >= min_ratio


def parse_int(text: str) -> Optional[int]:
    """'184,616' -> 184616; '9999999' -> 9999999. None unless the text is digits (and separators)."""
    t = text.strip().replace(" ", "").replace(",", "").replace(".", "")
    t = t.translate(_DIGIT_FIX)
    if not re.fullmatch(r"\d+", t):
        return None
    return int(t)


def parse_ratio(text: str) -> Optional[Tuple[int, int]]:
    """'40002503/200000' -> (40002503, 200000); '0/5000' -> (0, 5000)."""
    t = text.strip().replace(" ", "").replace(",", "")
    m = re.fullmatch(r"([0-9OoIl|]+)/([0-9OoIl|]+)", t)
    if not m:
        return None
    a, b = parse_int(m.group(1)), parse_int(m.group(2))
    if a is None or b is None:
        return None
    return a, b


def parse_stat_value(text: str, percent: bool) -> Optional[int]:
    """Panel value -> units. Flat '+38' -> 38. Percent '+8.4%' -> 84 (tenths of a percent).

    Percent values must carry exactly one decimal digit, which the game always prints.
    """
    t = text.strip().replace(" ", "").replace(",", ".")
    if t.startswith("+"):
        t = t[1:]
    if percent:
        m = re.fullmatch(r"([0-9OoIl|]{1,2})\.([0-9OoIl|])%?", t)
        if not m:
            return None
        whole, frac = parse_int(m.group(1)), parse_int(m.group(2))
        if whole is None or frac is None:
            return None
        return whole * 10 + frac
    m = re.fullmatch(r"([0-9OoIl|]{1,3})", t)
    if not m:
        return None
    return parse_int(m.group(1))


def parse_percent(text: str) -> Optional[int]:
    """'110%' -> 110; '90%' -> 90. Only multiples of 10 from 10 to 200 (and 0) are accepted."""
    t = text.strip().replace(" ", "")
    m = re.fullmatch(r"([0-9OoIl|]{1,3})%?", t)
    if not m:
        return None
    v = parse_int(m.group(1))
    if v is None or not (v == 0 or stats.is_valid_boost(v)):
        return None
    return v


_HEADER_RE = re.compile(
    r"^[^0-9A-Za-z|]*(?P<rank>[0-9A-Za-z|]{1,2})?\s*[\(\[\{]?\s*T\s*o\s*t\s*a\s*[l1I]\s*S\s*t\s*a\s*t\s*"
    r"(?P<sign>[+\-])?\s*(?P<total>[0-9OoIl|]{1,3})\s*%?",
    re.IGNORECASE,
)


def parse_header(text: str) -> Optional[Tuple[Optional[int], int]]:
    """'1(Total Stat +420%)' -> (1, 420). The rank may be unreadable ('I(Total ...'): then (None, 420).

    The total must be a multiple of 10 between 30 and 800.
    """
    t = text.strip()
    m = _HEADER_RE.search(t)
    if not m:
        return None
    total = parse_int(m.group("total"))
    if total is None or total % 10 or not (30 <= total <= 800):
        return None
    rank_txt = m.group("rank") or ""
    rank = None
    if re.fullmatch(r"\d{1,2}", rank_txt):
        rank = int(rank_txt)
    elif rank_txt in ("I", "l", "|"):
        rank = 1
    # anything else ("S" for 5, "B" for 8) is left as None and filled in from the neighbors
    return rank, total


_LINE_RE = re.compile(
    r"\[?\s*(?P<name>[A-Za-z][A-Za-z ]{2,22}?)\s*\]?\s*[il1|]?ncreases?\s*by\s*an?\s*addit\w*\s*"
    r"(?P<kept>[0-9OoIl|]{1,3})\s*%",
    re.IGNORECASE,
)


def parse_result_line(text: str) -> Optional[Tuple[str, int]]:
    """'[Attack Boost] increases by an additional 110%' -> ('Attack Boost', 110).

    The kept value may be 0 (a never-calibrated piece, not seen yet). The new value is a separate
    OCR box and is parsed with parse_percent.
    """
    m = _LINE_RE.search(text.strip())
    if not m:
        return None
    stat = stats.canonical_stat(m.group("name"))
    if stat is None:
        return None
    kept = parse_int(m.group("kept"))
    if kept is None or not (kept == 0 or stats.is_valid_boost(kept)):
        return None
    return stat, kept


def parse_line_name(text: str) -> Optional[str]:
    """Stat name from the start of a result line, even if the number at its end is cut off."""
    m = re.match(r"\s*\[?\s*([A-Za-z][A-Za-z ]{2,22}?)\s*\]", text)
    if not m:
        return None
    return stats.canonical_stat(m.group(1))
