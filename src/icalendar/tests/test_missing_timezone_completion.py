"""Complete missing VTIMEZONE components before a calendar is exported.

A subscribed calendar often references timezones by their ``TZID`` parameter
without shipping the matching ``VTIMEZONE`` component.  Before such a calendar
is exported again, the missing components have to be completed.  These tests
protect the whole behaviour chain as one:

1. **discovery** -- every ``TZID`` reference in the calendar is found, no
   matter which property or component carries it (``Calendar.get_used_tzids``
   and ``Calendar.get_missing_tzids``);
2. **completion** -- the missing ``VTIMEZONE`` components are generated and
   added (``Calendar.add_missing_timezones`` / ``Timezone.from_tzid``);
3. **round trip** -- the exported calendar can be parsed again and every
   event keeps both its local wall-clock time and its absolute point in time.

The rules protected here are:

* a ``VTIMEZONE`` component already present in the calendar is authoritative:
  completion never replaces or duplicates an existing definition;
* when several components share one timezone and their dates span an offset
  switch, the generated definition covers the complete validity date range
  handed in by the caller, including both sides of the switch;
* a reference that cannot be resolved stays recognizably missing: it is not
  silently dropped, it does not prevent the other references from being
  completed, and an existing custom definition is never overwritten.
"""

from datetime import date, datetime, timedelta, timezone

import pytest

from icalendar import Calendar, Event, Timezone, Todo

BERLIN = "Europe/Berlin"
NEW_YORK = "America/New_York"
SINGAPORE = "Asia/Singapore"
UNKNOWN_TZID = "Unrecognized/Imaginary_Zone"
CUSTOM_TZID = "Custom/Authoritative_Zone"


def calendar_without_vtimezones(ics: str) -> Calendar:
    """Parse a calendar that references timezones but defines none."""
    calendar = Calendar.from_ical(ics)
    assert calendar.timezones == [], "the fixture must not define a VTIMEZONE"
    return calendar


def _naive(value: datetime) -> datetime:
    """The local wall-clock time, without timezone information."""
    return value.replace(tzinfo=None)


# ---------------------------------------------------------------------------
# 1. Discovery: find all TZID references and tell which ones are missing.
# ---------------------------------------------------------------------------


def test_tzid_references_are_discovered_in_all_datetime_properties(tzp):
    """All properties that may carry a TZID contribute to the used set."""
    calendar = calendar_without_vtimezones(
        f"""BEGIN:VCALENDAR
BEGIN:VEVENT
UID:event@example.com
DTSTART;TZID={BERLIN};VALUE=DATE-TIME:20240331T023000
DTEND;TZID={BERLIN};VALUE=DATE-TIME:20240331T033000
EXDATE;TZID={NEW_YORK};VALUE=DATE-TIME:20240401T023000
RDATE;TZID={SINGAPORE};VALUE=DATE-TIME:20240402T023000
END:VEVENT
BEGIN:VEVENT
UID:recurrence@example.com
RECURRENCE-ID;TZID={BERLIN};VALUE=DATE-TIME:20240331T023000
END:VEVENT
BEGIN:VTODO
UID:todo@example.com
DUE;TZID={NEW_YORK};VALUE=DATE-TIME:20240601T120000
END:VTODO
END:VCALENDAR"""
    )

    assert calendar.get_used_tzids() == {BERLIN, NEW_YORK, SINGAPORE}
    # nothing is defined, so every referenced timezone is missing
    assert calendar.get_missing_tzids() == {BERLIN, NEW_YORK, SINGAPORE}


def test_repeated_references_to_one_tzid_are_reported_once(tzp):
    """One timezone shared by several properties yields a single entry."""
    calendar = calendar_without_vtimezones(
        f"""BEGIN:VCALENDAR
BEGIN:VEVENT
UID:event@example.com
DTSTART;TZID={BERLIN};VALUE=DATE-TIME:20240331T023000
DTEND;TZID={BERLIN};VALUE=DATE-TIME:20240331T033000
EXDATE;TZID={BERLIN};VALUE=DATE-TIME:20240401T023000
END:VEVENT
END:VCALENDAR"""
    )

    assert calendar.get_used_tzids() == {BERLIN}
    assert calendar.get_missing_tzids() == {BERLIN}


