"""The base for Core's pydantic models, and the one value-free way to describe their failures.

``str(ValidationError)`` quotes what was submitted (``input_value=...``,
truncated near fifty characters), so a credential typed into the wrong field
would otherwise reach a tool result, an HTTP body, a log line or a chained
traceback. Every Core model inherits ``hide_input_in_errors``, and every surface
that turns a validation failure into text goes through :func:`value_free_errors`
or :func:`describe_validation_failure`: location, message and type, never the
input, its context or a documentation URL.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

__all__ = ["CoreModel", "describe_validation_failure", "value_free_errors"]


class CoreModel(BaseModel):
    """Root of every Core pydantic model: its validation errors never carry the submitted input.

    A subclass's own ``model_config`` merges with this one, so it keeps
    ``hide_input_in_errors`` unless it sets the key itself.
    """

    model_config = ConfigDict(hide_input_in_errors=True)


# Error types whose pydantic message embeds text taken from the input (a
# discriminator tag, a parser's view of the characters, an exception's text).
# They are restated from the schema side only.
_SCHEMA_SIDE_MESSAGES: dict[str, str] = {
    "union_tag_invalid": "Input tag does not match any of the expected tags: {expected_tags}",
    "uuid_parsing": "Input should be a valid UUID",
    "get_attribute_error": "Error extracting attribute",
    "iteration_error": "Error iterating over object",
    "mapping_type": "Input should be a valid mapping",
    "datetime_object_invalid": "Invalid datetime object",
    "timezone_offset": "Timezone offset of {tz_expected} required",
    "bytes_invalid_encoding": "Data should be valid {encoding}",
}


def _message(item: Mapping[str, Any]) -> str:
    template = _SCHEMA_SIDE_MESSAGES.get(str(item.get("type", "")))
    if template is None:
        return str(item.get("msg", "invalid value"))
    try:
        return template.format(**(item.get("ctx") or {}))
    except (KeyError, IndexError, ValueError):
        return template.split("{", 1)[0].rstrip(": ")


def value_free_errors(errors: ValidationError | Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each problem as ``loc``, ``msg`` and ``type``; never ``input``, ``ctx`` or ``url``.

    Takes a ``ValidationError`` or an already-listed ``errors()`` sequence (such
    as FastAPI's ``RequestValidationError.errors()``).
    """
    items = errors.errors(include_url=False) if isinstance(errors, ValidationError) else errors
    return [
        {"type": str(item.get("type", "")), "loc": tuple(item.get("loc", ())), "msg": _message(item)} for item in items
    ]


def describe_validation_failure(errors: ValidationError | Iterable[Mapping[str, Any]]) -> str:
    """``field.path: message`` for each problem, joined by ``; ``. The submitted value is never quoted."""
    problems = []
    for item in value_free_errors(errors):
        where = ".".join(str(part) for part in item["loc"])
        message = item["msg"].removeprefix("Value error, ")
        problems.append(f"{where}: {message}" if where else message)
    return "; ".join(problems) or "invalid value"
