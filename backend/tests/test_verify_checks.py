"""Verifier checks (FR-10): numbers, skills, closed-vocabulary rephrase, number relations /
negation, and entailment (stub NLI model, lexical fallback, real cross-encoder if present)."""

from collections.abc import Sequence

import pytest

from app.core.config import Settings
from app.verify.nli import (
    CrossEncoderNLI,
    LexicalEntailment,
    NLIScores,
    get_nli_model,
    nli_available,
)
from app.verify.relations import (
    negation_cues,
    negation_problems,
    number_relation_problems,
    number_uses,
)
from app.verify.verifier import CHECK_ORDER, Verdict, Verifier

COVERAGE = "Raised backend test coverage from 52% to 85% with Jest and GitHub Actions CI"
LATENCY = "Reduced p95 API latency by 40% and increased throughput 2x with Redis caching"


def verdict(candidate: str, *sources: str, **kwargs: object) -> Verdict:
    return Verifier().verify(candidate, list(sources), **kwargs)  # type: ignore[arg-type]


def failed(candidate: str, *sources: str, **kwargs: object) -> list[str]:
    return list(verdict(candidate, *sources, **kwargs).failed())


def test_verdict_shape_and_order() -> None:
    result = verdict(COVERAGE, COVERAGE)
    assert result.ok and result.method == "lexical" and result.mode == "rephrase"
    assert [c.name for c in result.checks] == list(CHECK_ORDER)
    assert all(c.passed and c.detail == "ok" and not c.problems for c in result.checks)
    assert result.entailment_score == 1.0
    assert result.problems == []


def test_mode_defaults_to_extractive_for_several_sources() -> None:
    assert verdict("Raised backend test coverage.", COVERAGE, LATENCY).mode == "extractive"


# --- (a) numbers ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("candidate", "source"),
    [
        ("Raised backend test coverage from 52% to 85%", COVERAGE),
        ("Mentored 3 interns on data pipelines", "Mentored three interns on data pipelines"),
        ("Mentored three interns on data pipelines", "Mentored 3 interns on data pipelines"),
        ("Cut query time to 200", "Cut query time to 200ms"),  # dropping a unit understates
    ],
)
def test_numbers_pass(candidate: str, source: str) -> None:
    assert "numbers" not in failed(candidate, source)


@pytest.mark.parametrize(
    ("candidate", "source", "token"),
    [
        ("Raised backend test coverage from 52% to 95%", COVERAGE, "95%"),
        (
            "Mentored four interns on data pipelines",
            "Mentored three interns on data pipelines",
            "4",
        ),
        ("Cut query time to 200 seconds", "Cut query time to 200ms", "200s"),  # unit change
        ("Cut query time to 200%", "Cut query time to 200ms", "200%"),
        ("Cut costs by $40k", "Cut costs by 40%", "$40000"),
    ],
)
def test_numbers_fail(candidate: str, source: str, token: str) -> None:
    result = verdict(candidate, source)
    [numbers] = [c for c in result.checks if c.name == "numbers"]
    assert not numbers.passed and any(token in p for p in numbers.problems)


def test_keep_numbers_requires_every_source_number() -> None:
    short = "Raised backend test coverage with Jest and GitHub Actions CI"
    assert "numbers" not in failed(short, COVERAGE)
    problems = verdict(short, COVERAGE, keep_numbers=True).problems
    assert any("'52%' from the source is missing" in p for p in problems)


# --- (b) skills ----------------------------------------------------------------------------


def test_skills_pass_for_alias_of_same_skill() -> None:
    source = "Developed a REST API with FastAPI and PostgreSQL"
    assert verdict("Built a REST API with FastAPI and Postgres", source).ok


def test_skills_fail_for_new_skill() -> None:
    source = "Developed a REST API with FastAPI and PostgreSQL"
    result = verdict("Developed a REST API with FastAPI and Kubernetes", source)
    assert "skills" in result.failed()
    assert any("Kubernetes" in p for p in result.problems)


# --- (c) closed-vocabulary rephrase -------------------------------------------------------


def test_rephrase_allows_synonyms_and_shortening() -> None:
    assert verdict("Improved backend test coverage from 52% to 85% with Jest", COVERAGE).ok


@pytest.mark.parametrize(
    "candidate",
    [
        "Led a team that raised backend test coverage from 52% to 85% with Jest",
        "Spearheaded backend test coverage from 52% to 85% with Jest",
        "Raised backend test coverage from 52% to 85% across the entire platform",
    ],
)
def test_rephrase_rejects_scope_inflation(candidate: str) -> None:
    result = verdict(candidate, COVERAGE)
    assert "rephrase" in result.failed()
    assert any("scope word" in p for p in result.problems)


