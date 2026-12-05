"""Coverage-aware selection: set-cover reservation and the protected fit order."""

import dataclasses
import json
from typing import Any

from app.core.telemetry import InMemoryRunRecorder
from app.grounding.skills_vocab import SkillVocab
from app.llm.fake import FakeProvider
from app.match.coverage import score_profile, score_tailored
from app.schemas.jd import JDAnalysis, Requirement
from app.schemas.profile import MasterProfile
from app.schemas.tailored import check_citations
from app.tailor.budget import PageBudget, _drop_sequence
from app.tailor.engine import RESERVED_DROP, tailor_resume
from app.tailor.retrieval import Ranking, rank_profile
from app.tailor.selection import (
    SelectedEntry,
    SelectedSection,
    Selection,
    build_resume,
    reserve_coverage,
    select_content,
)

FILLER = (
    "Designed and shipped Python data services with pandas and SQL for the analytics team, "
    "covering ingestion, validation and reporting for many internal dashboards"
)


def _profile(
    fillers: int = 10, skills: list[str] | None = None, *, both: bool = True
) -> MasterProfile:
    bullets: list[dict[str, Any]] = [
        {"id": f"b_fill{i}", "text": f"{FILLER}; {FILLER} (part {i})", "skills": ["Python"]}
        for i in range(fillers)
    ]
    bullets += [
        {"id": "b_k8s", "text": "Deployed services on Kubernetes"},
        {"id": "b_go", "text": "Wrote a Go command-line tool"},
    ]
    if both:
        bullets.append({"id": "b_both", "text": "Ran Go services on Kubernetes clusters"})
    return MasterProfile.model_validate(
        {
            "basics": {"name": "Sam Example", "email": "sam@example.com"},
            "summary": "Engineer who builds data services.",
            "experience": [
                {
                    "id": "exp_a",
                    "company": "Acme",
                    "title": "Engineer",
                    "start": "2021",
                    "end": "Present",
                    "bullets": bullets,
                },
                {
                    "id": "exp_b",
                    "company": "Initech",
                    "title": "Intern",
                    "start": "2019",
                    "end": "2020",
                    "bullets": [{"id": "b_old", "text": "Fixed Python bugs in billing reports"}],
                },
            ],
            "skills": [{"id": "sk_lang", "category": "Languages", "items": skills or ["Python"]}],
            "education": [{"id": "edu_a", "institution": "State University", "degree": "BSc"}],
        }
    )


def _analysis(*musts: tuple[str, list[str]]) -> JDAnalysis:
    return JDAnalysis(
        title="Engineer",
        must_haves=[
            Requirement(id=f"req_{i}", text=text, skills=skills)
            for i, (text, skills) in enumerate(musts, start=1)
        ],
    )


def _demote(ranking: Ranking, *bullet_ids: str) -> Ranking:
    """``ranking`` with ``bullet_ids`` made the least relevant bullets."""
    bullets = dict(ranking.bullets)
    for bid in bullet_ids:
        bullets[bid] = dataclasses.replace(bullets[bid], score=-1.0)
    return dataclasses.replace(ranking, bullets=bullets)


def _rank(profile: MasterProfile, analysis: JDAnalysis) -> tuple[Ranking, SkillVocab]:
    vocab = SkillVocab.from_profile(profile)
    return rank_profile(profile, analysis, vocab=vocab), vocab


GO_K8S = _analysis(("Experience with Go", ["Go"]), ("Experience with Kubernetes", ["Kubernetes"]))


# --- Set-cover reservation ------------------------------------------------------------------


def test_one_bullet_covering_two_requirements_is_preferred() -> None:
    profile = _profile()
    ranking, vocab = _rank(profile, GO_K8S)
    reservation = reserve_coverage(profile, GO_K8S, ranking, vocab)
    assert reservation.bullets == ("b_both",)
    assert reservation.entries == ("exp_a",)
    assert reservation.target == {"req_1": "covered", "req_2": "covered"}
    assert reservation.reached == reservation.target