def test_an_existing_vtimezone_is_authoritative_and_not_missing(tzp):
    """A timezone already defined by the calendar must never be reported missing."""
    calendar = Calendar.from_ical(
        f"""BEGIN:VCALENDAR
BEGIN:VTIMEZONE
TZID:{CUSTOM_TZID}
BEGIN:STANDARD
DTSTART:19700101T000000
TZOFFSETFROM:+0000
TZOFFSETTO:+0000
TZNAME:CKM
END:STANDARD
END:VTIMEZONE
BEGIN:VEVENT
UID:event@example.com
DTSTART;TZID={CUSTOM_TZID};VALUE=DATE-TIME:20240101T120000
END:VEVENT
END:VCALENDAR"""
    )

    assert CUSTOM_TZID in calendar.get_used_tzids()
    assert CUSTOM_TZID not in calendar.get_missing_tzids()
    assert [timezone.tz_name for timezone in calendar.timezones] == [CUSTOM_TZID]


def test_utc_references_are_not_reported_as_missing(tzp):
    """UTC datetimes need no VTIMEZONE component."""
    calendar = calendar_without_vtimezones(
        """BEGIN:VCALENDAR
BEGIN:VEVENT
UID:event@example.com
DTSTART:20240331T023000Z
DTEND:20240331T033000Z
END:VEVENT
END:VCALENDAR"""
    )

    assert calendar.get_used_tzids() == set()
    assert calendar.get_missing_tzids() == set()


def test_an_empty_calendar_has_no_missing_timezones(tzp):
    """There is nothing to complete in an empty calendar."""
    assert Calendar().get_used_tzids() == set()
    assert Calendar().get_missing_tzids() == set()


# ---------------------------------------------------------------------------
# 2. Completion: generate the missing components and respect boundaries.
# ---------------------------------------------------------------------------


def test_all_missing_known_timezones_are_completed(tzp):
    """Every resolvable reference receives a VTIMEZONE component."""
    calendar = calendar_without_vtimezones(
        f"""BEGIN:VCALENDAR
BEGIN:VEVENT
UID:event@example.com
DTSTART;TZID={BERLIN};VALUE=DATE-TIME:20240331T023000
END:VEVENT
BEGIN:VEVENT
UID:other@example.com
DTSTART;TZID={NEW_YORK};VALUE=DATE-TIME:20240331T023000
END:VEVENT
BEGIN:VTODO
UID:todo@example.com
DUE;TZID={SINGAPORE};VALUE=DATE-TIME:20240601T120000
END:VTODO
END:VCALENDAR"""
    )

    calendar.add_missing_timezones()

    assert calendar.get_missing_tzids() == set()
    assert {timezone.tz_name for timezone in calendar.timezones} == {
        BERLIN,
        NEW_YORK,
        SINGAPORE,
    }


def test_completion_is_idempotent_and_adds_no_duplicate_components(tzp):
    """Running the completion twice must not duplicate a VTIMEZONE."""
    calendar = calendar_without_vtimezones(
        f"""BEGIN:VCALENDAR
BEGIN:VEVENT
UID:event@example.com
DTSTART;TZID={BERLIN};VALUE=DATE-TIME:20240331T023000
DTEND;TZID={BERLIN};VALUE=DATE-TIME:20240331T033000
END:VEVENT
END:VCALENDAR"""
    )

    calendar.add_missing_timezones()
    after_first_run = list(calendar.timezones)
    calendar.add_missing_timezones()

    assert calendar.timezones == after_first_run
    assert len(calendar.timezones) == 1
    assert calendar.timezones[0].tz_name == BERLIN


