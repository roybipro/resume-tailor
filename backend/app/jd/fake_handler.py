"""Fake-provider handler for JD analysis: parses the prompt, runs the heuristic extractor."""

import re
from typing import Any

from app.jd.heuristic import analyze_heuristic
from app.llm.base import LLMError, Message
from app.llm.fake import register_fake_handler
from app.schemas.jd import JDAnalysis

_BLOCK = re.compile(r"<<<JD_DATA (\w+)>>>\n(.*?)\n<<<END_JD_DATA \1>>>", re.DOTALL)
_HINT = re.compile(r"^(Title|Company) hint: (.*)$", re.MULTILINE)


def jd_handler(system: str, messages: list[Message]) -> dict[str, Any]:
    first = messages[0].content
    block = _BLOCK.search(first)
    if block is None:
        raise LLMError("fake JD handler: no JD data block in the prompt")
    hints = {k: v.strip() for k, v in _HINT.findall(first)}
    result = analyze_heuristic(
        block.group(2), title=hints.get("Title") or None, company=hints.get("Company") or None
    )
    return result.model_dump()


register_fake_handler(JDAnalysis, jd_handler)
