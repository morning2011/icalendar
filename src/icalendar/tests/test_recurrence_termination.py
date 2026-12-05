"""Recurrence termination tests across DATE / floating / TZID DTSTART forms.

A recurring meeting can start from three kinds of date/time values, and its
recurrence can end in two different ways.  This module pins the meaning of
every combination through both directions of the iCalendar round trip
(parse -> objects and objects -> ICS).

DTSTART representations
------------------------
1. DATE (all-day meeting): ``DTSTART;VALUE=DATE:20250101``.  The parsed
   value is a ``datetime.date`` and is written back as an 8-digit date.
2. Floating local DATE-TIME: ``DTSTART:20250101T090000``.  A naive
   ``datetime`` with neither a ``Z`` designator nor a ``TZID`` parameter.
3. Time-zone DATE-TIME: ``DTSTART;TZID=Europe/Berlin:20250101T090000``.
   The wall-clock time and the ``TZID`` parameter survive the round trip;
   the value is not silently converted to UTC.

Termination rules
-----------------
* ``COUNT=n`` means *exactly n occurrences*.  It is an integer occurrence
  count, never a date or time upper bound: a re-exported rule must still
  carry ``COUNT`` and must not gain an ``UNTIL``.
* ``UNTIL=<value>`` is an *inclusive* end boundary whose lexical type must
  match the DTSTART representation: an 8-digit DATE for a DATE DTSTART, a
  floating DATE-TIME for a floating DTSTART, and a UTC DATE-TIME (``Z``)
  for a TZID DTSTART.

For each combination the tests cover:

* the read direction (``Calendar.from_ical`` / ``Event.from_ical``):
  Python types, parameters and values;
* the write direction (``Event.to_ical``): canonical property lines and
  exact byte output;
* the round trip (parse -> export -> parse): the termination descriptor is
  preserved and, using ``dateutil.rrule`` as an independent recurrence
  oracle, the actual occurrence set -- the *termination meaning* -- is
  unchanged after re-export.
"""

from datetime import date, datetime, timedelta, timezone
from itertools import islice

import pytest
from dateutil.rrule import (
    DAILY,
    HOURLY,
    MINUTELY,
    MONTHLY,
    SECONDLY,
    WEEKLY,
    YEARLY,
    rrule,
)

from icalendar import Calendar, Event
from icalendar.prop import vDDDTypes, vRecur

try:  # Python < 3.9
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo

BERLIN_TZID = "Europe/Berlin"
BERLIN_TZ = ZoneInfo(BERLIN_TZID)
UTC_TZ = ZoneInfo("UTC")

#: Map the RFC 5545 FREQ names to the dateutil recurrence constants used by
#: the independent occurrence oracle.
FREQ_MAP = {
    "SECONDLY": SECONDLY,
    "MINUTELY": MINUTELY,
    "HOURLY": HOURLY,
    "DAILY": DAILY,
    "WEEKLY": WEEKLY,
    "MONTHLY": MONTHLY,
    "YEARLY": YEARLY,
}


def _calendar_ics(dtstart_line, rrule_line, uid):
    """Wrap one DTSTART/RRULE pair in a minimal VCALENDAR document."""
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//icalendar//recurrence-termination-tests//EN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        f"{dtstart_line}\r\n"
        f"{rrule_line}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


def _vevent_ics(dtstart_line, rrule_line):
    """Wrap one DTSTART/RRULE pair in a bare VEVENT component."""
    return f"BEGIN:VEVENT\r\n{dtstart_line}\r\n{rrule_line}\r\nEND:VEVENT\r\n"


def _daily_dates(year, month, first_day, last_day):
    """Hand-computed inclusive list of all-day dates."""
    return [date(year, month, day) for day in range(first_day, last_day + 1)]


def _daily_naive(year, month, first_day, last_day, hour=9):
    """Hand-computed inclusive list of floating local times."""
    return [datetime(year, month, day, hour) for day in range(first_day, last_day + 1)]


def _daily_berlin(year, month, first_day, last_day, hour=9):
    """Hand-computed inclusive list of Berlin wall-clock times."""
    return [
        datetime(year, month, day, hour, tzinfo=BERLIN_TZ)
        for day in range(first_day, last_day + 1)
    ]


