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


# --- Agency / scope inflation by deletion ------------------------------------------------


@pytest.mark.parametrize(
    ("source", "text", "word"),
    [
        # dropping the hedge turns someone else's (or shared) work into the bullet's own claim
        ("Assisted the team that led the Kubernetes migration", "Led the Kubernetes migration",
         "Led"),
        ("Helped design the billing API", "Designed the billing API", "Designed"),
        ("Supported senior engineers who architected the data platform",
         "Architected the data platform", "Architected"),
        ("Co-led the Kubernetes migration", "Led the Kubernetes migration", "Led"),
        ("Participated in the redesign of the checkout flow", "Redesigned the checkout flow",
         "Redesigned"),
        ("Worked with the SRE team to migrate billing to Postgres",
         "Migrated billing to Postgres", "Migrated"),
        ("Collaborated with designers to launch the mobile app", "Launched the mobile app",
         "Launched"),
        # a verb said of other people (relative clause), with no hedge word at all
        ("Joined the team that led the Kubernetes migration", "Led the Kubernetes migration",
         "Led"),
        ("Reported to the manager who owned the product roadmap", "Owned the product roadmap",
         "Owned"),
        ("Member of the group that shipped the mobile app", "Shipped the mobile app", "Shipped"),
        # a later clause is checked too; a relative clause continues past "and"
        ("Wrote the runbook, and supported engineers who architected the data platform",
         "Wrote the runbook and architected the data platform", "architected"),
        ("Assisted the team that designed and launched the mobile app",
         "Launched the mobile app", "Launched"),
        # several hedged verbs: each one is reported
        ("Helped design and build the billing API", "Designed and built the billing API",
         "Designed"),
    ],
)  # fmt: skip
def test_agency_inflation_by_deletion_rejected(
    vocab: SkillVocab, source: str, text: str, word: str
) -> None:
    problems = rephrase_problems(text, source, vocab)
    assert any(p.startswith(f"'{word}' overstates ownership") for p in problems), problems


@pytest.mark.parametrize(
    ("source", "text"),
    [
        # the hedge is kept, or swapped within its closed synonym group
        ("Helped design the billing API", "Helped design the billing API"),
        ("Helped design the billing API", "Supported design of the billing API"),
        ("Assisted the team that led the Kubernetes migration",
         "Assisted the team that led the Kubernetes migration"),
        ("Co-led the Kubernetes migration", "Co-led the Kubernetes migration"),
        ("Helped design the billing API and docs", "Helped design the API and docs"),
        # the hedge governs only its own clause: the author's other claims stay their own
        ("Helped design the billing API and documented its endpoints",
         "Documented the billing API endpoints"),
        ("As part of the Kubernetes migration, rewrote the deploy scripts",
         "Rewrote the deploy scripts"),
        ("Rewrote the deploy scripts as part of the Kubernetes migration",
         "Rewrote the deploy scripts"),
        ("Built a tool that helped support agents resolve tickets",
         "Built a tool for support agents"),
        # a hedge word inside a hyphenated compound noun is not a hedge
        ("Wrote customer-support macros and docs", "Wrote docs and macros for customer support"),
        # a relative clause about a thing (not people) is the author's own result
        ("Built a dashboard that reduced triage time 40%",
         "Reduced triage time 40% with a dashboard"),
        # the author's own verb is kept, objects that came from a relative clause are fine
        ("Mentored 3 interns who built the onboarding tool",
         "Mentored 3 interns on the onboarding tool"),
        # the source's own leading verb, with reordering
        ("Led a team of 4 to write a C++ chess engine",
         "Led a team of 4 to build a C++ chess engine"),
    ],
)  # fmt: skip
def test_agency_preserving_rephrases_pass(vocab: SkillVocab, source: str, text: str) -> None:
    assert rephrase_problems(text, source, vocab) == []


def test_achieved_for_contributed_is_a_new_word(vocab: SkillVocab) -> None:
    problems = rephrase_problems(
        "Achieved a 30% latency reduction", "Contributed to a 30% latency reduction", vocab
    )
    assert "word 'Achieved' is not in the source" in problems


def test_agency_inflation_in_summary_rejected(vocab: SkillVocab) -> None:
    sources = ["Helped design the billing API.", "Assisted the team that led the migration."]
    assert summary_problems("Helped design the billing API.", sources, vocab) == []
    [problem] = summary_problems("Led the migration.", sources, vocab)
    assert "overstates ownership" in problem


def test_dropped_negation_is_a_verifier_relation(vocab: SkillVocab) -> None:
    """Negation drops are owned by :mod:`app.verify.relations` (not duplicated here)."""
    from app.verify.verifier import Verifier

    verdict = Verifier().verify(
        "Responsible for on-call rotations", ["Not responsible for on-call rotations"], vocab=vocab
    )
    failed = {c.name: c.problems for c in verdict.checks if not c.passed}
    assert "negation 'not' from the source is dropped" in failed["relations"]


def test_verifier_rephrase_check_catches_relative_clause_ownership(vocab: SkillVocab) -> None:
    from app.verify.verifier import Verifier

    verdict = Verifier().verify(
        "Owned the product roadmap",
        ["Reported to the manager who owned the product roadmap"],
        vocab=vocab,
    )
    failed = {c.name: c.problems for c in verdict.checks if not c.passed}
    assert any("'Owned' overstates ownership" in p for p in failed["rephrase"])
