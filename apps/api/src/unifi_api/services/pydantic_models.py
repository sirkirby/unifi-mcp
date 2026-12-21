"""Re-exported / wrapper Pydantic models for REST routes.

The Page wrapper matches the canonical pagination envelope returned by
list endpoints: {items, next_cursor, render_hint}. REST routes use
``response_model=Page[to_pydantic_model(SomeType)]``.
"""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import ConfigDict
from unifi_core.core_model import CoreModel

T = TypeVar("T")


class Page(CoreModel, Generic[T]):
    model_config = ConfigDict(extra="allow")
    items: list[T]
    next_cursor: str | None = None
    render_hint: dict | None = None


class Detail(CoreModel, Generic[T]):
    """Single-resource detail envelope: {data, render_hint}.

    Mirrors what detail handlers return and lets ``response_model=Detail[ItemModel]``
    project the underlying type into OpenAPI.
    """

    model_config = ConfigDict(extra="allow")
    data: T
    render_hint: dict | None = None
