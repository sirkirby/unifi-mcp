"""Bounded, read-only incident evidence collection shared by every product.

Product collectors (``unifi_core.network.incident_collection`` and
``unifi_core.protect.incident_collection``) plan their sources and read each
one through :func:`read_source_pages`, which checks the evidence set's
budgets before every read. :func:`combine_incident_evidence` merges evidence
sets for one window into one set and keeps every source's own outcome, and
:func:`evidence_from_console` labels a set with the console it was read from
so that sets from different consoles combine.

Nothing here performs controller I/O: collectors pass page readers bound to
manager read methods. Budgets (see ``docs/incident-evidence.md``):

- ``window``: a requested window longer than ``window_seconds`` is not read.
- ``events``: every row a request returns counts, including rows outside the
  window or later removed by an exact-identifier filter. A read never asks
  for more rows than remain.
- ``calls``: every HTTP request a read sends, including the API-version
  probe and retries (see ``unifi_core.request_budget``); a request the
  budget cannot pay for is refused before it is sent.
- ``elapsed``: wall time across reads, including waiting for the manager's
  connection; a read still running when the budget runs out is cancelled.

A budget that stops collection is reported exhausted, the source it stopped
is ``partial`` (or ``not_attempted`` if it returned nothing), and every
source after it is ``not_attempted``.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, TypeVar, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from unifi_core.core_model import CoreModel, value_free_errors
from unifi_core.incident_evidence import (
    BudgetKind,
    BudgetLimits,
    Budgets,
    BudgetUsage,
    EvidenceRecord,
    FailureKind,
    IncidentEvidence,
    MappingAssertion,
    MappingOutcome,
    MappingStatus,
    SourceEvidence,
    SourceFailure,
    TimeWindow,
    assemble_incident_evidence,
    canonical_json,
    content_identity,
    failure_from_exception,
    validate_incident_evidence,
    version_identity,
)
from unifi_core.request_budget import RequestBudgetSpent, charging_requests
from unifi_core.source_page import SourcePage
from unifi_core.targeting.model import is_console_handle

MAX_WINDOW_SECONDS = 30 * 24 * 3600
MAX_EVENTS = 10_000
MAX_CALLS = 100
MAX_ELAPSED_MS = 120_000
MAX_FILTER_IDS = 50
# Every assertion is returned with the evidence, so the count bounds its size.
MAX_MAPPINGS = 20
# Labels are repeated in every source's scope and mapping identifiers with
# every assertion and mapped record, so their length and characters bound the
# evidence view as the counts above do: a control character, quote or
# backslash costs several tokens once escaped in JSON. Identifiers are never
# cut to fit; they are refused.
MAX_LABEL_LENGTH = 128
MAX_MAPPING_ID_LENGTH = 64
_UNLABELLED = re.compile(r'[\x00-\x1f\x7f"\\]')
LABEL_RULE = "without control characters, quotes or backslashes"

DEFAULT_WINDOW_SECONDS = 24 * 3600
DEFAULT_EVENTS = 1_000
DEFAULT_CALLS = 20
DEFAULT_ELAPSED_MS = 30_000

#: The failure of a source a budget kept from being read at all.
BUDGET_EXHAUSTED = SourceFailure(kind=FailureKind.BUDGET_EXHAUSTED)
_NOT_EVALUATED = MappingOutcome(status=MappingStatus.NOT_EVALUATED)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Request
# ---------------------------------------------------------------------------


def is_label(value: Any, max_length: int = MAX_LABEL_LENGTH) -> bool:
    """Whether ``value`` is 1 to ``max_length`` characters with no control character, quote or backslash."""
    return isinstance(value, str) and 0 < len(value) <= max_length and not _UNLABELLED.search(value)


def require_label(name: str, value: Any, max_length: int = MAX_LABEL_LENGTH) -> str:
    """Return ``value`` if it is a label, else raise ``ValueError`` naming ``name`` and the rule, never the value.

    For labels that reach the evidence from configuration or a route rather
    than a request model, such as the Network site recorded in each source's
    scope.
    """
    if not is_label(value, max_length):
        raise ValueError(f"{name}: must be 1-{max_length} characters {LABEL_RULE}")
    return value


def parse_window_bound(value: Any, name: str) -> datetime:
    """Parse an ISO 8601 window bound that states its UTC offset.

    A bound without an offset is ambiguous, so it is rejected rather than
    assumed to be UTC. The rejected value is never echoed.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be an ISO 8601 timestamp with a UTC offset, for example 2026-08-08T12:00:00Z")
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        raise ValueError(
            f"{name} must be an ISO 8601 timestamp with a UTC offset, for example 2026-08-08T12:00:00Z"
        ) from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{name} needs an explicit UTC offset (Z or +HH:MM); without one the time is ambiguous")
    return parsed


