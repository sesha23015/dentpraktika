"""Common HTTP representations for the pilot API."""

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field


MAX_HTTP_ID = 2**53 - 1


def read_url_id(value: object) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    raise ValueError("Expected a decimal integer in the URL")


JsonId = Annotated[int, Field(strict=True, ge=1, le=MAX_HTTP_ID)]
UrlId = Annotated[JsonId, BeforeValidator(read_url_id)]


class ErrorDetails(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetails
