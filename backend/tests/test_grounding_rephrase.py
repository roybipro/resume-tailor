import pytest

from app.grounding.rephrase import (
    SCOPE_WORDS,
    SYNONYM_GROUPS,
    rephrase_problems,
    summary_problems,
)
from app.grounding.skills_vocab import SkillVocab
from app.schemas.profile import MasterProfile
from app.tailor.fake_handler import VERB_SYNONYMS, light_rephrase

TESTS = "Raised backend test coverage from 52% to 85% with Jest and GitHub Actions CI"
API = (
    "Developed 12 REST endpoints in Node.js and Postgres for a shipment-tracking dashboard "
    "used by 300+ dispatchers"
)


@pytest.fixture
def vocab(sample_profile: MasterProfile) -> SkillVocab:
    return SkillVocab.from_profile(sample_profile)


@pytest.mark.parametrize(
    ("text", "scope"),
    [
        ("Led a team that raised backend test coverage from 52% to 85% with Jest and GitHub "
         "Actions CI", ["Led", "team"]),
        ("Managed and led raised backend test coverage from 52% to 85% with Jest and GitHub "
         "Actions CI", ["Managed", "led"]),
        ("Spearheaded cross-functional effort that raised backend test coverage from 52% to 85% "
         "with Jest and GitHub Actions CI", ["Spearheaded", "cross"]),
        ("As senior engineer, raised backend test coverage from 52% to 85% with Jest and GitHub "
         "Actions CI", ["senior"]),
    ],
)  # fmt: skip
def test_scope_inflation_rejected(vocab: SkillVocab, text: str, scope: list[str]) -> None:
    problems = rephrase_problems(text, TESTS, vocab)
    assert [p for p in problems if p.startswith("scope word")] == [
        f"scope word '{w}' is not in the source" for w in scope
    ]


def test_scope_word_allowed_when_source_has_it(vocab: SkillVocab) -> None:
    source = "Led a team of 4 to write a C++ chess engine"
    assert rephrase_problems("Led a team of 4 to build a C++ chess engine", source, vocab) == []


@pytest.mark.parametrize(
    "text",
    [
        "Improved backend test coverage from 52% to 85% with Jest and GitHub Actions CI",
        "Increased backend test coverage from 52% to 85% using Jest and GitHub Actions CI",
        # clause reorder
        "With Jest and GitHub Actions CI, raised backend test coverage from 52% to 85%",
        # dropping a trailing clause
        "Raised backend test coverage from 52% to 85%",
    ],
)
def test_legit_rephrases_pass(vocab: SkillVocab, text: str) -> None:
    assert rephrase_problems(text, TESTS, vocab) == []


def test_skill_alias_of_same_canonical_skill_passes(vocab: SkillVocab) -> None:
    text = API.replace("Postgres", "PostgreSQL").replace("Developed", "Built")
    assert rephrase_problems(text, API, vocab) == []
    # A different skill is not an alias.
    problems = rephrase_problems(API.replace("Postgres", "MySQL"), API, vocab)
    assert problems == ["skill 'MySQL' is not in the source"]


@pytest.mark.parametrize(
    ("text", "word"),
    [
        (TESTS + " for a production platform", "production"),
        (TESTS + " at Google", "Google"),
        ("Never raised backend test coverage from 52% to 85% with Jest and GitHub Actions CI",
         "Never"),
        ("Raised all backend test coverage from 52% to 85% with Jest and GitHub Actions CI",
         "all"),
    ],
)  # fmt: skip
def test_unjustified_new_words_rejected(vocab: SkillVocab, text: str, word: str) -> None:
    assert f"word '{word}' is not in the source" in rephrase_problems(text, TESTS, vocab)


def test_numbers_kept_or_dropped(vocab: SkillVocab) -> None:
    short = "Raised backend test coverage with Jest"
    assert rephrase_problems(short, TESTS, vocab, keep_numbers=False) == []
    assert "number '52%' from the source is missing" in rephrase_problems(short, TESTS, vocab)


def test_synonym_table_is_closed_and_has_no_scope_words() -> None:
    assert not any(group & SCOPE_WORDS for group in SYNONYM_GROUPS)
    for old, new in VERB_SYNONYMS.items():  # the fake model's swaps are allowlisted
        assert any({old.lower(), new.lower()} <= group for group in SYNONYM_GROUPS)


def test_fake_handler_rephrasings_pass(sample_profile: MasterProfile, vocab: SkillVocab) -> None:
    for bullet in sample_profile.bullet_index().values():
        assert rephrase_problems(light_rephrase(bullet.text), bullet.text, vocab) == []


def test_summary_is_extractive(sample_profile: MasterProfile, vocab: SkillVocab) -> None:
    profile_summary = sample_profile.summary
    assert profile_summary
    sources = [TESTS, profile_summary]
    assert summary_problems(profile_summary, sources, vocab) == []
    assert summary_problems("Raised backend test coverage with Jest.", sources, vocab) == []
    for invented in (
        "Engineer who led a team at Google building production systems.",
        "Senior architect who owned the entire platform and mentored many engineers.",
    ):
        [problem] = summary_problems(invented, sources, vocab)
        assert "is not taken from a cited source" in problem
    # Every sentence is checked, not just the first.
    mixed = profile_summary + " Led a team of 10 at Google."
    [problem] = summary_problems(mixed, sources, vocab)
    assert "Led a team of 10" in problem