class IncidentCollectionRequest(CoreModel):
    """Arguments shared by every product's incident evidence collection.

    Adapters build the product subclass from caller input; the collector
    reads only what it describes.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    start: str = Field(description="Window start, ISO 8601 with a UTC offset (inclusive).")
    end: str = Field(description="Window end, ISO 8601 with a UTC offset (exclusive).")
    location_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_LABEL_LENGTH,
        description="Caller's label for the investigated location, recorded in each source's scope.",
    )
    max_window_seconds: int = Field(default=DEFAULT_WINDOW_SECONDS, ge=1, le=MAX_WINDOW_SECONDS)
    max_events: int = Field(default=DEFAULT_EVENTS, ge=1, le=MAX_EVENTS)
    max_calls: int = Field(default=DEFAULT_CALLS, ge=1, le=MAX_CALLS)
    max_elapsed_ms: int = Field(default=DEFAULT_ELAPSED_MS, ge=1, le=MAX_ELAPSED_MS)
    mappings: tuple[MappingAssertion, ...] | None = Field(
        default=None,
        max_length=MAX_MAPPINGS,
        description="Explicit exact-identifier assertions records are mapped against; never inferred.",
    )

    @field_validator("location_id")
    @classmethod
    def _label(cls, value: str | None) -> str | None:
        if value is not None and not is_label(value):
            raise ValueError(f"location_id must be 1-{MAX_LABEL_LENGTH} characters {LABEL_RULE}")
        return value

    @field_validator("mappings")
    @classmethod
    def _identifiers(cls, value: tuple[MappingAssertion, ...] | None) -> tuple[MappingAssertion, ...] | None:
        refs = [ref for assertion in value or () for ref in (assertion.entity, assertion.target)]
        if any(not is_label(ref.id, MAX_MAPPING_ID_LENGTH) for ref in refs):
            raise ValueError(f"mapping identifiers must be 1-{MAX_MAPPING_ID_LENGTH} characters {LABEL_RULE}")
        # Records are mapped by identity alone, so an assertion states no role.
        if any(ref.role is not None for ref in refs):
            raise ValueError("mapping assertions identify entities by kind, id_kind and id only; omit role")
        return value

    @model_validator(mode="after")
    def _window(self) -> IncidentCollectionRequest:
        start = parse_window_bound(self.start, "start")
        end = parse_window_bound(self.end, "end")
        if start >= end:
            raise ValueError("start must be before end")
        return self

    @property
    def window(self) -> TimeWindow:
        return TimeWindow.from_datetimes(parse_window_bound(self.start, "start"), parse_window_bound(self.end, "end"))

    @property
    def limits(self) -> BudgetLimits:
        return BudgetLimits(
            window_seconds=self.max_window_seconds,
            events=self.max_events,
            calls=self.max_calls,
            elapsed_ms=self.max_elapsed_ms,
        )

    @property
    def window_exhausted(self) -> bool:
        return self.max_window_seconds < self.window.duration_seconds


def _model_in(annotation: Any) -> type[BaseModel] | None:
    """The pydantic model an annotation holds (directly, optionally, or in a tuple/list)."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    for argument in get_args(annotation):
        found = _model_in(argument)
        if found is not None:
            return found
    return None


def _declared_location(location: tuple[Any, ...], model: type[BaseModel] | None) -> str:
    """The location up to its first part that is neither a declared field nor an index.

    An undeclared key (an extra mapping field, say) is caller input, so it is
    never echoed.
    """
    parts: list[str] = []
    current = model
    for part in location:
        if isinstance(part, int):
            parts.append(str(part))
            continue
        if current is None or not isinstance(part, str) or part not in current.model_fields:
            break
        parts.append(part)
        current = _model_in(current.model_fields[part].annotation)
    return ".".join(parts) or "request"


