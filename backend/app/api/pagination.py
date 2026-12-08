"""Shared ``limit`` / ``offset`` query parameters for list endpoints.

Responses stay plain JSON lists; the total number of matching rows is returned in the
``X-Total-Count`` header (exposed to browsers through CORS).
"""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Query, Response

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
TOTAL_COUNT_HEADER = "X-Total-Count"


@dataclass(frozen=True)
class Page:
    limit: int
    offset: int


def page_params(
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page:
    return Page(limit, offset)


PageParams = Annotated[Page, Depends(page_params)]


def set_total_count(response: Response, total: int) -> None:
    response.headers[TOTAL_COUNT_HEADER] = str(total)
