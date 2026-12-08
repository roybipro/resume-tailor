import math
from typing import Any

import pytest

from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume, check_citations
from app.tailor.budget import LINES_PER_PAGE, PageBudget, estimate_lines, estimate_pages
from app.tailor.selection import SelectedEntry, SelectedSection, Selection, build_resume

LONG = (
    "Designed and shipped a data quality checker for nightly loads covering many tables and "
    "alerting the on-call engineer through chat when a column drifted"
)


def _big_profile(data: dict[str, Any], extra_bullets: int = 12) -> MasterProfile:
    """The sample profile with many extra long bullets on every job and project."""
    for section in ("experience", "projects"):
        for entry in data[section]:
            entry["bullets"] += [
                {"id": f"{entry['id']}_x{i}", "text": f"{LONG} ({entry['id']} item {i})"}
                for i in range(extra_bullets)
            ]
    return MasterProfile.model_validate(data)


def _everything(profile: MasterProfile) -> Selection:
    sections: list[SelectedSection] = []
    for kind in ("experience", "projects", "skills", "education", "publications"):
        entries = []
        for section, entry in profile.iter_entries():
            if section != kind:
                continue
            bullets = tuple(b.id for b in getattr(entry, "bullets", []))
            skills = tuple(getattr(entry, "technologies", None) or getattr(entry, "items", []))
            entries.append(SelectedEntry(entry.id, bullets, skills))
        if entries:
            sections.append(SelectedSection(kind, tuple(entries)))  # type: ignore[arg-type]
    return Selection(tuple(sections), include_summary=True)


def _assert_structure(resume: TailoredResume, profile: MasterProfile) -> None:
    kinds = {s.kind: s for s in resume.sections}
    assert [e.source_entry_id for e in kinds["education"].entries] == [
        e.id for e in profile.education
    ]
    assert kinds["experience"].entries, "at least one experience entry is kept"
    for kind in ("experience", "projects"):
        for entry in kinds[kind].entries if kind in kinds else []:
            assert entry.bullets, f"{entry.source_entry_id} was left without bullets"
    assert check_citations(resume, profile) == []


def test_estimate_grows_with_content(sample_profile: MasterProfile) -> None:
    small = build_resume(sample_profile, Selection(()))
    full = build_resume(sample_profile, _everything(sample_profile))
    assert estimate_lines(small) < estimate_lines(full)
    assert estimate_pages(small) == 1


@pytest.mark.parametrize("max_pages", [1, 2])
def test_fit_by_estimate_keeps_education_and_experience(
    sample_profile_data: dict[str, Any], max_pages: int
) -> None:
    profile = _big_profile(sample_profile_data)
    resume = build_resume(profile, _everything(profile))
    assert estimate_lines(resume) > 2 * LINES_PER_PAGE
    budget = PageBudget(max_pages=max_pages)  # type: ignore[arg-type]
    relevance = {f"exp_northwind_x{i}": 5.0 for i in range(12)}
    result = budget.fit(resume, relevance=relevance)
    assert result.fits
    assert estimate_lines(result.resume) <= max_pages * LINES_PER_PAGE
    assert result.pages is None
    _assert_structure(result.resume, profile)
    # The highly relevant bullets are the last to go: none is dropped while a zero-relevance
    # extra bullet of the other job survives.
    kept = {b.source_bullet_id for _, _, b in result.resume.iter_bullets()}
    dropped = {s.id for s in result.dropped}
    if dropped & set(relevance):
        assert not kept & {f"exp_bluefin_x{i}" for i in range(12)}


def test_fit_drops_lowest_relevance_first(sample_profile: MasterProfile) -> None:
    resume = build_resume(sample_profile, _everything(sample_profile))
    relevance = {b.id: 10.0 for _, _, b in sample_profile.iter_bullets()}
    relevance.update({e.id: 20.0 for _, e in sample_profile.iter_entries()})
    relevance["b_bf_tests"] = 0.1
    budget = PageBudget(1)
    # Force exactly one removal with a page counter that wants one bullet fewer.
    total = len(resume.iter_bullets())
    result = budget.fit(
        resume, lambda r: 1 if len(r.iter_bullets()) < total else 2, relevance=relevance
    )
    assert [s.id for s in result.dropped] == ["b_bf_tests"]
    assert result.pages == 1


def test_fit_with_page_counter_uses_few_renders(sample_profile_data: dict[str, Any]) -> None:
    profile = _big_profile(sample_profile_data)
    resume = build_resume(profile, _everything(profile))
    calls: list[int] = []

    def counter(candidate: TailoredResume) -> int:
        calls.append(1)
        return max(1, math.ceil(estimate_lines(candidate) / LINES_PER_PAGE))

    result = PageBudget(1).fit(resume, counter)
    assert result.fits and result.pages == 1
    n_steps = len(resume.iter_bullets()) + sum(len(s.entries) for s in resume.sections) + 1
    assert len(calls) <= 2 + math.ceil(math.log2(n_steps))
    _assert_structure(result.resume, profile)


def test_impossible_budget_still_keeps_floor(sample_profile_data: dict[str, Any]) -> None:
    profile = _big_profile(sample_profile_data)
    resume = build_resume(profile, _everything(profile))
    result = PageBudget(1).fit(resume, lambda r: 3)
    assert not result.fits
    _assert_structure(result.resume, profile)
    exp = next(s for s in result.resume.sections if s.kind == "experience")
    assert len(exp.entries) == 1 and len(exp.entries[0].bullets) == 1
    assert result.resume.summary is None


def test_page_budget_rejects_other_sizes() -> None:
    with pytest.raises(ValueError):
        PageBudget(3)  # type: ignore[arg-type]


@pytest.mark.parametrize("error", ["render", "busy"])
def test_fit_falls_back_to_estimate_when_renderer_fails(
    sample_profile_data: dict[str, Any], error: str, caplog: pytest.LogCaptureFixture
) -> None:
    from app.render.typst import RenderBusyError, RenderError

    profile = _big_profile(sample_profile_data)
    resume = build_resume(profile, _everything(profile))

    def broken(candidate: TailoredResume) -> int:
        raise RenderError("boom") if error == "render" else RenderBusyError("busy")

    with caplog.at_level("WARNING"):
        result = PageBudget(1).fit(resume, broken)
    expected = PageBudget(1).fit(resume, None)
    assert result.fits == expected.fits
    assert [s.id for s in result.dropped] == [s.id for s in expected.dropped]
    assert any("falling back" in r.message for r in caplog.records)


def test_fit_does_not_swallow_other_counter_errors(sample_profile_data: dict[str, Any]) -> None:
    profile = _big_profile(sample_profile_data)
    resume = build_resume(profile, _everything(profile))

    def broken(candidate: TailoredResume) -> int:
        raise ValueError("bug")

    with pytest.raises(ValueError):
        PageBudget(1).fit(resume, broken)