def describe_validation_error(error: ValidationError, model: type[BaseModel] | None = None) -> str:
    """Field and reason for each problem, without rejected values or undeclared keys.

    ``model`` is the model validated; locations are reported only through its
    declared fields and list indexes. Without it, only the location's leading
    indexes and identifiers before an ``extra_forbidden`` key are kept.
    """
    problems = []
    for item in value_free_errors(error):
        location = tuple(item.get("loc", ()))
        if model is None and item.get("type") == "extra_forbidden":
            location = location[:-1]
        reported = _declared_location(location, model) if model is not None else ".".join(map(str, location))
        message = str(item.get("msg", "invalid value")).removeprefix("Value error, ")
        problems.append(f"{reported or 'request'}: {message}")
    return "; ".join(problems) or "invalid request"


# ---------------------------------------------------------------------------
# Budgets
# ---------------------------------------------------------------------------


class _ReadCharge:
    """The request charge installed for one read; inert once the read is over."""

    def __init__(self, meter: BudgetMeter) -> None:
        self._meter = meter
        self._attempts = 0
        self._open = True

    def __call__(self) -> None:
        if not self._open:
            return
        self._attempts += 1
        if self._attempts == 1:
            return
        if self._meter.calls >= self._meter.limits.calls:
            raise RequestBudgetSpent("call budget spent")
        self._meter.calls += 1

    def close(self) -> None:
        self._open = False


class BudgetMeter:
    """Usage of one collection's call, event and elapsed budgets."""

    def __init__(self, limits: BudgetLimits, *, clock: Callable[[], float] | None = None) -> None:
        self.limits = limits
        self._clock = clock or time.monotonic
        self._started = self._clock()
        self._stopped_ms: int | None = None
        self.events = 0
        self.calls = 0
        self._exhausted: set[BudgetKind] = set()

    def elapsed_ms(self) -> int:
        if self._stopped_ms is not None:
            return self._stopped_ms
        return max(0, int((self._clock() - self._started) * 1000))

    def remaining_events(self) -> int:
        return max(0, self.limits.events - self.events)

    def remaining_seconds(self) -> float:
        return max(0.0, self.limits.elapsed_ms / 1000 - (self._clock() - self._started))

    def blocking(self) -> BudgetKind | None:
        """Record and return the budget that forbids another read, if any."""
        used = {
            BudgetKind.CALLS: (self.calls, self.limits.calls),
            BudgetKind.EVENTS: (self.events, self.limits.events),
            BudgetKind.ELAPSED: (self.elapsed_ms(), self.limits.elapsed_ms),
        }
        spent = [kind for kind, (value, limit) in used.items() if value >= limit]
        self._exhausted.update(spent)
        return spent[0] if spent else None

    def exhaust(self, kind: BudgetKind) -> None:
        self._exhausted.add(kind)

    def read_charge(self) -> _ReadCharge:
        """Charge one read: one call now, and one more for each request after its first.

        A read is charged its first call even if it sends nothing (a fake
        reader, or an acquisition that failed), so a read can never be free.
        Later requests are refused with ``RequestBudgetSpent`` once the call
        budget is spent. Close the charge when the read ends: a background
        task started during the read inherits it and must not keep charging.
        """
        self.calls += 1
        return _ReadCharge(self)

    def stop(self) -> None:
        """Freeze elapsed usage at the end of reading."""
        if self._stopped_ms is None:
            self._stopped_ms = self.elapsed_ms()

    def budgets(self, *, window_exhausted: bool) -> Budgets:
        exhausted = set(self._exhausted)
        elapsed = self.elapsed_ms()
        if BudgetKind.ELAPSED in exhausted:
            # A read cancelled at the deadline used the whole budget.
            elapsed = max(elapsed, self.limits.elapsed_ms)
        for kind, used, limit in (
            (BudgetKind.EVENTS, self.events, self.limits.events),
            (BudgetKind.CALLS, self.calls, self.limits.calls),
            (BudgetKind.ELAPSED, elapsed, self.limits.elapsed_ms),
        ):
            if used > limit:
                exhausted.add(kind)
        if window_exhausted:
            exhausted.add(BudgetKind.WINDOW)
        return Budgets(
            limits=self.limits,
            usage=BudgetUsage(events=self.events, calls=self.calls, elapsed_ms=elapsed),
            exhausted=tuple(sorted(exhausted, key=lambda kind: kind.value)),
        )