# The full matrix: three DTSTART representations x two termination forms.
# Every expected occurrence list is computed by hand (not via icalendar) so
# that it can serve as an independent oracle.
MATRIX = [
    {
        "id": "date-dtstart-with-date-UNTIL",
        "ics": _calendar_ics(
            "DTSTART;VALUE=DATE:20250101",
            "RRULE:FREQ=DAILY;UNTIL=20250110",
            "date-until",
        ),
        "dtstart_py": date(2025, 1, 1),
        "dtstart_exact_date": True,
        "dtstart_params": {"VALUE": "DATE"},
        "dtstart_value_ical": b"20250101",
        "dtstart_line": "DTSTART;VALUE=DATE:20250101",
        "term": "UNTIL",
        "count": None,
        "until_py": date(2025, 1, 10),
        "until_kind": "date",
        "rrule_ical": b"FREQ=DAILY;UNTIL=20250110",
        "rrule_line": "RRULE:FREQ=DAILY;UNTIL=20250110",
        # UNTIL=20250110 is inclusive: ten all-day occurrences Jan 1..10.
        "occurrences": _daily_dates(2025, 1, 1, 10),
    },
    {
        "id": "date-dtstart-with-COUNT",
        "ics": _calendar_ics(
            "DTSTART;VALUE=DATE:20250101",
            "RRULE:FREQ=DAILY;COUNT=10",
            "date-count",
        ),
        "dtstart_py": date(2025, 1, 1),
        "dtstart_exact_date": True,
        "dtstart_params": {"VALUE": "DATE"},
        "dtstart_value_ical": b"20250101",
        "dtstart_line": "DTSTART;VALUE=DATE:20250101",
        "term": "COUNT",
        "count": 10,
        "until_py": None,
        "until_kind": None,
        "rrule_ical": b"FREQ=DAILY;COUNT=10",
        "rrule_line": "RRULE:FREQ=DAILY;COUNT=10",
        # COUNT=10 produces the same ten dates, but the rule ends by count,
        # not by a date boundary.
        "occurrences": _daily_dates(2025, 1, 1, 10),
    },
    {
        "id": "floating-dtstart-with-floating-UNTIL",
        "ics": _calendar_ics(
            "DTSTART:20250101T090000",
            "RRULE:FREQ=DAILY;UNTIL=20250110T090000",
            "float-until",
        ),
        "dtstart_py": datetime(2025, 1, 1, 9, 0),
        "dtstart_exact_date": False,
        "dtstart_params": {},
        "dtstart_value_ical": b"20250101T090000",
        "dtstart_line": "DTSTART:20250101T090000",
        "term": "UNTIL",
        "count": None,
        "until_py": datetime(2025, 1, 10, 9, 0),
        "until_kind": "naive-datetime",
        "rrule_ical": b"FREQ=DAILY;UNTIL=20250110T090000",
        "rrule_line": "RRULE:FREQ=DAILY;UNTIL=20250110T090000",
        "occurrences": _daily_naive(2025, 1, 1, 10),
    },
    {
        "id": "floating-dtstart-with-COUNT",
        "ics": _calendar_ics(
            "DTSTART:20250101T090000",
            "RRULE:FREQ=DAILY;COUNT=10",
            "float-count",
        ),
        "dtstart_py": datetime(2025, 1, 1, 9, 0),
        "dtstart_exact_date": False,
        "dtstart_params": {},
        "dtstart_value_ical": b"20250101T090000",
        "dtstart_line": "DTSTART:20250101T090000",
        "term": "COUNT",
        "count": 10,
        "until_py": None,
        "until_kind": None,
        "rrule_ical": b"FREQ=DAILY;COUNT=10",
        "rrule_line": "RRULE:FREQ=DAILY;COUNT=10",
        "occurrences": _daily_naive(2025, 1, 1, 10),
    },
    {
        "id": "tzid-dtstart-with-utc-UNTIL",
        "ics": _calendar_ics(
            "DTSTART;TZID=Europe/Berlin:20250101T090000",
            "RRULE:FREQ=DAILY;UNTIL=20250110T080000Z",
            "tzid-until",
        ),
        "dtstart_py": datetime(2025, 1, 1, 9, 0, tzinfo=BERLIN_TZ),
        "dtstart_exact_date": False,
        "dtstart_params": {"TZID": BERLIN_TZID},
        "dtstart_value_ical": b"20250101T090000",
        "dtstart_line": "DTSTART;TZID=Europe/Berlin:20250101T090000",
        "term": "UNTIL",
        "count": None,
        # 2025-01-10 08:00 UTC == 2025-01-10 09:00 Berlin (CET, +01:00),
        # so the inclusive UNTIL is exactly the tenth 09:00 local occurrence.
        "until_py": datetime(2025, 1, 10, 8, 0, tzinfo=UTC_TZ),
        "until_kind": "utc-datetime",
        "rrule_ical": b"FREQ=DAILY;UNTIL=20250110T080000Z",
        "rrule_line": "RRULE:FREQ=DAILY;UNTIL=20250110T080000Z",
        "occurrences": _daily_berlin(2025, 1, 1, 10),
    },
    {
        "id": "tzid-dtstart-with-COUNT",
        "ics": _calendar_ics(
            "DTSTART;TZID=Europe/Berlin:20250101T090000",
            "RRULE:FREQ=DAILY;COUNT=10",
            "tzid-count",
        ),
        "dtstart_py": datetime(2025, 1, 1, 9, 0, tzinfo=BERLIN_TZ),
        "dtstart_exact_date": False,
        "dtstart_params": {"TZID": BERLIN_TZID},
        "dtstart_value_ical": b"20250101T090000",
        "dtstart_line": "DTSTART;TZID=Europe/Berlin:20250101T090000",
        "term": "COUNT",
        "count": 10,
        "until_py": None,
        "until_kind": None,
        "rrule_ical": b"FREQ=DAILY;COUNT=10",
        "rrule_line": "RRULE:FREQ=DAILY;COUNT=10",
        "occurrences": _daily_berlin(2025, 1, 1, 10),
    },
]