def test_requirements_shown_by_the_skills_section_reserve_nothing() -> None:
    profile = _profile(skills=["Python", "Go", "Kubernetes"])
    ranking, vocab = _rank(profile, GO_K8S)
    reservation = reserve_coverage(profile, GO_K8S, ranking, vocab)
    assert reservation.bullets == ()
    assert reservation.reached == {"req_1": "covered", "req_2": "covered"}


def test_unreachable_requirement_reserves_nothing() -> None:
    analysis = _analysis(("Experience with Rust", ["Rust"]))
    profile = _profile()
    ranking, vocab = _rank(profile, analysis)
    reservation = reserve_coverage(profile, analysis, ranking, vocab)
    assert reservation.bullets == ()
    assert reservation.target == {"req_1": "missing"}


def test_cheaper_bullet_wins_a_tie() -> None:
    analysis = _analysis(("Experience with Kubernetes", ["Kubernetes"]))
    data = _profile().model_dump(mode="json")
    data["experience"][1]["bullets"].append(
        {"id": "b_k8s_long", "text": "Deployed many services on Kubernetes " + "with care " * 20}
    )
    profile = MasterProfile.model_validate(data)
    ranking, vocab = _rank(profile, analysis)
    reservation = reserve_coverage(profile, analysis, ranking, vocab)
    assert reservation.bullets in (("b_k8s",), ("b_both",))
    assert "b_k8s_long" not in reservation.bullets


def test_low_relevance_only_evidence_survives_the_page_budget() -> None:
    profile = _profile(fillers=17)
    ranking, vocab = _rank(profile, GO_K8S)
    ranking = _demote(ranking, "b_k8s", "b_go", "b_both")
    full = score_profile(profile, GO_K8S).must_have_coverage
    assert full == 100.0

    selection = select_content(profile, GO_K8S, ranking, PageBudget(1), vocab=vocab)
    resume = build_resume(profile, selection)
    assert "b_both" in selection.bullet_ids()
    assert "b_both" in selection.reserved
    assert score_tailored(resume, GO_K8S).must_have_coverage == full
    assert check_citations(resume, profile) == []
    # Without the reservation the plain relevance fit loses it.
    plain = PageBudget(1).fit(
        build_resume(profile, _everything(profile)), relevance=ranking.relevance(), slack=1.2
    )
    kept = {b.source_bullet_id for _, _, b in plain.resume.iter_bullets()}
    assert "b_both" not in kept
    # Deterministic.
    assert select_content(profile, GO_K8S, ranking, PageBudget(1), vocab=vocab) == selection


def _everything(profile: MasterProfile) -> Selection:
    return Selection(
        (
            SelectedSection(
                "experience",
                tuple(
                    SelectedEntry(e.id, tuple(b.id for b in e.bullets)) for e in profile.experience
                ),
            ),
            SelectedSection("education", tuple(SelectedEntry(e.id) for e in profile.education)),
        ),
        include_summary=True,
    )


def test_skills_section_keeps_requirement_skills_first() -> None:
    items = [f"Tool{i}" for i in range(40)] + ["Kubernetes"]
    analysis = _analysis(("Experience with Kubernetes", ["Kubernetes"]))
    profile = _profile(skills=items)
    ranking, vocab = _rank(profile, analysis)
    selection = select_content(profile, analysis, ranking, PageBudget(1), vocab=vocab)
    skills = selection.section("skills")
    assert skills is not None
    assert skills.entries[0].skills[0] == "Kubernetes"


# --- Fit order ------------------------------------------------------------------------------


def _resume(profile: MasterProfile) -> Any:
    return build_resume(profile, _everything(profile))


