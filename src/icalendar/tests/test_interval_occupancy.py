"""Tests for unified event time intervals and resource occupancy queries.

These tests pin the business semantics described for resource occupancy
queries: every ``VEVENT`` is normalized to a half-open ``[start, end)``
interval, the three ways of expressing the end (``DTSTART`` alone,
explicit ``DTEND`` and ``DURATION``) resolve to the same end semantics,
all-day ends follow the exclusive rule, multi-day events do not occupy an
extra day, and the historical behavior for events without an end property
and for ``DATE-TIME`` events is preserved.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from icalendar import (
    Calendar,
    Event,
    Interval,
    TimeInterval,
    calendar_intervals,
    event_interval,
    merge_intervals,
)
from icalendar.error import IncompleteComponent, InvalidCalendar


def make_event(*property_lines: str) -> Event:
    """Parse a minimal VCALENDAR containing one VEVENT from property lines."""
    ics = "\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:test-interval",
            "BEGIN:VEVENT",
            "UID:interval-test@example.com",
            "DTSTAMP:20250101T000000Z",
            *property_lines,
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )
    return Calendar.from_ical(ics).events[0]


def day_interval(day: date) -> TimeInterval:
    """Return the half-open interval covering one calendar day."""
    return TimeInterval(day, day + timedelta(days=1))


# ---------------------------------------------------------------------------
# The three ways of expressing the end yield consistent intervals
# ---------------------------------------------------------------------------


def test_all_day_dtstart_only_uses_exclusive_next_day():
    event = make_event("DTSTART;VALUE=DATE:20260101")

    interval = event.interval

    assert interval.start == date(2026, 1, 1)
    assert interval.end == date(2026, 1, 2)
    assert interval.is_all_day is True
    assert interval.duration == timedelta(days=1)
    assert list(interval.iter_dates()) == [date(2026, 1, 1)]


@pytest.mark.parametrize(
    ("dtend_line", "expected_end", "occupied_days"),
    [
        ("DTEND;VALUE=DATE:20260102", date(2026, 1, 2), [date(2026, 1, 1)]),
        (
            "DTEND;VALUE=DATE:20260103",
            date(2026, 1, 3),
            [date(2026, 1, 1), date(2026, 1, 2)],
        ),
        (
            "DTEND;VALUE=DATE:20260104",
            date(2026, 1, 4),
            [date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3)],
        ),
    ],
)
def test_all_day_explicit_dtend_is_exclusive(dtend_line, expected_end, occupied_days):
    event = make_event("DTSTART;VALUE=DATE:20260101", dtend_line)

    interval = event.interval

    assert interval.end == expected_end
    assert list(interval.iter_dates()) == occupied_days
    # The exclusive end date itself is not occupied.
    assert interval.contains(expected_end) is False


@pytest.mark.parametrize(
    ("duration_line", "expected_end"),
    [
        ("DURATION:P1D", date(2026, 1, 2)),
        ("DURATION:P2D", date(2026, 1, 3)),
        ("DURATION:P3D", date(2026, 1, 4)),
        ("DURATION:P1W", date(2026, 1, 8)),
    ],
)
def test_all_day_duration_matches_equivalent_dtend(duration_line, expected_end):
    by_duration = make_event("DTSTART;VALUE=DATE:20260101", duration_line)
    by_dtend = make_event(
        "DTSTART;VALUE=DATE:20260101",
        f"DTEND;VALUE=DATE:{expected_end.strftime('%Y%m%d')}",
    )
    dtstart_only = make_event("DTSTART;VALUE=DATE:20260101")

    assert by_duration.interval == by_dtend.interval
    assert event_interval(by_duration) == by_duration.interval
    # A one-day duration is exactly the default for DTSTART-only all-day events.
    if expected_end == date(2026, 1, 2):
        dtstart_only = make_event("DTSTART;VALUE=DATE:20260101")
        assert by_duration.interval == dtstart_only.interval


def test_datetime_dtstart_only_keeps_zero_length_compatibility():
    event = make_event("DTSTART:20260101T090000")

    interval = event.interval

    assert interval.start == datetime(2026, 1, 1, 9, 0)
    assert interval.end == datetime(2026, 1, 1, 9, 0)
    assert interval.duration == timedelta(0)
    assert interval.is_all_day is False


def test_datetime_dtend_and_duration_are_equivalent():
    by_dtend = make_event("DTSTART:20260101T090000", "DTEND:20260101T103000")
    by_duration = make_event("DTSTART:20260101T090000", "DURATION:PT1H30M")

    assert by_dtend.interval == by_duration.interval
    assert by_dtend.interval.duration == timedelta(minutes=90)
    assert by_dtend.interval.contains(datetime(2026, 1, 1, 10, 29, 59))
    assert by_dtend.interval.contains(datetime(2026, 1, 1, 10, 30)) is False


def test_timezone_information_is_preserved():
    tzid_event = make_event(
        "DTSTART;TZID=Europe/Berlin:20260101T090000",
        "DTEND;TZID=Europe/Berlin:20260101T100000",
    )
    utc_event = make_event("DTSTART:20260101T090000Z", "DTEND:20260101T100000Z")

    tzid_interval = tzid_event.interval
    utc_interval = utc_event.interval

    assert tzid_interval.start.tzinfo is not None
    assert tzid_interval.end.tzinfo is not None
    assert tzid_interval.duration == timedelta(hours=1)
    assert utc_interval.start.utcoffset() == timedelta(0)
    assert utc_interval.duration == timedelta(hours=1)


# ---------------------------------------------------------------------------
# Occupancy counting: exclusive ends and cross-day spans
# ---------------------------------------------------------------------------


def test_multi_day_all_day_event_does_not_occupy_extra_day():
    event = make_event("DTSTART;VALUE=DATE:20260101", "DTEND;VALUE=DATE:20260104")

    interval = event.interval
    occupied_dates = list(interval.iter_dates())

    # DTEND 2026-01-04 is the exclusive boundary, so January 4 is not occupied.
    assert occupied_dates == [
        date(2026, 1, 1),
        date(2026, 1, 2),
        date(2026, 1, 3),
    ]
    assert len(occupied_dates) == (interval.end - interval.start).days == 3
    assert interval.contains(date(2026, 1, 3))
    assert not interval.contains(date(2026, 1, 4))


def test_occupancy_query_for_each_calendar_day():
    meeting = make_event(
        "DTSTART;VALUE=DATE:20260101", "DTEND;VALUE=DATE:20260104"
    ).interval

    queried_days = [date(2026, 1, 1) + timedelta(days=offset) for offset in range(6)]
    occupied = [day for day in queried_days if meeting.overlaps(day_interval(day))]

    assert occupied == [
        date(2026, 1, 1),
        date(2026, 1, 2),
        date(2026, 1, 3),
    ]


def test_cross_midnight_date_time_event_is_one_continuous_interval():
    event = make_event("DTSTART:20260101T230000", "DTEND:20260102T010000")

    interval = event.interval

    assert interval.duration == timedelta(hours=2)
    assert interval.contains(datetime(2026, 1, 1, 23, 30))
    assert interval.contains(datetime(2026, 1, 2, 0, 30))
    # The exclusive end at 01:00 is not occupied.
    assert interval.contains(datetime(2026, 1, 2, 1, 0)) is False
    # Both calendar days are touched by the same interval.
    assert interval.overlaps(
        TimeInterval(datetime(2026, 1, 1, 0, 0), datetime(2026, 1, 2, 0, 0))
    )
    assert interval.overlaps(
        TimeInterval(datetime(2026, 1, 2, 0, 0), datetime(2026, 1, 3, 0, 0))
    )


def test_back_to_back_events_do_not_overlap_but_merge():
    first = TimeInterval(date(2026, 1, 1), date(2026, 1, 2))
    second = TimeInterval(date(2026, 1, 2), date(2026, 1, 3))

    assert first.overlaps(second) is False
    assert first.intersection(second) is None
    assert merge_intervals([second, first]) == [
        TimeInterval(date(2026, 1, 1), date(2026, 1, 3))
    ]


# ---------------------------------------------------------------------------
# Calendar-level and constructed-object entry points
# ---------------------------------------------------------------------------


TWO_EVENTS_ICS = """\
BEGIN:VCALENDAR
VERSION:2.0
PRODID:test-interval
BEGIN:VEVENT
UID:one
DTSTAMP:20250101T000000Z
DTSTART;VALUE=DATE:20260101
DTEND;VALUE=DATE:20260102
END:VEVENT
BEGIN:VEVENT
UID:two
DTSTAMP:20250101T000000Z
DTSTART:20260101T100000
DURATION:PT1H
END:VEVENT
END:VCALENDAR
"""


def test_calendar_intervals_property_matches_function():
    calendar = Calendar.from_ical(TWO_EVENTS_ICS)

    assert calendar.intervals == calendar_intervals(calendar)
    assert calendar.intervals == [
        TimeInterval(date(2026, 1, 1), date(2026, 1, 2)),
        TimeInterval(datetime(2026, 1, 1, 10, 0), datetime(2026, 1, 1, 11, 0)),
    ]


def test_constructed_events_expose_interval():
    all_day = Event()
    all_day.start = date(2026, 1, 1)
    assert all_day.interval == TimeInterval(date(2026, 1, 1), date(2026, 1, 2))
    assert event_interval(all_day) == all_day.interval
    assert all_day.get_interval() == all_day.interval

    timed = Event()
    timed.start = datetime(2026, 1, 1, 9, 0)
    assert timed.interval == TimeInterval(
        datetime(2026, 1, 1, 9, 0), datetime(2026, 1, 1, 9, 0)
    )


def test_interval_from_real_example_calendar():
    calendar = Calendar.example()

    intervals = calendar.intervals

    assert len(intervals) == len(calendar.events) == 3
    assert all(interval.is_all_day for interval in intervals)
    assert intervals[0].start == date(2022, 1, 1)
    # The shipped example encodes DTEND equal to DTSTART; under the exclusive
    # rule that is an empty span, and the interval layer preserves the
    # component's resolved end instead of inventing one.
    assert intervals[0].end == date(2022, 1, 1)


# ---------------------------------------------------------------------------
# Validation and interval algebra
# ---------------------------------------------------------------------------


def test_interval_requires_dtstart():
    event = Event()
    with pytest.raises(IncompleteComponent):
        _ = event.interval
    with pytest.raises(IncompleteComponent):
        event_interval(event)


def test_dtend_and_duration_together_are_invalid():
    event = make_event(
        "DTSTART:20260101T090000",
        "DTEND:20260101T100000",
        "DURATION:PT1H",
    )
    with pytest.raises(InvalidCalendar):
        _ = event.interval


def test_all_day_start_with_time_duration_is_invalid():
    event = make_event("DTSTART;VALUE=DATE:20260101", "DURATION:PT1H")
    with pytest.raises(InvalidCalendar):
        _ = event.interval


def test_interval_is_tuple_like_and_immutable():
    interval = TimeInterval(date(2026, 1, 1), date(2026, 1, 2))
    plain_tuple = (date(2026, 1, 1), date(2026, 1, 2))

    assert interval[0] == date(2026, 1, 1)
    assert interval[1] == date(2026, 1, 2)
    assert tuple(interval) == plain_tuple
    assert interval == plain_tuple
    assert len(interval) == 2
    assert Interval is TimeInterval
    assert repr(interval) == (
        "TimeInterval(start=datetime.date(2026, 1, 1), end=datetime.date(2026, 1, 2))"
    )
    with pytest.raises(IndexError):
        interval[2]
    with pytest.raises(AttributeError):
        interval.start = date(2026, 1, 2)  # type: ignore[misc]


def test_interval_can_be_unpacked():
    start, end = TimeInterval(date(2026, 1, 1), date(2026, 1, 3))
    assert start == date(2026, 1, 1)
    assert end == date(2026, 1, 3)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (date(2026, 1, 1), datetime(2026, 1, 2, 0, 0)),
        (datetime(2026, 1, 1, 0, 0), date(2026, 1, 2)),
    ],
)
def test_interval_rejects_mixed_date_and_datetime(start, end):
    with pytest.raises(ValueError):
        TimeInterval(start, end)


def test_interval_rejects_reversed_endpoints():
    with pytest.raises(ValueError):
        TimeInterval(date(2026, 1, 3), date(2026, 1, 2))


def test_interval_rejects_non_date_endpoints():
    with pytest.raises(TypeError):
        TimeInterval("20260101", "20260102")  # type: ignore[arg-type]


def test_interval_intersection_and_union():
    first = TimeInterval(date(2026, 1, 1), date(2026, 1, 4))
    second = TimeInterval(date(2026, 1, 2), date(2026, 1, 5))

    assert first.intersection(second) == TimeInterval(
        date(2026, 1, 2), date(2026, 1, 4)
    )
    assert first.union(second) == TimeInterval(date(2026, 1, 1), date(2026, 1, 5))


def test_merge_intervals_sorts_and_combines():
    intervals = [
        TimeInterval(date(2026, 1, 3), date(2026, 1, 6)),
        TimeInterval(date(2026, 1, 1), date(2026, 1, 3)),
        TimeInterval(date(2026, 1, 10), date(2026, 1, 11)),
        TimeInterval(date(2026, 1, 5), date(2026, 1, 7)),
    ]

    assert merge_intervals(intervals) == [
        TimeInterval(date(2026, 1, 1), date(2026, 1, 7)),
        TimeInterval(date(2026, 1, 10), date(2026, 1, 11)),
    ]


def test_merge_intervals_empty():
    assert merge_intervals([]) == []


def test_as_datetime_interval_normalizes_all_day_endpoints():
    interval = TimeInterval(date(2026, 1, 1), date(2026, 1, 2))

    normalized = interval.as_datetime_interval()

    assert normalized == TimeInterval(
        datetime(2026, 1, 1, 0, 0), datetime(2026, 1, 2, 0, 0)
    )
    # The original date-valued interval is untouched.
    assert interval.start == date(2026, 1, 1)
    assert interval.end == date(2026, 1, 2)


def test_iter_dates_rejects_date_time_interval():
    interval = TimeInterval(datetime(2026, 1, 1, 9, 0), datetime(2026, 1, 1, 10, 0))
    with pytest.raises(TypeError):
        list(interval.iter_dates())