MATRIX_IDS = [scenario["id"] for scenario in MATRIX]


def _assert_dtstart_matches(scenario, dtstart):
    """Assert a parsed/built DTSTART value object matches the scenario."""
    assert isinstance(dtstart, vDDDTypes)
    actual = dtstart.dt

    if scenario["dtstart_exact_date"]:
        # A DATE value must stay a plain date, never become a datetime.
        assert type(actual) is date
    else:
        assert type(actual) is datetime

    # datetime equality compares instants for aware values, so this is
    # independent of which timezone provider produced the tzinfo.
    assert actual == scenario["dtstart_py"]
    assert dict(dtstart.params) == scenario["dtstart_params"]
    assert dtstart.to_ical() == scenario["dtstart_value_ical"]


def _assert_until_matches(until, kind, expected):
    if kind == "date":
        assert type(until) is date
        assert until == expected
    elif kind == "naive-datetime":
        assert type(until) is datetime
        assert until.tzinfo is None
        assert until == expected
    elif kind == "utc-datetime":
        assert isinstance(until, datetime)
        assert until.tzinfo is not None
        assert until.utcoffset() == timedelta(0)
        assert until == expected
    else:  # pragma: no cover - scenario table is fixed
        raise AssertionError(f"unknown UNTIL kind: {kind!r}")


def _assert_termination_matches(scenario, rrule):
    """Assert the RRULE carries exactly the scenario's termination form."""
    assert isinstance(rrule, vRecur)
    if scenario["term"] == "COUNT":
        # COUNT is present as an integer and UNTIL must not exist.
        assert "COUNT" in rrule
        assert len(rrule["COUNT"]) == 1
        assert int(rrule["COUNT"][0]) == scenario["count"]
        assert "UNTIL" not in rrule
    else:
        assert "UNTIL" in rrule
        assert len(rrule["UNTIL"]) == 1
        _assert_until_matches(
            rrule["UNTIL"][0], scenario["until_kind"], scenario["until_py"]
        )
        # A rule terminated by UNTIL must not also carry a COUNT.
        assert "COUNT" not in rrule
    # Canonical serialization must preserve the termination descriptor.
    assert rrule.to_ical() == scenario["rrule_ical"]


#: Safety cap for the oracle.  Every rule under test is bounded by COUNT
#: (<= 10 occurrences) or UNTIL, so the cap is never reached on the real
#: library; it only keeps a regression that drops the termination rule from
#: turning the oracle into an infinite expansion.
_MAX_ORACLE_OCCURRENCES = 1000


