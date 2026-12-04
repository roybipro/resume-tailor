"""Fake-provider handler for JD analysis: parses the prompt, runs the heuristic extractor."""

import re
from typing import Any

from app.jd.heuristic import analyze_heuristic
from app.llm.base import LLMError, Message
from app.llm.fake import register_fake_handler
from app.schemas.jd import JDAnalysis

_BLOCK = re.compile(r"<<<JD_DATA (\w+)>>>\n(.*?)\n<<<END_JD_DATA \1>>>", re.DOTALL)
_HINTS = re.compile(r"\A(?:Title hint: ([^\n]*)\n)(?:Company hint: ([^\n]*)\n)(.*)\Z", re.DOTALL)


def jd_handler(system: str, messages: list[Message]) -> dict[str, Any]:
    first = messages[0].content
    block = _BLOCK.search(first)
    if block is None:
        raise LLMError("fake JD handler: no JD data block in the prompt")
    inner = _HINTS.match(block.group(2))
    if inner is None:
        raise LLMError("fake JD handler: malformed JD data block")
    title, company, body = inner.groups()
    result = analyze_heuristic(body, title=title.strip() or None, company=company.strip() or None)
    return result.model_dump()


register_fake_handler(JDAnalysis, jd_handler)
