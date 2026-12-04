"""Deterministic fact extraction shared by the parser (tagging) and the verifier (grounding).

Every digit run in a text is classified into exactly one kind of :class:`NumericMention`:

``metric``
    A quantity: ``40%``, ``-40%``, ``$1.2M``, ``3x``, ``10k``, ``10+``, ``1,000``, ``0.5``,
    ranges like ``20-30%`` / ``$5-10M`` / ``3 to 5``. A time/size/rate unit right after the
    number is part of it (``200ms``, ``200 seconds``, ``10 GB``, ``5k req/s``, ``1M rows per
    day``). Only these are returned by :func:`extract_metrics`.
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
    Digits glued to letters: ``p95``, ``GPT-4``, ``H100``, ``3D``, ``5G``, ``1st``. Skill
    aliases such as ``k8s`` / ``EC2`` are not numbers at all: the skill check covers them.
``spelled``
    Number words (see :data:`SPELLED_NUMBERS`), found by :func:`find_spelled_numbers` only.

Grounding rule (see :func:`numbers_in` / :func:`unsupported_numbers`): every mention yields
kind-aware tokens (``year:2000``, ``ver:3.10``, ``id:p95``, ``date:01/2024``; metrics and
number words share the plain metric form ``2000``, ``40%``, ``$18000``, ``200ms``), and a
candidate text is grounded only if all of its tokens appear in the source. Kinds never match
each other, so "Processed 2000 requests" is not grounded by "since Jan 2000". Over-flagging is
preferred to letting an invented number through, because a flagged bullet simply falls back to
the original text.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Literal

from app.grounding.skills_vocab import SkillVocab
from app.schemas.profile import Metric

MentionKind = Literal["metric", "year", "version", "date", "identifier", "spelled"]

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

# Measurement units (lowercased spelling -> canonical token suffix). Units are compared, so
# "200ms" and "200 seconds" differ; a candidate may drop a unit the source has ("200").
_UNITS: dict[str, str] = {
    **dict.fromkeys(("ms", "msec", "msecs", "millisecond", "milliseconds"), "ms"),
    **dict.fromkeys(("s", "sec", "secs", "second", "seconds"), "s"),
    **dict.fromkeys(("min", "mins", "minute", "minutes"), "min"),
    **dict.fromkeys(("h", "hr", "hrs", "hour", "hours"), "h"),
    **{u: u for u in ("kb", "mb", "gb", "tb", "pb", "kbps", "mbps", "gbps")},
    **{u: u for u in ("hz", "khz", "mhz", "ghz", "fps")},
    **dict.fromkeys(("qps", "rps", "tps"), "/s"),
    "rpm": "/min",
}
_PER: dict[str, str] = {
    **dict.fromkeys(("s", "sec", "second"), "/s"),
    **dict.fromkeys(("min", "minute"), "/min"),
    **dict.fromkeys(("h", "hr", "hour"), "/h"),
    **dict.fromkeys(("d", "day"), "/d"),
}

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
        (?P<sign>(?<![^\s(\[,;:])[-−](?=[$€£¥₹]?\ ?\d))?        # -40% (not 20-30%)
        (?:(?P<cur>[$€£¥₹])\ ?)?
        (?P<val>\d+(?:\.\d+){2,}|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)
        (?P<suf>
            MM(?![A-Za-z]) | bn(?![A-Za-z]) | [kKMB](?![A-Za-z])
          | \ (?i:thousand|million|billion)\b
        )?
        (?P<tail>(?![xX×](?![A-Za-z0-9]))[A-Za-z]+)?
        (?P<sunit>\ (?:
            (?i:milliseconds?|seconds?|minutes?|hours?)
          | ms|msecs?|secs?|mins?|hrs?|[KkMGTP]B|[kmgtp]b|[KkMG]bps|[kmg]bps|[kKMG]?Hz|fps
          | QPS|qps|RPS|rps|TPS|tps|RPM|rpm
        )(?![A-Za-z0-9]))?
        (?P<rate>
            \ ?(?:(?i:reqs?|requests|queries|ops|operations|events|msgs|messages|calls
                 |transactions|txns|jobs|records|rows|items|documents|docs)\ ?)?
            (?:/\ ?|\ per\ )
            (?P<per>(?i:seconds?|sec|s|minutes?|min|hours?|hr|h|days?|d))(?![A-Za-z0-9])
        )?
        (?P<plus>\+)?
        (?P<unit>\ ?%|\ (?i:percent)\b|[xX×](?![A-Za-z0-9]))?
        (?P<plus2>\+)?
        (?P<code>\ (?:USD|EUR|GBP|JPY|INR|CAD|AUD)\b)?
      )
    """,
    re.VERBOSE,
)