# ---------------------------------------------------------------------------
# Reading one source
# ---------------------------------------------------------------------------

PageReader = Callable[[int, int], Awaitable[SourcePage]]
"""``(offset, limit) -> SourcePage``: one manager page read."""

T = TypeVar("T")


def acquire_once(source: T | Callable[[], Awaitable[T]], read_method: str) -> Callable[[], Awaitable[T]]:
    """A getter for a manager, or for one acquired on first use and then reused.

    Adapters may pass how to acquire the manager instead of the manager, so
    acquisition (connecting, logging in) happens inside the first read: it is
    bounded by the elapsed budget, and a failure becomes that source's
    classified failure. A failed acquisition is not retried.
    """
    if hasattr(source, read_method):

        async def ready() -> T:
            return source  # type: ignore[return-value]

        return ready
    acquire: Callable[[], Awaitable[T]] = source  # type: ignore[assignment]
    outcome: list[Any] = []

    async def acquired() -> T:
        if not outcome:
            try:
                outcome.append(await acquire())
            except Exception as exc:  # noqa: BLE001 - classified by the read that awaited it
                outcome.append(exc)
        if isinstance(outcome[0], Exception):
            raise outcome[0]
        return outcome[0]

    return acquired


@dataclass(frozen=True)
class SourceRead:
    """What bounded page reads of one source returned and how they ended."""

    # Every page merged into one; None when no read returned.
    page: SourcePage | None
    # The read that failed, when one did.
    failure: SourceFailure | None
    # A budget stopped reading before the source showed its end.
    budget_stopped: bool
    # Sum of the limits sent across reads.
    requested: int
    started_at: datetime
    finished_at: datetime

    def evidence_failure(self) -> SourceFailure | None:
        """The failure to report for a source that produced no page."""
        if self.page is not None:
            return self.failure
        return self.failure or BUDGET_EXHAUSTED


def _source_ended(page: SourcePage, seen: int) -> bool:
    if page.has_more is False:
        return True
    if page.has_more is True:
        return False
    return page.total_reported is not None and not page.post_filtered and seen >= page.total_reported


def _aligned_limit(offset: int, limit: int) -> int:
    """The largest page size up to ``limit`` that ``offset`` is a whole number of pages of."""
    return next(size for size in range(limit, 0, -1) if offset % size == 0)


def _intersect(windows: list[tuple[int, int] | None]) -> tuple[int, int] | None:
    if not windows or any(window is None for window in windows):
        return None
    return max(w[0] for w in windows), min(w[1] for w in windows)  # type: ignore[index]


def _merge_pages(pages: list[SourcePage], *, ended: bool) -> SourcePage:
    """One page describing consecutive reads of one source.

    A single read keeps what its source proved. Across several offset reads
    nothing proves the population held still: an event inserted or removed
    between reads shifts every later offset, so a row can be skipped while
    totals stay equal (and Protect reports none). Neither product offers a
    snapshot or cursor, so a multi-read source never claims its end; its
    truncation is ``unknown``. This is decided before any exact-identifier
    filter, which could hide the duplicates that betray movement. The queried
    window is the part every read covered.
    """
    last = pages[-1]
    if len(pages) > 1:
        has_more, total = (True if last.has_more is True else None), None
    elif ended:
        has_more, total = False, last.total_reported
    else:
        has_more, total = last.has_more, last.total_reported
    caps = [page.cap for page in pages]
    paths = {page.api_path for page in pages}
    return SourcePage(
        rows=[row for page in pages for row in page.rows],
        has_more=has_more,
        total_reported=total,
        offset=pages[0].offset,
        cap=None if any(cap is None for cap in caps) else sum(caps),  # type: ignore[misc]
        api_path=pages[0].api_path if len(paths) == 1 else None,
        submitted_window_ms=_intersect([page.submitted_window_ms for page in pages]),
        post_filtered=any(page.post_filtered for page in pages),
    )


