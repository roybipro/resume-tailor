"""Heuristic (no-LLM) resume parser: extracted lines -> ``MasterProfile`` plus warnings.

Strategy: find section headings (synonym table, or all-caps / "Heading 1" lines for unknown
sections, which are skipped), parse the top block for contact details, then parse each
section with simple line rules:

* an *entry heading* is a line holding a date range (``Jan 2023 - Present``, ``2021 - 2023``),
  or a DOCX ``Heading 2+`` paragraph; the text around the dates is split on ``|``, bullets,
  spaced dashes or the first comma into company / title / location (experience), name / role /
  URL / technologies (projects) or institution / degree / field / GPA (education);
* a *bullet* starts with a list marker or is a DOCX list paragraph; following unmarked lines are
  wrapped into it;
* skills are ``Category: a, b, c`` lines; publications are one entry per line.

The parser never raises on odd content: missing or unreadable parts become empty lists plus a
warning, and anything uncertain gets ``needs_review`` and a lower ``confidence``.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from pydantic import ValidationError

from app.grounding.facts import extract_metrics, extract_skills
from app.grounding.ids import assign_missing_ids
from app.grounding.skills_vocab import SkillVocab
from app.parsing.extract import ExtractedDoc
from app.schemas.profile import (
    MAX_BULLETS_PER_ENTRY,
    MAX_ENTRIES_PER_SECTION,
    Basics,
    Bullet,
    EducationEntry,
    ExperienceEntry,
    Link,
    MasterProfile,
    ProjectEntry,
    PublicationEntry,
    SkillGroup,
)

# --------------------------------------------------------------------------- patterns

_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
_SEASON = r"(?:Spring|Summer|Fall|Autumn|Winter)"
_DATE = (
    rf"(?:(?<![A-Za-z\d])(?:(?:{_MONTH}|{_SEASON})\s*)?(?:19|20)\d{{2}}(?!\d)"
    r"|(?<!\d)\d{1,2}/(?:19|20)\d{2}(?!\d))"
)
_PRESENT = r"(?:Present|Current|Now|Ongoing|Today)"
_RANGE_RE = re.compile(
    rf"(?P<start>{_DATE})\s*(?:[-–—]+|\bto\b|\buntil\b|\bthrough\b)\s*(?P<end>{_DATE}|{_PRESENT}\b)",
    re.IGNORECASE,
)
_SINGLE_DATE_RE = re.compile(
    rf"\(?\s*(?:(?:expected|anticipated|exp\.?)\s+)?(?P<d>(?:{_MONTH}|{_SEASON})\s*(?:19|20)\d{{2}})\s*\)?\s*$",
    re.IGNORECASE,
)

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_URL_RE = re.compile(
    r"(?:https?://|www\.)[^\s|,;<>()]+"
    r"|\b(?:[a-z0-9-]+\.)+(?:com|org|io|dev|net|edu|ai|me|co|app|xyz|tech)\b(?:/[^\s|,;<>()]*)?",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(r"(?<![\w@./-])\+?\(?\d[\d\s().-]{5,}\d(?![\w@])")
_HEADER_SEP_RE = re.compile(r"\s*[|•·]\s*")

_STATES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV"
    "|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|ON|BC|QC|AB"
)
_COUNTRIES = (
    "USA|US|UK|Canada|Germany|France|India|Australia|Singapore|Ireland|Netherlands|Japan|China"
    "|Brazil|Mexico|Spain|Italy|Sweden|Switzerland|Israel|UAE|Poland|Portugal|Norway|Denmark"
)
_PLACE = r"[A-Z][A-Za-z.'’ -]*"
_LOCATION_RE = re.compile(rf"^{_PLACE}(?:,\s*{_PLACE})?,\s*(?:{_STATES}|{_COUNTRIES})$")
_TRAILING_LOCATION_RE = re.compile(rf",\s*({_PLACE},\s*(?:{_STATES}|{_COUNTRIES}))$")
_REMOTE_RE = re.compile(r"^(?:remote|hybrid|on-?site)(?:\s*[,(].*)?$", re.IGNORECASE)

_TITLE_RE = re.compile(
    r"\b(?:engineer\w*|developer|intern\w*|analyst|scientist|manager|lead|assistant|consultant"
    r"|researcher|designer|architect|director|specialist|associate|administrator|coordinator"
    r"|officer|fellow|instructor|tutor|technician|programmer|head|founder|president|teaching"
    r"|co-?op|apprentice|trainee|student|volunteer|mentor|owner|captain)\b",
    re.IGNORECASE,
)
_INSTITUTION_RE = re.compile(
    r"\b(?:university|college|institute|school|academy|polytechnic|universit[àé]t)\b", re.IGNORECASE
)
_DEGREE_RE = re.compile(
    r"^(?P<deg>(?:B|M)\.?\s?(?:Sc?|A|Eng|Tech|Ed|BA)\.?(?![A-Za-z])|MBA|M\.B\.A\.|Ph\.?\s?D\.?"
    r"|D\.?Phil\.?|Bachelor(?:'s|’s)?(?:\s+of\s+[A-Za-z]+)?"
    r"|Master(?:'s|’s)?(?:\s+of\s+[A-Za-z]+)?|Associate(?:'s|’s)?(?:\s+of\s+[A-Za-z]+)?"
    r"|Doctor(?:ate)?\s+of\s+[A-Za-z]+|Diploma|Certificate)"
    r"(?:\s*,|\s+(?:in|of)\b|\s+|\s*-\s*|$)\s*(?P<field>.*)$",
    re.IGNORECASE,
)
_GPA_RE = re.compile(r"\bGPA\s*[:\-]?\s*(\d(?:\.\d+)?(?:\s*/\s*\d(?:\.\d+)?)?)", re.IGNORECASE)
_TECH_LINE_RE = re.compile(
    r"^(?:technologies(?:\s+used)?|tech(?:nical)?\s+stack|tech|stack|built\s+with|tools)\s*[:\-–—]\s*(.+)$",
    re.IGNORECASE,
)
_LABEL_RE = re.compile(
    r"^(?:relevant\s+)?(?:coursework|courses|honors|awards|activities|thesis|advisor)\s*:", re.I
)
_BULLET_RE = re.compile(r"^(?:[•▪◦●■□‣⁃∙○◆►▸➢✓]\s*|[-–—*·]\s+)(?P<text>\S.*)$")
_LONE_MARKER_RE = re.compile(r"^[•▪◦●■□‣⁃∙○◆►▸➢✓*·\-–—]$")
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_QUOTED_RE = re.compile(r"[“\"](?P<t>[^”\"]{8,}?)[”\"]")
_PUB_SPLIT_RE = re.compile(r"(?<!\b[A-Z])\.\s+(?=\S)")
_AUTHOR_SPLIT_RE = re.compile(r",\s*(?:and\s+)?|\s+and\s+|\s*&\s*|\s*;\s*")
_PART_SEP_RE = re.compile(r"\s*[|•·]\s*|\s+[–—-]\s+|\s+@\s+")
_UPPER_HEADING_RE = re.compile(r"^[A-Z][A-Z &/,-]{4,38}$")

_SECTIONS: dict[str, tuple[str, bool]] = {
    # normalised heading -> (section kind, guessed). "guessed" = a looser synonym.
    "experience": ("experience", False),
    "work experience": ("experience", False),
    "professional experience": ("experience", False),
    "employment": ("experience", False),
    "employment history": ("experience", False),
    "work history": ("experience", False),
    "relevant experience": ("experience", False),
    "research experience": ("experience", True),
    "internships": ("experience", True),
    "projects": ("projects", False),
    "personal projects": ("projects", False),
    "selected projects": ("projects", False),
    "academic projects": ("projects", False),
    "side projects": ("projects", False),
    "technical projects": ("projects", False),
    "skills": ("skills", False),
    "technical skills": ("skills", False),
    "skills & tools": ("skills", False),
    "technical skills & tools": ("skills", False),
    "core competencies": ("skills", True),
    "technologies": ("skills", True),
    "education": ("education", False),
    "education & training": ("education", False),
    "academic background": ("education", True),
    "publications": ("publications", False),
    "selected publications": ("publications", False),
    "research publications": ("publications", False),
    "papers": ("publications", True),
    "summary": ("summary", False),
    "professional summary": ("summary", False),
    "profile": ("summary", True),
    "professional profile": ("summary", True),
    "about": ("summary", True),
    "about me": ("summary", True),
    "objective": ("summary", True),
    "career objective": ("summary", True),
}

_REQUIRED = (
    ("summary", "summary"),
    ("experience", "experience"),
    ("projects", "projects"),
    ("skills", "skills"),
    ("education", "education"),
    ("publications", "publications"),
)

_LINK_LABELS = (
    ("github.com", "GitHub"),
    ("linkedin.com", "LinkedIn"),
    ("gitlab.com", "GitLab"),
    ("scholar.google", "Google Scholar"),
    ("twitter.com", "Twitter"),
    ("kaggle.com", "Kaggle"),
    ("medium.com", "Medium"),
)

_HEADING_MAX_CHARS = 120
_LOW_CONFIDENCE = 0.75


# --------------------------------------------------------------------------- data types


@dataclass(frozen=True)
class ParseResult:
    profile: MasterProfile
    warnings: list[str]


@dataclass(frozen=True)
class _Line:
    text: str
    bullet: bool = False
    style: str | None = None


@dataclass
class _Section:
    kind: str
    guessed: bool
    title: str
    lines: list[_Line] = field(default_factory=list)


@dataclass
class _DraftBullet:
    text: str
    prose: bool = False


BulletEntryModel = ExperienceEntry | ProjectEntry | EducationEntry


@dataclass
class _Draft:
    entry: BulletEntryModel
    confident: bool = True
    bullets: list[_DraftBullet] = field(default_factory=list)


# --------------------------------------------------------------------------- helpers


def _clip(text: str | None, limit: int = 200) -> str:
    return (text or "").strip()[:limit]


def _norm_heading(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z&\s]", " ", text).replace("&", " & ")
    return " ".join(cleaned.lower().split())


def _join(previous: str, nxt: str) -> str:
    """Join a wrapped line to its predecessor, repairing end-of-line hyphenation."""
    if (
        previous.endswith("-")
        and len(previous) > 1
        and previous[-2].isalpha()
        and nxt[:1].islower()
    ):
        return previous + nxt
    return f"{previous} {nxt}"


def _split_list(text: str) -> list[str]:
    """Split on commas/semicolons/bullets outside parentheses."""
    items: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in text:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        if depth == 0 and ch in ",;•|·":
            items.append("".join(current))
            current = []
        else:
            current.append(ch)
    items.append("".join(current))
    return [i.strip(" .\t") for i in items if i.strip(" .\t")]


def _strip_edges(text: str) -> str:
    return text.strip(" \t()[]|,;:•·–—-")


def _split_dates(text: str) -> tuple[str, str | None, str | None]:
    """Return ``(text without dates, start, end)``; dates are ``None`` when absent."""
    match = _RANGE_RE.search(text)
    if match:
        end = " ".join(match["end"].split())
        if re.fullmatch(_PRESENT, end, re.IGNORECASE):
            end = end.capitalize()
        rest = f"{text[: match.start()]} {text[match.end() :]}"
        return _strip_edges(rest), " ".join(match["start"].split()), end
    single = _SINGLE_DATE_RE.search(text)
    if single:
        return _strip_edges(text[: single.start()]), None, " ".join(single["d"].split())
    return text, None, None


def _is_location(text: str) -> bool:
    text = text.strip("() ")
    return bool(_LOCATION_RE.match(text) or _REMOTE_RE.match(text))


def _is_url(text: str) -> bool:
    return _URL_RE.fullmatch(text.strip()) is not None


def _normalize_link(raw: str) -> str:
    raw = raw.rstrip(".,;:)")
    return raw if re.match(r"https?://", raw, re.IGNORECASE) else f"https://{raw}"


def _link_label(url: str, seen: set[str]) -> str:
    host = (urlparse(url).hostname or "").removeprefix("www.")
    label = next((name for needle, name in _LINK_LABELS if needle in host), "Portfolio")
    if label in seen:
        label = host or label
    seen.add(label)
    return label


# --------------------------------------------------------------------------- line preparation


def _prepare(doc: ExtractedDoc) -> list[_Line]:
    """Detect bullet markers (also lone markers on their own line) and strip them."""
    out: list[_Line] = []
    pending_marker = False
    for raw in doc.lines:
        text = raw.text.strip()
        if not text:
            continue
        if _LONE_MARKER_RE.match(text):
            pending_marker = True
            continue
        bullet = raw.is_list or pending_marker
        pending_marker = False
        match = _BULLET_RE.match(text)
        if match:
            bullet, text = True, match["text"].strip()
        out.append(_Line(text, bullet, raw.style))
    return out


def _section_for(line: _Line, index: int) -> tuple[str, bool, str] | None:
    """``(kind, guessed, title)`` if ``line`` is a section heading, else ``None``."""
    if line.bullet or len(line.text) > 45:
        return None
    key = _norm_heading(line.text)
    if key in _SECTIONS:
        kind, guessed = _SECTIONS[key]
        return kind, guessed, line.text
    if index == 0:
        return None
    is_style = line.style in ("Heading 1", "Title")
    is_caps = bool(_UPPER_HEADING_RE.match(line.text.rstrip(":")))
    if is_style or is_caps:
        return "other", False, line.text
    return None


def _split_sections(lines: list[_Line]) -> tuple[list[_Line], list[_Section]]:
    header: list[_Line] = []
    sections: list[_Section] = []
    for i, line in enumerate(lines):
        found = _section_for(line, i)
        if found:
            sections.append(_Section(found[0], found[1], found[2]))
        elif sections:
            sections[-1].lines.append(line)
        else:
            header.append(line)
    return header, sections


# --------------------------------------------------------------------------- basics


def _parse_basics(header: list[_Line], warnings: list[str]) -> Basics:
    if not header:
        warnings.append("No contact header found at the top of the resume.")
        return Basics()
    first = header[0].text
    name = ""
    if "@" not in first and not _PHONE_RE.search(first):
        name = _clip(_HEADER_SEP_RE.split(first)[0])
    else:
        warnings.append("Could not identify the name in the first line.")
    body = " | ".join(line.text for line in header)
    email_match = _EMAIL_RE.search(body)
    email = email_match.group(0) if email_match else None
    remainder = _EMAIL_RE.sub(" ", body)

    links: list[Link] = []
    seen_labels: set[str] = set()
    seen_urls: set[str] = set()
    for match in _URL_RE.finditer(remainder):
        url = _normalize_link(match.group(0))
        if url.lower() in seen_urls:
            continue
        seen_urls.add(url.lower())
        try:
            links.append(Link(label=_link_label(url, seen_labels), url=url))
        except ValueError:
            continue
    remainder = _URL_RE.sub(" ", remainder)

    phone = None
    for match in _PHONE_RE.finditer(remainder):
        digits = re.sub(r"\D", "", match.group(0))
        if 7 <= len(digits) <= 15 and not re.fullmatch(
            r"(?:19|20)\d{2}\s*-\s*(?:19|20)\d{2}", match.group(0)
        ):
            phone = " ".join(match.group(0).split())
            break
    remainder = _PHONE_RE.sub(" ", remainder)

    location = None
    for token in _HEADER_SEP_RE.split(remainder):
        token = token.strip(" ,;-–—")
        if token and token != name and _is_location(token):
            location = token.strip("() ")
            break
    if email is None:
        warnings.append("No email address found.")
    try:
        return Basics(name=name, email=email, phone=phone, location=location, links=links[:20])
    except ValidationError:
        warnings.append("Contact details looked malformed and were skipped.")
        return Basics(name=name)


# --------------------------------------------------------------------------- entry headings


def _has_title_word(text: str) -> bool:
    return _TITLE_RE.search(text) is not None


def _split_parts(text: str) -> tuple[list[str], str | None]:
    """Split heading text into parts; pull a location out of the parts."""
    location: str | None = None
    parts = [p.strip() for p in _PART_SEP_RE.split(text) if p and p.strip()]
    if len(parts) == 1:
        trailing = _TRAILING_LOCATION_RE.search(parts[0])
        if trailing:
            location = trailing.group(1)
            parts = [parts[0][: trailing.start()].strip()]
        if len(parts) == 1 and "," in parts[0] and not _is_location(parts[0]):
            first, second = parts[0].split(",", 1)
            parts = [first.strip(), second.strip()]
    if location is None:
        for part in reversed(parts):
            if len(parts) > 1 and _is_location(part):
                location = part.strip("() ")
                parts.remove(part)
                break
    if location is None and len(parts) == 1 and _is_location(parts[0]):
        location, parts = parts[0].strip("() "), []
    return [p for p in parts if p], location


def _parse_experience_heading(text: str, vocab: SkillVocab) -> tuple[dict[str, Any], bool]:
    rest, start, end = _split_dates(text)
    parts, location = _split_parts(rest)
    company = title = ""
    confident = True
    if len(parts) >= 2:
        a, b = parts[0], parts[1]
        a_title, b_title = _has_title_word(a), _has_title_word(b)
        if b_title and not a_title:
            title, company = b, a
        elif a_title:
            title, company = a, b
        else:
            company, title, confident = a, b, False
        confident = confident and len(parts) == 2
    elif parts:
        if _has_title_word(parts[0]):
            title = parts[0]
        else:
            company = parts[0]
        confident = False
    fields = {
        "company": _clip(company),
        "title": _clip(title),
        "location": location,
        "start": start,
        "end": end,
    }
    return fields, confident


def _parse_project_heading(text: str, vocab: SkillVocab) -> tuple[dict[str, Any], bool]:
    rest, start, end = _split_dates(text)
    parts = [p.strip() for p in _PART_SEP_RE.split(rest) if p.strip()]
    name = parts[0] if parts else ""
    role: str | None = None
    url: str | None = None
    technologies: list[str] = []
    for part in parts[1:]:
        items = _split_list(part)
        known = [i for i in items if i in vocab]
        if _is_url(part) and url is None:
            url = _normalize_link(part)
        elif items and (
            len(known) == len(items) or (len(items) >= 2 and len(known) * 2 >= len(items))
        ):
            technologies.extend(items)
        elif role is None:
            role = _clip(part)
    fields = {
        "name": _clip(name),
        "role": role,
        "url": url,
        "technologies": technologies,
        "start": start,
        "end": end,
    }
    return fields, bool(name)


def _split_degree(text: str) -> tuple[str | None, str | None]:
    match = _DEGREE_RE.match(text.strip())
    if not match:
        return None, None
    return _clip(match["deg"]), _clip(match["field"].strip(" ,-")) or None


def _parse_education_heading(text: str, vocab: SkillVocab) -> tuple[dict[str, Any], bool]:
    rest, start, end = _split_dates(text)
    gpa = None
    gpa_match = _GPA_RE.search(rest)
    if gpa_match:
        gpa = "".join(gpa_match.group(1).split())
        rest = _strip_edges(f"{rest[: gpa_match.start()]} {rest[gpa_match.end() :]}")
    parts, _location = _split_parts(rest)
    institution = ""
    degree: str | None = None
    field_name: str | None = None
    leftovers: list[str] = []
    for part in parts:
        if not institution and _INSTITUTION_RE.search(part) and not _DEGREE_RE.match(part):
            institution = part
        elif degree is None and _DEGREE_RE.match(part):
            degree, field_name = _split_degree(part)
        else:
            leftovers.append(part)
    if not institution and leftovers:
        institution = leftovers.pop(0)
    if field_name is None and leftovers:
        field_name = _clip(leftovers[0])
    fields = {
        "institution": _clip(institution),
        "degree": degree,
        "field": field_name,
        "gpa": gpa,
        "start": start,
        "end": end,
    }
    return fields, bool(institution)


_HEADING_PARSERS: dict[str, Callable[[str, SkillVocab], tuple[dict[str, Any], bool]]] = {
    "experience": _parse_experience_heading,
    "projects": _parse_project_heading,
    "education": _parse_education_heading,
}


def _make_entry(kind: str, fields: dict[str, Any]) -> BulletEntryModel:
    if kind == "experience":
        return ExperienceEntry(**fields)
    if kind == "projects":
        return ProjectEntry(**fields)
    return EducationEntry(**fields)


def _merge(entry: BulletEntryModel, fields: dict[str, Any]) -> bool:
    """Fill blank fields of ``entry`` from ``fields``; return whether anything changed."""
    changed = False
    for key, value in fields.items():
        if value in (None, "", []) or not hasattr(entry, key):
            continue
        if getattr(entry, key) in (None, "", []):
            setattr(entry, key, value)
            changed = True
    return changed


# --------------------------------------------------------------------------- sections


def _looks_like_heading(line: _Line, draft: _Draft | None) -> bool:
    if line.style and line.style.startswith("Heading") and line.style != "Heading 1":
        return True
    rest, start, end = _split_dates(line.text)
    if start is None and end is None:
        return False
    if _RANGE_RE.search(line.text) is None:
        # single trailing date: only when it cannot be the tail of a wrapped bullet
        has_open_bullet = draft is not None and bool(draft.bullets)
        return not has_open_bullet and not line.text[:1].islower()
    return len(rest) <= _HEADING_MAX_CHARS and not line.text[:1].islower()


def _parse_bullet_section(
    kind: str, lines: list[_Line], vocab: SkillVocab, warnings: list[str]
) -> list[_Draft]:
    drafts: list[_Draft] = []
    current: _Draft | None = None
    parse_heading = _HEADING_PARSERS[kind]
    warned_orphan = False

    def new_draft(fields: dict[str, Any], confident: bool) -> _Draft:
        draft = _Draft(_make_entry(kind, fields), confident)
        drafts.append(draft)
        return draft

    for index, line in enumerate(lines):
        text = line.text
        if line.bullet:
            if current is None:
                if not warned_orphan:
                    warnings.append(
                        f"Bullets at the start of {kind} had no entry heading above them."
                    )
                    warned_orphan = True
                current = new_draft({}, False)
            current.bullets.append(_DraftBullet(text))
            continue

        tech = _TECH_LINE_RE.match(text) if kind == "projects" else None
        if tech and current is not None and isinstance(current.entry, ProjectEntry):
            current.entry.technologies = _split_list(tech.group(1))[:50]
            continue
        gpa = _GPA_RE.match(text) if kind == "education" else None
        if gpa and current is not None and isinstance(current.entry, EducationEntry):
            current.entry.gpa = "".join(gpa.group(1).split())
            continue

        following = lines[index + 1] if index + 1 < len(lines) else None
        starts_two_line_heading = (
            following is not None
            and not following.bullet
            and _RANGE_RE.search(following.text) is not None
            and len(text) <= 60
            and text[:1].isupper()
            and not text.endswith((".", ","))
            and _RANGE_RE.search(text) is None
        )
        if current is not None and current.bullets and not _LABEL_RE.match(text):
            if not (_looks_like_heading(line, current) or starts_two_line_heading):
                last = current.bullets[-1]
                last.text = _join(last.text, text)
                continue
        elif current is not None and not current.bullets and not _looks_like_heading(line, current):
            if len(text) <= 80 and not text.endswith("."):
                fields, _ = parse_heading(text, vocab)
                if _merge(current.entry, fields):
                    continue
            current.bullets.append(_DraftBullet(text, prose=True))
            continue
        elif current is not None and current.bullets and _LABEL_RE.match(text):
            current.bullets.append(_DraftBullet(text, prose=True))
            continue

        # entry heading (dated line, DOCX heading style, or first line of the section)
        fields, confident = parse_heading(text, vocab)
        dated = fields["start"] is not None or fields["end"] is not None
        has_identity = any(fields.get(k) for k in ("company", "title", "name", "institution"))
        if (
            current is not None
            and not current.bullets
            and dated
            and getattr(current.entry, "start", None) is None
            and getattr(current.entry, "end", None) is None
        ):
            _merge(current.entry, fields)  # two-line heading: identity first, dates second
            current.confident = current.confident and confident
            continue
        if current is not None and not current.bullets and not has_identity and dated:
            _merge(current.entry, fields)
            continue
        current = new_draft(fields, confident and (dated or kind == "education"))
    return drafts[:MAX_ENTRIES_PER_SECTION]


def _parse_skills(lines: list[_Line]) -> list[SkillGroup]:
    raw: list[tuple[str, str]] = []
    pending_general = False
    for line in lines:
        match = re.match(r"^(?P<cat>[^:/]{1,60}?)\s*:\s*(?P<items>\S.*)$", line.text)
        if match and "http" not in match["cat"].lower():
            raw.append((match["cat"].strip(), match["items"]))
        elif raw and (not raw[-1][1].endswith(".") or line.text[:1].islower()):
            raw[-1] = (raw[-1][0], _join(raw[-1][1], line.text))
        else:
            raw.append(("Skills", line.text))
            pending_general = True
    groups: list[SkillGroup] = []
    for category, items_text in raw:
        items = [i[:80] for i in _split_list(items_text)][:200]
        if items:
            groups.append(
                SkillGroup(
                    category=_clip(category),
                    items=items,
                    needs_review=category == "Skills" and pending_general,
                )
            )
    return groups[:50]


def _parse_publications(lines: list[_Line]) -> list[PublicationEntry]:
    texts: list[str] = []
    for line in lines:
        starts_new = (
            line.bullet
            or not texts
            or texts[-1].rstrip().endswith((".", ")"))
            and not line.text[:1].islower()
        )
        if starts_new:
            texts.append(line.text)
        else:
            texts[-1] = _join(texts[-1], line.text)
    entries = [_publication(text) for text in texts]
    return [e for e in entries if e.title][:MAX_ENTRIES_PER_SECTION]


def _publication(text: str) -> PublicationEntry:
    url = None
    url_match = re.search(r"https?://[^\s,;)]+", text)
    if url_match:
        url = url_match.group(0).rstrip(".")
        text = _strip_edges(text.replace(url_match.group(0), " "))
    years = _YEAR_RE.findall(text)
    year = years[-1] if years else None
    title, authors_text, venue = text, "", ""
    review = True
    quoted = _QUOTED_RE.search(text)
    if quoted:
        title = quoted["t"].rstrip(".,")
        authors_text = text[: quoted.start()]
        venue = text[quoted.end() :]
        review = False
    else:
        parts = [p.strip() for p in _PUB_SPLIT_RE.split(text) if p.strip()]
        if len(parts) >= 3 and len(parts[1].split()) <= 30:
            title, authors_text, venue = parts[0], parts[1], ". ".join(parts[2:])
            review = False
    venue = re.sub(rf",?\s*\(?{re.escape(year)}\)?", "", venue) if year else venue
    authors = [a.strip(" .") for a in _AUTHOR_SPLIT_RE.split(authors_text) if a.strip(" .")]
    try:
        return PublicationEntry(
            title=_clip(title.rstrip(". ")),
            authors=[_clip(a) for a in authors[:100] if a],
            venue=_clip(_strip_edges(venue.strip(" .,")), 200) or None,
            year=year,
            url=url,
            needs_review=review or not authors,
        )
    except ValidationError:
        return PublicationEntry(title=_clip(title), needs_review=True)


# --------------------------------------------------------------------------- finalising


def _bullet_confidence(text: str, draft: _Draft, guessed: bool, prose: bool) -> float:
    entry = draft.entry
    score = 1.0
    if not getattr(entry, "start", None):
        score -= 0.15
    if not (
        getattr(entry, "company", "")
        and getattr(entry, "title", "")
        or getattr(entry, "name", "")
        or getattr(entry, "institution", "")
    ):
        score -= 0.15
    if not draft.confident:
        score -= 0.1
    if len(text) < 20 or len(text.split()) < 4 or len(text) > 350:
        score -= 0.2
    if guessed:
        score -= 0.1
    if prose:
        score -= 0.1
    return max(0.1, round(score, 2))


def _finalize(drafts: list[_Draft], guessed: bool, vocab: SkillVocab, warnings: list[str]) -> None:
    truncated = False
    for draft in drafts:
        if len(draft.bullets) > MAX_BULLETS_PER_ENTRY:
            draft.bullets = draft.bullets[:MAX_BULLETS_PER_ENTRY]
            truncated = True
        bullets: list[Bullet] = []
        for raw in draft.bullets:
            text = raw.text.strip()[:1000]
            confidence = _bullet_confidence(text, draft, guessed, raw.prose)
            bullets.append(
                Bullet(
                    text=text,
                    skills=extract_skills(text, vocab),
                    metrics=extract_metrics(text, vocab),
                    confidence=confidence,
                    needs_review=confidence < _LOW_CONFIDENCE,
                )
            )
        draft.entry.bullets = bullets
        entry = draft.entry
        missing_identity = not (
            getattr(entry, "company", None)
            or getattr(entry, "name", None)
            or getattr(entry, "institution", None)
        )
        entry.needs_review = (
            not draft.confident
            or missing_identity
            or (not isinstance(entry, ProjectEntry) and not entry.start)
            or guessed
        )
    if truncated:
        warnings.append(f"Entries with more than {MAX_BULLETS_PER_ENTRY} bullets were truncated.")


def _parse_summary(lines: list[_Line]) -> str | None:
    text = ""
    for line in lines:
        text = _join(text, line.text) if text else line.text
    return text[:5000].strip() or None


def parse_resume(doc: ExtractedDoc) -> ParseResult:
    """Parse extracted lines into a ``MasterProfile`` with stable IDs and warnings."""
    warnings: list[str] = list(doc.warnings)
    header, sections = _split_sections(_prepare(doc))
    basics = _parse_basics(header, warnings)

    by_kind: dict[str, list[_Section]] = {}
    for section in sections:
        if section.kind == "other":
            warnings.append(f"Ignored unrecognised section '{section.title}'.")
        else:
            by_kind.setdefault(section.kind, []).append(section)
    if not sections:
        warnings.append("No section headings were recognised; enter your details manually.")
    else:
        for kind, label in _REQUIRED:
            if kind not in by_kind:
                warnings.append(f"No {label} section found.")
    guessed = {kind: all(s.guessed for s in group) for kind, group in by_kind.items()}

    def lines_of(kind: str) -> list[_Line]:
        return [line for s in by_kind.get(kind, []) for line in s.lines]

    skills = _parse_skills(lines_of("skills"))
    base_vocab = SkillVocab.from_profile(MasterProfile(skills=skills))
    kinds: dict[str, list[_Draft]] = {
        kind: _parse_bullet_section(kind, lines_of(kind), base_vocab, warnings)
        for kind in ("experience", "projects", "education")
    }
    projects_only = MasterProfile(
        skills=skills,
        projects=[d.entry for d in kinds["projects"] if isinstance(d.entry, ProjectEntry)],
    )
    vocab = SkillVocab.from_profile(projects_only)
    for kind, drafts in kinds.items():
        _finalize(drafts, guessed.get(kind, False), vocab, warnings)

    try:
        profile = assign_missing_ids(
            MasterProfile(
                basics=basics,
                summary=_parse_summary(lines_of("summary")),
                experience=[
                    d.entry for d in kinds["experience"] if isinstance(d.entry, ExperienceEntry)
                ],
                projects=[d.entry for d in kinds["projects"] if isinstance(d.entry, ProjectEntry)],
                skills=skills,
                education=[
                    d.entry for d in kinds["education"] if isinstance(d.entry, EducationEntry)
                ],
                publications=_parse_publications(lines_of("publications")),
            )
        )
    except ValidationError:
        warnings.append(
            "The resume could not be turned into a profile; enter your details manually."
        )
        return ParseResult(MasterProfile(basics=basics), warnings)

    low = sum(1 for _, _, b in profile.iter_bullets() if b.needs_review)
    if low:
        warnings.append(f"{low} bullet(s) have low parsing confidence and need review.")
    return ParseResult(profile, warnings)