def _oracle_dtstart(event):
    """Return the DTSTART for the oracle with a stdlib ``zoneinfo`` tzinfo.

    The library may attach either ``zoneinfo`` or ``pytz`` tzinfo depending
    on the configured timezone provider.  dateutil's rrule builds generated
    datetimes by attaching the tzinfo directly, which can report wrong
    transition offsets for pytz zones; normalizing to zoneinfo keeps the
    independent oracle correct and provider-independent while preserving the
    wall-clock fields (the TZID local time).
    """
    dtstart_prop = event["DTSTART"]
    dtstart = dtstart_prop.dt
    if not isinstance(dtstart, datetime):
        return dtstart  # plain ``date`` (all-day DTSTART)
    tzid = dtstart_prop.params.get("TZID")
    if tzid:
        return dtstart.replace(tzinfo=ZoneInfo(str(tzid)))
    if dtstart.tzinfo is not None:
        # A UTC (``Z``) DTSTART: keep the instant but use zoneinfo UTC.
        return dtstart.astimezone(UTC_TZ)
    return dtstart  # floating local time


def _oracle_until(until):
    """Normalize an aware UNTIL to zoneinfo UTC; leave DATE/floating alone."""
    if isinstance(until, datetime) and until.tzinfo is not None:
        return until.astimezone(UTC_TZ)
    return until


def _expand_occurrences(event):
    """Expand an event's RRULE with dateutil.

    This is an independent recurrence oracle for the termination meaning.
    The returned values use the same date/datetime kind as the event's
    DTSTART (a DATE DTSTART yields ``date`` instances).
    """
    dtstart = _oracle_dtstart(event)
    recur = event["RRULE"]

    # The combinations under test always terminate.  If a re-export lost
    # both COUNT and UNTIL, fail here instead of expanding forever.
    assert "COUNT" in recur or "UNTIL" in recur, (
        f"RRULE has neither COUNT nor UNTIL; termination was lost: {recur.to_ical()!r}"
    )

    kwargs = {"dtstart": dtstart, "freq": FREQ_MAP[str(recur["FREQ"][0])]}
    if "COUNT" in recur:
        kwargs["count"] = int(recur["COUNT"][0])
    if "UNTIL" in recur:
        kwargs["until"] = _oracle_until(recur["UNTIL"][0])
    if "INTERVAL" in recur:
        kwargs["interval"] = int(recur["INTERVAL"][0])

    occurrences = list(islice(rrule(**kwargs), _MAX_ORACLE_OCCURRENCES))
    assert len(occurrences) < _MAX_ORACLE_OCCURRENCES, (
        "oracle expansion hit the safety cap; the rule appears unbounded"
    )
    if type(dtstart) is date:  # exact date, not the datetime subclass
        return [occurrence.date() for occurrence in occurrences]
    return occurrences


def _build_event_from_scenario(scenario):
    """Build an Event from native Python values (the write direction)."""
    event = Event()
    event.add("UID", f"write-back-{scenario['id']}")
    event.add("DTSTART", scenario["dtstart_py"])
    if scenario["term"] == "COUNT":
        rule = {"FREQ": ["DAILY"], "COUNT": [scenario["count"]]}
    else:
        rule = {"FREQ": ["DAILY"], "UNTIL": [scenario["until_py"]]}
    event.add("RRULE", rule)
    return event


# ---------------------------------------------------------------------------
# Read direction: raw ICS -> parsed objects and types
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("scenario", MATRIX, ids=MATRIX_IDS)
def test_read_parses_dtstart_representation(scenario):
    """Parsing keeps DATE / floating / TZID DTSTART distinct."""
    calendar = Calendar.from_ical(scenario["ics"])
    event = calendar.walk("VEVENT")[0]
    _assert_dtstart_matches(scenario, event["DTSTART"])


@pytest.mark.parametrize("scenario", MATRIX, ids=MATRIX_IDS)
def test_read_parses_termination_descriptor(scenario):
    """Parsing keeps COUNT as an integer count and UNTIL with its type."""
    calendar = Calendar.from_ical(scenario["ics"])
    event = calendar.walk("VEVENT")[0]
    _assert_termination_matches(scenario, event["RRULE"])


