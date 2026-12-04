from collections.abc import Sequence

import pytest

from app.core.telemetry import InMemoryRunRecorder
from app.jd.service import InMemoryJDCache, analyze_jd
from app.llm.fake import FakeProvider
from app.schemas.jd import JDAnalysis, Requirement
from app.schemas.profile import MasterProfile
from app.tailor import retrieval
from app.tailor.retrieval import BM25, rank_profile, tokenize
from tests.conftest import FIXTURES

ML_BULLETS = {"b_nw_model", "b_tr_model", "b_sc_rag"}
BLUEFIN_BULLETS = {"b_bf_api", "b_bf_tests", "b_bf_perf"}


def analysis_for(name: str) -> JDAnalysis:
    return analyze_jd(
        (FIXTURES / "jds" / name).read_text("utf-8"),
        provider=FakeProvider(),
        cache=InMemoryJDCache(),
        recorder=InMemoryRunRecorder(),
    )


def test_tokenize_stems_and_drops_stopwords_and_numbers() -> None:
    assert tokenize("Trained models and deployed 3 pipelines with the team") == [
        "train",
        "model",
        "deploy",
        "pipelin",
    ]
    assert tokenize("pipeline") == tokenize("pipelines")
    assert "c++" in tokenize("Wrote C++ code")


def test_bm25_prefers_matching_and_rarer_terms() -> None:
    docs = [tokenize("python sql"), tokenize("pytorch model training"), tokenize("python")]
    bm25 = BM25(docs)
    query = {"pytorch": 1.0, "python": 1.0}
    scores = [bm25.score(query, i) for i in range(len(docs))]
    assert scores[1] > 0 and scores[0] > 0
    assert bm25.idf("pytorch") > bm25.idf("python")
    assert bm25.score({"missing": 1.0}, 0) == 0.0


def test_ml_jd_ranks_ml_bullets_first(sample_profile: MasterProfile) -> None:
    ranking = rank_profile(sample_profile, analysis_for("ml_engineer_intern.txt"))
    ordered = [s.bullet_id for s in ranking.ranked_bullets()]
    assert ordered[0] in ML_BULLETS
    assert ordered.index("b_nw_model") < min(ordered.index(b) for b in BLUEFIN_BULLETS)
    # Every ML bullet beats the coverage/testing bullet that has nothing to do with ML.
    assert all(ordered.index(b) < ordered.index("b_bf_tests") for b in ML_BULLETS)
    assert ranking.entries["skg_ml"] > 0
    assert "Python" in ranking.jd_skills and "PyTorch" in ranking.jd_skills


def test_must_haves_weigh_more_than_nice_to_haves(sample_profile: MasterProfile) -> None:
    def top(must: str, nice: str) -> str:
        analysis = JDAnalysis(
            must_haves=[Requirement(id="req_1", text=must)],
            nice_to_haves=[Requirement(id="req_2", text=nice)],
        )
        return rank_profile(sample_profile, analysis).ranked_bullets()[0].bullet_id

    assert top("Redis caching", "Jest test coverage") == "b_nw_latency"
    assert top("Jest test coverage", "Redis caching") == "b_bf_tests"


def test_canonical_skill_overlap_bonus(sample_profile: MasterProfile) -> None:
    # "Postgres" is an alias: the skill bonus matches PostgreSQL bullets even though the
    # lexical term differs.
    analysis = JDAnalysis(must_haves=[Requirement(id="req_1", text="Postgres")])
    ranking = rank_profile(sample_profile, analysis)
    assert ranking.bullets["b_bf_perf"].skill_bonus > 0
    assert "PostgreSQL" in ranking.bullets["b_bf_perf"].matched_skills
    assert ranking.ranked_bullets()[0].bullet_id in {"b_bf_perf", "b_bf_api"}


def test_ranking_is_deterministic(sample_profile: MasterProfile) -> None:
    analysis = analysis_for("backend_engineer_junior.txt")
    first = rank_profile(sample_profile, analysis)
    second = rank_profile(MasterProfile.model_validate(sample_profile.model_dump()), analysis)
    assert first == second


def test_empty_analysis_keeps_document_order(sample_profile: MasterProfile) -> None:
    ranking = rank_profile(sample_profile, JDAnalysis())
    ordered = [s.bullet_id for s in ranking.ranked_bullets()]
    assert ordered == [b.id for _, _, b in sample_profile.iter_bullets()]


class _FakeDense:
    """Prefers the bullet mentioning "dashboard" (a stand-in for semantic similarity)."""

    def similarities(self, query: str, docs: Sequence[str]) -> list[float]:
        return [1.0 if "dashboard" in d else 0.0 for d in docs]


def test_dense_reranker_blends_into_scores(sample_profile: MasterProfile) -> None:
    analysis = analysis_for("ml_engineer_intern.txt")
    plain = rank_profile(sample_profile, analysis)
    blended = rank_profile(sample_profile, analysis, reranker=_FakeDense())
    dash = "b_tr_dash"
    plain_rank = [s.bullet_id for s in plain.ranked_bullets()].index(dash)
    blended_rank = [s.bullet_id for s in blended.ranked_bullets()].index(dash)
    assert blended_rank < plain_rank


def test_dense_reranker_absent_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval, "dense_available", lambda: False)
    retrieval.get_dense_reranker.cache_clear()
    try:
        assert retrieval.get_dense_reranker() is None
    finally:
        retrieval.get_dense_reranker.cache_clear()


def test_sentence_transformers_reranker_never_downloads(sample_profile: MasterProfile) -> None:
    pytest.importorskip("sentence_transformers")
    retrieval.get_dense_reranker.cache_clear()
    try:
        reranker = retrieval.get_dense_reranker()  # local cache only; None if not cached
    finally:
        retrieval.get_dense_reranker.cache_clear()
    if reranker is None:
        pytest.skip("no locally cached sentence-transformers model")
    sims = reranker.similarities("machine learning", ["trained a model", "made coffee"])
    assert len(sims) == 2 and all(0.0 <= s <= 1.0 for s in sims)
