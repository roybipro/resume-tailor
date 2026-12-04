from app.grounding.check import check_text_grounded
from app.grounding.skills_vocab import SkillVocab

VOCAB = SkillVocab.default()


def test_grounded_rewrite_has_no_problems() -> None:
    source = "Reduced p95 API latency by 40% by adding Redis caching to a FastAPI service"
    candidate = "Cut p95 latency 40 percent with Redis caching in FastAPI"
    assert check_text_grounded(candidate, [source], VOCAB) == []


def test_reports_numbers_then_skills() -> None:
    problems = check_text_grounded(
        "Cut latency 45% since 2021 with Redis and Kafka", ["Cut latency 40% with Redis"], VOCAB
    )
    assert problems == [
        "number '45%' is not in the source",
        "number 'year:2021' is not in the source",
        "skill 'Apache Kafka' is not in the source",
    ]


def test_any_source_may_support_a_fact() -> None:
    sources = ["Built APIs in Go", "Served 300+ dispatchers", "Joined in 2021"]
    assert (
        check_text_grounded("Since 2021, built Go APIs for 300 dispatchers", sources, VOCAB) == []
    )


def test_no_sources_means_nothing_is_grounded() -> None:
    assert check_text_grounded("Led three Python teams", [], VOCAB) == [
        "number '3' is not in the source",
        "skill 'Python' is not in the source",
    ]


def test_skill_aliases_match_across_texts() -> None:
    assert check_text_grounded("Deployed on k8s", ["Ran on Kubernetes"], VOCAB) == []


def test_profile_vocab_catches_custom_skills() -> None:
    vocab = VOCAB.extend(["Typst"])
    assert check_text_grounded("Rendered with Typst", ["Rendered PDFs"], vocab) == [
        "skill 'Typst' is not in the source"
    ]


def test_skill_alias_with_digits_is_compared_as_a_skill() -> None:
    assert check_text_grounded("Hosted on EC2", ["Hosted on S3"], VOCAB) == [
        "skill 'Amazon EC2' is not in the source"
    ]