# ---------------------------------------------------------------------------
# Write direction: Python objects -> ICS, then read the export back
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("scenario", MATRIX, ids=MATRIX_IDS)
def test_write_emits_canonical_lines_and_reads_back(scenario):
    """Constructing an Event and exporting it yields the right lines."""
    event = _build_event_from_scenario(scenario)
    raw = event.to_ical()

    lines = [line.decode("ascii") for line in raw.split(b"\r\n") if line]
    # The exact property lines pin the date/time representation boundary.
    assert scenario["dtstart_line"] in lines
    assert scenario["rrule_line"] in lines

    # Write -> read: the exported component must parse back to the same
    # DTSTART representation and termination descriptor.
    reparsed = Event.from_ical(raw)
    _assert_dtstart_matches(scenario, reparsed["DTSTART"])
    _assert_termination_matches(scenario, reparsed["RRULE"])


# ---------------------------------------------------------------------------
# Round trip meaning: parse -> re-export the calendar -> parse -> expand
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("scenario", MATRIX, ids=MATRIX_IDS)
def test_reexport_preserves_termination_meaning(scenario):
    """A re-exported combination expands to exactly the expected occurrences."""
    calendar = Calendar.from_ical(scenario["ics"])
    event = calendar.walk("VEVENT")[0]

    # The freshly read rule already has the intended termination meaning.
    assert _expand_occurrences(event) == scenario["occurrences"]

    # Re-export the whole calendar (the "重新导出" direction) and parse it
    # again; both the serialized rule and its occurrence set must survive.
    reexported_calendar = Calendar.from_ical(calendar.to_ical())
    reexported_event = reexported_calendar.walk("VEVENT")[0]

    assert reexported_event["RRULE"].to_ical() == event["RRULE"].to_ical()
    reexported_occurrences = _expand_occurrences(reexported_event)
    assert reexported_occurrences == scenario["occurrences"]
    assert reexported_occurrences == _expand_occurrences(event)


# ---------------------------------------------------------------------------
# COUNT must never be mistaken for a time/date upper bound
# ---------------------------------------------------------------------------

COUNT_MEANING_CASES = [
    {
        "id": "daily-count-10-date",
        "dtstart_line": "DTSTART;VALUE=DATE:20250101",
        "rrule_line": "RRULE:FREQ=DAILY;COUNT=10",
        "expected": _daily_dates(2025, 1, 1, 10),
    },
    {
        # 2025-01-01 is a Wednesday; four weekly instances land on Wednesdays.
        "id": "weekly-count-4-from-wednesday",
        "dtstart_line": "DTSTART;VALUE=DATE:20250101",
        "rrule_line": "RRULE:FREQ=WEEKLY;COUNT=4",
        "expected": [
            date(2025, 1, 1),
            date(2025, 1, 8),
            date(2025, 1, 15),
            date(2025, 1, 22),
        ],
    },
    {
        # Month-end start: a naive "COUNT -> end date" conversion would not
        # reproduce Jan 31 / Mar 31 / May 31.
        "id": "monthly-count-3-on-month-end",
        "dtstart_line": "DTSTART;VALUE=DATE:20250131",
        "rrule_line": "RRULE:FREQ=MONTHLY;COUNT=3",
        "expected": [date(2025, 1, 31), date(2025, 3, 31), date(2025, 5, 31)],
    },
    {
        "id": "hourly-count-3-floating",
        "dtstart_line": "DTSTART:20250101T090000",
        "rrule_line": "RRULE:FREQ=HOURLY;COUNT=3",
        "expected": [
            datetime(2025, 1, 1, 9, 0),
            datetime(2025, 1, 1, 10, 0),
            datetime(2025, 1, 1, 11, 0),
        ],
    },
    {
        "id": "tzid-daily-count-10",
        "dtstart_line": "DTSTART;TZID=Europe/Berlin:20250101T090000",
        "rrule_line": "RRULE:FREQ=DAILY;COUNT=10",
        "expected": _daily_berlin(2025, 1, 1, 10),
    },
]

COUNT_MEANING_IDS = [case["id"] for case in COUNT_MEANING_CASES]