def test_protected_units_are_dropped_after_all_others() -> None:
    profile = _profile(fillers=3)
    resume = _resume(profile)
    relevance = {"b_k8s": 0.0, "b_go": 5.0, "b_both": 5.0, "b_old": 5.0, "exp_b": 5.0}
    relevance.update({f"b_fill{i}": 1.0 + i for i in range(3)})
    steps = _drop_sequence(resume, relevance, frozenset({"b_k8s", "b_go"}))
    order = [s.id for s in steps]
    # Every unprotected unit, then the summary, then protected ones (least relevant first);
    # b_go is then its entry's last bullet, so it stays.
    assert order[-2:] == ["summary", "b_k8s"]
    assert steps[-1].protected
    assert not any(s.protected for s in steps[:-1])
    assert "b_go" not in order
    # Unprotected, the least relevant bullet goes first.
    assert _drop_sequence(resume, relevance)[0].id == "b_k8s"


def test_protected_entry_outlives_more_relevant_entries() -> None:
    profile = _profile(fillers=1)
    resume = _resume(profile)
    relevance = {"exp_b": 0.0, "b_old": 0.0, "exp_a": 9.0}
    # Unprotected, the least relevant entry goes first...
    assert _drop_sequence(resume, relevance)[0].id == "exp_b"
    # ...protected, the far more relevant exp_a goes instead (once down to one bullet), and
    # exp_b is then the last experience entry, which is never dropped.
    order = [s.id for s in _drop_sequence(resume, relevance, frozenset({"exp_b", "b_old"}))]
    assert "exp_a" in order
    assert "exp_b" not in order


def test_fit_keeps_protected_content_until_last_resort() -> None:
    profile = _profile(fillers=17)
    resume = _resume(profile)
    relevance = {f"b_fill{i}": 10.0 for i in range(17)}
    fitted = PageBudget(1).fit(resume, relevance=relevance, protected=frozenset({"b_k8s"}))
    assert fitted.fits
    assert "b_k8s" in {b.source_bullet_id for _, _, b in fitted.resume.iter_bullets()}
    assert not any(s.protected for s in fitted.dropped)
    # A counter that never fits forces protected drops, and they are flagged.
    guarded = frozenset({"b_k8s", "b_go"})
    forced = PageBudget(1).fit(resume, lambda _: 2, relevance=relevance, protected=guarded)
    assert not forced.fits
    flagged = [s.id for s in forced.dropped if s.protected]
    assert len(flagged) == 1 and set(flagged) < guarded  # the other is then its entry's last


# --- Engine ---------------------------------------------------------------------------------


def _run(profile: MasterProfile, analysis: JDAnalysis, **kwargs: Any) -> Any:
    return tailor_resume(
        profile,
        analysis,
        provider=kwargs.pop("provider", FakeProvider()),
        recorder=InMemoryRunRecorder(),
        budget=PageBudget(1),
        profile_version_id=None,
        job_id=None,
        **kwargs,
    )


def test_engine_restores_reserved_bullets_the_model_left_out() -> None:
    profile = _profile(fillers=4)
    out = {
        "sections": [
            {
                "kind": "experience",
                "entries": [
                    {
                        "source_entry_id": "exp_a",
                        "bullets": [
                            {"source_bullet_id": "b_fill0", "text": f"{FILLER}; {FILLER} (part 0)"}
                        ],
                    }
                ],
            }
        ]
    }
    result = _run(profile, GO_K8S, provider=FakeProvider(script=[json.dumps(out)]))
    kept = {b.source_bullet_id for _, _, b in result.resume.iter_bullets()}
    assert "b_both" in kept
    assert score_tailored(result.resume, GO_K8S).must_have_coverage == 100.0
    assert check_citations(result.resume, profile) == []


def test_engine_reports_reserved_drops_as_last_resort() -> None:
    profile = _profile(fillers=4, both=False)
    result = _run(profile, GO_K8S)  # fits: both reserved bullets are kept
    kept = {b.source_bullet_id for _, _, b in result.resume.iter_bullets()}
    assert {"b_go", "b_k8s"} <= kept
    forced = _run(profile, GO_K8S, page_counter=lambda _: 2)  # never fits
    reasons = {d.id: d.reason for d in forced.report.dropped}
    assert RESERVED_DROP in {reasons.get("b_go"), reasons.get("b_k8s")}
