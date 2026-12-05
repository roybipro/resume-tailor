"""Fake-provider handler for cover letters: a deterministic, well-behaved "LLM".

It parses the two data blocks of the cover prompt, ranks the bullet sources by overlap with the
job's terms (stable) and restates the top ones in the first person: "Built X" -> "I built X."
(only when the bullet starts with a past-tense verb; otherwise the bullet text verbatim). It
never adds a word, number or skill, so every sentence passes the verifier.
"""

import json
from typing import Any

from app.cover.prompts import JOB_BLOCK, SOURCE_BLOCK, block_pattern
from app.cover.schemas import LLMCoverOutput
from app.llm.base import LLMError, Message
from app.llm.fake import register_fake_handler
from app.tailor.retrieval import tokenize

FAKE_SENTENCES = 5
_IRREGULAR_PAST = frozenset({"built", "cut", "made", "wrote", "ran", "won", "taught", "led"})
_SOURCE_RE = block_pattern(SOURCE_BLOCK)
_JOB_RE = block_pattern(JOB_BLOCK)


def first_person(text: str) -> str:
    """``"Built X"`` -> ``"I built X."``; other texts verbatim, with a final period."""
    text = text.strip()
    first, sep, rest = text.partition(" ")
    if (
        sep
        and first.isalpha()
        and first[1:].islower()
        and (first.lower().endswith("ed") or first.lower() in _IRREGULAR_PAST)
    ):
        text = f"I {first.lower()} {rest}"
    return text if text[-1:] in ".!?" else text + "."


def _block(pattern: Any, content: str, name: str) -> dict[str, Any]:
    match = pattern.search(content)
    if match is None:
        raise LLMError(f"fake cover handler: no {name} block in the prompt")
    data = json.loads(match.group(2))
    if not isinstance(data, dict):
        raise LLMError(f"fake cover handler: malformed {name} block")
    return data


def _job_terms(job: dict[str, Any]) -> set[str]:
    texts: list[str] = [str(job.get("title", ""))]
    for key in ("must_haves", "nice_to_haves"):
        for req in job.get(key, []):
            texts.append(str(req.get("text", "")))
            texts.extend(str(s) for s in req.get("skills", []))
    texts.extend(str(t) for t in job.get("responsibilities", []))
    texts.extend(str(k) for k in job.get("keywords", []))
    return {t for text in texts for t in tokenize(text)}


def cover_handler(system: str, messages: list[Message]) -> dict[str, Any]:
    content = messages[0].content
    sources = _block(_SOURCE_RE, content, SOURCE_BLOCK).get("sources", [])
    terms = _job_terms(_block(_JOB_RE, content, JOB_BLOCK))
    bullets = [s for s in sources if s.get("kind") == "bullet" and s.get("texts")]
    ranked = sorted(
        enumerate(bullets),
        key=lambda p: (-len(terms & set(tokenize(p[1]["texts"][0]))), p[0]),
    )
    sentences = [
        {
            "source_ids": [source["id"]],
            "text": first_person(source["texts"][0]),
            "new_paragraph": i == 3,
        }
        for i, (_, source) in enumerate(ranked[:FAKE_SENTENCES])
    ]
    if not sentences:
        summary = next((s for s in sources if s.get("kind") == "summary"), None)
        if summary is None:
            raise LLMError("fake cover handler: nothing to cite")
        sentences = [{"source_ids": [summary["id"]], "text": summary["texts"][0]}]
    return {"sentences": sentences}


register_fake_handler(LLMCoverOutput, cover_handler)