@pytest.mark.parametrize("case", COUNT_MEANING_CASES, ids=COUNT_MEANING_IDS)
def test_count_is_an_occurrence_count_not_a_time_bound(case):
    """COUNT drives the number of instances; it is not an UNTIL date."""
    event = Event.from_ical(_vevent_ics(case["dtstart_line"], case["rrule_line"]))
    rrule = event["RRULE"]

    # Read direction: COUNT is an integer and no time bound is present.
    assert "COUNT" in rrule
    assert "UNTIL" not in rrule
    count = int(rrule["COUNT"][0])

    occurrences = _expand_occurrences(event)
    assert count == len(case["expected"]) == len(occurrences)
    assert occurrences == case["expected"]

    # Write-back direction: re-export must keep COUNT as COUNT and must not
    # rewrite it into an UNTIL (or otherwise turn the count into a ceiling).
    raw = event.to_ical()
    assert b"UNTIL" not in raw
    reexported = Event.from_ical(raw)
    assert "COUNT" in reexported["RRULE"]
    assert "UNTIL" not in reexported["RRULE"]
    assert reexported["RRULE"].to_ical() == rrule.to_ical()
    assert _expand_occurrences(reexported) == case["expected"]


def test_non_canonical_rule_order_is_canonicalized_without_changing_count():
    """Re-export sorts rule parts but keeps the COUNT termination meaning."""
    event = Event.from_ical(
        _vevent_ics(
            "DTSTART;VALUE=DATE:20250101",
            # COUNT appears before FREQ on purpose (Mac iCal style ordering).
            "RRULE:COUNT=10;FREQ=DAILY",
        )
    )
    assert event["RRULE"].to_ical() == b"FREQ=DAILY;COUNT=10"

    reexported = Event.from_ical(event.to_ical())
    assert reexported["RRULE"].to_ical() == b"FREQ=DAILY;COUNT=10"
    assert _expand_occurrences(reexported) == _daily_dates(2025, 1, 1, 10)


# ---------------------------------------------------------------------------
# Date vs time representation boundaries at the value-type level
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lexical", "kind", "expected"),
    [
        ("20250110", "date", date(2025, 1, 10)),
        ("20250110T090000", "naive-datetime", datetime(2025, 1, 10, 9, 0)),
        (
            "20250110T080000Z",
            "utc-datetime",
            datetime(2025, 1, 10, 8, 0, tzinfo=UTC_TZ),
        ),
    ],
)
def test_until_lexical_form_decides_date_or_datetime(lexical, kind, expected):
    """An 8-digit UNTIL is a DATE; 15/16-digit forms are DATE-TIME."""
    rule = vRecur.from_ical(f"FREQ=DAILY;UNTIL={lexical}")
    until = rule["UNTIL"][0]
    _assert_until_matches(until, kind, expected)
    # The lexical representation is reproduced exactly on write-back.
    assert rule.to_ical() == f"FREQ=DAILY;UNTIL={lexical}".encode("ascii")


def test_date_value_round_trips_through_vdddtypes():
    """vDDDTypes dispatches an 8-digit value to vDate, not vDatetime."""
    value = vDDDTypes.from_ical("20250110")
    assert type(value) is date
    assert value == date(2025, 1, 10)
    assert vDDDTypes(value).to_ical() == b"20250110"


def test_utc_dtstart_uses_z_and_has_no_tzid_parameter():
    """A UTC DATE-TIME is rendered with ``Z`` and no TZID parameter."""
    event = Event.from_ical(
        _vevent_ics("DTSTART:20250101T090000Z", "RRULE:FREQ=DAILY;COUNT=10")
    )
    dtstart = event["DTSTART"]
    assert type(dtstart.dt) is datetime
    assert dtstart.dt.tzinfo is not None
    assert dtstart.dt.utcoffset() == timedelta(0)
    assert dict(dtstart.params) == {}
    assert dtstart.to_ical() == b"20250101T090000Z"

    raw = event.to_ical()
    assert b"DTSTART:20250101T090000Z\r\n" in raw
    assert b"DTSTART;TZID" not in raw

    # Write direction from a stdlib UTC datetime.
    built = Event()
    built.add("DTSTART", datetime(2025, 1, 1, 9, 0, tzinfo=timezone.utc))
    built.add("RRULE", {"FREQ": ["DAILY"], "COUNT": [10]})
    assert b"DTSTART:20250101T090000Z\r\n" in built.to_ical()


