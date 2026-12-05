"""Unified half-open time intervals for calendar events.

A resource occupancy query needs to treat every calendar event as one time
interval ``[start, end)``: the start is inclusive and the end is exclusive.
RFC 5545 allows the end of a ``VEVENT`` to be expressed in three different
ways, and all three must resolve to the same end semantics:

* ``DTSTART`` on its own -- a ``DATE`` value (an all-day event) ends at the
  next calendar day, while a ``DATE-TIME`` value is a zero-length point
  event;
* an explicit ``DTEND`` -- already the non-inclusive end (for ``DATE`` values
  it is the first day *after* the occupied days);
* a ``DURATION`` -- added to ``DTSTART`` to obtain the non-inclusive end.

:func:`event_interval` resolves these forms through the canonical
:attr:`icalendar.cal.Event.start` and :attr:`icalendar.cal.Event.end`
properties and returns a :class:`TimeInterval`.  The interval type also
provides the small set of overlap, containment and merging operations that
occupancy queries need.

.. code-block:: pycon

    >>> from datetime import date
    >>> from icalendar import Calendar, Event
    >>> calendar = Calendar()
    >>> event = Event()
    >>> event.uid = "multi-day"
    >>> event.start = date(2026, 1, 1)
    >>> event.end = date(2026, 1, 3)
    >>> calendar.add_component(event)
    >>> interval = calendar.events[0].interval
    >>> interval.start
    datetime.date(2026, 1, 1)
    >>> interval.end  # exclusive boundary: only Jan 1 and Jan 2 are occupied
    datetime.date(2026, 1, 3)
    >>> interval.duration
    datetime.timedelta(days=2)
    >>> list(interval.iter_dates())
    [datetime.date(2026, 1, 1), datetime.date(2026, 1, 2)]

The same interval is obtained when the end is given as a ``DURATION`` or
omitted entirely for a single all-day event:

.. code-block:: pycon

    >>> from datetime import date, timedelta
    >>> from icalendar import Event
    >>> explicit = Event()
    >>> explicit.start = date(2026, 1, 1)
    >>> explicit.end = date(2026, 1, 3)
    >>> by_duration = Event()
    >>> by_duration.start = date(2026, 1, 1)
    >>> by_duration.DURATION = timedelta(days=2)
    >>> explicit.interval == by_duration.interval
    True
    >>> only_start = Event()
    >>> only_start.start = date(2026, 1, 1)
    >>> only_start.interval
    TimeInterval(start=datetime.date(2026, 1, 1), end=datetime.date(2026, 1, 2))

A ``DATE-TIME`` event without an end keeps the historical compatibility
behavior of a zero-length interval at its start:

.. code-block:: pycon

    >>> from datetime import datetime
    >>> point = Event()
    >>> point.start = datetime(2026, 1, 1, 9, 0)
    >>> point.interval.start == point.interval.end
    True
    >>> point.interval.duration
    datetime.timedelta(0)
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Optional, Union

from icalendar.tools import is_date, to_datetime

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from icalendar.cal import Calendar, Event

DateOrDateTime = Union[date, datetime]

__all__ = [
    "Interval",
    "TimeInterval",
    "calendar_intervals",
    "event_interval",
    "merge_intervals",
]


class TimeInterval(tuple):
    """A half-open time interval ``[start, end)``.

    ``start`` is the inclusive beginning and ``end`` is the exclusive end.
    Both endpoints are either :class:`datetime.date` (an all-day interval)
    or :class:`datetime.datetime` (a date-time interval), and they always
    use the same type.

    The interval is an immutable ``(start, end)`` tuple subclass, so it
    supports attribute access (``interval.start``, ``interval.end``),
    indexing (``interval[0]``), tuple unpacking and equality with plain
    ``(start, end)`` tuples.  Its representation is
    ``TimeInterval(start=..., end=...)``.

    The exclusive end is what makes occupancy counting correct: an all-day
    event on ``2026-01-01`` with ``DTEND`` of ``2026-01-02`` has
    ``end == date(2026, 1, 2)`` and occupies exactly one day; a multi-day
    event from ``2026-01-01`` to the exclusive ``2026-01-04`` occupies
    January 1, 2 and 3 -- never an extra day at the end.
    """

    __slots__ = ()

    def __new__(  # noqa: PYI034 - validated tuple subclass
        cls, start: DateOrDateTime, end: DateOrDateTime
    ) -> TimeInterval:
        if not isinstance(start, date) or not isinstance(end, date):
            raise TypeError(
                "TimeInterval endpoints must be datetime.date or datetime.datetime, "
                f"got {type(start).__name__} and {type(end).__name__}."
            )
        if is_date(start) != is_date(end):
            raise ValueError(
                "TimeInterval start and end must both be dates or both be datetimes, "
                f"got {start!r} ({type(start).__name__}) and {end!r} "
                f"({type(end).__name__})."
            )
        if end < start:
            raise ValueError(
                f"TimeInterval end ({end!r}) must not be before start ({start!r})."
            )
        return super().__new__(cls, (start, end))

    def __repr__(self) -> str:
        return f"{type(self).__name__}(start={self.start!r}, end={self.end!r})"

    @property
    def start(self) -> DateOrDateTime:
        """The inclusive start of the interval."""
        return self[0]

    @property
    def end(self) -> DateOrDateTime:
        """The exclusive (non-inclusive) end of the interval."""
        return self[1]

    @property
    def duration(self) -> timedelta:
        """The length of the interval as a :class:`datetime.timedelta`."""
        return self.end - self.start

    @property
    def is_all_day(self) -> bool:
        """Whether this interval is expressed with plain :class:`date` values."""
        return is_date(self.start)

    def contains(self, moment: DateOrDateTime) -> bool:
        """Return whether ``moment`` lies in the inclusive-start/exclusive-end interval.

        The exclusive end is not contained: ``interval.contains(interval.end)``
        is ``False``.  ``moment`` must use the same kind of value as the
        endpoints (a :class:`date` for an all-day interval or a
        :class:`datetime` for a date-time interval).
        """
        return self.start <= moment < self.end

    def overlaps(self, other: TimeInterval) -> bool:
        """Return whether this interval and ``other`` share any time.

        Intervals that only touch at an endpoint (``self.end == other.start``
        or vice versa) do not overlap because intervals are half-open.
        """
        return self.start < other.end and other.start < self.end

    def intersection(self, other: TimeInterval) -> Optional[TimeInterval]:
        """Return the overlap of this interval and ``other``, or ``None``.

        The result is again a half-open :class:`TimeInterval`.  Intervals
        that merely touch at an endpoint have an empty intersection and
        return ``None``.
        """
        start = max(self.start, other.start)
        end = min(self.end, other.end)
        if start >= end:
            return None
        return TimeInterval(start, end)

    def union(self, other: TimeInterval) -> TimeInterval:
        """Return the smallest interval containing both this interval and ``other``."""
        return TimeInterval(min(self.start, other.start), max(self.end, other.end))

    def as_datetime_interval(self) -> TimeInterval:
        """Return a copy with plain ``date`` endpoints converted to midnight datetimes.

        Date-time endpoints are returned unchanged.  This allows all-day and
        timed events to be compared on a single datetime timeline.  Time zone
        information is not added: converted dates are naive midnight values.
        """
        return TimeInterval(to_datetime(self.start), to_datetime(self.end))

    def iter_dates(self) -> Iterator[date]:
        """Yield every calendar date occupied by an all-day interval.

        The dates are ``start``, ``start + 1 day``, ... up to but excluding
        the exclusive ``end``.  Raises :class:`TypeError` for date-time
        intervals.
        """
        if not self.is_all_day:
            raise TypeError(
                "iter_dates() is only supported for all-day (date) intervals, "
                f"not {type(self.start).__name__} endpoints."
            )
        for offset in range((self.end - self.start).days):
            yield self.start + timedelta(days=offset)


#: Alias for callers that prefer the generic name ``Interval``.
Interval = TimeInterval


def event_interval(event: Event) -> TimeInterval:
    """Return the unified ``[start, end)`` interval of a calendar component.

    This is the canonical entry point for resource occupancy queries.  It
    works for :class:`~icalendar.cal.Event` (and similarly shaped components
    such as :class:`~icalendar.cal.Todo`) and delegates end resolution to the
    component's ``start`` and ``end`` properties, which implement the RFC 5545
    rules for ``DTSTART`` alone, explicit ``DTEND`` and ``DURATION``.

    :param event: A parsed or constructed ``VEVENT`` component.
    :returns: A :class:`TimeInterval` with consistent exclusive end semantics.
    :raises ~icalendar.error.IncompleteComponent: if no ``DTSTART`` is given.
    :raises ~icalendar.error.InvalidCalendar: if the properties are inconsistent.
    """
    return TimeInterval(event.start, event.end)


def calendar_intervals(calendar: Calendar) -> list[TimeInterval]:
    """Return the unified intervals of all ``VEVENT`` components in a calendar.

    Events are returned in the order in which they are walked from the
    calendar.  Recurrence rules are not expanded; this mirrors the behavior of
    :attr:`icalendar.cal.Calendar.events` and the ``start``/``end`` properties.
    """
    return [event_interval(event) for event in calendar.events]


def merge_intervals(intervals: Iterable[TimeInterval]) -> list[TimeInterval]:
    """Merge a collection of half-open intervals into their union.

    Overlapping intervals and intervals that are adjacent (one ends exactly
    where another begins) are combined.  The returned list is sorted by start
    and contains no overlapping or adjacent intervals.  This is useful for
    computing the busy spans of a resource from several events.
    """
    ordered = sorted(intervals, key=lambda interval: interval.start)
    merged: list[TimeInterval] = []
    for interval in ordered:
        if not merged or interval.start > merged[-1].end:
            merged.append(interval)
        else:
            current = merged[-1]
            merged[-1] = TimeInterval(current.start, max(current.end, interval.end))
    return merged
