"""Instance index for calendar synchronization.

A recurring meeting is described by one master ``VEVENT`` (the series) and
zero or more exception ``VEVENT`` components that share the same ``UID`` and
carry a ``RECURRENCE-ID`` pointing at the *original* occurrence they modify.
This module groups those components into a :class:`InstanceIndex` and turns
them into a stable index of meeting instances:

* The identity of an instance is its original occurrence time -- the
  ``RECURRENCE-ID`` of an exception, or the master's ``DTSTART`` for the
  first occurrence.  A rescheduled exception changes the effective meeting
  time (its own ``DTSTART``) but never the identity key.
* Several revisions of the same exception (same identity) are resolved
  version-aware: the highest ``SEQUENCE`` wins, then the newest
  ``DTSTAMP``, then the order in which the component was imported.  This is
  the "latest exception wins / later version overrides earlier one" rule.
* A ``STATUS:CANCELLED`` exception is a tombstone.  Re-importing the same
  calendar (or an older snapshot that does not contain the cancellation)
  never brings the instance back: the index is a merge store, not a rebuild
  of a flat component list.  Tombstones and full revision history can be
  serialized with :meth:`InstanceIndex.to_state` /
  :meth:`InstanceIndex.from_state` and restored in a later process.
* The original master component is always retained.  Every resolved
  :class:`Instance` exposes ``master``/``original_master`` and falls back to
  the master's properties (summary, location, description, ...) whenever an
  exception does not override them, so the master's other attributes stay
  traceable.

The module only depends on the standard library and :mod:`icalendar`.

Example
-------

The following example indexes a weekly meeting with one rescheduled
exception and one cancelled instance::

    >>> from datetime import datetime
    >>> from icalendar.instance_index import InstanceIndex
    >>> ics = (
    ...     "BEGIN:VCALENDAR\\n"
    ...     "VERSION:2.0\\n"
    ...     "BEGIN:VEVENT\\n"
    ...     "UID:standup@example.com\\n"
    ...     "DTSTAMP:20260101T000000Z\\n"
    ...     "DTSTART:20260105T090000\\n"
    ...     "DTEND:20260105T093000\\n"
    ...     "RRULE:FREQ=WEEKLY;BYDAY=MO\\n"
    ...     "SUMMARY:Daily standup\\n"
    ...     "LOCATION:Room 1\\n"
    ...     "SEQUENCE:1\\n"
    ...     "END:VEVENT\\n"
    ...     "BEGIN:VEVENT\\n"
    ...     "UID:standup@example.com\\n"
    ...     "DTSTAMP:20260102T000000Z\\n"
    ...     "RECURRENCE-ID:20260112T090000\\n"
    ...     "DTSTART:20260112T140000\\n"
    ...     "DTEND:20260112T143000\\n"
    ...     "SUMMARY:Daily standup (moved)\\n"
    ...     "SEQUENCE:2\\n"
    ...     "END:VEVENT\\n"
    ...     "BEGIN:VEVENT\\n"
    ...     "UID:standup@example.com\\n"
    ...     "DTSTAMP:20260103T000000Z\\n"
    ...     "RECURRENCE-ID:20260119T090000\\n"
    ...     "STATUS:CANCELLED\\n"
    ...     "SEQUENCE:3\\n"
    ...     "END:VEVENT\\n"
    ...     "END:VCALENDAR\\n"
    ... )
    >>> index = InstanceIndex.from_ics(ics)
    >>> moved = index.get_instance("standup@example.com", datetime(2026, 1, 12, 9, 0))
    >>> moved.original_start
    datetime.datetime(2026, 1, 12, 9, 0)
    >>> moved.start
    datetime.datetime(2026, 1, 12, 14, 0)
    >>> moved.summary
    'Daily standup (moved)'
    >>> moved.location
    'Room 1'
    >>> cancelled = index.get_instance(
    ...     "standup@example.com", datetime(2026, 1, 19, 9, 0)
    ... )
    >>> cancelled.cancelled
    True
    >>> [instance.original_start.day for instance in index.active_instances()]
    [5, 12]
    >>> report = index.import_ics(ics)  # second import is idempotent
    >>> report.duplicates_skipped
    3
    >>> len(index.cancelled_instances())
    1

"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Tuple,
    Union,
)

from icalendar.cal import Calendar, Event

__all__ = [
    "CalendarGroup",
    "CalendarSync",
    "EventIndex",
    "EventInstance",
    "EventSeries",
    "ImportReport",
    "Instance",
    "InstanceIdentity",
    "InstanceIndex",
    "InstanceKey",
    "InstanceRevision",
    "InstanceStore",
    "MeetingIndex",
    "MeetingInstance",
    "MeetingSeries",
    "Revision",
    "build_instance_index",
    "identity_key",
    "index_calendar",
    "organize_instances",
    "sync_calendar",
    "sync_calendars",
]

#: Status value that marks an instance as cancelled (RFC 5545).
STATUS_CANCELLED = "CANCELLED"
#: Status value that marks an instance as confirmed.
STATUS_CONFIRMED = "CONFIRMED"
#: Status value for tentative instances.
STATUS_TENTATIVE = "TENTATIVE"

#: Property names that carry a date/time value and should be read via ``.dt``.
_DATE_TIME_PROPERTIES = frozenset(
    {"DTSTART", "DTEND", "DUE", "DTSTAMP", "CREATED", "LAST-MODIFIED", "RECURRENCE-ID"}
)

DateLike = Union[date, datetime]
IdentityValue = Optional[DateLike]


def _as_datetime(value: Any) -> Optional[datetime]:
    """Return the Python :class:`datetime` behind a parsed property value."""
    if value is None or value == []:
        return None
    if isinstance(value, list):
        value = value[0]
    dt = getattr(value, "dt", value)
    if isinstance(dt, tuple):
        # A PERIOD value: use its start.
        dt = dt[0]
    if isinstance(dt, datetime):
        return dt
    if isinstance(dt, date):
        # A plain date is deliberately converted to a naive datetime.
        return datetime(dt.year, dt.month, dt.day)  # noqa: DTZ001
    return None


def _as_date_like(value: Any) -> IdentityValue:
    """Return the Python ``date``/``datetime`` behind a property value."""
    if value is None or value == []:
        return None
    if isinstance(value, list):
        value = value[0]
    dt = getattr(value, "dt", value)
    if isinstance(dt, tuple):
        dt = dt[0]
    if isinstance(dt, (date, datetime)):
        return dt
    return None


def identity_key(value: IdentityValue) -> Tuple[Any, ...]:
    """Build the canonical, hashable key of an occurrence identity value.

    Aware datetimes that denote the same instant in different time zones
    compare equal, while naive datetimes and plain dates keep their own
    category.  ``None`` (a component without any start) gets a dedicated
    bucket.
    """
    if value is None:
        return ("none",)
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            instant = value.astimezone(timezone.utc).replace(tzinfo=None)
            return ("dt-utc", instant.isoformat())
        return ("dt-naive", value.isoformat())
    if isinstance(value, date):
        return ("date", value.isoformat())
    return ("raw", str(value))


def _datetime_rank_key(value: Optional[datetime]) -> Tuple[Any, ...]:
    """Ordering key for a revision timestamp (DTSTAMP)."""
    if value is None:
        return (-1.0,)
    if value.tzinfo is not None:
        return (1, value.astimezone(timezone.utc).timestamp())
    # Naive timestamps are interpreted in the local system zone, which is
    # only used as a tie-breaker after SEQUENCE anyway.
    return (0, value.timestamp())


@dataclass(frozen=True)
class InstanceIdentity:
    """The stable identity of one recurrence instance.

    The identity is the *original* occurrence time referenced by
    ``RECURRENCE-ID`` (or the master ``DTSTART`` for the series' first
    occurrence).  It is independent of any rescheduled ``DTSTART`` on an
    exception.
    """

    uid: str
    recurrence_id: IdentityValue = None
    key: Tuple[Any, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "key", identity_key(self.recurrence_id))

    def __hash__(self) -> int:
        return hash((self.uid, self.key))

    def __eq__(self, other: object) -> bool:
        if isinstance(other, InstanceIdentity):
            return self.uid == other.uid and self.key == other.key
        if isinstance(other, tuple):
            # Allow ``index.get_instance(uid, (year, month, day, ...))``? No:
            # tuples are accepted as raw identity values via the index API.
            return NotImplemented
        return NotImplemented

    def __repr__(self) -> str:
        return (
            f"InstanceIdentity(uid={self.uid!r}, recurrence_id={self.recurrence_id!r})"
        )


#: Backwards-friendly alias.
InstanceKey = InstanceIdentity


@dataclass
class Revision:
    """One imported VEVENT version for a UID / instance identity."""

    component: Event
    order: int
    uid: str
    identity: InstanceIdentity
    is_master: bool = False
    source: Optional[str] = None
    sequence: int = 0
    dtstamp: Optional[datetime] = None
    status: Optional[str] = None
    fingerprint: str = ""

    @property
    def rank(self) -> Tuple[int, Tuple[Any, ...], int]:
        """Comparable version precedence: higher wins.

        ``SEQUENCE`` is the RFC 5545 revision counter; ``DTSTAMP`` breaks
        ties when sequence numbers are absent/equal; the global import
        order is the final tie-breaker (later in the same feed / later
        import wins for otherwise identical versions).
        """
        return (self.sequence, _datetime_rank_key(self.dtstamp), self.order)

    @property
    def is_cancelled(self) -> bool:
        return (self.status or "").upper() == STATUS_CANCELLED

    def revision_label(self) -> str:
        """Human-readable provenance label for this revision."""
        kind = "master" if self.is_master else "exception"
        origin = f"@{self.source}" if self.source else f"#import-{self.order}"
        return f"{kind}{origin}(seq={self.sequence})"


InstanceRevision = Revision


@dataclass
class ImportReport:
    """Summary of an :meth:`InstanceIndex.import_calendar` call."""

    events_seen: int = 0
    revisions_added: int = 0
    duplicates_skipped: int = 0
    groups_touched: List[str] = field(default_factory=list)
    instances_touched: int = 0
    cancelled_instances: int = 0

    def __len__(self) -> int:
        return self.revisions_added

    def __bool__(self) -> bool:
        return self.revisions_added > 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "events_seen": self.events_seen,
            "revisions_added": self.revisions_added,
            "duplicates_skipped": self.duplicates_skipped,
            "groups_touched": list(self.groups_touched),
            "instances_touched": self.instances_touched,
            "cancelled_instances": self.cancelled_instances,
        }


class Instance:
    """A resolved recurrence instance of an :class:`EventSeries`.

    An instance keeps its original :attr:`identity` (the ``RECURRENCE-ID``
    value) while its effective :attr:`start`/:attr:`end` and properties are
    derived from the newest exception revision, falling back to the master
    component.
    """

    def __init__(self, identity: InstanceIdentity, series: EventSeries) -> None:
        self.identity = identity
        self.series = series
        self._revisions: List[Revision] = []

    # ------------------------------------------------------------------
    # Revision history
    # ------------------------------------------------------------------
    def _add_revision(self, revision: Revision) -> None:
        self._revisions.append(revision)

    @property
    def revisions(self) -> Tuple[Revision, ...]:
        """All stored revisions for this instance, in import order."""
        return tuple(self._revisions)

    @property
    def history(self) -> Tuple[Revision, ...]:
        """Revisions ordered oldest first by version precedence."""
        return tuple(sorted(self._revisions, key=lambda r: r.rank))

    @property
    def current(self) -> Revision:
        """The winning (newest) revision for this instance."""
        return max(self._revisions, key=lambda r: r.rank)

    #: Alias used by callers that think of the latest exception.
    latest_revision = current

    @property
    def effective_revision(self) -> Revision:
        """The revision that supplies the effective time/properties.

        For an instance with exception revisions this is the newest
        exception; for the master's own first occurrence it is the current
        master revision.
        """
        exceptions = [r for r in self._revisions if not r.is_master]
        if exceptions:
            return max(exceptions, key=lambda r: r.rank)
        master = self.series.master_revision
        if master is not None:
            return master
        return self.current

    @property
    def exception(self) -> Optional[Revision]:
        """The newest exception revision, or ``None`` if none exists."""
        exceptions = [r for r in self._revisions if not r.is_master]
        if not exceptions:
            return None
        return max(exceptions, key=lambda r: r.rank)

    # ------------------------------------------------------------------
    # Identity (preserved original instance identity)
    # ------------------------------------------------------------------
    @property
    def uid(self) -> str:
        return self.identity.uid

    @property
    def key(self) -> Tuple[Any, ...]:
        return self.identity.key

    @property
    def recurrence_id(self) -> IdentityValue:
        """The original ``RECURRENCE-ID`` / occurrence time (identity)."""
        return self.identity.recurrence_id

    @property
    def original_start(self) -> IdentityValue:
        """The original scheduled start that identifies this instance."""
        return self.identity.recurrence_id

    @property
    def is_master_instance(self) -> bool:
        """True when this identity is the master's own ``DTSTART``."""
        return self.exception is None

    # ------------------------------------------------------------------
    # Effective time, taken from the latest exception
    # ------------------------------------------------------------------
    @property
    def start(self) -> IdentityValue:
        """Effective start of the instance.

        A rescheduled exception's ``DTSTART`` is returned when the newest
        exception carries one; a cancellation without ``DTSTART`` falls back
        to the original identity time.
        """
        component = self.effective_revision.component
        start = component.DTSTART
        if start is not None:
            return start
        return self.original_start

    dtstart = start
    #: Alternative name for the effective meeting time.
    time = start
    meeting_time = start

    @property
    def end(self) -> Optional[DateLike]:
        """Effective end of the instance, inheriting duration if needed."""
        component = self.effective_revision.component
        end = component.DTEND
        if end is not None:
            return end
        duration = component.DURATION
        start = self.start
        if duration is not None and isinstance(start, datetime):
            return start + duration
        if duration is not None and isinstance(start, date):
            return start + duration
        master = self.series.master
        if master is not None:
            master_start = master.DTSTART
            master_end = master.DTEND
            master_duration = master.DURATION
            if master_duration is not None and isinstance(start, date):
                return start + master_duration
            if master_end is not None and master_start is not None:
                try:
                    delta = master_end - master_start
                except TypeError:
                    return None
                if isinstance(start, date) and not isinstance(start, datetime):
                    return start + (
                        delta if isinstance(delta, timedelta) else timedelta()
                    )
                if isinstance(start, datetime):
                    return start + delta
        return None

    dtend = end

    @property
    def duration(self) -> Optional[timedelta]:
        end = self.end
        start = self.start
        if end is None or start is None:
            return None
        try:
            return end - start
        except TypeError:
            return None

    # ------------------------------------------------------------------
    # Status / state flags
    # ------------------------------------------------------------------
    @property
    def status(self) -> Optional[str]:
        """Effective ``STATUS`` (exception overrides master)."""
        value = self._property_value("STATUS")
        if value is not None:
            return str(value).upper()
        master = self.series.master
        if master is not None:
            status = master.get("STATUS")
            if status is not None and status != []:
                return str(status).upper()
        return None

    @property
    def cancelled(self) -> bool:
        """True when the effective status is ``CANCELLED`` (tombstone)."""
        return self.status == STATUS_CANCELLED

    is_cancelled = cancelled

    @property
    def active(self) -> bool:
        """True unless the instance is cancelled."""
        return not self.cancelled

    @property
    def rescheduled(self) -> bool:
        """True when the latest exception moved the start off the identity."""
        exception = self.exception
        if exception is None:
            return False
        new_start = exception.component.DTSTART
        if new_start is None:
            return False
        original = self.original_start
        if original is None:
            return False
        return identity_key(new_start) != identity_key(original)

    is_rescheduled = rescheduled

    @property
    def sequence(self) -> int:
        """Sequence number of the winning revision."""
        return self.current.sequence

    # ------------------------------------------------------------------
    # Traceable properties with master fallback
    # ------------------------------------------------------------------
    @property
    def master(self) -> Optional[Event]:
        """The current master ``VEVENT`` of the UID series (never modified)."""
        return self.series.master

    @property
    def original_master(self) -> Optional[Event]:
        """The very first master component imported for this UID."""
        return self.series.original_master

    def _raw_property(self, name: str) -> Tuple[Any, str]:
        """Return ``(value, source)`` with exception-over-master precedence.

        ``source`` is ``"exception"`` when the winning exception carries the
        property and ``"master"`` when it is inherited from the master.
        """
        eff = self.effective_revision.component
        if name in eff and eff[name] not in (None, []):
            return eff[name], "exception"
        master = self.series.master
        if master is not None and name in master and master[name] not in (None, []):
            return master[name], "master"
        return None, "none"

    def _property_value(self, name: str) -> Any:
        value, _ = self._raw_property(name)
        if name in _DATE_TIME_PROPERTIES:
            return _as_date_like(value)
        if isinstance(value, list):
            value = value[0] if value else None
        if value is None:
            return None
        # Encoded date/time property objects expose their Python value via
        # ``.dt``; encoded text properties (vText, vCalAddress, ...) are
        # ``str`` subclasses with library-specific reprs, so return the
        # plain Python string for a clean business API.
        if not isinstance(value, str):
            dt = getattr(value, "dt", None)
            if dt is not None:
                return dt
        if isinstance(value, str):
            return str(value)
        return value

    def get(self, name: str, default: Any = None) -> Any:
        """Get an effective property value with master fallback.

        Date/time properties are returned as Python ``date``/``datetime``
        objects; other properties are returned as their parsed value
        (typically a :class:`str` subclass).
        """
        value = self._property_value(name.upper())
        return default if value is None else value

    def __getitem__(self, name: str) -> Any:
        value = self.get(name)
        if value is None:
            raise KeyError(name)
        return value

    def property_source(self, name: str) -> str:
        """Return where the effective value of ``name`` comes from.

        One of ``"exception"``, ``"master"`` or ``"none"``.  This makes the
        provenance of every inherited master attribute traceable.
        """
        _, source = self._raw_property(name.upper())
        return source

    def provenance(self, name: str) -> Dict[str, Any]:
        """Detailed provenance for an effective property.

        Returns a dict with ``name``, ``value``, ``source`` and the
        ``revision`` label that supplied the value.
        """
        name = name.upper()
        value, source = self._raw_property(name)
        revision = None
        if source == "exception":
            revision = self.effective_revision.revision_label()
        elif source == "master":
            revision = (
                self.series.master_revision.revision_label()
                if self.series.master_revision
                else None
            )
        return {
            "name": name,
            "value": self.get(name),
            "source": source,
            "revision": revision,
        }

    # Convenience accessors for the most common meeting attributes.
    @property
    def summary(self) -> Optional[str]:
        return self.get("SUMMARY")

    @property
    def location(self) -> Optional[str]:
        return self.get("LOCATION")

    @property
    def description(self) -> Optional[str]:
        return self.get("DESCRIPTION")

    # ------------------------------------------------------------------
    # Materialization / export
    # ------------------------------------------------------------------
    def to_event(self) -> Event:
        """Materialize the resolved instance as a standalone ``VEVENT``.

        The result is a fresh copy of the current master with every property
        of the winning exception overlaid.  The original stored components
        (and the original master) are never mutated.  The returned event
        keeps ``UID`` and ``RECURRENCE-ID`` so the instance identity is
        preserved.
        """
        master = self.series.master
        if master is None:
            merged = Event()
        else:
            merged = Event.from_ical(master.to_ical())
        eff_revision = self.effective_revision
        eff = eff_revision.component
        if eff is not None and not eff_revision.is_master:
            for name in eff:
                merged[name] = copy.deepcopy(eff[name])
        # Ensure the identity is explicit on the materialized instance.
        if self.identity.recurrence_id is not None and "RECURRENCE-ID" not in merged:
            merged.add("RECURRENCE-ID", copy.deepcopy(self.identity.recurrence_id))
        return merged

    as_event = to_event

    def to_ical(self) -> bytes:
        """Serialize the materialized instance to iCalendar bytes."""
        return self.to_event().to_ical()

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the resolved (effective) view of this instance."""
        return {
            "uid": self.uid,
            "identity": _identity_to_dict(self.identity),
            "original_start": _jsonable(self.original_start),
            "start": _jsonable(self.start),
            "end": _jsonable(self.end),
            "status": self.status,
            "cancelled": self.cancelled,
            "rescheduled": self.rescheduled,
            "sequence": self.sequence,
            "summary": self.summary,
            "location": self.location,
            "revision_count": len(self._revisions),
        }

    def __repr__(self) -> str:
        state = "cancelled" if self.cancelled else "active"
        return (
            f"<Instance uid={self.uid!r} original={self.original_start!r} "
            f"start={self.start!r} {state}>"
        )


MeetingInstance = Instance
EventInstance = Instance
ResolvedInstance = Instance


class EventSeries:
    """All master and exception components belonging to one ``UID``."""

    def __init__(self, uid: str) -> None:
        self.uid = uid
        self._master_revisions: List[Revision] = []
        self._instances: Dict[InstanceIdentity, Instance] = {}

    def _register(self, revision: Revision) -> Instance:
        """Register a revision and return the affected instance."""
        if revision.is_master:
            self._master_revisions.append(revision)
            identity = revision.identity
            instance = self._instances.get(identity)
            if instance is None:
                instance = Instance(identity, self)
                self._instances[identity] = instance
            instance._add_revision(revision)  # noqa: SLF001
            return instance
        instance = self._instances.get(revision.identity)
        if instance is None:
            instance = Instance(revision.identity, self)
            self._instances[revision.identity] = instance
        instance._add_revision(revision)  # noqa: SLF001
        return instance

    # ------------------------------------------------------------------
    # Master traceability
    # ------------------------------------------------------------------
    @property
    def master_revisions(self) -> Tuple[Revision, ...]:
        return tuple(self._master_revisions)

    @property
    def master_revision(self) -> Optional[Revision]:
        if not self._master_revisions:
            return None
        return max(self._master_revisions, key=lambda r: r.rank)

    @property
    def master(self) -> Optional[Event]:
        """The newest master ``VEVENT`` (effective series template)."""
        revision = self.master_revision
        return revision.component if revision is not None else None

    @property
    def original_master(self) -> Optional[Event]:
        """The first master ``VEVENT`` ever imported for this UID."""
        return self._master_revisions[0].component if self._master_revisions else None

    # ------------------------------------------------------------------
    # Instances
    # ------------------------------------------------------------------
    @property
    def instances(self) -> List[Instance]:
        """All known instances, ordered by original occurrence time."""
        return sorted(
            self._instances.values(),
            key=lambda inst: identity_key(inst.original_start),
        )

    @property
    def instance_map(self) -> Dict[InstanceIdentity, Instance]:
        return dict(self._instances)

    def get_instance(
        self,
        recurrence_id: IdentityValue = None,
        *,
        identity: Optional[InstanceIdentity] = None,
    ) -> Optional[Instance]:
        if identity is None:
            identity = InstanceIdentity(self.uid, recurrence_id)
        return self._instances.get(identity)

    def __getitem__(self, recurrence_id: IdentityValue) -> Instance:
        instance = self.get_instance(recurrence_id)
        if instance is None:
            raise KeyError((self.uid, recurrence_id))
        return instance

    def __contains__(self, recurrence_id: object) -> bool:
        if isinstance(recurrence_id, InstanceIdentity):
            return recurrence_id in self._instances
        if isinstance(recurrence_id, (date, datetime)):
            return InstanceIdentity(self.uid, recurrence_id) in self._instances
        return False

    def __len__(self) -> int:
        return len(self._instances)

    def __iter__(self) -> Iterator[Instance]:
        return iter(self.instances)

    @property
    def active_instances(self) -> List[Instance]:
        return [instance for instance in self.instances if not instance.cancelled]

    @property
    def cancelled_instances(self) -> List[Instance]:
        return [instance for instance in self.instances if instance.cancelled]

    def all_revisions(self) -> List[Revision]:
        revisions = list(self._master_revisions)
        for instance in self._instances.values():
            revisions.extend(r for r in instance.revisions if not r.is_master)
        return revisions

    def to_dict(self) -> Dict[str, Any]:
        return {
            "uid": self.uid,
            "master_count": len(self._master_revisions),
            "instance_count": len(self._instances),
            "instances": [instance.to_dict() for instance in self.instances],
        }

    def __repr__(self) -> str:
        return (
            f"<EventSeries uid={self.uid!r} instances={len(self._instances)} "
            f"masters={len(self._master_revisions)}>"
        )


MeetingSeries = EventSeries
CalendarGroup = EventSeries


def _identity_to_dict(identity: InstanceIdentity) -> Dict[str, Any]:
    value = identity.recurrence_id
    if isinstance(value, datetime):
        return {
            "uid": identity.uid,
            "value": value.isoformat(),
            "value_type": "datetime",
            "key": list(identity.key),
        }
    if isinstance(value, date):
        return {
            "uid": identity.uid,
            "value": value.isoformat(),
            "value_type": "date",
            "key": list(identity.key),
        }
    return {
        "uid": identity.uid,
        "value": None,
        "value_type": "none",
        "key": list(identity.key),
    }


def _jsonable(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


class InstanceIndex:
    """Index master and ``RECURRENCE-ID`` exception events by UID/identity.

    Use :meth:`import_calendar` / :meth:`import_ics` to merge calendar data
    into the index.  The index is stateful and merge-aware: repeated imports
    are idempotent and cancellation tombstones persist across imports.
    """

    def __init__(
        self,
        calendar: Union[Calendar, Event, bytes, str, None] = None,
        *,
        calendars: Optional[Iterable[Union[Calendar, bytes, str]]] = None,
        events: Optional[Iterable[Event]] = None,
        source: Optional[str] = None,
    ) -> None:
        self._groups: Dict[str, EventSeries] = {}
        self._order_counter = 0
        self._import_counter = 0
        if calendar is not None:
            self.import_calendar(calendar, source=source)
        if calendars:
            for item in calendars:
                self.import_calendar(item, source=source)
        if events:
            self.import_calendar(list(events), source=source)

    # ------------------------------------------------------------------
    # Import
    # ------------------------------------------------------------------
    @classmethod
    def from_ics(
        cls,
        data: Union[bytes, str],
        *,
        source: Optional[str] = None,
    ) -> InstanceIndex:
        """Create an index and import iCalendar text/bytes."""
        index = cls()
        index.import_ics(data, source=source)
        return index

    @classmethod
    def from_calendar(
        cls, calendar: Calendar, *, source: Optional[str] = None
    ) -> InstanceIndex:
        """Create an index from a parsed :class:`~icalendar.Calendar`."""
        return cls(calendar, source=source)

    @classmethod
    def from_file(
        cls, path: Union[str, Path], *, source: Optional[str] = None
    ) -> InstanceIndex:
        """Create an index from an ``.ics`` file on disk."""
        path = Path(path)
        data = path.read_bytes()
        return cls.from_ics(data, source=source or str(path))

    def import_ics(
        self, data: Union[bytes, str], *, source: Optional[str] = None
    ) -> ImportReport:
        """Parse iCalendar data and merge all its ``VEVENT`` components."""
        calendar = Calendar.from_ical(data)
        return self.import_calendar(calendar, source=source)

    def import_calendar(
        self,
        calendar: Union[Calendar, Event, bytes, str, Iterable[Event]],
        *,
        source: Optional[str] = None,
    ) -> ImportReport:
        """Merge a :class:`Calendar`, a single :class:`Event`, ICS data or
        an iterable of events into the index.

        Returns an :class:`ImportReport` describing what was added.
        """
        report = ImportReport()
        events = self._coerce_events(calendar)
        self._import_counter += 1
        for event in events:
            report.events_seen += 1
            revision = self._build_revision(event, source=source)
            existing = self._find_duplicate(revision)
            if existing is not None:
                report.duplicates_skipped += 1
                continue
            self._register_revision(revision, report=report)
        report.cancelled_instances = len(self.cancelled_instances())
        return report

    def add_event(self, event: Event, *, source: Optional[str] = None) -> Revision:
        """Merge a single :class:`Event` and return its stored revision."""
        revision = self._build_revision(event, source=source)
        existing = self._find_duplicate(revision)
        if existing is not None:
            return existing
        self._register_revision(revision)
        return revision

    # Common alternative names for the import entry points.  All accept a
    # Calendar, a single Event, iCalendar bytes/str or an iterable of events.
    add_calendar = import_calendar
    add = import_calendar
    sync = import_calendar
    load_ics = import_ics

    def _coerce_events(self, calendar: Any) -> List[Event]:
        if isinstance(calendar, Event):
            return [calendar]
        if isinstance(calendar, Calendar):
            return list(calendar.walk("VEVENT"))
        if isinstance(calendar, (bytes, str)):
            return list(Calendar.from_ical(calendar).walk("VEVENT"))
        if isinstance(calendar, Iterable):
            events: List[Event] = []
            for item in calendar:
                if isinstance(item, Event):
                    events.append(item)
                elif isinstance(item, Calendar):
                    events.extend(item.walk("VEVENT"))
                else:
                    raise TypeError(
                        f"Cannot import {type(item).__name__!r} as a VEVENT"
                    )
            return events
        raise TypeError(f"Cannot import {type(calendar).__name__!r} into InstanceIndex")

    def _build_revision(self, event: Event, *, source: Optional[str]) -> Revision:
        # Normalize to a plain ``str``: ``Event.uid`` may return a ``vText``
        # subclass whose repr is not suitable for dict keys / output.
        uid = str(event.uid or "")
        recurrence_id = event.recurrence_id
        is_master = "RECURRENCE-ID" not in event or recurrence_id is None
        if is_master:
            identity_value = event.DTSTART
            if identity_value is None:
                identity_value = recurrence_id
        else:
            identity_value = recurrence_id
        identity = InstanceIdentity(uid, identity_value)
        self._order_counter += 1
        order = self._order_counter
        dtstamp = _as_datetime(event.get("DTSTAMP"))
        status = event.status
        try:
            sequence = event.sequence
        except Exception:  # noqa: BLE001 - tolerate malformed SEQUENCE
            sequence = 0
        fingerprint = hashlib.sha256(event.to_ical()).hexdigest()
        return Revision(
            component=event,
            order=order,
            uid=uid,
            identity=identity,
            is_master=is_master,
            source=source,
            sequence=sequence or 0,
            dtstamp=dtstamp,
            status=status,
            fingerprint=fingerprint,
        )

    def _find_duplicate(self, revision: Revision) -> Optional[Revision]:
        group = self._groups.get(revision.uid)
        if group is None:
            return None
        candidates: List[Revision] = list(group.master_revisions)
        instance = group.get_instance(identity=revision.identity)
        if instance is not None:
            candidates.extend(instance.revisions)
        for existing in candidates:
            if existing.fingerprint and existing.fingerprint == revision.fingerprint:
                return existing
        return None

    def _register_revision(
        self,
        revision: Revision,
        *,
        report: Optional[ImportReport] = None,
    ) -> Instance:
        group = self._groups.get(revision.uid)
        if group is None:
            group = EventSeries(revision.uid)
            self._groups[revision.uid] = group
        instance = group._register(revision)  # noqa: SLF001
        if report is not None:
            report.revisions_added += 1
            if revision.uid not in report.groups_touched:
                report.groups_touched.append(revision.uid)
            report.instances_touched += 1
        return instance

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------
    @property
    def groups(self) -> Mapping[str, EventSeries]:
        """Mapping of UID to :class:`EventSeries` (read-only view)."""
        return MappingProxyType(self._groups)

    @property
    def series(self) -> Mapping[str, EventSeries]:
        return self.groups

    @property
    def uids(self) -> List[str]:
        return sorted(self._groups)

    def get_group(self, uid: str) -> Optional[EventSeries]:
        return self._groups.get(uid)

    def get_instance(
        self,
        uid: str,
        recurrence_id: IdentityValue = None,
        *,
        identity: Optional[InstanceIdentity] = None,
        default: Optional[Instance] = None,
    ) -> Optional[Instance]:
        """Look up an instance by UID and original ``RECURRENCE-ID`` time.

        The time may be a naive/aware :class:`datetime` or a :class:`date`;
        timezone representations of the same instant match.
        """
        group = self._groups.get(uid)
        if group is None:
            return default
        instance = group.get_instance(recurrence_id, identity=identity)
        return instance if instance is not None else default

    def get(
        self,
        uid: str,
        recurrence_id: IdentityValue = None,
        default: Any = None,
    ) -> Any:
        """Dict-style lookup: ``index.get(uid, recurrence_id)``."""
        return self.get_instance(uid, recurrence_id, default=default)

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, str):
            return self._groups[key]
        if isinstance(key, tuple) and len(key) == 2:
            uid, recurrence_id = key
            instance = self.get_instance(uid, recurrence_id)
            if instance is None:
                raise KeyError(key)
            return instance
        if isinstance(key, InstanceIdentity):
            instance = self.get_instance(key.uid, identity=key)
            if instance is None:
                raise KeyError(key)
            return instance
        raise KeyError(key)

    def __contains__(self, key: object) -> bool:
        if isinstance(key, str):
            return key in self._groups
        if isinstance(key, tuple) and len(key) == 2:
            uid, recurrence_id = key
            return self.get_instance(uid, recurrence_id) is not None
        if isinstance(key, InstanceIdentity):
            return self.get_instance(key.uid, identity=key) is not None
        return False

    def __len__(self) -> int:
        return sum(len(group) for group in self._groups.values())

    def __iter__(self) -> Iterator[Instance]:
        for group in self._groups.values():
            yield from group.instances

    def instances(self, *, include_cancelled: bool = True) -> List[Instance]:
        """Return all instances, optionally excluding cancelled tombstones."""
        result: List[Instance] = []
        for uid in sorted(self._groups):
            for instance in self._groups[uid].instances:
                if include_cancelled or not instance.cancelled:
                    result.append(instance)
        return result

    @property
    def all_instances(self) -> List[Instance]:
        """Every known instance, including cancelled tombstones."""
        return self.instances(include_cancelled=True)

    @property
    def meetings(self) -> List[Instance]:
        """The active (non-cancelled) meeting instances."""
        return self.active_instances()

    def active_instances(self) -> List[Instance]:
        """All non-cancelled instances, ordered by original start."""
        return self.instances(include_cancelled=False)

    def cancelled_instances(self) -> List[Instance]:
        """All cancelled instances (tombstones)."""
        return [
            instance
            for instance in self.instances(include_cancelled=True)
            if instance.cancelled
        ]

    def find(self, predicate: Callable[[Instance], bool]) -> List[Instance]:
        """Return instances for which ``predicate(instance)`` is true."""
        return [instance for instance in self.instances() if predicate(instance)]

    # ------------------------------------------------------------------
    # Business operations: reschedule / cancel / reinstate
    # ------------------------------------------------------------------
    def _bump_sequence(
        self, uid: str, instance: Optional[Instance], explicit: Optional[int]
    ) -> int:
        if explicit is not None:
            return explicit
        current = 0
        group = self._groups.get(uid)
        if group is not None and group.master_revision is not None:
            current = max(current, group.master_revision.sequence)
        if instance is not None:
            current = max(current, instance.sequence)
        return current + 1

    def _new_exception(
        self,
        uid: str,
        recurrence_id: IdentityValue,
        *,
        status: Optional[str] = None,
        sequence: Optional[int] = None,
        dtstamp: Optional[datetime] = None,
        **properties: Any,
    ) -> Event:
        event = Event()
        event.add("UID", uid)
        event.add("DTSTAMP", dtstamp or datetime.now(timezone.utc))
        if recurrence_id is not None:
            event.add("RECURRENCE-ID", recurrence_id)
        if status is not None:
            event.add("STATUS", status)
        event.add("SEQUENCE", sequence if sequence is not None else 0)
        for name, value in properties.items():
            if value is None:
                continue
            event.add(name.upper().replace("_", "-"), value)
        return event

    def reschedule(
        self,
        uid: str,
        recurrence_id: IdentityValue,
        new_start: DateLike,
        new_end: Optional[DateLike] = None,
        *,
        duration: Optional[timedelta] = None,
        sequence: Optional[int] = None,
        dtstamp: Optional[datetime] = None,
        source: Optional[str] = None,
        **properties: Any,
    ) -> Instance:
        """Record a reschedule of the instance identified by its original time.

        A new exception ``VEVENT`` with the preserved ``RECURRENCE-ID`` and
        the new ``DTSTART`` is merged into the index as the newest revision.
        The instance identity stays ``recurrence_id``; its effective time
        becomes ``new_start``.
        """
        instance = self.get_instance(uid, recurrence_id)
        sequence = self._bump_sequence(uid, instance, sequence)
        event = self._new_exception(
            uid,
            recurrence_id,
            sequence=sequence,
            dtstamp=dtstamp,
            **properties,
        )
        event.add("DTSTART", new_start)
        if new_end is not None:
            event.add("DTEND", new_end)
        elif duration is not None:
            event.add("DURATION", duration)
        elif (
            instance is not None
            and instance.duration is not None
            and isinstance(new_start, datetime)
        ):
            event.add("DTEND", new_start + instance.duration)
        self.add_event(event, source=source)
        return self.get_instance(uid, recurrence_id)  # type: ignore[return-value]

    def cancel(
        self,
        uid: str,
        recurrence_id: IdentityValue,
        *,
        reason: Optional[str] = None,
        sequence: Optional[int] = None,
        dtstamp: Optional[datetime] = None,
        source: Optional[str] = None,
        **properties: Any,
    ) -> Instance:
        """Record a cancellation tombstone for the identified instance.

        The merged ``STATUS:CANCELLED`` exception wins over earlier versions
        and survives later imports of older data.
        """
        instance = self.get_instance(uid, recurrence_id)
        sequence = self._bump_sequence(uid, instance, sequence)
        props = dict(properties)
        if reason is not None:
            props.setdefault("COMMENT", reason)
        event = self._new_exception(
            uid,
            recurrence_id,
            status=STATUS_CANCELLED,
            sequence=sequence,
            dtstamp=dtstamp,
            **props,
        )
        self.add_event(event, source=source)
        return self.get_instance(uid, recurrence_id)  # type: ignore[return-value]

    def reinstate(
        self,
        uid: str,
        recurrence_id: IdentityValue,
        start: Optional[DateLike] = None,
        *,
        end: Optional[DateLike] = None,
        sequence: Optional[int] = None,
        dtstamp: Optional[datetime] = None,
        source: Optional[str] = None,
        **properties: Any,
    ) -> Instance:
        """Record a newer confirmed version that brings a cancelled instance back."""
        instance = self.get_instance(uid, recurrence_id)
        sequence = self._bump_sequence(uid, instance, sequence)
        event = self._new_exception(
            uid,
            recurrence_id,
            status=STATUS_CONFIRMED,
            sequence=sequence,
            dtstamp=dtstamp,
            **properties,
        )
        if start is not None:
            event.add("DTSTART", start)
            if end is not None:
                event.add("DTEND", end)
        self.add_event(event, source=source)
        return self.get_instance(uid, recurrence_id)  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Merge with another index
    # ------------------------------------------------------------------
    def merge(
        self, other: InstanceIndex, *, source: Optional[str] = None
    ) -> ImportReport:
        """Merge all revisions from another index into this one."""
        report = ImportReport()
        for uid, group in other.groups.items():
            for revision in group.all_revisions():
                report.events_seen += 1
                merged_source = source or revision.source
                duplicate = self._find_duplicate(
                    Revision(
                        component=revision.component,
                        order=0,
                        uid=uid,
                        identity=revision.identity,
                        is_master=revision.is_master,
                        fingerprint=revision.fingerprint,
                    )
                )
                if duplicate is not None:
                    report.duplicates_skipped += 1
                    continue
                # Re-register with a fresh local order so rank tie-breaks
                # reflect this index's import sequence.
                new_revision = Revision(
                    component=revision.component,
                    order=self._order_counter + 1,
                    uid=uid,
                    identity=revision.identity,
                    is_master=revision.is_master,
                    source=merged_source,
                    sequence=revision.sequence,
                    dtstamp=revision.dtstamp,
                    status=revision.status,
                    fingerprint=revision.fingerprint,
                )
                self._order_counter += 1
                self._register_revision(new_revision, report=report)
        report.cancelled_instances = len(self.cancelled_instances())
        return report

    # ------------------------------------------------------------------
    # Serialization / persistence (tombstones survive a fresh process)
    # ------------------------------------------------------------------
    def to_state(self) -> Dict[str, Any]:
        """Serialize the complete merge state, including every revision."""
        groups: List[Dict[str, Any]] = []
        for uid in sorted(self._groups):
            group = self._groups[uid]
            revisions = []
            for revision in group.all_revisions():
                revisions.append(
                    {
                        "order": revision.order,
                        "source": revision.source,
                        "is_master": revision.is_master,
                        "component_ical": revision.component.to_ical().decode("utf-8"),
                    }
                )
            groups.append({"uid": uid, "revisions": revisions})
        return {
            "format": "icalendar-instance-index",
            "format_version": 1,
            "order_counter": self._order_counter,
            "import_counter": self._import_counter,
            "groups": groups,
        }

    def to_json(self, *, indent: Optional[int] = 2) -> str:
        """Serialize the state to a JSON string."""
        return json.dumps(
            self.to_state(), ensure_ascii=False, indent=indent, sort_keys=False
        )

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the complete merge state to a plain JSON-compatible dict."""
        return self.to_state()

    @classmethod
    def from_dict(cls, state: Mapping[str, Any]) -> InstanceIndex:
        """Rebuild an index from :meth:`to_dict` output."""
        return cls.from_state(state)

    @classmethod
    def from_state(cls, state: Mapping[str, Any]) -> InstanceIndex:
        """Rebuild an index from :meth:`to_state` output."""
        index = cls()
        index._order_counter = int(state.get("order_counter", 0))
        index._import_counter = int(state.get("import_counter", 0))
        for group_state in state.get("groups", []):
            for rev_state in group_state.get("revisions", []):
                component = Event.from_ical(rev_state["component_ical"])
                # Re-derive metadata from the parsed component so identity
                # normalization matches ordinary imports.
                revision = index._build_revision(
                    component, source=rev_state.get("source")
                )
                revision.order = int(rev_state.get("order", revision.order))
                index._order_counter = max(index._order_counter, revision.order)
                index._register_revision(revision)
        return index

    @classmethod
    def from_json(cls, data: Union[str, bytes]) -> InstanceIndex:
        """Rebuild an index from :meth:`to_json` output."""
        if isinstance(data, bytes):
            data = data.decode("utf-8")
        return cls.from_state(json.loads(data))

    def save(self, path: Union[str, Path]) -> Path:
        """Write the JSON state to ``path`` and return the path."""
        path = Path(path)
        path.write_text(self.to_json(), encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Union[str, Path]) -> InstanceIndex:
        """Load an index previously written with :meth:`save`."""
        path = Path(path)
        return cls.from_json(path.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------
    # Export back to iCalendar
    # ------------------------------------------------------------------
    def to_calendar(self, *, materialized: bool = False) -> Calendar:
        """Export the synchronized state as a :class:`Calendar`.

        By default the newest master and the winning revision of every
        instance are emitted (cancellations included).  With
        ``materialized=True`` each instance is emitted as a resolved event
        (master properties overlaid with the latest exception).
        """
        calendar = Calendar()
        calendar.add("VERSION", "2.0")
        calendar.add("PRODID", "-//icalendar//InstanceIndex//EN")
        for uid in sorted(self._groups):
            group = self._groups[uid]
            if materialized:
                for instance in group.instances:
                    calendar.add_component(instance.to_event())
                continue
            master = group.master
            if master is not None:
                calendar.add_component(master)
            for instance in group.instances:
                exception = instance.exception
                if exception is not None:
                    calendar.add_component(exception.component)
        return calendar

    def to_ical(self) -> bytes:
        """Serialize :meth:`to_calendar` (canonical winning components)."""
        return self.to_calendar().to_ical()

    def __repr__(self) -> str:
        return (
            f"<InstanceIndex uids={len(self._groups)} instances={len(self)} "
            f"cancelled={len(self.cancelled_instances())}>"
        )


# Common alternative names for the main facade.
CalendarSync = InstanceIndex
EventIndex = InstanceIndex
MeetingIndex = InstanceIndex
InstanceStore = InstanceIndex


def build_instance_index(
    calendar: Union[Calendar, Event, bytes, str, None] = None,
    *,
    calendars: Optional[Iterable[Union[Calendar, bytes, str]]] = None,
    source: Optional[str] = None,
) -> InstanceIndex:
    """Build an :class:`InstanceIndex` from one or more calendars/events."""
    return InstanceIndex(calendar, calendars=calendars, source=source)


def index_calendar(
    calendar: Union[Calendar, Event, bytes, str],
    *,
    source: Optional[str] = None,
) -> InstanceIndex:
    """Alias for :func:`build_instance_index` with a single calendar."""
    return InstanceIndex(calendar, source=source)


def sync_calendar(
    calendar: Union[Calendar, Event, bytes, str],
    *,
    source: Optional[str] = None,
) -> InstanceIndex:
    """Alias for :func:`index_calendar`."""
    return InstanceIndex(calendar, source=source)


def organize_instances(
    calendar: Union[Calendar, Event, bytes, str],
    *,
    source: Optional[str] = None,
) -> InstanceIndex:
    """Organize the master and RECURRENCE-ID exceptions into an index."""
    return InstanceIndex(calendar, source=source)


def sync_calendars(
    *calendars: Union[Calendar, Event, bytes, str, Iterable[Event]],
    source: Optional[str] = None,
) -> InstanceIndex:
    """Merge several calendars/events into a single :class:`InstanceIndex`."""
    index = InstanceIndex(source=source)
    for calendar in calendars:
        index.import_calendar(calendar, source=source)
    return index