def test_an_existing_custom_timezone_is_never_replaced(tzp):
    """Completion keeps an existing custom definition byte for byte."""
    calendar = Calendar.from_ical(
        f"""BEGIN:VCALENDAR
BEGIN:VTIMEZONE
TZID:{CUSTOM_TZID}
BEGIN:STANDARD
DTSTART:19700101T000000
TZOFFSETFROM:+0000
TZOFFSETTO:+0000
TZNAME:CKM
END:STANDARD
END:VTIMEZONE
BEGIN:VEVENT
UID:custom@example.com
DTSTART;TZID={CUSTOM_TZID};VALUE=DATE-TIME:20240101T120000
END:VEVENT
BEGIN:VEVENT
UID:known@example.com
DTSTART;TZID={BERLIN};VALUE=DATE-TIME:20240331T023000
END:VEVENT
END:VCALENDAR"""
    )
    custom_component = next(
        timezone for timezone in calendar.timezones if timezone.tz_name == CUSTOM_TZID
    )
    custom_definition = custom_component.to_ical()

    calendar.add_missing_timezones()

    kept_component = next(
        timezone for timezone in calendar.timezones if timezone.tz_name == CUSTOM_TZID
    )
    assert kept_component.to_ical() == custom_definition
    assert CUSTOM_TZID not in calendar.get_missing_tzids()
    assert {timezone.tz_name for timezone in calendar.timezones} == {
        CUSTOM_TZID,
        BERLIN,
    }


def test_unrecognized_references_stay_missing_but_do_not_block_others(tzp):
    """An unknown TZID remains identifiable while known ones still complete."""
    calendar = calendar_without_vtimezones(
        f"""BEGIN:VCALENDAR
BEGIN:VEVENT
UID:known@example.com
DTSTART;TZID={BERLIN};VALUE=DATE-TIME:20240331T023000
END:VEVENT
BEGIN:VEVENT
UID:unknown@example.com
DTSTART;TZID={UNKNOWN_TZID};VALUE=DATE-TIME:20240101T120000
END:VEVENT
END:VCALENDAR"""
    )

    calendar.add_missing_timezones()

    # the unresolvable reference is still reported as missing ...
    assert calendar.get_missing_tzids() == {UNKNOWN_TZID}
    # ... and nothing was invented for it ...
    assert UNKNOWN_TZID not in {timezone.tz_name for timezone in calendar.timezones}
    # ... while the resolvable reference was completed normally
    assert [timezone.tz_name for timezone in calendar.timezones] == [BERLIN]


def test_unrecognized_reference_survives_the_export_round_trip(tzp):
    """The unknown TZID keeps its place and its local time on re-export."""
    calendar = calendar_without_vtimezones(
        f"""BEGIN:VCALENDAR
BEGIN:VEVENT
UID:unknown@example.com
DTSTART;TZID={UNKNOWN_TZID};VALUE=DATE-TIME:20240101T120000
END:VEVENT
END:VCALENDAR"""
    )

    calendar.add_missing_timezones()
    reparsed = Calendar.from_ical(calendar.to_ical())

    assert reparsed.get_missing_tzids() == {UNKNOWN_TZID}
    event = reparsed.events[0]
    assert _naive(event.start) == datetime(2024, 1, 1, 12, 0)
    assert event["DTSTART"].params["TZID"] == UNKNOWN_TZID


def test_generated_timezone_covers_the_caller_supplied_validity_range(tzp):
    """The generated definition spans exactly the requested date range.

    Two events share ``Europe/Berlin`` and their dates lie on different sides
    of the spring offset switch.  The generated VTIMEZONE therefore has to
    describe both the standard and the daylight offset and all of its
    sub-component start dates must lie within the caller's validity range.
    """
    first_date = date(2024, 1, 1)
    last_date = date(2024, 12, 31)
    calendar = calendar_without_vtimezones(
        f"""BEGIN:VCALENDAR
BEGIN:VEVENT
UID:before-switch@example.com
DTSTART;TZID={BERLIN};VALUE=DATE-TIME:20240330T120000
DTEND;TZID={BERLIN};VALUE=DATE-TIME:20240330T130000
END:VEVENT
BEGIN:VEVENT
UID:after-switch@example.com
DTSTART;TZID={BERLIN};VALUE=DATE-TIME:20240402T120000
DTEND;TZID={BERLIN};VALUE=DATE-TIME:20240402T130000
END:VEVENT
END:VCALENDAR"""
    )

    calendar.add_missing_timezones(first_date=first_date, last_date=last_date)

    assert len(calendar.timezones) == 1
    component = calendar.timezones[0]
    assert component.tz_name == BERLIN
    assert component.standard, "a standard-time definition is required"
    assert component.daylight, "a daylight-time definition is required"

    starts = [
        subcomponent.DTSTART for subcomponent in component.standard + component.daylight
    ]
    for start in starts:
        assert first_date <= start.date() <= last_date
    # both observed transitions of 2024 (spring forward, fall back) are inside
    assert datetime(2024, 3, 31, 3, 0) in starts
    assert any(start.date() == date(2024, 10, 27) for start in starts)