SPELLED_NUMBERS: dict[str, tuple[int, str | None]] = {
    **{
        word: (i, None)
        for i, word in enumerate(
            [
                "one",
                "two",
                "three",
                "four",
                "five",
                "six",
                "seven",
                "eight",
                "nine",
                "ten",
                "eleven",
                "twelve",
                "thirteen",
                "fourteen",
                "fifteen",
                "sixteen",
                "seventeen",
                "eighteen",
                "nineteen",
                "twenty",
            ],
            start=1,
        )
    },
    "hundred": (100, None),
    "thousand": (1000, None),
    **dict.fromkeys(("double", "doubled", "doubling"), (2, "x")),
    **dict.fromkeys(("triple", "tripled", "tripling"), (3, "x")),
    **dict.fromkeys(("half", "halved", "halving"), (50, "%")),
}
"""Number words and the metric they stand for: ``three`` = ``3``, ``two hundred`` = ``200``,
``doubled`` = ``2x``, ``tripled`` = ``3x``, ``half``/``halved`` = ``50%``. A word is grounded by
the same word or its digit equivalent in the source, and vice versa."""

_SMALL_WORDS = "|".join(w for w, (n, u) in SPELLED_NUMBERS.items() if u is None and n <= 20)
_SPELLED_RE = re.compile(
    rf"(?i)\b(?:(?P<n>{_SMALL_WORDS})[\s-]+(?P<scale>hundred|thousand)"
    rf"|(?P<word>{'|'.join(SPELLED_NUMBERS)}))\b"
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
    raw_end: int  # end of the displayed raw text (spaced units / rates are not part of it)
    sign: bool
    cur: str | None
    val: str
    suf: str | None
    tail: str | None  # glued letters that are not a known unit -> identifier
    measure: str | None  # canonical time/size/rate unit
    plus: bool
    unit: str | None  # "%" or "x"
    code: str | None

    @property
    def scale(self) -> int:
        return _SUFFIX_SCALE[self.suf.strip().lower()] if self.suf else 1

    def signed(self, value: Decimal) -> Decimal:
        return -value if self.sign else value

    @property
    def value(self) -> Decimal:
        return self.signed(Decimal(self.val.replace(",", "")) * self.scale)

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
        """Bare unsigned digits: no currency, suffix, letters, unit, plus or code."""
        return not (
            self.sign
            or self.cur
            or self.suf
            or self.tail
            or self.measure
            or self.plus
            or self.unit
            or self.code
        )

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
    """``%``, ``x`` or a currency (metrics and number words only)."""
    at_least: bool = False
    measure: str | None = None
    """Canonical time/size/rate unit, e.g. ``ms``, ``gb``, ``/s`` (metrics only)."""

    def tokens(self) -> list[str]:
        """Normalized, kind-aware comparison tokens (one per bound for ranges)."""
        if self.kind in ("metric", "spelled"):
            assert self.value is not None
            bounds = [self.value] if self.max_value is None else [self.value, self.max_value]
            return [_metric_token(b, self.unit, self.measure, self.at_least) for b in bounds]
        if self.kind == "version":
            return [f"ver:{self.raw.lstrip('vV')}"]
        if self.kind == "date":
            return [f"date:{self.raw.replace('’', "'")}"]
        if self.kind == "year":
            return [f"year:{self.raw}"]
        return [f"id:{self.raw.lower()}"]

    def supporting_tokens(self) -> set[str]:
        """Tokens this mention supports when it is in the *source* text.

        Besides its own tokens, a quantity supports the same number without ``+`` (``10+``
        supports ``10``: dropping "or more" understates) and without its measurement unit
        (``200ms`` supports ``200``). Sign, ``%``/``x`` and currency are never dropped.
        """
        out = set(self.tokens())
        if self.kind in ("metric", "spelled"):
            for at_least in (self.at_least, False):
                for measure in (self.measure, None):
                    out.update(replace(self, at_least=at_least, measure=measure).tokens())
        return out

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


def _metric_token(value: Decimal, unit: str | None, measure: str | None, at_least: bool) -> str:
    plus = "+" if at_least else ""
    suffix = measure or ""
    if unit in ("%", "x"):
        return f"{_fmt(value)}{unit}{suffix}{plus}"
    return f"{unit or ''}{_fmt(value)}{suffix}{plus}"


def _measure(m: re.Match[str]) -> tuple[str | None, str | None]:
    """Return ``(tail, measure)``: glued letters that are a known unit become the measure."""
    tail = m.group("tail")
    measure: str | None = None
    if tail and tail.lower() in _UNITS:
        measure, tail = _UNITS[tail.lower()], None
    if m.group("sunit"):
        measure = _UNITS[m.group("sunit").strip().lower()]
    if m.group("per"):
        per = m.group("per").lower()
        per = _PER.get(per, _PER.get(per.rstrip("s"), "/" + per))
        if measure is None:
            measure = per
        elif not measure.startswith("/"):
            measure += per  # "10 GB/s" -> "gb/s"
    return tail, measure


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
            tail, measure = _measure(m)
            spaced = [m.start(g) for g in ("sunit", "rate") if m.group(g)]
            raw_end = min(spaced) if spaced and not (unit or m.group("code")) else m.end()
            found.append(
                _Num(
                    start=m.start(),
                    end=m.end(),
                    raw_end=raw_end,
                    sign=bool(m.group("sign")),
                    cur=m.group("cur"),
                    val=m.group("val"),
                    suf=m.group("suf"),
                    tail=tail,
                    measure=measure,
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
    if not _RANGE_GAP_RE.fullmatch(gap) or left.tail or left.plus or right.tail or right.sign:
        return None
    if gap.strip() == "to" and _FROM_PREFIX_RE.search(
        text[max(0, left.start - _CONTEXT) : left.start]
    ):
        return None  # "from 10 to 40%" describes a change, not a range
    if left.unit and right.unit and left.unit != right.unit:
        return None
    if left.measure and right.measure and left.measure != right.measure:
        return None
    left_cur, right_cur = left.currency, right.currency
    if left_cur and right_cur and left_cur != right_cur:
        return None
    unit = left.unit or right.unit
    currency = left_cur or right_cur
    low = left.value if left.suf else left.signed(Decimal(left.val.replace(",", "")) * right.scale)
    high = right.value
    if low > high:
        return None
    return NumericMention(
        "metric",
        text[left.start : right.raw_end].strip(),
        left.start,
        right.end,
        value=low,
        max_value=high,
        unit=currency or unit,
        at_least=right.plus,
        measure=left.measure or right.measure,
    )


def _classify_single(text: str, num: _Num, vocab: SkillVocab) -> NumericMention:
    raw = text[num.start : num.raw_end].strip()
    eligible_version = not (
        num.sign or num.cur or num.suf or num.tail or num.measure or num.unit or num.code
    )
    if eligible_version and (
        num.val.count(".") >= 2
        or vocab.ends_with_skill(text[max(0, num.start - _CONTEXT) : num.start])
    ):
        return NumericMention("version", raw, num.start, num.end)
    if num.tail:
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
    return NumericMention(
        "metric",
        raw,
        num.start,
        num.end,
        value=num.value,
        unit=num.currency or num.unit,
        at_least=num.plus,
        measure=num.measure,
    )


def find_numbers(text: str, vocab: SkillVocab | None = None) -> list[NumericMention]:
    """Classify every digit-based numeric span in ``text`` (in order).

    Number words are not included (see :func:`find_spelled_numbers`). ``vocab`` drives version
    detection and drops identifiers that are skill aliases (``k8s``).
    """
    vocab = vocab or SkillVocab.default()
    scanned = _scan(text)
    out: list[NumericMention] = []
    i = 0
    while i < len(scanned):
        item = scanned[i]
        if isinstance(item, NumericMention):
            # An identifier that is exactly a skill alias (k8s, EC2, S3, Python3, OAuth2) is
            # judged by the skill check instead, which compares canonical names.
            if item.kind != "identifier" or vocab.canonical(item.raw) is None:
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


def find_spelled_numbers(
    text: str, numeric: Sequence[NumericMention] | None = None
) -> list[NumericMention]:
    """Number words in ``text`` (see :data:`SPELLED_NUMBERS`) as ``spelled`` mentions.

    Words inside a digit mention (the ``thousand`` of ``2 thousand``) are skipped; pass the
    text's :func:`find_numbers` result as ``numeric`` to avoid scanning twice.
    """
    spans = [(m.start, m.end) for m in (find_numbers(text) if numeric is None else numeric)]
    out: list[NumericMention] = []
    for m in _SPELLED_RE.finditer(text):
        if any(start < m.end() and m.start() < end for start, end in spans):
            continue
        if m.group("word"):
            number, unit = SPELLED_NUMBERS[m.group("word").lower()]
        else:
            number = SPELLED_NUMBERS[m.group("n").lower()][0]
            number *= SPELLED_NUMBERS[m.group("scale").lower()][0]
            unit = None
        out.append(
            NumericMention("spelled", m.group(0), m.start(), m.end(), Decimal(number), unit=unit)
        )
    return out


def _all_mentions(text: str, vocab: SkillVocab | None) -> list[NumericMention]:
    numeric = find_numbers(text, vocab)
    return numeric + find_spelled_numbers(text, numeric)


def extract_metrics(text: str, vocab: SkillVocab | None = None) -> list[Metric]:
    """Quantities in ``text`` (years, versions, dates, identifiers, number words excluded)."""
    return [m.to_metric() for m in find_numbers(text, vocab) if m.kind == "metric"]


def numbers_in(text: str, vocab: SkillVocab | None = None) -> set[str]:
    """Normalized, kind-aware tokens for every number in ``text``, for grounding comparisons.

    Metrics: thousands separators dropped (``1,000`` -> ``1000``), suffixes scaled (``1.2k``
    -> ``1200``, ``$1.2M`` -> ``$1200000``), trailing decimal zeros dropped (``2.50`` ->
    ``2.5``), ``40 %`` / ``40 percent`` -> ``40%``, ``3×`` -> ``3x``, ``USD`` -> ``$``, units
    canonicalized (``200 milliseconds`` -> ``200ms``, ``5k req/s`` -> ``5000/s``), ranges yield
    both bounds with the shared unit (``20-30%`` -> ``20%``, ``30%``). Sign, ``%``, ``x``,
    currency, unit and ``+`` are part of the token (``-40%`` != ``40%`` != ``40``). Number
    words use the metric form (``three`` -> ``3``, ``doubled`` -> ``2x``). Other kinds are
    prefixed: ``year:2021``, ``ver:3.10`` (verbatim), ``id:p95`` (lowercased),
    ``date:01/2024``.
    """
    tokens: set[str] = set()
    for mention in _all_mentions(text, vocab):
        tokens.update(mention.tokens())
    return tokens


def supported_numbers(source: str | Sequence[str], vocab: SkillVocab | None = None) -> set[str]:
    """Every token that ``source`` (one text or several) supports in a candidate.

    Each source text is scanned on its own, so numbers in different texts never merge into a
    range. See :meth:`NumericMention.supporting_tokens` for the allowed relaxations.
    """
    texts = [source] if isinstance(source, str) else source
    allowed: set[str] = set()
    for text in texts:
        for mention in _all_mentions(text, vocab):
            allowed |= mention.supporting_tokens()
    return allowed


def unsupported_numbers(
    candidate: str, source: str | Sequence[str], vocab: SkillVocab | None = None
) -> list[str]:
    """Tokens in ``candidate`` that ``source`` does not support (sorted; empty = grounded).

    A ``+`` in the source also supports the bare number (``10+`` supports ``10``), and a unit
    may be dropped (``200ms`` supports ``200``), since both understate rather than invent; the
    reverse is not allowed. Kinds never cross: ``year:2000`` does not support ``2000``.
    """
    return sorted(numbers_in(candidate, vocab) - supported_numbers(source, vocab))


def extract_skills(text: str, vocab: SkillVocab | None = None) -> list[str]:
    """Canonical skill names mentioned in ``text`` (order of appearance, no duplicates)."""
    return (vocab or SkillVocab.default()).find(text)