def test_rephrase_rejects_new_content_word() -> None:
    result = verdict("Raised flaky backend test coverage from 52% to 85%", COVERAGE)
    assert any("word 'flaky'" in p for p in result.problems)


def test_extractive_mode_needs_each_sentence_from_one_source() -> None:
    ok = verdict("Raised backend test coverage from 52% to 85%.", COVERAGE, LATENCY)
    assert ok.ok
    # Combines claims of two sources in one sentence.
    mixed = verdict(
        "Raised backend test coverage with Redis caching.", COVERAGE, LATENCY, mode="extractive"
    )
    assert "rephrase" in mixed.failed()


# --- (d) number relations and negation --------------------------------------------------


@pytest.mark.parametrize(
    "candidate",
    [
        "Raised backend test coverage from 85% to 52% with Jest and GitHub Actions CI",
        "Raised backend test coverage 85% to 52% with Jest and GitHub Actions CI",
        "Raised backend test coverage 85% → 52% with Jest and GitHub Actions CI",
    ],
)
def test_from_to_swap_fails(candidate: str) -> None:
    result = verdict(candidate, COVERAGE)
    assert "relations" in result.failed()
    assert any("swapped numbers" in p for p in result.problems)
    # The token checks alone accept it: that was the known gap this check closes.
    assert {"numbers", "skills", "rephrase"}.isdisjoint(result.failed())


def test_from_to_kept_passes() -> None:
    assert "relations" not in failed("Raised test coverage from 52% to 85%", COVERAGE)
    # A range gives its bounds the same from/to roles as "from X to Y".
    assert number_relation_problems("Grew users from 20% to 30%", ["Grew users 20-30%"]) == []
    assert number_relation_problems("Grew users 30% to 20%", ["Grew users 20-30%"])


def test_direction_flip_fails() -> None:
    flipped = "Increased p95 API latency by 40% and reduced throughput 2x with Redis caching"
    result = verdict(flipped, LATENCY)
    assert "relations" in result.failed()
    problems = " ".join(result.problems)
    assert "'40%' is a decrease in the source but an increase here" in problems
    assert "'2x' is an increase in the source but a decrease here" in problems
    assert {"numbers", "skills", "rephrase"}.isdisjoint(result.failed())


@pytest.mark.parametrize(
    ("candidate", "source"),
    [
        ("Lowered API latency by 40%", "Reduced API latency by 40%"),
        ("Cut API latency by 40%", "Decreased API latency by 40%"),
        ("Boosted throughput by 2x", "Increased throughput by 2x"),
        ("40% reduction in API latency", "Reduced API latency by 40%"),
    ],
)
def test_same_direction_passes(candidate: str, source: str) -> None:
    assert number_relation_problems(candidate, [source]) == []


@pytest.mark.parametrize(
    ("candidate", "source"),
    [
        ("Increased API latency by 40%", "Reduced API latency by 40%"),
        ("Raised costs by 30%", "Cut costs by 30%"),
        ("Grew error rate by 15%", "Lowered error rate by 15%"),
        ("Decreased throughput by 2x", "Improved throughput by 2x"),
        ("40% increase in API latency", "Reduced API latency by 40%"),
    ],
)
def test_opposite_direction_fails(candidate: str, source: str) -> None:
    assert any("direction flipped" in p for p in number_relation_problems(candidate, [source]))


def test_years_and_identifiers_have_no_direction() -> None:
    uses = {u.token: u for u in number_uses("Reduced p95 latency by 40% in 2023")}
    assert uses["40%"].direction == "down"
    assert uses["id:p95"].direction is None and uses["year:2023"].direction is None


def test_added_negation_fails() -> None:
    source = "Migrated the billing service to Kubernetes"
    result = verdict("Never migrated the billing service to Kubernetes", source)
    assert "relations" in result.failed()
    assert any("negation 'never' is added" in p for p in result.problems)


def test_dropped_negation_fails() -> None:
    source = "Shipped the billing release without downtime"
    result = verdict("Shipped the billing release with downtime", source)
    assert "relations" in result.failed()
    assert any("negation 'without' from the source is dropped" in p for p in result.problems)
    # Every other check accepts it ("with" is a function word): negation is what catches it.
    assert {"numbers", "skills", "rephrase"}.isdisjoint(result.failed())


def test_negation_kept_passes_and_cues_normalise() -> None:
    source = "Shipped the billing release without downtime"
    assert verdict("Shipped billing release without downtime", source).ok
    assert negation_cues("didn't ship; cannot scale; no outages") == {"not": 2, "no": 1}
    assert negation_problems("Did not ship it", ["Didn't ship it"]) == []


def test_negation_is_compared_with_the_aligned_source_sentence() -> None:
    sources = ["Never missed a release deadline.", "Shipped the billing service on time."]
    assert negation_problems("Shipped the billing service on time.", sources) == []
    assert negation_problems("Missed a release deadline.", sources)


