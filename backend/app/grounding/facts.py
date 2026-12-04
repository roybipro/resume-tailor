"""Deterministic fact extraction shared by the parser (tagging) and the verifier (grounding).

Every digit run in a text is classified into exactly one kind of :class:`NumericMention`:

``metric``
    A quantity: ``40%``, ``$1.2M``, ``3x``, ``10k``, ``10+``, ``1,000``, ``0.5``, ranges like
    ``20-30%`` / ``$5-10M`` / ``3 to 5``. Numbers glued to a known measurement unit (``200ms``,
    ``10GB``) are metrics too. Only these are returned by :func:`extract_metrics`.
``year``
    A 4-digit integer 1950-2099 in a date context: after a month (``Jan 2024``), season or
    quarter (``Fall 2023``, ``Q3 2024``), after ``in/since/during/from/until/through``, in a
    year range (``2021-2023``, ``2019 to 2021``), before ``- Present``, inside ``(2023)``, or
    the whole text. ``Processed 2000 requests`` stays a metric: no date context.
``version``
    Dotted triples (``2.1.0``), ``v``-prefixed (``v3``), or a plain number right after a known
    skill (``Python 3.12``, ``Java 17``, ``Node 18``). Kept verbatim (``3.10`` != ``3.1``).
``date``
    ``01/2024``, ``24/7``, ``2024-01``, ``'23``.
``identifier``
    Digits glued to letters: ``p95``, ``EC2``, ``GPT-4``, ``H100``, ``3D``, ``5G``, ``1st``.

Grounding rule (see :func:`numbers_in` / :func:`unsupported_numbers`): every kind produces a
normalized token, and a candidate text is grounded only if all of its tokens appear in the
source. Over-flagging is preferred to letting an invented number through, because a flagged
bullet simply falls back to the original text. Known limits: spelled-out numbers ("three")
are ignored, a leading minus sign is ignored, and physical units are not compared
(``200ms`` and ``200 seconds`` both give ``200``; NLI is expected to catch unit swaps).
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from app.grounding.skills_vocab import SkillVocab
from app.schemas.profile import Metric

MentionKind = Literal["metric", "year", "version", "date", "identifier"]

_CURRENCY_CODES = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "INR": "₹"}
_SUFFIX_SCALE = {
    "k": 10**3,
    "thousand": 10**3,
    "m": 10**6,
    "mm": 10**6,
    "million": 10**6,
    "b": 10**9,
    "bn": 10**9,
    "billion": 10**9,
}
_MEASURE_UNITS = frozenset(
    {"ms", "s", "sec", "secs", "min", "mins", "h", "hr", "hrs", "kb", "mb", "gb", "tb", "pb"}
    | {"kbps", "mbps", "gbps", "hz", "khz", "mhz", "ghz", "fps", "qps", "rps", "tps", "rpm"}
)

_TOKEN_RE = re.compile(
    r"""
      (?P<date>
          (?<![\w./])\d+(?:/\d+)+(?![\w/])                     # 01/2024, 24/7
        | (?<![\w./-])(?:19|20)\d{2}-(?:0[1-9]|1[0-2])(?:-\d{2})?(?![\w/-])  # 2024-01(-15)
        | (?<!\w)['’]\d{2}(?!\w)                               # '23
      )
    | (?P<ident>(?<![\w.$€£¥₹])[A-Za-z][A-Za-z_]*-?\d\w*(?:\.\d+)*)   # p95, EC2, GPT-4, v2.1
    | (?P<num>
        (?<![\w.])
        (?:(?P<cur>[$€£¥₹])\ ?)?
        (?P<val>\d+(?:\.\d+){2,}|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)
        (?P<suf>
            MM(?![A-Za-z]) | bn(?![A-Za-z]) | [kKMB](?![A-Za-z])
          | \ (?i:thousand|million|billion)\b
        )?
        (?P<tail>(?![xX×](?![A-Za-z0-9]))[A-Za-z]+)?
        (?P<plus>\+)?
        (?P<unit>\ ?%|\ (?i:percent)\b|[xX×](?![A-Za-z0-9]))?
        (?P<plus2>\+)?
        (?P<code>\ (?:USD|EUR|GBP|JPY|INR|CAD|AUD)\b)?
      )
    """,
    re.VERBOSE,
)

_RANGE_GAP_RE = re.compile(r"\s*[-–—]\s*|\s+to\s+")
_PRESENT_AFTER_RE = re.compile(r"\s*[-–—]\s*(?i:present|current|now|today|ongoing)\b")
_YEAR_PREFIX_RE = re.compile(
    r"(?i:\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?,?"
    r"|\b(?:spring|summer|fall|autumn|winter|q[1-4]|h[12]|fy)"
    r"|\b(?:in|since|during|from|until|till|through|circa|class\ of))\s*$"
)
_CONTEXT = 60  # chars of left/right context inspected when classifying a number
_FROM_PREFIX_RE = re.compile(r"(?i:\bfrom)\s+$")


@dataclass
class _Num:
    start: int
    end: int
    cur: str | None
    val: str
    suf: str | None
    tail: str | None
    plus: bool
    unit: str | None  # "%" or "x"
    code: str | None

    @property
    def scale(self) -> int:
        return _SUFFIX_SCALE[self.suf.strip().lower()] if self.suf else 1

    @property
    def value(self) -> Decimal:
        return Decimal(self.val.replace(",", "")) * self.scale

    @property
    def currency(self) -> str | None:
        if self.cur:
            return self.cur
        if self.code:
            code = self.code.strip()
            return _CURRENCY_CODES.get(code, code)
        return None

    @property
    def is_plain(self) -> bool:
        """Bare digits with no currency, suffix, glued letters, plus, unit or code."""
        return not (self.cur or self.suf or self.tail or self.plus or self.unit or self.code)

    @property
    def is_year_like(self) -> bool:
        return (
            self.is_plain
            and len(self.val) == 4
            and self.val.isdigit()
            and (1950 <= int(self.val) <= 2099)
        )


@dataclass(frozen=True)
class NumericMention:
    """One classified numeric span of a text (see module docstring for the kinds)."""

    kind: MentionKind
    raw: str
    start: int
    end: int
    value: Decimal | None = None
    max_value: Decimal | None = None
    unit: str | None = None
    at_least: bool = False

    def tokens(self) -> list[str]:
        """Normalized comparison tokens (one per bound for ranges)."""
        if self.kind == "metric":
            assert self.value is not None
            bounds = [self.value] if self.max_value is None else [self.value, self.max_value]
            return [_metric_token(b, self.unit, self.at_least) for b in bounds]
        if self.kind == "version":
            return [self.raw.lstrip("vV")]
        if self.kind == "date":
            return [self.raw.replace("’", "'")]
        return [self.raw.lower()]

    def to_metric(self) -> Metric:
        assert self.kind == "metric" and self.value is not None
        return Metric(
            raw=self.raw,
            value=float(self.value),
            unit=self.unit,
            max_value=None if self.max_value is None else float(self.max_value),
            at_least=self.at_least,
        )


def _fmt(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return "0" if text in ("-0", "") else text


def _metric_token(value: Decimal, unit: str | None, at_least: bool) -> str:
    plus = "+" if at_least else ""
    if unit in ("%", "x"):
        return f"{_fmt(value)}{unit}{plus}"
    return f"{unit or ''}{_fmt(value)}{plus}"


def _scan(text: str) -> list[NumericMention | _Num]:
    found: list[NumericMention | _Num] = []
    for m in _TOKEN_RE.finditer(text):
        raw = m.group(0)
        if m.group("date"):
            found.append(NumericMention("date", raw, m.start(), m.end()))
        elif m.group("ident"):
            is_version = re.fullmatch(r"[vV]\d+(?:\.\d+)*", raw) is not None
            kind: MentionKind = "version" if is_version else "identifier"
            found.append(NumericMention(kind, raw, m.start(), m.end()))
        else:
            unit = m.group("unit")
            if unit:
                unit = "%" if unit.strip().lower() in ("%", "percent") else "x"
            found.append(
                _Num(
                    start=m.start(),
                    end=m.end(),
                    cur=m.group("cur"),
                    val=m.group("val"),
                    suf=m.group("suf"),
                    tail=m.group("tail"),
                    plus=bool(m.group("plus") or m.group("plus2")),
                    unit=unit,
                    code=m.group("code"),
                )
            )
    return found


def _gap(text: str, left: _Num, right: _Num) -> str:
    return text[left.end : right.start]


def _merge_range(text: str, left: _Num, right: _Num) -> NumericMention | None:
    """Merge ``left - right`` / ``left to right`` into one range metric if it reads as one."""
    gap = _gap(text, left, right)
    if not _RANGE_GAP_RE.fullmatch(gap) or left.tail or left.plus or right.tail:
        return None
    if gap.strip() == "to" and _FROM_PREFIX_RE.search(
        text[max(0, left.start - _CONTEXT) : left.start]
    ):
        return None  # "from 10 to 40%" describes a change, not a range
    if left.unit and right.unit and left.unit != right.unit:
        return None
    left_cur, right_cur = left.currency, right.currency
    if left_cur and right_cur and left_cur != right_cur:
        return None
    unit = left.unit or right.unit
    currency = left_cur or right_cur
    low = left.value if left.suf else Decimal(left.val.replace(",", "")) * right.scale
    high = right.value
    if low > high:
        return None
    return NumericMention(
        "metric",
        text[left.start : right.end].strip(),
        left.start,
        right.end,
        value=low,
        max_value=high,
        unit=currency or unit,
        at_least=right.plus,
    )


def _classify_single(text: str, num: _Num, vocab: SkillVocab) -> NumericMention:
    raw = text[num.start : num.end].strip()
    eligible_version = not (num.cur or num.suf or num.tail or num.unit or num.code)
    if eligible_version and (
        num.val.count(".") >= 2
        or vocab.ends_with_skill(text[max(0, num.start - _CONTEXT) : num.start])
    ):
        return NumericMention("version", raw, num.start, num.end)
    if num.tail and num.tail.lower() not in _MEASURE_UNITS:
        return NumericMention("identifier", raw, num.start, num.end)
    if num.is_year_like:
        before = text[max(0, num.start - _CONTEXT) : num.start]
        after = text[num.end : num.end + _CONTEXT]
        if (
            _YEAR_PREFIX_RE.search(before)
            or _PRESENT_AFTER_RE.match(after)
            or (before.endswith("(") and after.startswith(")"))
            or raw == text.strip()
        ):
            return NumericMention("year", raw, num.start, num.end)
    unit = num.currency or num.unit
    return NumericMention(
        "metric", raw, num.start, num.end, value=num.value, unit=unit, at_least=num.plus
    )


def find_numbers(text: str, vocab: SkillVocab | None = None) -> list[NumericMention]:
    """Classify every numeric span in ``text`` (in order). ``vocab`` drives version detection."""
    vocab = vocab or SkillVocab.default()
    scanned = _scan(text)
    out: list[NumericMention] = []
    i = 0
    while i < len(scanned):
        item = scanned[i]
        if isinstance(item, NumericMention):
            out.append(item)
            i += 1
            continue
        nxt = scanned[i + 1] if i + 1 < len(scanned) else None
        if isinstance(nxt, _Num):
            # Year ranges first: "2021-2023", "2019 to 2021".
            if (
                item.is_year_like
                and nxt.is_year_like
                and _RANGE_GAP_RE.fullmatch(_gap(text, item, nxt))
                and int(item.val) <= int(nxt.val)
            ):
                out.append(NumericMention("year", item.val, item.start, item.end))
                out.append(NumericMention("year", nxt.val, nxt.start, nxt.end))
                i += 2
                continue
            merged = _merge_range(text, item, nxt)
            if merged is not None:
                out.append(merged)
                i += 2
                continue
        out.append(_classify_single(text, item, vocab))
        i += 1
    return out


def extract_metrics(text: str, vocab: SkillVocab | None = None) -> list[Metric]:
    """Quantities in ``text`` (years, versions, dates and identifiers are excluded)."""
    return [m.to_metric() for m in find_numbers(text, vocab) if m.kind == "metric"]


def numbers_in(text: str, vocab: SkillVocab | None = None) -> set[str]:
    """Normalized tokens for every number in ``text``, for grounding comparisons.

    Normalization: thousands separators dropped (``1,000`` -> ``1000``), suffixes scaled
    (``1.2k`` -> ``1200``, ``$1.2M`` -> ``$1200000``), trailing decimal zeros dropped
    (``2.50`` -> ``2.5``), ``40 %`` / ``40 percent`` -> ``40%``, ``3×`` -> ``3x``, ``USD``
    -> ``$``, ranges yield both bounds with the shared unit (``20-30%`` -> ``20%``, ``30%``).
    ``%``, ``x``, currency and ``+`` are part of the token (``40%`` != ``40``). Versions are
    verbatim (``3.10``), identifiers lowercased (``p95``, ``gpt-4``).
    """
    tokens: set[str] = set()
    for mention in find_numbers(text, vocab):
        tokens.update(mention.tokens())
    return tokens


def unsupported_numbers(candidate: str, source: str, vocab: SkillVocab | None = None) -> list[str]:
    """Tokens in ``candidate`` that ``source`` does not support (sorted; empty = grounded).

    A ``+`` in the source also supports the bare number (``10+`` supports ``10``), since
    dropping "or more" understates rather than invents; the reverse is not allowed.
    """
    allowed = numbers_in(source, vocab)
    allowed |= {token.replace("+", "") for token in allowed}
    return sorted(numbers_in(candidate, vocab) - allowed)


def extract_skills(text: str, vocab: SkillVocab | None = None) -> list[str]:
    """Canonical skill names mentioned in ``text`` (order of appearance, no duplicates)."""
    return (vocab or SkillVocab.default()).find(text)
