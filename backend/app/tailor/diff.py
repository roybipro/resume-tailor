"""Word-level diff between a bullet's original text and its tailored text (FR-9).

Tokens keep punctuation and whitespace, so the ops are lossless: joining the ``equal`` and
``delete`` ops gives back the original, joining ``equal`` and ``insert`` gives the tailored text.
"""

import re
from difflib import SequenceMatcher
from typing import Literal

from pydantic import BaseModel

DiffKind = Literal["equal", "insert", "delete"]

_TOKEN = re.compile(r"\w+|\s+|[^\w\s]")


class DiffOp(BaseModel):
    op: DiffKind
    text: str


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text)


def diff_words(original: str, tailored: str) -> list[DiffOp]:
    """Word-level ops turning ``original`` into ``tailored``.

    Whitespace between two changed spans is folded into the change so a rewritten phrase shows
    as one deletion and one insertion instead of word-by-word confetti."""
    a, b = tokenize(original), tokenize(tailored)
    # Each segment: [is_equal, original_text, tailored_text]
    segments: list[list[object]] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        segments.append([tag == "equal", "".join(a[i1:i2]), "".join(b[j1:j2])])
    for k, seg in enumerate(segments):
        if (
            seg[0]
            and 0 < k < len(segments) - 1
            and not segments[k - 1][0]
            and not segments[k + 1][0]
            and not str(seg[1]).strip()
        ):
            seg[0] = False
    merged: list[list[object]] = []
    for seg in segments:
        if merged and merged[-1][0] == seg[0]:
            merged[-1][1] = str(merged[-1][1]) + str(seg[1])
            merged[-1][2] = str(merged[-1][2]) + str(seg[2])
        else:
            merged.append(list(seg))
    ops: list[DiffOp] = []
    for equal, old, new in merged:
        if equal:
            ops.append(DiffOp(op="equal", text=str(old)))
            continue
        if old:
            ops.append(DiffOp(op="delete", text=str(old)))
        if new:
            ops.append(DiffOp(op="insert", text=str(new)))
    return ops