async def read_source_pages(
    read: PageReader,
    meter: BudgetMeter,
    *,
    page_size: int,
    paged: bool = True,
    aligned: bool = False,
    now: Callable[[], datetime] = utc_now,
) -> SourceRead:
    """Read one source page by page while every budget allows another request.

    Each read is charged one call up front; any further request it sends
    (an API-version probe, a retry) is charged as it is attempted and refused
    once the call budget is spent. Reading stops when the source proves its
    end, when a read fails, or when a budget is spent. ``paged=False`` reads a
    source that has no offset exactly once; ``aligned`` keeps every offset a
    whole number of pages, for sources that page by number.
    """
    started_at = now()
    pages: list[SourcePage] = []
    failure: SourceFailure | None = None
    stopped = ended = False
    requested = offset = 0
    while True:
        if meter.blocking() is not None:
            stopped = True
            break
        limit = min(page_size, meter.remaining_events())
        if aligned:
            limit = _aligned_limit(offset, limit)
        requested += limit
        deadline = asyncio.timeout(meter.remaining_seconds())
        charge = meter.read_charge()
        try:
            with charging_requests(charge):
                async with deadline:
                    page = await read(offset, limit)
        except RequestBudgetSpent:
            meter.exhaust(BudgetKind.CALLS)
            stopped = True
            break
        except TimeoutError as exc:
            if deadline.expired():
                meter.exhaust(BudgetKind.ELAPSED)
                stopped = True
            else:
                failure = failure_from_exception(exc)
            break
        except Exception as exc:  # noqa: BLE001 - classified into evidence, never re-raised
            failure = failure_from_exception(exc)
            break
        finally:
            charge.close()
        # Every row the request returned is charged, whatever the caller keeps.
        meter.events += len(page.rows)
        pages.append(page)
        seen = offset + len(page.rows)
        if _source_ended(page, seen):
            ended = True
            break
        if not paged or not page.rows:
            break
        offset = seen
    return SourceRead(
        page=_merge_pages(pages, ended=ended) if pages else None,
        failure=failure,
        budget_stopped=stopped and not ended,
        requested=requested,
        started_at=started_at,
        finished_at=now(),
    )


# ---------------------------------------------------------------------------
# Combining evidence sets
# ---------------------------------------------------------------------------


