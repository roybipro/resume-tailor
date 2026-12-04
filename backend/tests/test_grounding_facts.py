import pytest

from app.grounding.facts import (
    extract_metrics,
    extract_skills,
    find_numbers,
    numbers_in,
    unsupported_numbers,
)
from app.grounding.skills_vocab import BUILTIN_SKILLS, SkillVocab
from app.schemas.profile import MasterProfile, Metric

# --- extract_metrics -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "raw", "value", "unit"),
    [
        ("Served 12 teams", "12", 12, None),
        ("accuracy of 0.92", "0.92", 0.92, None),
        ("handled 1,000 requests", "1,000", 1000, None),
        ("cut errors by 40%", "40%", 40, "%"),
        ("cut errors by 40 %", "40 %", 40, "%"),
        ("cut errors by 40 percent", "40 percent", 40, "%"),
        ("saved $1.2M", "$1.2M", 1_200_000, "$"),
        ("saved $ 500", "$ 500", 500, "$"),
        ("raised €2.5k", "€2.5k", 2500, "€"),
        ("budget of 1,000 USD", "1,000 USD", 1000, "$"),
        ("3x faster", "3x", 3, "x"),
        ("10× throughput", "10×", 10, "x"),
        ("10k users", "10k", 10_000, None),
        ("2.5B events", "2.5B", 2_500_000_000, None),
        ("$3MM pipeline", "$3MM", 3_000_000, "$"),
        ("1.2 million rows", "1.2 million", 1_200_000, None),
        ("200ms p50", "200ms", 200, None),
        ("Processed 2000 requests", "2000", 2000, None),
    ],
)
def test_single_metrics(text: str, raw: str, value: float, unit: str | None) -> None:
    metrics = extract_metrics(text)
    assert len(metrics) == 1, metrics
    metric = metrics[0]
    assert (metric.raw, metric.unit) == (raw, unit)
    assert metric.value == pytest.approx(value)


def test_at_least() -> None:
    (metric,) = extract_metrics("Mentored 10+ engineers")
    assert metric == Metric(raw="10+", value=10, unit=None, at_least=True)
    (money,) = extract_metrics("$500K+ ARR")
    assert (money.value, money.unit, money.at_least) == (500_000, "$", True)


@pytest.mark.parametrize(
    ("text", "low", "high", "unit"),
    [
        ("20-30% fewer errors", 20, 30, "%"),
        ("20–30% fewer errors", 20, 30, "%"),
        ("20% - 30% fewer errors", 20, 30, "%"),
        ("$5-10M deals", 5_000_000, 10_000_000, "$"),
        ("2-3x faster", 2, 3, "x"),
        ("teams of 3 to 5 engineers", 3, 5, None),
    ],
)
def test_ranges(text: str, low: float, high: float, unit: str | None) -> None:
    (metric,) = extract_metrics(text)
    assert (metric.value, metric.max_value, metric.unit) == (low, high, unit)


def test_change_is_not_a_range() -> None:
    # "from X to Y" and descending pairs are two separate numbers.
    assert [m.raw for m in extract_metrics("grew from 10 to 40%")] == ["10", "40%"]
    assert [m.raw for m in extract_metrics("p50 800ms to 480ms")] == ["800ms", "480ms"]


@pytest.mark.parametrize(
    "text",
    [
        "Jan 2023 - Present",
        "January 2023 – Dec 2024",
        "Sept. 2021",
        "2019 - 2021",
        "2019 to 2021",
        "Fall 2023",
        "Q3 2024",
        "since 2021",
        "in 2023",
        "(2023)",
        "2024",
        "2023 – Present",
        "01/2024",
        "2024-01",
        "class of '25",
    ],
)
def test_dates_and_years_are_not_metrics(text: str) -> None:
    assert extract_metrics(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "Python 3.12",
        "Java 17",
        "Node 18",
        "React 18 and Node.js 20",
        "v2.1.0",
        "release 1.4.2",
        "upgraded PostgreSQL 16",
    ],
)
def test_versions_are_not_metrics(text: str) -> None:
    assert extract_metrics(text) == []


@pytest.mark.parametrize("text", ["p95 latency", "on EC2", "GPT-4", "H100 GPUs", "1st place", "3D"])
def test_identifiers_are_not_metrics(text: str) -> None:
    assert extract_metrics(text) == []


def test_mixed_sentence() -> None:
    text = "Since 2022, cut p95 latency 40% on Python 3.12 services serving 1.2M users"
    kinds = [(m.kind, m.raw) for m in find_numbers(text)]
    assert kinds == [
        ("year", "2022"),
        ("identifier", "p95"),
        ("metric", "40%"),
        ("version", "3.12"),
        ("metric", "1.2M"),
    ]


def test_no_numbers() -> None:
    assert extract_metrics("Led the migration to Kubernetes") == []
    assert numbers_in("") == set()


