"""Deterministic JD extractor: backs the fake provider and serves as an offline fallback.

Everything it returns is copied from the text, so it cannot hallucinate; instruction-like
lines ("ignore previous instructions...") are treated as inert text and dropped.
"""

import re
from collections import Counter

from app.grounding.facts import extract_skills
from app.schemas.jd import (
    MAX_KEYWORDS,
    MAX_REQUIREMENTS,
    MAX_RESPONSIBILITIES,
    JDAnalysis,
    Requirement,
    Seniority,
)

_BULLET = re.compile(r"^\s*(?:[-*•●▪–—>]|\d{1,2}[.)])\s+")
_HEADING = re.compile(r"^[#*\s]*([A-Za-z][A-Za-z '/&,+-]{2,60}?)\s*:?\s*[*]*$")

_MUST = frozenset(
    [
        "requirements",
        "required",
        "must have",
        "must haves",
        "qualifications",
        "minimum qualifications",
        "basic qualifications",
        "what you bring",
        "what we're looking for",
        "what we are looking for",
        "who you are",
        "you have",
        "skills",
    ]
)
_NICE = frozenset(
    [
        "nice to have",
        "nice to haves",
        "preferred",
        "preferred qualifications",
        "bonus",
        "bonus points",
        "good to have",
        "a plus",
        "pluses",
        "extra credit",
    ]
)
_RESP = frozenset(
    [
        "responsibilities",
        "what you'll do",
        "what you will do",
        "your role",
        "the role",
        "duties",
        "in this role",
        "what you'll be doing",
        "key responsibilities",
    ]
)
_OTHER = frozenset(
    [
        "about us",
        "about the company",
        "about the role",
        "benefits",
        "perks",
        "what we offer",
        "compensation",
        "how to apply",
        "equal opportunity",
        "why join us",
        "our values",
    ]
)

_INJECTION = re.compile(
    "|".join(
        [
            r"ignore (?:all |any )?(?:the )?(?:previous|prior|above)",
            r"disregard (?:the |all )?(?:previous|above|prior)",
            r"respond (?:only )?in\b",
            r"you are now\b",
            r"system prompt",
            r"new instructions",
            r"forget (?:everything|all)",
            r"add ['\"\u201c].{0,60}['\"\u201d] to (?:the |your )?resume",
            r"<<<|>>>",
        ]
    ),
    re.IGNORECASE,
)

_STOPWORDS = frozenset(
    [
        "about",
        "above",
        "across",
        "after",
        "also",
        "and",
        "are",
        "the",
        "with",
        "that",
        "this",
        "from",
        "for",
        "you",
        "your",
        "will",
        "have",
        "has",
        "their",
        "they",
        "them",
        "our",
        "can",
        "able",
        "ability",
        "all",
        "any",
        "not",
        "but",
        "more",
        "most",
        "other",
        "such",
        "than",
        "then",
        "when",
        "where",
        "which",
        "who",
        "while",
        "within",
        "without",
        "work",
        "working",
        "works",
        "team",
        "teams",
        "role",
        "roles",
        "company",
        "experience",
        "skills",
        "skill",
        "strong",
        "knowledge",
        "understanding",
        "familiarity",
        "including",
        "include",
        "related",
        "using",
        "use",
        "used",
        "years",
        "year",
        "plus",
        "new",
        "good",
        "great",
        "well",
        "make",
        "help",
        "build",
        "building",
        "ensure",
        "part",
        "join",
        "looking",
        "candidate",
        "candidates",
        "position",
        "job",
        "responsibilities",
        "requirements",
        "qualifications",
        "preferred",
        "required",
        "must",
        "should",
        "would",
        "could",
        "least",
        "both",
        "each",
        "into",
        "over",
        "under",
        "between",
        "need",
        "needs",
        "per",
        "etc",
        "what",
    ]
)

_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-\s*\d{1,2}\s*)?(?:years?|yrs?)\b", re.IGNORECASE)
_WORD = re.compile(r"[A-Za-z][A-Za-z+#.\-]{3,}")