def _canonical(value: BaseModel) -> str:
    return json.dumps(value.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


def _combined_budgets(documents: list[IncidentEvidence], window: TimeWindow) -> Budgets:
    limits = BudgetLimits(
        window_seconds=min(doc.budgets.limits.window_seconds for doc in documents),
        events=sum(doc.budgets.limits.events for doc in documents),
        calls=sum(doc.budgets.limits.calls for doc in documents),
        elapsed_ms=sum(doc.budgets.limits.elapsed_ms for doc in documents),
    )
    usage = BudgetUsage(
        events=sum(doc.budgets.usage.events for doc in documents),
        calls=sum(doc.budgets.usage.calls for doc in documents),
        elapsed_ms=sum(doc.budgets.usage.elapsed_ms for doc in documents),
    )
    # A budget that stopped any one collection stopped the combined one, however
    # much of the summed limit the others left unused. ``window`` follows too:
    # the smallest window limit is below the duration exactly when one set's was.
    exhausted = {kind for doc in documents for kind in doc.budgets.exhausted}
    for kind, used, limit in (
        (BudgetKind.EVENTS, usage.events, limits.events),
        (BudgetKind.CALLS, usage.calls, limits.calls),
        (BudgetKind.ELAPSED, usage.elapsed_ms, limits.elapsed_ms),
    ):
        if used > limit:
            exhausted.add(kind)
    return Budgets(limits=limits, usage=usage, exhausted=tuple(sorted(exhausted, key=lambda kind: kind.value)))


def evidence_from_console(document: IncidentEvidence | Mapping[str, Any], console: str) -> IncidentEvidence:
    """Label an evidence set with the console it was read from, so sets from different consoles combine.

    A product names its sources the same on every console (``network.events``), so two consoles'
    sets for one window disagree about one source ID and cannot be combined as they are. A consumer
    that sent the request to ``console`` (a console handle) labels the set first: every source and
    record gets ``console`` as its scope's ``controller_id``, and every source ID gains it as a final
    ``.<console>`` segment. Record evidence IDs and conflict groups follow from the new source ID by
    the usual identity rules; their digests cover no scope, so nothing else changes.

    The label is the only addition and nothing a source reported is altered: a set whose scope
    already names a controller is refused, as is a name that is not a console handle or a source ID
    that would grow past the contract's length.
    """
    if not is_console_handle(console):
        raise ValueError("evidence is labelled with a console handle")
    doc = validate_incident_evidence(document)
    renamed: dict[str, str] = {}
    sources = []
    for source in doc.sources:
        if source.scope.controller_id is not None:
            raise ValueError(f"source {source.source_id} already names its controller")
        renamed[source.source_id] = f"{source.source_id}.{console}"
        sources.append(
            source.model_copy(
                update={
                    "source_id": renamed[source.source_id],
                    "scope": source.scope.model_copy(update={"controller_id": console}),
                }
            )
        )
    records: dict[str, list[EvidenceRecord]] = {source.source_id: [] for source in sources}
    for record in doc.records:
        moved = record.model_copy(
            update={
                "source_id": renamed[record.source_id],
                "provenance": record.provenance.model_copy(
                    update={"scope": record.provenance.scope.model_copy(update={"controller_id": console})}
                ),
                "mapping": _NOT_EVALUATED,
            }
        )
        base = moved.identity_base()
        if base is None:
            identity = {"evidence_id": content_identity(moved.source_id, moved.digest()), "conflict_group": None}
        elif record.conflict_group is None:
            identity = {"evidence_id": base, "conflict_group": None}
        else:
            identity = {"evidence_id": version_identity(base, moved.digest()), "conflict_group": base}
        records[moved.source_id].append(moved.model_copy(update=identity))
    try:
        sources = [type(source).model_validate(source.model_dump(mode="python", round_trip=True)) for source in sources]
    except ValidationError:
        raise ValueError(f"a source ID labelled with console {console} is too long") from None
    labelled = assemble_incident_evidence(
        requested_window=doc.requested_window,
        budgets=doc.budgets,
        sources=[SourceEvidence(source=source, records=tuple(records[source.source_id])) for source in sources],
        mappings=doc.mappings,
    )
    # Every record is checked again against its new source and identity.
    return validate_incident_evidence(labelled)


def combine_incident_evidence(documents: Iterable[IncidentEvidence | Mapping[str, Any]]) -> IncidentEvidence:
    """Merge evidence sets for one requested window into one validated set.

    Pure and order-independent; identical sets count once. Every source keeps its own outcome, failure,
    partial reasons and coverage. A source ID that appears in more than one
    set must describe the same source and records, or the sets conflict.
    Mapping assertions are the union of every set's assertions, and each
    record's mapping is resolved again against them (``None`` only when no
    set carried assertions).

    Budgets add up: limits and usage are summed, except ``window_seconds``,
    which is the smallest limit. ``exhausted`` is the union of every set's
    exhausted kinds, so combining never hides exhaustion, even when the
    summed usage is below the summed limit.
    """
    # The same set passed twice is one collection, not two budgets' worth.
    unique = {canonical_json(document): document for document in documents}
    docs = [validate_incident_evidence(unique[key]) for key in sorted(unique)]
    if not docs:
        raise ValueError("combining evidence needs at least one evidence set")
    window = docs[0].requested_window
    if any(doc.requested_window != window for doc in docs):
        raise ValueError("evidence sets can be combined only for the same requested window")

    sources: dict[str, SourceEvidence] = {}
    for doc in docs:
        records: dict[str, list[EvidenceRecord]] = {source.source_id: [] for source in doc.sources}
        for record in doc.records:
            records[record.source_id].append(record.model_copy(update={"mapping": _NOT_EVALUATED}))
        for source in doc.sources:
            item = SourceEvidence(source=source, records=tuple(records[source.source_id]))
            existing = sources.setdefault(source.source_id, item)
            if existing != item:
                raise ValueError(f"evidence sets disagree about source {source.source_id}")

    assertion_sets = [doc.mappings for doc in docs if doc.mappings is not None]
    mappings = None
    if assertion_sets:
        unique = {_canonical(assertion): assertion for assertions in assertion_sets for assertion in assertions}
        mappings = [unique[key] for key in sorted(unique)]

    return assemble_incident_evidence(
        requested_window=window,
        budgets=_combined_budgets(docs, window),
        sources=sources.values(),
        mappings=mappings,
    )