def test_generated_timezone_describes_offsets_on_both_sides_of_switch(tzp):
    """The tzinfo built from the generated component resolves both offsets.

    This checks the component itself rather than relying on a TZID lookup in
    the timezone provider, so it works even for an otherwise unknown id.
    """
    first_date = date(2024, 1, 1)
    last_date = date(2024, 12, 31)
    component = Timezone.from_tzid(
        BERLIN, tzp, first_date=first_date, last_date=last_date
    )
    generated_tzinfo = component.to_tz(tzp, lookup_tzid=False)

    def at(year: int, month: int, day: int) -> datetime:
        """Place a local datetime in the generated timezone.

        pytz tzinfo objects cannot be attached with ``replace``; they have to
        go through ``localize``.  Going through the provider keeps this test
        provider independent.
        """
        return tzp.localize(datetime(year, month, day, 12, 0), generated_tzinfo)

    winter = at(2024, 1, 15)
    summer = at(2024, 7, 15)

    assert winter.utcoffset() == timedelta(hours=1)
    assert winter.dst() == timedelta(0)
    assert summer.utcoffset() == timedelta(hours=2)
    assert summer.dst() == timedelta(hours=1)


def test_narrowing_the_validity_range_shrinks_the_generated_definition(tzp):
    """A short range only keeps transitions that fall inside of it."""
    component = Timezone.from_tzid(
        BERLIN,
        tzp,
        first_date=date(2024, 4, 1),
        last_date=date(2024, 9, 30),
    )
    starts = [
        subcomponent.DTSTART for subcomponent in component.standard + component.daylight
    ]
    assert all(
        date(2024, 4, 1) <= start.date() <= date(2024, 9, 30) for start in starts
    )
    # no fall-back transition can appear before October
    assert all(start.month != 10 for start in starts)


# ---------------------------------------------------------------------------
# 3. Round trip: discovery, completion and export as one behaviour chain.
# ---------------------------------------------------------------------------


def _calendar_with_events_on_both_sides_of_a_switch() -> Calendar:
    return calendar_without_vtimezones(
        f"""BEGIN:VCALENDAR
BEGIN:VEVENT
UID:before-switch@example.com
DTSTART;TZID={BERLIN};VALUE=DATE-TIME:20240330T120000
DTEND;TZID={BERLIN};VALUE=DATE-TIME:20240330T133000
END:VEVENT
BEGIN:VEVENT
UID:after-switch@example.com
DTSTART;TZID={BERLIN};VALUE=DATE-TIME:20240402T120000
DTEND;TZID={BERLIN};VALUE=DATE-TIME:20240402T133000
END:VEVENT
END:VCALENDAR"""
    )


def test_full_chain_discovery_completion_and_round_trip(tzp):
    """Discover, complete, export, re-parse: times must stay identical.

    Both the local wall-clock time (what a subscriber sees in their calendar
    application) and the absolute UTC instant have to survive the chain.
    """
    calendar = _calendar_with_events_on_both_sides_of_a_switch()
    assert calendar.get_missing_tzids() == {BERLIN}

    expected = []
    for event in calendar.events:
        expected.append(
            (
                event.uid,
                _naive(event.start),
                _naive(event.end),
                event.start.astimezone(timezone.utc),
                event.end.astimezone(timezone.utc),
            )
        )

    calendar.add_missing_timezones(
        first_date=date(2024, 1, 1), last_date=date(2024, 12, 31)
    )
    assert calendar.get_missing_tzids() == set()

    reparsed = Calendar.from_ical(calendar.to_ical())
    assert reparsed.get_missing_tzids() == set()
    assert [timezone.tz_name for timezone in reparsed.timezones] == [BERLIN]

    assert len(reparsed.events) == len(expected)
    for event, (uid, local_start, local_end, utc_start, utc_end) in zip(
        reparsed.events, expected
    ):
        assert event.uid == uid
        assert _naive(event.start) == local_start
        assert _naive(event.end) == local_end
        assert event.start.astimezone(timezone.utc) == utc_start
        assert event.end.astimezone(timezone.utc) == utc_end


