"""Serial-number formats.

A format is compiled into a list of *slots*. Each slot is a character class
(digit / letter / alphanumeric) with a min/max length, or a literal string.
Two ways to write one in config.yaml:

  slots:  'N5 X3 A1 "-" N3-4'
      N = digit, A = letter, X = letter or digit, "..." = literal text.
      A number after the class is a fixed length; "3-4" is a range.

  sigma:  '%CEN%$YYWW$%MB%!NNNNN!'
      The token syntax SigmaEms stores in WorkOrder.SerialNoFormat:
      %LIT% literal, $YYWW$ / $YYMMDD$ / $YYMM$ date digits, !NNN! digits.
      Lets phase 2 feed formats straight from Sigma without a new matcher.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

DIGIT, LETTER, ALNUM, LITERAL = "N", "A", "X", "L"


@dataclass(frozen=True)
class Slot:
    kind: str          # N / A / X / L
    min_len: int = 1
    max_len: int = 1
    text: str = ""     # only for literals


@dataclass
class SerialFormat:
    name: str
    slots: list[Slot]
    min_score: float = 0.5
    extras: dict = field(default_factory=dict)

    @property
    def min_length(self) -> int:
        return sum(s.min_len if s.kind != LITERAL else len(s.text) for s in self.slots)


_SLOT_TOKEN = re.compile(r'"([^"]*)"|([NAX])(\d+)(?:-(\d+))?')


def parse_slots(spec: str) -> list[Slot]:
    slots: list[Slot] = []
    pos = 0
    spec = spec.strip()
    while pos < len(spec):
        if spec[pos].isspace():
            pos += 1
            continue
        m = _SLOT_TOKEN.match(spec, pos)
        if not m:
            raise ValueError(f"Bad slot spec near {spec[pos:]!r} in {spec!r}")
        if m.group(1) is not None:
            slots.append(Slot(LITERAL, text=m.group(1).upper()))
        else:
            lo = int(m.group(3))
            hi = int(m.group(4)) if m.group(4) else lo
            slots.append(Slot(m.group(2), lo, hi))
        pos = m.end()
    return slots


_SIGMA_TOKEN = re.compile(r"%([^%]*)%|\$([A-Z]+)\$|!(N+)!")


def parse_sigma(fmt: str) -> list[Slot]:
    """Convert a Sigma WorkOrder.SerialNoFormat string into slots."""
    slots: list[Slot] = []
    pos = 0
    for m in _SIGMA_TOKEN.finditer(fmt):
        if m.start() != pos:
            slots.append(Slot(LITERAL, text=fmt[pos:m.start()].upper()))
        if m.group(1) is not None:
            slots.append(Slot(LITERAL, text=m.group(1).upper()))
        elif m.group(2) is not None:
            n = len(m.group(2))  # YYWW -> 4, YYMMDD -> 6
            slots.append(Slot(DIGIT, n, n))
        else:
            n = len(m.group(3))
            slots.append(Slot(DIGIT, n, n))
        pos = m.end()
    if pos != len(fmt):
        slots.append(Slot(LITERAL, text=fmt[pos:].upper()))
    return slots


def load_formats(cfg_formats: list[dict]) -> list[SerialFormat]:
    out = []
    for f in cfg_formats:
        if "slots" in f:
            slots = parse_slots(f["slots"])
        elif "sigma" in f:
            slots = parse_sigma(f["sigma"])
        else:
            raise ValueError(f"Format {f.get('name')!r} needs 'slots' or 'sigma'")
        extras = {k: v for k, v in f.items() if k not in ("name", "slots", "sigma", "min_score")}
        out.append(SerialFormat(f["name"], slots, float(f.get("min_score", 0.5)), extras))
    return out
