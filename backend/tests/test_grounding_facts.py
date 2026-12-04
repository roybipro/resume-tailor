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
    assert numbers_in(text) == {
        "year:2021",
        "40%",
        "$18000",
        "ver:3.10",
        "id:p95",
        "date:24/7",
        "ver:2.0.1",
        "10+",
    }


def test_unsupported_numbers() -> None:
    source = "Reduced latency by 40% for 1,000+ users, saving $1.2M"
    assert (
        unsupported_numbers("Cut latency 40 percent for 1000 users, saving $1.2 million", source)
        == []
    )
    assert unsupported_numbers("Cut latency 45% for 1000+ users", source) == ["45%"]
    assert unsupported_numbers("Cut latency 40% for 2,000 users in 2023", source) == [
        "2000",
        "year:2023",
    ]
    # Adding "or more" to a number that did not have it is an inflation.
    assert unsupported_numbers("40%+", "40%") == ["40%+"]


def test_unsupported_catches_new_version_and_identifier() -> None:
    assert unsupported_numbers("Used Python 3.12 on H100s", "Used Python on GPUs") == [
        "id:h100s",
        "ver:3.12",
    ]


def test_skill_alias_identifiers_are_left_to_the_skill_check() -> None:
    assert numbers_in("Ran on k8s and EC2 with Python3") == set()
    assert unsupported_numbers("Deployed on K8s", "Deployed on Kubernetes") == []


# --- kind-aware tokens (regression: years must not ground metrics and vice versa) ---------


@pytest.mark.parametrize(
    ("candidate", "source"),
    [
        ("Processed 2000 requests", "Worked here since Jan 2000"),
        ("Cut cost by 2024", "Joined in 2024"),
        ("Joined in 2024", "Cut cost by 2024"),
        ("Shipped in 2023", "Released 01/2023"),
        ("Python 3.10", "Improved accuracy 3.10 points"),
        ("Used H100 GPUs", "Ran 100 GPUs"),
    ],
)
def test_kinds_never_ground_each_other(candidate: str, source: str) -> None:
    assert unsupported_numbers(candidate, source) != []


def test_same_kind_still_grounds() -> None:
    assert unsupported_numbers("Since 2022, cut p95 by 40%", "From Jan 2022: p95 down 40%") == []
    assert unsupported_numbers("Processed 2000 requests", "handled 2,000 requests") == []


def test_unsupported_numbers_accepts_several_sources() -> None:
    # Scanned separately: "2021" and "2023" in two texts must not merge into a range.
    assert unsupported_numbers("Led 4 people in 2021", ["team of 4", "Jan 2021"]) == []
    assert unsupported_numbers("Led 5 people", ["team of 4", "Jan 2021"]) == ["5"]


# --- sign, units, number words ---------------------------------------------------------------


def test_sign_is_kept() -> None:
    assert numbers_in("costs fell -40%") == {"-40%"}
    assert unsupported_numbers("changed revenue -40%", "grew revenue 40%") == ["-40%"]
    assert unsupported_numbers("grew revenue 40%", "changed revenue -40%") == ["40%"]
    assert unsupported_numbers("margin (-5%)", "margin (-5%)") == []
    # A hyphen between numbers is a range, not a sign.
    assert numbers_in("20%-30%") == {"20%", "30%"}
    assert numbers_in("2021-2023") == {"year:2021", "year:2023"}


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("200ms", "200 ms"),
        ("200ms", "200 milliseconds"),
        ("5 sec", "5 seconds"),
        ("3 hrs", "3 hours"),
        ("10GB", "10 GB"),
        ("5k req/s", "5,000 requests per second"),
        ("5k QPS", "5000 queries/sec"),
        ("1.2M records per day", "1,200,000 rows/day"),
    ],
)
def test_units_normalize(a: str, b: str) -> None:
    assert numbers_in(a) == numbers_in(b)


@pytest.mark.parametrize(
    ("candidate", "source"),
    [
        ("200ms", "200 seconds"),
        ("200 seconds", "200ms"),
        ("5 min", "5 hours"),
        ("10 GB", "10 MB"),
        ("10TB", "10GB"),
        ("5k req/s", "5k req/min"),
        ("10 GB/s", "10 GB"),
    ],
)
def test_unit_swaps_are_unsupported(candidate: str, source: str) -> None:
    assert unsupported_numbers(candidate, source) != []


def test_dropping_a_unit_or_plus_is_allowed() -> None:
    assert unsupported_numbers("cut p50 to 200", "cut p50 to 200ms") == []
    assert unsupported_numbers("served 10 teams", "served 10+ teams") == []
    assert unsupported_numbers("served 10+ teams", "served 10 teams") == ["10+"]


def test_units_do_not_change_metric_raw() -> None:
    (metric,) = extract_metrics("handled 5k req/s at 200 ms")[:1]
    assert metric.raw == "5k" and metric.value == 5000
    assert [m.raw for m in extract_metrics("p50 of 200 ms")] == ["200"]
    assert [m.raw for m in extract_metrics("5-10 GB disks")] == ["5-10"]


@pytest.mark.parametrize(
    ("text", "tokens"),
    [
        ("three teams", {"3"}),
        ("Twenty engineers", {"20"}),
        ("two hundred users", {"200"}),
        ("a thousand users", {"1000"}),
        ("doubled throughput", {"2x"}),
        ("tripled sign-ups", {"3x"}),
        ("cut costs in half", {"50%"}),
        ("halved latency", {"50%"}),
        ("2 thousand users", {"2000"}),  # "thousand" here is a digit suffix, not a word
        ("someone, anyone, often", set()),
    ],
)
def test_spelled_numbers_are_tokens(text: str, tokens: set[str]) -> None:
    assert numbers_in(text) == tokens


@pytest.mark.parametrize(
    ("candidate", "source"),
    [
        ("Led three teams", "Led 3 teams"),
        ("Led 3 teams", "Led three teams"),
        ("Doubled throughput", "Improved throughput 2x"),
        ("Improved throughput 2x", "Doubled throughput"),
        ("Halved latency", "Cut latency by 50%"),
        ("Tripled sign-ups", "Grew sign-ups 3x"),
    ],
)
def test_spelled_numbers_grounded_by_equivalents(candidate: str, source: str) -> None:
    assert unsupported_numbers(candidate, source) == []


@pytest.mark.parametrize(
    ("candidate", "source"),
    [
        ("Led three teams", "Led teams across the org"),
        ("Doubled throughput", "Improved throughput"),
        ("Tripled sign-ups", "Grew sign-ups 2x"),
        ("Cut latency in half", "Cut latency by 40%"),
    ],
)
def test_spelled_numbers_cannot_be_introduced(candidate: str, source: str) -> None:
    assert unsupported_numbers(candidate, source) != []


def test_spelled_numbers_are_not_metrics() -> None:
    assert extract_metrics("Led three teams and doubled output") == []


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