def test_round_trip_keeps_offsets_on_both_sides_of_the_switch(tzp):
    """After the chain, standard and daylight offsets both resolve correctly."""
    calendar = _calendar_with_events_on_both_sides_of_a_switch()
    calendar.add_missing_timezones(
        first_date=date(2024, 1, 1), last_date=date(2024, 12, 31)
    )

    reparsed = Calendar.from_ical(calendar.to_ical())
    by_uid = {event.uid: event for event in reparsed.events}

    before = by_uid["before-switch@example.com"].start
    after = by_uid["after-switch@example.com"].start
    assert before.utcoffset() == timedelta(hours=1)
    assert after.utcoffset() == timedelta(hours=2)
    assert before.astimezone(timezone.utc) == datetime(
        2024, 3, 30, 11, 0, tzinfo=timezone.utc
    )
    assert after.astimezone(timezone.utc) == datetime(
        2024, 4, 2, 10, 0, tzinfo=timezone.utc
    )


def test_round_trip_with_a_mix_of_known_unknown_and_custom_timezones(tzp):
    """One chain exercises every rule at once.

    * the custom component is authoritative and stays untouched;
    * the known reference gets completed;
    * the unknown reference stays recognizably missing;
    * all local and absolute times are preserved.
    """
    calendar = Calendar.from_ical(
        f"""BEGIN:VCALENDAR
BEGIN:VTIMEZONE
TZID:{CUSTOM_TZID}
BEGIN:STANDARD
DTSTART:19700101T000000
TZOFFSETFROM:+0000
TZOFFSETTO:+0000
TZNAME:CKM
END:STANDARD
END:VTIMEZONE
BEGIN:VEVENT
UID:custom@example.com
DTSTART;TZID={CUSTOM_TZID};VALUE=DATE-TIME:20240101T120000
END:VEVENT
BEGIN:VEVENT
UID:known@example.com
DTSTART;TZID={BERLIN};VALUE=DATE-TIME:20240331T023000
DTEND;TZID={BERLIN};VALUE=DATE-TIME:20240331T033000
END:VEVENT
BEGIN:VEVENT
UID:unknown@example.com
DTSTART;TZID={UNKNOWN_TZID};VALUE=DATE-TIME:20240101T120000
END:VEVENT
END:VCALENDAR"""
    )
    custom_definition = next(
        item for item in calendar.timezones if item.tz_name == CUSTOM_TZID
    ).to_ical()
    known_event = next(
        event for event in calendar.events if event.uid == "known@example.com"
    )
    known_local = (_naive(known_event.start), _naive(known_event.end))
    known_utc = (
        known_event.start.astimezone(timezone.utc),
        known_event.end.astimezone(timezone.utc),
    )

    assert calendar.get_missing_tzids() == {BERLIN, UNKNOWN_TZID}
    calendar.add_missing_timezones(
        first_date=date(2024, 1, 1), last_date=date(2024, 12, 31)
    )
    assert calendar.get_missing_tzids() == {UNKNOWN_TZID}

    reparsed = Calendar.from_ical(calendar.to_ical())

    # custom definition untouched
    kept_custom = next(
        item for item in reparsed.timezones if item.tz_name == CUSTOM_TZID
    )
    assert kept_custom.to_ical() == custom_definition
    # known reference now resolved, unknown one still missing
    assert reparsed.get_missing_tzids() == {UNKNOWN_TZID}
    assert {item.tz_name for item in reparsed.timezones} == {
        CUSTOM_TZID,
        BERLIN,
    }

    events_by_uid = {event.uid: event for event in reparsed.events}
    assert _naive(events_by_uid["custom@example.com"].start) == datetime(
        2024, 1, 1, 12, 0
    )
    assert events_by_uid["custom@example.com"].start.utcoffset() == timedelta(0)
    known = events_by_uid["known@example.com"]
    assert (_naive(known.start), _naive(known.end)) == known_local
    assert (
        known.start.astimezone(timezone.utc),
        known.end.astimezone(timezone.utc),
    ) == known_utc
    unknown = events_by_uid["unknown@example.com"]
    assert _naive(unknown.start) == datetime(2024, 1, 1, 12, 0)
    assert unknown["DTSTART"].params["TZID"] == UNKNOWN_TZID