# --- numbers_in / unsupported_numbers ------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("1,000 users", "1000 users"),
        ("40 %", "40%"),
        ("40 percent", "40%"),
        ("1.2k", "1,200"),
        ("$1.2M", "$1,200,000"),
        ("1.2 million", "1200000"),
        ("2.50", "2.5"),
        ("3×", "3x"),
        ("1,000 USD", "$1000"),
        ("20-30%", "20% and 30%"),
    ],
)
def test_numbers_in_normalizes_equal_forms(a: str, b: str) -> None:
    assert numbers_in(a) == numbers_in(b)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("40%", "40"),
        ("$40", "40"),
        ("3x", "3"),
        ("10+", "10"),
        ("Python 3.10", "Python 3.1"),
        ("p95", "p99"),
        ("2023", "2024"),
    ],
)
def test_numbers_in_distinguishes(a: str, b: str) -> None:
    assert numbers_in(a) != numbers_in(b)


def test_numbers_in_tokens() -> None:
    text = "Since 2021 cut cost 40% ($18K) on Python 3.10 at p95, 24/7, v2.0.1, 10+ teams"
    assert numbers_in(text) == {"2021", "40%", "$18000", "3.10", "p95", "24/7", "2.0.1", "10+"}


def test_unsupported_numbers() -> None:
    source = "Reduced latency by 40% for 1,000+ users, saving $1.2M"
    assert (
        unsupported_numbers("Cut latency 40 percent for 1000 users, saving $1.2 million", source)
        == []
    )
    assert unsupported_numbers("Cut latency 45% for 1000+ users", source) == ["45%"]
    assert unsupported_numbers("Cut latency 40% for 2,000 users in 2023", source) == [
        "2000",
        "2023",
    ]
    # Adding "or more" to a number that did not have it is an inflation.
    assert unsupported_numbers("40%+", "40%") == ["40%+"]


def test_unsupported_catches_new_version_and_identifier() -> None:
    assert unsupported_numbers("Used Python 3.12 on EC2", "Used Python on AWS") == ["3.12", "ec2"]


# --- skills ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Built services in C++ and C#", ["C++", "C#"]),
        ("Ported .NET apps to ASP.NET Core", [".NET", "ASP.NET"]),
        ("APIs in Node.js and Node", ["Node.js"]),
        ("Ran on k8s with Postgres", ["Kubernetes", "PostgreSQL"]),
        ("Trained models with scikit-learn and sklearn", ["scikit-learn"]),
        ("Wrote Java, not JavaScript", ["Java", "JavaScript"]),
        ("Analysis in R and C", ["R", "C"]),
        ("Golang and Go services", ["Go"]),
        ("spring boot and SPRING BOOT", ["Spring Boot"]),
        ("Spring   Boot microservices", ["Spring Boot", "Microservices"]),
        ("python, PYTHON and Python3", ["Python"]),
    ],
)
def test_extract_skills(text: str, expected: list[str]) -> None:
    assert extract_skills(text, SkillVocab.default()) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Led R&D for the C-suite",
        "go to market quickly",
        "excel at teamwork and react to incidents",
        "rest of the team at the helm",
    ],
)
def test_extract_skills_avoids_common_words(text: str) -> None:
    assert extract_skills(text) == []


def test_case_sensitive_single_letters() -> None:
    assert extract_skills("wrote r scripts and c code") == []
    assert extract_skills("wrote R scripts and C code") == ["R", "C"]


def test_builtin_vocab_size_and_lookup() -> None:
    vocab = SkillVocab.default()
    assert len(vocab) >= 150
    assert len(vocab) == len(BUILTIN_SKILLS)
    assert vocab.canonical("K8S") == "Kubernetes"
    assert vocab.canonical("postgres") == "PostgreSQL"
    assert vocab.canonical("nope") is None
    assert "nodejs" in vocab


def test_alias_conflict_rejected() -> None:
    with pytest.raises(ValueError, match="maps to both"):
        SkillVocab({"A1": ("shared",), "B1": ("Shared",)})


def test_extend_and_from_profile(sample_profile: MasterProfile) -> None:
    base = SkillVocab.default()
    extended = base.extend(["Typst", "postgres", "  "])
    assert extended.canonical("typst") == "Typst"
    assert extended.canonical("postgres") == "PostgreSQL"  # not shadowed
    assert len(extended) == len(base) + 1
    assert "Typst" not in base  # immutable
    assert extract_skills("Rendered PDFs with Typst", extended) == ["Typst"]

    sample_profile.skills[0].items.append("Bevy Engine")
    vocab = SkillVocab.from_profile(sample_profile)
    assert extract_skills("built a game in bevy engine", vocab) == ["Bevy Engine"]


# --- fixture consistency -------------------------------------------------------------------


def test_fixture_tags_match_extractors(sample_profile: MasterProfile) -> None:
    """The sample profile's stored skills/metrics are exactly what the extractors produce."""
    for _, _, bullet in sample_profile.iter_bullets():
        assert bullet.skills == extract_skills(bullet.text), bullet.id
        assert bullet.metrics == extract_metrics(bullet.text), bullet.id
