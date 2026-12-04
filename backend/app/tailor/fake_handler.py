"""Fake-provider handler for tailoring: a deterministic, well-behaved "LLM".

It parses the two data blocks of the tailoring prompt and returns a plausible
:class:`LLMTailorOutput`: it keeps the pre-selected candidates, reorders each entry's bullets by
overlap with the job's terms (stable), and lightly rephrases a bullet only by swapping its
leading verb for a synonym from :data:`VERB_SYNONYMS` - never touching numbers or skills, so
grounding passes. The profile summary, when present, is returned unchanged citing ``summary``.
"""

import json
from typing import Any

from app.llm.base import LLMError, Message
from app.llm.fake import register_fake_handler
from app.schemas.tailored import LLMTailorOutput
from app.tailor.prompts import JOB_BLOCK, PROFILE_BLOCK, block_pattern
from app.tailor.retrieval import tokenize

VERB_SYNONYMS: dict[str, str] = {
    "Built": "Developed",
    "Created": "Developed",
    "Wrote": "Developed",
    "Helped": "Supported",
    "Used": "Applied",
}
"""Leading-verb swaps the fake model makes ("light, safe rephrasing")."""

_LLM_TEXT_MAX = 500
_SUMMARY_MAX = 600
_PROFILE_RE = block_pattern(PROFILE_BLOCK)
_JOB_RE = block_pattern(JOB_BLOCK)


def light_rephrase(text: str) -> str:
    first, sep, rest = text.partition(" ")
    swap = VERB_SYNONYMS.get(first)
    return f"{swap}{sep}{rest}" if swap and sep else text


def _job_terms(job: dict[str, Any]) -> set[str]:
    texts: list[str] = [job.get("title", "")]
    for key in ("must_haves", "nice_to_haves"):
        for req in job.get(key, []):
            texts.append(req.get("text", ""))
            texts.extend(req.get("skills", []))
    texts.extend(job.get("responsibilities", []))
    texts.extend(job.get("keywords", []))
    return {t for text in texts for t in tokenize(str(text))}


def _block(pattern: Any, content: str, name: str) -> dict[str, Any]:
    match = pattern.search(content)
    if match is None:
        raise LLMError(f"fake tailor handler: no {name} block in the prompt")
    data = json.loads(match.group(2))
    if not isinstance(data, dict):
        raise LLMError(f"fake tailor handler: malformed {name} block")
    return data


def tailor_handler(system: str, messages: list[Message]) -> dict[str, Any]:
    content = messages[0].content
    candidates = _block(_PROFILE_RE, content, PROFILE_BLOCK)
    terms = _job_terms(_block(_JOB_RE, content, JOB_BLOCK))

    sections: list[dict[str, Any]] = []
    for section in candidates.get("sections", []):
        entries: list[dict[str, Any]] = []
        for entry in section.get("entries", []):
            bullets = [b for b in entry.get("bullets", []) if len(b["text"]) <= _LLM_TEXT_MAX]
            ranked = sorted(
                enumerate(bullets),
                key=lambda p: (-len(terms & set(tokenize(p[1]["text"]))), p[0]),
            )
            out: dict[str, Any] = {"source_entry_id": entry["source_entry_id"]}
            if ranked:
                out["bullets"] = [
                    {"source_bullet_id": b["id"], "text": light_rephrase(b["text"])}
                    for _, b in ranked
                ]
            if entry.get("skills"):
                out["skills"] = list(entry["skills"])
            entries.append(out)
        sections.append({"kind": section["kind"], "entries": entries})

    result: dict[str, Any] = {"sections": sections}
    summary = candidates.get("profile_summary")
    if isinstance(summary, dict) and 0 < len(summary.get("text", "")) <= _SUMMARY_MAX:
        result["summary"] = {"text": summary["text"], "source_ids": [summary["id"]]}
    return result


register_fake_handler(LLMTailorOutput, tailor_handler)