def test_tzid_dtstart_keeps_wall_time_across_dst_roundtrip():
    """TZID wall-clock time is preserved even across a DST transition."""
    event = Event.from_ical(
        _vevent_ics(
            f"DTSTART;TZID={BERLIN_TZID}:20250325T090000",
            "RRULE:FREQ=DAILY;COUNT=8",
        )
    )
    assert dict(event["DTSTART"].params) == {"TZID": BERLIN_TZID}

    raw = event.to_ical()
    # The local wall time and TZID are kept; it must not be converted to the
    # equivalent UTC instant (2025-03-25 08:00Z) and re-exported as Z.
    assert f"DTSTART;TZID={BERLIN_TZID}:20250325T090000".encode() in raw
    assert b"20250325T080000Z" not in raw

    reexported = Event.from_ical(raw)
    occurrences = _expand_occurrences(reexported)
    expected = [datetime(2025, 3, day, 9, 0, tzinfo=BERLIN_TZ) for day in range(25, 32)]
    expected.append(datetime(2025, 4, 1, 9, 0, tzinfo=BERLIN_TZ))

    assert occurrences == expected
    assert [occurrence.hour for occurrence in occurrences] == [9] * 8
    # 2025 DST transition in Berlin is 2025-03-30 02:00 -> 03:00.
    assert [occurrence.utcoffset() for occurrence in occurrences[:5]] == [
        timedelta(hours=1)
    ] * 5
    assert [occurrence.utcoffset() for occurrence in occurrences[5:]] == [
        timedelta(hours=2)
    ] * 3


# ---------------------------------------------------------------------------
# Exact byte-level write-back golden output
# ---------------------------------------------------------------------------


def test_golden_bytes_date_count():
    event = Event()
    event.add("SUMMARY", "All-day daily meeting")
    event.add("DTSTART", date(2025, 1, 1))
    event.add("RRULE", {"FREQ": ["DAILY"], "COUNT": [10]})
    assert event.to_ical() == (
        b"BEGIN:VEVENT\r\n"
        b"SUMMARY:All-day daily meeting\r\n"
        b"DTSTART;VALUE=DATE:20250101\r\n"
        b"RRULE:FREQ=DAILY;COUNT=10\r\n"
        b"END:VEVENT\r\n"
    )


def test_golden_bytes_date_until():
    event = Event()
    event.add("SUMMARY", "All-day meeting ending by date")
    event.add("DTSTART", date(2025, 1, 1))
    event.add("RRULE", {"FREQ": ["DAILY"], "UNTIL": [date(2025, 1, 10)]})
    assert event.to_ical() == (
        b"BEGIN:VEVENT\r\n"
        b"SUMMARY:All-day meeting ending by date\r\n"
        b"DTSTART;VALUE=DATE:20250101\r\n"
        b"RRULE:FREQ=DAILY;UNTIL=20250110\r\n"
        b"END:VEVENT\r\n"
    )


def test_golden_bytes_floating_until():
    event = Event()
    event.add("SUMMARY", "Floating local daily meeting")
    event.add("DTSTART", datetime(2025, 1, 1, 9, 0))
    event.add(
        "RRULE",
        {"FREQ": ["DAILY"], "UNTIL": [datetime(2025, 1, 10, 9, 0)]},
    )
    assert event.to_ical() == (
        b"BEGIN:VEVENT\r\n"
        b"SUMMARY:Floating local daily meeting\r\n"
        b"DTSTART:20250101T090000\r\n"
        b"RRULE:FREQ=DAILY;UNTIL=20250110T090000\r\n"
        b"END:VEVENT\r\n"
    )


def test_golden_bytes_tzid_with_utc_until():
    event = Event()
    event.add("SUMMARY", "Berlin daily meeting")
    event.add("DTSTART", datetime(2025, 1, 1, 9, 0, tzinfo=BERLIN_TZ))
    event.add(
        "RRULE",
        {"FREQ": ["DAILY"], "UNTIL": [datetime(2025, 1, 10, 8, 0, tzinfo=UTC_TZ)]},
    )
    assert event.to_ical() == (
        b"BEGIN:VEVENT\r\n"
        b"SUMMARY:Berlin daily meeting\r\n"
        b"DTSTART;TZID=Europe/Berlin:20250101T090000\r\n"
        b"RRULE:FREQ=DAILY;UNTIL=20250110T080000Z\r\n"
        b"END:VEVENT\r\n"
    )
