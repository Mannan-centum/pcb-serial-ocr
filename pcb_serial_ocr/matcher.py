"""Find serial numbers in OCR output by their format.

OCR on silkscreen confuses look-alike characters (0/O/D, 1/I, 5/S, 8/B ...).
Because a format says which positions are digits and which are letters, the
character in each position can be corrected to the right class. Every
correction costs score, so a clean read always beats a corrected one.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

from .formats import ALNUM, DIGIT, LETTER, LITERAL, SerialFormat, Slot

TO_DIGIT = {"O": "0", "Q": "0", "D": "0", "U": "0", "I": "1", "L": "1", "|": "1",
            "J": "1", "Z": "2", "S": "5", "B": "8", "G": "6"}
TO_LETTER = {"0": "O", "1": "I", "2": "Z", "5": "S", "8": "B", "6": "G", "4": "A"}
DASH_LIKE = set("-_~–—=.")

CORRECTION_FACTOR = 0.85   # score multiplier per corrected character
DROPPED_LITERAL_FACTOR = 0.9
TRIM_PENALTY = 0.03        # per extra char dropped at either end of a token run


@dataclass
class OcrLine:
    text: str
    score: float
    box: np.ndarray            # 4x2 polygon in image coordinates

    @property
    def center(self) -> np.ndarray:
        return self.box.mean(axis=0)

    @property
    def height(self) -> float:
        # shorter side of the min-area rectangle = text height for any rotation
        e1 = np.linalg.norm(self.box[1] - self.box[0])
        e2 = np.linalg.norm(self.box[2] - self.box[1])
        return float(min(e1, e2))


@dataclass
class Candidate:
    serial: str
    format_name: str
    score: float
    corrections: int
    raw: str
    box: np.ndarray
    extras: dict = field(default_factory=dict)
    source: str = ""          # which read produced it (pass / region / variant) — used for voting
    votes: int = 1            # filled in by decide(): independent reads that agree


def _match_slots(s: str, slots: list[Slot]):
    """Return (normalised, corrections, dropped_literals) for a full match of s, or None.

    Tries every allowed length for each slot; small inputs so plain recursion is fine.
    """
    best = None

    def rec(i: int, k: int, out: list[str], corr: int, dropped: int):
        nonlocal best
        if k == len(slots):
            if i == len(s):
                cand = ("".join(out), corr, dropped)
                if best is None or (corr + dropped) < (best[1] + best[2]):
                    best = cand
            return
        slot = slots[k]
        if slot.kind == LITERAL:
            lit = slot.text
            seg = s[i:i + len(lit)]
            if lit == "-" and seg and seg in DASH_LIKE:
                rec(i + 1, k + 1, out + ["-"], corr, dropped)
            elif seg == lit:
                rec(i + len(lit), k + 1, out + [lit], corr, dropped)
            elif len(seg) == len(lit):
                fixed, c = _fix_literal(seg, lit)
                if fixed:
                    rec(i + len(lit), k + 1, out + [lit], corr + c, dropped)
            if lit == "-":  # OCR often drops a dash entirely
                rec(i, k + 1, out + ["-"], corr, dropped + 1)
            return
        for n in range(slot.min_len, slot.max_len + 1):
            seg = s[i:i + n]
            if len(seg) < n:
                break
            fixed, c = _fix_class(seg, slot.kind)
            if fixed is not None:
                rec(i + n, k + 1, out + [fixed], corr + c, dropped)

    rec(0, 0, [], 0, 0)
    return best


def _fix_class(seg: str, kind: str):
    out, corr = [], 0
    for ch in seg:
        if kind == DIGIT:
            if ch.isdigit():
                out.append(ch)
            elif ch in TO_DIGIT:
                out.append(TO_DIGIT[ch]); corr += 1
            else:
                return None, 0
        elif kind == LETTER:
            if "A" <= ch <= "Z":
                out.append(ch)
            elif ch in TO_LETTER:
                out.append(TO_LETTER[ch]); corr += 1
            else:
                return None, 0
        else:  # ALNUM
            if ch.isdigit() or "A" <= ch <= "Z":
                out.append(ch)
            else:
                return None, 0
    return "".join(out), corr


def _fix_literal(seg: str, lit: str):
    corr = 0
    for a, b in zip(seg, lit):
        if a == b:
            continue
        if TO_DIGIT.get(a) == b or TO_LETTER.get(a) == b or TO_DIGIT.get(b) == a or TO_LETTER.get(b) == a:
            corr += 1
        else:
            return False, 0
    return True, corr


def _clean(text: str) -> str:
    return text.upper().replace("—", "-").replace("–", "-")


def find_candidates(lines: list[OcrLine], formats: list[SerialFormat], source: str = "") -> list[Candidate]:
    cands: list[Candidate] = []
    for line in lines:
        tokens = _clean(line.text).split()
        if not tokens:
            continue
        for fmt in formats:
            min_len = fmt.min_length - 1  # allow one dropped dash
            for a in range(len(tokens)):
                for b in range(a + 1, min(len(tokens), a + 4) + 1):
                    run = "".join(tokens[a:b])
                    if len(run) < min_len:
                        continue
                    # whole token run first, then substrings (penalised by trimmed length)
                    for i in range(0, len(run) - min_len + 1):
                        for j in range(len(run), i + min_len - 1, -1):
                            m = _match_slots(run[i:j], fmt.slots)
                            if not m:
                                continue
                            serial, corr, dropped = m
                            trimmed = i + (len(run) - j)
                            score = (line.score * (CORRECTION_FACTOR ** corr)
                                     * (DROPPED_LITERAL_FACTOR ** dropped)
                                     - TRIM_PENALTY * trimmed)
                            cands.append(Candidate(serial, fmt.name, score, corr + dropped,
                                                   line.text, line.box, source=source))
    for c in cands:
        fmt = next(f for f in formats if f.name == c.format_name)
        if fmt.extras.get("date_code_nearby"):
            dc = find_date_code_near(lines, c)
            if dc:
                c.extras["date_code"] = dc
    return cands


_DATE_RE = re.compile(r"^(?:E[O0]S\d?)?(\d{4})$")


def find_date_code_near(lines: list[OcrLine], cand: Candidate) -> str | None:
    """YYWW date code printed next to the serial (e.g. 'EOS 2611' above it)."""
    c_center = cand.box.mean(axis=0)
    c_w = float(np.linalg.norm(cand.box[1] - cand.box[0]))
    c_h = float(np.linalg.norm(cand.box[2] - cand.box[1]))
    reach = max(c_w, c_h) * 0.9
    best, best_d = None, None
    for line in lines:
        for tok in _clean(line.text).split():
            m = _DATE_RE.match(tok)
            if not m or m.group(1) in cand.serial:
                continue
            ww = int(m.group(1)[2:])
            if not 1 <= ww <= 53:
                continue
            d = float(np.linalg.norm(line.center - c_center))
            if d <= reach and (best_d is None or d < best_d):
                best, best_d = m.group(1), d
    return best


@dataclass
class ReadResult:
    status: str                     # OK / AMBIGUOUS / NOT_FOUND
    best: Candidate | None
    alternatives: list[Candidate]


def decide(cands: list[Candidate], formats: list[SerialFormat], min_votes: int = 2,
           rival_ratio: float = 0.5) -> ReadResult:
    """Vote across independent reads.

    Each source (a pass or a re-read of a region with some preprocessing) gets one vote per
    serial, weighted by its score. OK needs `min_votes` agreeing reads and no rival serial with
    at least `rival_ratio` of the winner's support; anything less is AMBIGUOUS so the operator
    checks it instead of a single misread (6 vs 8) being recorded silently.
    """
    min_score = {f.name: f.min_score for f in formats}
    cands = [c for c in cands if c.score >= min_score.get(c.format_name, 0.5)]
    if not cands:
        return ReadResult("NOT_FOUND", None, [])

    # best candidate per (serial, source), then aggregate per serial
    per_source: dict[tuple[str, str], Candidate] = {}
    for c in cands:
        k = (c.serial, c.source)
        if k not in per_source or c.score > per_source[k].score:
            per_source[k] = c
    support: dict[str, float] = {}
    votes: dict[str, int] = {}
    best_of: dict[str, Candidate] = {}
    dates: dict[str, dict[str, int]] = {}
    for (serial, _), c in per_source.items():
        support[serial] = support.get(serial, 0.0) + c.score
        votes[serial] = votes.get(serial, 0) + 1
        if serial not in best_of or c.score > best_of[serial].score:
            best_of[serial] = c
        if c.extras.get("date_code"):
            d = dates.setdefault(serial, {})
            d[c.extras["date_code"]] = d.get(c.extras["date_code"], 0) + 1

    ranked = sorted(best_of.values(), key=lambda c: (support[c.serial], c.score), reverse=True)
    for c in ranked:
        c.votes = votes[c.serial]
        if c.serial in dates:  # majority date code across reads
            c.extras["date_code"] = max(dates[c.serial].items(), key=lambda kv: kv[1])[0]
    best = ranked[0]
    # A shorter read contained in the winner is the same text cut short - not a rival.
    # A LONGER read containing the winner is: the winner may be the truncated one
    # (22506973D-187 vs 22506973D-1871 are both valid), so that goes to the operator.
    rivals = [c for c in ranked[1:]
              if c.serial not in best.serial and support[c.serial] >= rival_ratio * support[best.serial]]
    status = "OK" if (best.votes >= min_votes and not rivals) else "AMBIGUOUS"
    return ReadResult(status, best, ranked[1:5])