# --- (e) entailment ------------------------------------------------------------------------


class StubNLI:
    """Scores every pair with a fixed label; records the pairs it saw."""

    name = "stub"

    def __init__(self, label: str, *, entail_if_in_premise: str | None = None) -> None:
        self.label = label
        self.key = entail_if_in_premise
        self.pairs: list[tuple[str, str]] = []

    def predict(self, pairs: Sequence[tuple[str, str]]) -> list[NLIScores]:
        self.pairs.extend(pairs)
        out = []
        for premise, _ in pairs:
            label = "entailment" if self.key and self.key in premise else self.label
            out.append(
                {
                    "entailment": NLIScores(0.9, 0.05, 0.05),
                    "neutral": NLIScores(0.2, 0.7, 0.1),
                    "contradiction": NLIScores(0.05, 0.05, 0.9),
                }[label]
            )
        return out


def test_nli_entailment_passes() -> None:
    model = StubNLI("entailment")
    result = Verifier(nli=model, threshold=0.5).verify(COVERAGE, [COVERAGE])
    assert result.ok and result.method == "nli" and result.entailment_score == 0.9
    assert model.pairs == [(COVERAGE, COVERAGE)]


@pytest.mark.parametrize(("label", "score"), [("contradiction", 0.05), ("neutral", 0.2)])
def test_nli_contradiction_and_neutral_fail(label: str, score: float) -> None:
    result = Verifier(nli=StubNLI(label), threshold=0.5).verify(COVERAGE, [COVERAGE])
    assert not result.ok and result.failed() == ["entailment"]
    assert result.method == "nli" and result.entailment_score == score
    [entailment] = [c for c in result.checks if c.name == "entailment"]
    assert label in entailment.detail and "< 0.50" in entailment.detail


def test_nli_threshold_is_respected() -> None:
    strict = Verifier(nli=StubNLI("entailment"), threshold=0.95).verify(COVERAGE, [COVERAGE])
    assert strict.failed() == ["entailment"]


def test_nli_uses_best_premise_per_sentence() -> None:
    model = StubNLI("neutral", entail_if_in_premise="Redis")
    candidate = "Raised backend test coverage. Increased throughput 2x with Redis caching."
    result = Verifier(nli=model).verify(candidate, [COVERAGE, LATENCY], mode="extractive")
    entailment = next(c for c in result.checks if c.name == "entailment")
    assert entailment.passed  # each sentence has an entailing premise (the joined sources)
    assert len(model.pairs) == 2 * 3  # 2 sentences x (2 sources + joined)


def test_lexical_entailment_fallback() -> None:
    lexical = LexicalEntailment()
    from app.grounding.skills_vocab import SkillVocab

    vocab = SkillVocab.default()
    ok = lexical.check("Raised test coverage from 52% to 85%", [COVERAGE], vocab)
    assert ok.entailed and ok.method == "lexical" and ok.score == 1.0
    new = lexical.check("Raised flaky test coverage from 52% to 85%", [COVERAGE], vocab)
    assert not new.entailed and 0 < new.score < 1
    swapped = lexical.check("Raised test coverage from 85% to 52%", [COVERAGE], vocab)
    assert not swapped.entailed and any("swapped" in p for p in swapped.problems)


def test_without_nli_model_the_method_is_lexical() -> None:
    assert Verifier().method == "lexical"
    assert verdict(COVERAGE, COVERAGE).method == "lexical"


def test_from_settings_is_lexical_without_the_ml_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.verify.nli.nli_available", lambda: False)
    get_nli_model.cache_clear()
    try:
        verifier = Verifier.from_settings(Settings(nli_threshold=0.7))
        assert verifier.method == "lexical" and verifier.threshold == 0.7
    finally:
        get_nli_model.cache_clear()


def test_get_nli_model_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise OSError("not in the local cache")

    monkeypatch.setattr("app.verify.nli.nli_available", lambda: True)
    monkeypatch.setattr("app.verify.nli.CrossEncoderNLI", boom)
    get_nli_model.cache_clear()
    try:
        assert get_nli_model("some/model") is None
    finally:
        get_nli_model.cache_clear()


@pytest.mark.skipif(not nli_available(), reason="sentence-transformers (extra 'ml') not installed")
def test_real_cross_encoder_if_cached() -> None:
    model_name = Settings().nli_model
    try:
        model = CrossEncoderNLI(model_name, local_files_only=True)
    except Exception as exc:  # pragma: no cover - depends on the local HF cache
        pytest.skip(f"NLI model {model_name} not in the local cache: {exc}")
    verifier = Verifier(nli=model)
    assert verifier.verify(COVERAGE, [COVERAGE]).ok
    flipped = verifier.verify("Lowered backend test coverage from 85% to 52%", [COVERAGE])
    assert not flipped.ok