def test_chain_works_for_a_programmatically_built_calendar(tzp):
    """The same chain is available without ICS text, on a built calendar."""
    calendar = Calendar()
    event = Event()
    event.add(
        "dtstart",
        tzp.localize(datetime(2024, 3, 30, 12, 0), BERLIN),
    )
    event.add(
        "dtend",
        tzp.localize(datetime(2024, 3, 30, 13, 30), BERLIN),
    )
    calendar.add_component(event)
    todo = Todo()
    todo.add("due", tzp.localize(datetime(2024, 10, 27, 2, 30), BERLIN))
    calendar.add_component(todo)

    assert calendar.get_missing_tzids() == {BERLIN}
    local_start = _naive(event.start)
    absolute_start = event.start.astimezone(timezone.utc)

    calendar.add_missing_timezones(
        first_date=date(2024, 1, 1), last_date=date(2024, 12, 31)
    )
    reparsed = Calendar.from_ical(calendar.to_ical())

    assert reparsed.get_missing_tzids() == set()
    reparsed_event = reparsed.events[0]
    assert _naive(reparsed_event.start) == local_start
    assert reparsed_event.start.astimezone(timezone.utc) == absolute_start
    # the todo sits right at the fall-back switch and keeps its local time
    assert _naive(reparsed.todos[0].end) == datetime(2024, 10, 27, 2, 30)


@pytest.mark.parametrize(
    ("tzid", "winter_offset", "summer_offset"),
    [
        (BERLIN, timedelta(hours=1), timedelta(hours=2)),
        (NEW_YORK, timedelta(hours=-5), timedelta(hours=-4)),
    ],
)
def test_completion_round_trips_for_several_known_timezones(
    tzp, tzid, winter_offset, summer_offset
):
    """The chain must hold independently of the completed timezone."""
    calendar = calendar_without_vtimezones(
        f"""BEGIN:VCALENDAR
BEGIN:VEVENT
UID:winter@example.com
DTSTART;TZID={tzid};VALUE=DATE-TIME:20240115T120000
END:VEVENT
BEGIN:VEVENT
UID:summer@example.com
DTSTART;TZID={tzid};VALUE=DATE-TIME:20240715T120000
END:VEVENT
END:VCALENDAR"""
    )
    expected_local = {event.uid: _naive(event.start) for event in calendar.events}
    expected_utc = {
        event.uid: event.start.astimezone(timezone.utc) for event in calendar.events
    }

    calendar.add_missing_timezones(
        first_date=date(2024, 1, 1), last_date=date(2024, 12, 31)
    )
    reparsed = Calendar.from_ical(calendar.to_ical())
    assert reparsed.get_missing_tzids() == set()

    events_by_uid = {event.uid: event for event in reparsed.events}
    assert (
        _naive(events_by_uid["winter@example.com"].start)
        == expected_local["winter@example.com"]
    )
    assert (
        _naive(events_by_uid["summer@example.com"].start)
        == expected_local["summer@example.com"]
    )
    assert (
        events_by_uid["winter@example.com"].start.astimezone(timezone.utc)
        == expected_utc["winter@example.com"]
    )
    assert (
        events_by_uid["summer@example.com"].start.astimezone(timezone.utc)
        == expected_utc["summer@example.com"]
    )
    assert events_by_uid["winter@example.com"].start.utcoffset() == winter_offset
    assert events_by_uid["summer@example.com"].start.utcoffset() == summer_offset
