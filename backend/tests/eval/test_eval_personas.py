"""Persona master profiles (``eval/profiles/``) and the JD -> persona pairing in the corpus."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from app.eval import metrics as m
from app.schemas.profile import MasterProfile

PERSONAS = {"student", "switcher", "researcher"}
_JUNIOR_TITLE = re.compile(r"\b(intern|junior|new grad|graduate|entry[- ]level)\b", re.I)


def _manifest() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(m.CORPUS_PATH.read_text("utf-8"))
    return data


def _rule(category: str, title: str) -> str:
    """The pairing rule as written in ``personas.rule`` of ``eval/corpus.json``."""
    if category == "research":
        return "researcher"
    if _JUNIOR_TITLE.search(title):
        return "student"
    return "switcher"


def test_manifest_names_three_persona_profiles_and_a_rule() -> None:
    paths = m.persona_paths()
    assert set(paths) == PERSONAS
    for rel in paths.values():
        assert (m.REPO_DIR / rel).is_file(), rel
    rule = m.persona_rule()
    assert "research" in rule and "student" in rule and "switcher" in rule


def test_every_corpus_jd_is_paired_with_a_persona_by_the_written_rule() -> None:
    entries = m.load_corpus()
    assert len(entries) == 20
    for entry in entries:
        assert entry.persona in PERSONAS, entry.id
        title = entry.text.splitlines()[0]
        assert entry.persona == _rule(entry.category, title), entry.id
    assert {e.persona for e in entries} == PERSONAS


def test_load_corpus_rejects_an_entry_without_a_persona(tmp_path: Path) -> None:
    manifest = _manifest()
    manifest["jds"] = [dict(manifest["jds"][0])]
    del manifest["jds"][0]["persona"]
    path = tmp_path / "corpus.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="persona"):
        m.load_corpus(path)


@pytest.mark.parametrize("persona", sorted(PERSONAS))
def test_persona_profile_validates_with_unique_ids(persona: str) -> None:
    raw = json.loads((m.REPO_DIR / m.persona_paths()[persona]).read_text("utf-8"))
    profile = MasterProfile.model_validate(raw)
    bullet_ids = [b.id for _, _, b in profile.iter_bullets()]
    assert bullet_ids and all(bullet_ids)
    assert len(set(bullet_ids)) == len(bullet_ids)
    entry_ids = [
        e.id
        for kind in ("experience", "projects", "education", "publications", "skills")
        for e in getattr(profile, kind)
    ]
    assert all(entry_ids) and len(set(entry_ids)) == len(entry_ids)


# ---- not tailored to individual JDs -----------------------------------------------------------

PHRASE_WORDS = 5
"""No persona profile may share a run of this many words with any corpus JD."""
_STOP = frozenset(
    {"a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "by", "at", "from"}
    | {"as", "is", "are", "be", "we", "you", "our"}
)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9+#.]+", text.casefold().replace("-", " "))


def _strings(node: Any) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for k, v in node.items() if k != "id" for s in _strings(v)]
    if isinstance(node, list):
        return [s for v in node for s in _strings(v)]
    return []


def _phrases(text: str, n: int) -> set[tuple[str, ...]]:
    words = _words(text)
    grams = {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}
    return {g for g in grams if sum(w not in _STOP for w in g) >= 3}


@pytest.mark.parametrize("persona", sorted(PERSONAS))
def test_persona_profile_shares_no_long_phrase_with_any_jd(persona: str) -> None:
    raw = json.loads((m.REPO_DIR / m.persona_paths()[persona]).read_text("utf-8"))
    profile_phrases: set[tuple[str, ...]] = set()
    for text in _strings(raw):
        profile_phrases |= _phrases(text, PHRASE_WORDS)
    for entry in m.load_corpus():
        shared = _phrases(entry.text, PHRASE_WORDS) & profile_phrases
        assert not shared, (entry.id, [" ".join(g) for g in shared])