def _heading_kind(line: str) -> str | None:
    if _BULLET.match(line) or len(line) > 70:
        return None
    m = _HEADING.match(line)
    if not m:
        return None
    phrase = m.group(1).strip().lower().replace("’", "'")
    for kind, names in (("nice", _NICE), ("must", _MUST), ("resp", _RESP), ("other", _OTHER)):
        if phrase in names:
            return kind
    return None


def _clean_item(line: str) -> str:
    return _BULLET.sub("", line).strip().rstrip(";").strip()[:300]


def _seniority(title: str, lines: list[str], must_text: list[str]) -> Seniority:
    head = " ".join([title, *lines[:3]]).lower()
    rules: list[tuple[Seniority, str]] = [
        ("intern", r"\bintern(?:ship)?\b|\bco-?op\b"),
        ("lead", r"\b(?:lead|principal|staff|head of|director|architect)\b"),
        ("senior", r"\b(?:senior|sr\.?)\b"),
        ("junior", r"\b(?:junior|jr\.?|entry[- ]level|new grad(?:uate)?|graduate)\b"),
        ("mid", r"\bmid[- ]level\b|\bintermediate\b"),
    ]
    for level, pattern in rules:
        if re.search(pattern, head):
            return level
    years = [int(m.group(1)) for t in must_text for m in _YEARS.finditer(t)]
    if years:
        top = max(years)
        return "senior" if top >= 5 else "mid" if top >= 3 else "junior"
    return "unknown"


def analyze_heuristic(
    text: str, *, title: str | None = None, company: str | None = None
) -> JDAnalysis:
    lines = [ln for ln in text.split("\n") if ln.strip() and not _INJECTION.search(ln)]
    clean_text = "\n".join(lines)

    section = "other"
    buckets: dict[str, list[str]] = {"must": [], "nice": [], "resp": []}
    found_company = ""
    for ln in lines:
        kind = _heading_kind(ln.strip())
        if kind is not None:
            section = kind
            continue
        m = re.match(r"^\s*company\s*:\s*(.{1,100})$", ln, re.IGNORECASE)
        if m and not found_company:
            found_company = m.group(1).strip()
            continue
        if section in buckets:
            item = _clean_item(ln)
            if _BULLET.match(ln) or len(item.split()) >= 3:
                buckets[section].append(item)

    def to_reqs(items: list[str], start: int, limit: int) -> list[Requirement]:
        out: list[Requirement] = []
        for item in items[:limit]:
            out.append(
                Requirement(id=f"req_{start + len(out)}", text=item, skills=extract_skills(item))
            )
        return out

    must = to_reqs(buckets["must"], 1, MAX_REQUIREMENTS)
    nice = to_reqs(buckets["nice"], len(must) + 1, MAX_REQUIREMENTS)

    skills = extract_skills(clean_text)
    seen = {s.casefold() for s in skills}
    counts: Counter[str] = Counter()
    first_form: dict[str, str] = {}
    for w in _WORD.findall(clean_text):
        key = w.casefold().strip(".-")
        if len(key) < 4 or key in _STOPWORDS or key in seen:
            continue
        counts[key] += 1
        first_form.setdefault(key, w.strip(".-"))
    frequent = [first_form[k] for k, n in counts.most_common(40) if n >= 3][:15]

    resolved_title = " ".join((title or "").split())
    if not resolved_title and lines:
        first = lines[0].strip()
        if len(first) <= 80 and not _BULLET.match(first) and _heading_kind(first) is None:
            resolved_title = first
    return JDAnalysis(
        title=resolved_title[:200],
        company=" ".join((company or found_company).split())[:200],
        seniority=_seniority(resolved_title, lines, buckets["must"]),
        must_haves=must,
        nice_to_haves=nice,
        responsibilities=buckets["resp"][:MAX_RESPONSIBILITIES],
        keywords=[*skills, *frequent][:MAX_KEYWORDS],
    )
