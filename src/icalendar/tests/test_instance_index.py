"""Tests for :mod:`icalendar.instance_index`.

These tests cover the calendar-synchronization business rules:

* master ``VEVENT`` and ``RECURRENCE-ID`` exceptions of the same ``UID``
  are organized into an instance index;
* the original instance identity (``RECURRENCE-ID``) is preserved while the
  effective meeting time is taken from the latest exception (reschedule);
* ``STATUS:CANCELLED`` exceptions become tombstones and a second import
  (including an older snapshot) does not resurrect them;
* later versions (higher ``SEQUENCE`` / newer ``DTSTAMP`` / later import
  order) override earlier ones, including a newer reinstatement;
* the original master component and its other properties stay traceable.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

import icalendar
from icalendar import Calendar, Event
from icalendar.instance_index import (
    InstanceIdentity,
    InstanceIndex,
    build_instance_index,
    index_calendar,
    sync_calendar,
    organize_instances,
    identity_key,
)
from icalendar.sync import InstanceIndex as SyncInstanceIndex
from icalendar.instances import InstanceIndex as InstancesInstanceIndex

try:  # pragma: no cover - environment dependent
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]


UID = "standup@example.com"
ORIGINAL_MON = datetime(2026, 1, 5, 9, 0)
MOVED_FROM = datetime(2026, 1, 12, 9, 0)
MOVED_TO = datetime(2026, 1, 12, 14, 0)
CANCELLED_AT = datetime(2026, 1, 19, 9, 0)
OVERRIDE_AT = datetime(2026, 1, 26, 9, 0)
OVERRIDE_TO = datetime(2026, 1, 26, 16, 0)


def _ics(lines):
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


MASTER_LINES = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//Test//InstanceIndex//EN",
    "BEGIN:VEVENT",
    f"UID:{UID}",
    "DTSTAMP:20260101T000000Z",
    "DTSTART:20260105T090000",
    "DTEND:20260105T093000",
    "RRULE:FREQ=WEEKLY;BYDAY=MO",
    "SUMMARY:Weekly standup",
    "LOCATION:Room A",
    "DESCRIPTION:Master description kept on the series",
    "SEQUENCE:1",
    "END:VEVENT",
]

MOVED_LINES = [
    "BEGIN:VEVENT",
    f"UID:{UID}",
    "DTSTAMP:20260102T000000Z",
    f"RECURRENCE-ID:{MOVED_FROM:%Y%m%dT%H%M%S}",
    f"DTSTART:{MOVED_TO:%Y%m%dT%H%M%S}",
    "DTEND:20260112T143000",
    "SUMMARY:Weekly standup (moved)",
    "SEQUENCE:2",
    "END:VEVENT",
]

CANCELLED_LINES = [
    "BEGIN:VEVENT",
    f"UID:{UID}",
    "DTSTAMP:20260103T000000Z",
    f"RECURRENCE-ID:{CANCELLED_AT:%Y%m%dT%H%M%S}",
    "STATUS:CANCELLED",
    "SEQUENCE:3",
    "END:VEVENT",
]

CALENDAR_END = ["END:VCALENDAR"]

SERIES_ICS = _ics(MASTER_LINES + MOVED_LINES + CANCELLED_LINES + CALENDAR_END)

MASTER_ONLY_ICS = _ics(MASTER_LINES + CALENDAR_END)

# An older snapshot of the cancelled instance: a plain reschedule with a
# lower sequence and no cancellation.
OLD_REVIVE_LINES = [
    "BEGIN:VEVENT",
    f"UID:{UID}",
    "DTSTAMP:20251230T000000Z",
    f"RECURRENCE-ID:{CANCELLED_AT:%Y%m%dT%H%M%S}",
    "DTSTART:20260119T100000",
    "DTEND:20260119T103000",
    "SUMMARY:Weekly standup (old time)",
    "SEQUENCE:1",
    "END:VEVENT",
]
OLD_SNAPSHOT_ICS = _ics(MASTER_LINES + OLD_REVIVE_LINES + CALENDAR_END)

# A newer version of the moved exception that overrides the 14:00 move.
MOVED_V2_LINES = [
    "BEGIN:VEVENT",
    f"UID:{UID}",
    "DTSTAMP:20260104T000000Z",
    f"RECURRENCE-ID:{MOVED_FROM:%Y%m%dT%H%M%S}",
    f"DTSTART:{datetime(2026, 1, 12, 15, 0):%Y%m%dT%H%M%S}",
    "DTEND:20260112T154500",
    "SUMMARY:Weekly standup (moved again)",
    "SEQUENCE:4",
    "LOCATION:Room B",
    "END:VEVENT",
]
MOVED_V2_ICS = _ics(
    [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
    ]
    + MOVED_V2_LINES
    + CALENDAR_END
)


@pytest.fixture
def index():
    return InstanceIndex.from_ics(SERIES_ICS, source="series.ics")


# ---------------------------------------------------------------------------
# Grouping and identity
# ---------------------------------------------------------------------------


def test_index_groups_master_and_exceptions_by_uid(index):
    assert index.uids == [UID]
    group = index.get_group(UID)
    assert group is not None
    assert group.uid == UID
    # master first occurrence + two exception identities
    assert len(group) == 3
    assert len(index) == 3
    assert len(index.groups) == 1
    assert isinstance(index.groups[UID], icalendar.EventSeries)


def test_master_component_is_retained_and_traceable(index):
    group = index.get_group(UID)
    master = group.master
    assert master is not None
    assert master.name == "VEVENT"
    assert str(master.get("SUMMARY")) == "Weekly standup"
    assert str(master.get("LOCATION")) == "Room A"
    assert str(master.get("DESCRIPTION")) == "Master description kept on the series"
    # The very first master is kept as well.
    assert group.original_master is master
    assert len(group.master_revisions) == 1


def test_preserves_original_identity_after_reschedule(index):
    moved = index.get_instance(UID, MOVED_FROM)
    assert moved is not None
    # The identity is the original RECURRENCE-ID, not the moved DTSTART.
    assert moved.recurrence_id == MOVED_FROM
    assert moved.original_start == MOVED_FROM
    assert moved.key == identity_key(MOVED_FROM)
    identity = InstanceIdentity(UID, MOVED_FROM)
    assert moved.identity == identity
    assert hash(moved.identity) == hash(identity)
    # Looking up by the *new* time does not address the same identity.
    assert index.get_instance(UID, MOVED_TO) is None
    assert index[(UID, MOVED_FROM)] is moved


def test_effective_time_comes_from_latest_exception(index):
    moved = index.get_instance(UID, MOVED_FROM)
    assert moved.start == MOVED_TO
    assert moved.dtstart == MOVED_TO
    assert moved.end == datetime(2026, 1, 12, 14, 30)
    assert moved.rescheduled is True
    assert moved.is_master_instance is False
    assert moved.exception is not None
    assert moved.current.sequence == 2


def test_master_first_instance_uses_master_time(index):
    first = index.get_instance(UID, ORIGINAL_MON)
    assert first is not None
    assert first.start == ORIGINAL_MON
    assert first.end == datetime(2026, 1, 5, 9, 30)
    assert first.exception is None
    assert first.is_master_instance is True
    assert first.summary == "Weekly standup"


def test_master_attributes_fall_back_and_are_traceable(index):
    moved = index.get_instance(UID, MOVED_FROM)
    # Exception overrides SUMMARY...
    assert moved.summary == "Weekly standup (moved)"
    assert moved.property_source("SUMMARY") == "exception"
    # ...while every other master attribute remains available.
    assert moved.location == "Room A"
    assert moved.property_source("LOCATION") == "master"
    assert moved.description == "Master description kept on the series"
    assert moved.property_source("DESCRIPTION") == "master"
    assert moved.master is index.get_group(UID).master
    assert moved.original_master is index.get_group(UID).original_master
    provenance = moved.provenance("LOCATION")
    assert provenance["source"] == "master"
    assert provenance["value"] == "Room A"
    assert "master" in provenance["revision"]
    # Mapping-style access works and returns plain Python strings.
    assert moved["SUMMARY"] == "Weekly standup (moved)"
    assert isinstance(moved.get("SUMMARY"), str)


def test_materialized_event_merges_without_mutating_master(index):
    group = index.get_group(UID)
    master_summary = str(group.master.get("SUMMARY"))
    moved = index.get_instance(UID, MOVED_FROM)
    merged = moved.to_event()
    assert merged.name == "VEVENT"
    assert str(merged["UID"]) == UID
    # Identity preserved on the materialized exception.
    assert merged.recurrence_id == MOVED_FROM
    assert merged.DTSTART == MOVED_TO
    assert str(merged["SUMMARY"]) == "Weekly standup (moved)"
    # Inherited master property.
    assert str(merged["LOCATION"]) == "Room A"
    # The stored master object was not mutated by materialization.
    assert str(group.master.get("SUMMARY")) == master_summary
    assert "RECURRENCE-ID" not in group.master
    # The materialized event round-trips through iCalendar parsing.
    reparsed = Event.from_ical(merged.to_ical())
    assert reparsed.recurrence_id == MOVED_FROM
    assert reparsed.DTSTART == MOVED_TO


# ---------------------------------------------------------------------------
# Cancellation and repeated imports
# ---------------------------------------------------------------------------


def test_cancelled_instance_is_a_tombstone(index):
    cancelled = index.get_instance(UID, CANCELLED_AT)
    assert cancelled is not None
    assert cancelled.cancelled is True
    assert cancelled.is_cancelled is True
    assert cancelled.active is False
    assert cancelled.status == "CANCELLED"
    assert cancelled in index.cancelled_instances()
    assert cancelled not in index.active_instances()
    # A cancellation without DTSTART keeps the original identity time.
    assert cancelled.start == CANCELLED_AT
    assert cancelled.exception.is_cancelled is True
    active_days = [inst.original_start.day for inst in index.active_instances()]
    assert active_days == [5, 12]


def test_second_import_is_idempotent(index):
    report = index.import_ics(SERIES_ICS)
    assert report.events_seen == 3
    assert report.revisions_added == 0
    assert report.duplicates_skipped == 3
    assert len(index) == 3
    assert len(index.get_group(UID).master_revisions) == 1
    moved = index.get_instance(UID, MOVED_FROM)
    assert len(moved.revisions) == 1
    assert len(index.cancelled_instances()) == 1
    # Importing a freshly parsed Calendar object is idempotent too.
    report2 = index.import_calendar(Calendar.from_ical(SERIES_ICS))
    assert report2.revisions_added == 0
    assert report2.duplicates_skipped == 3


def test_reimporting_older_snapshot_does_not_resurrect_cancelled(index):
    # The index already knows the cancellation (SEQUENCE 3).  A later import
    # of an older feed that only carries a lower-sequence reschedule for the
    # same identity must not revive the instance.  The master block is
    # byte-identical to the one already stored and is deduplicated.
    report = index.import_ics(OLD_SNAPSHOT_ICS, source="old-feed.ics")
    assert report.events_seen == 2
    assert report.revisions_added == 1  # only the old reschedule is new
    assert report.duplicates_skipped == 1  # the unchanged master
    cancelled = index.get_instance(UID, CANCELLED_AT)
    assert cancelled.cancelled is True
    assert len(index.cancelled_instances()) == 1
    assert index.get_instance(UID, CANCELLED_AT) in index.cancelled_instances()
    # The old reschedule is retained as history but does not win.
    assert len(cancelled.revisions) == 2
    assert cancelled.current.sequence == 3
    assert cancelled.start == CANCELLED_AT


def test_master_only_reimport_keeps_tombstone(index):
    index.import_ics(MASTER_ONLY_ICS)
    cancelled = index.get_instance(UID, CANCELLED_AT)
    assert cancelled is not None
    assert cancelled.cancelled
    assert len(index.active_instances()) == 2


def test_cancellation_survives_json_state_roundtrip(tmp_path):
    index = InstanceIndex.from_ics(SERIES_ICS)
    state = index.to_state()
    assert state["format"] == "icalendar-instance-index"
    assert state["format_version"] == 1

    restored = InstanceIndex.from_state(state)
    assert len(restored) == 3
    cancelled = restored.get_instance(UID, CANCELLED_AT)
    assert cancelled.cancelled

    # A second import into the restored store (older snapshot) still does
    # not resurrect the cancelled instance.
    restored.import_ics(OLD_SNAPSHOT_ICS)
    assert restored.get_instance(UID, CANCELLED_AT).cancelled

    # JSON text and file persistence paths.
    json_text = index.to_json()
    again = InstanceIndex.from_json(json_text)
    assert again.get_instance(UID, MOVED_FROM).start == MOVED_TO
    path = index.save(tmp_path / "index-state.json")
    loaded = InstanceIndex.load(path)
    assert loaded.get_instance(UID, CANCELLED_AT).cancelled
    assert json.loads((tmp_path / "index-state.json").read_text(encoding="utf-8"))[
        "format"
    ]


def test_fresh_index_importing_cancel_then_reimport_same_bytes():
    first = InstanceIndex.from_ics(SERIES_ICS)
    second = InstanceIndex()
    second.import_ics(SERIES_ICS)
    second.import_ics(SERIES_ICS)
    assert len(second.cancelled_instances()) == 1
    assert second.get_instance(UID, CANCELLED_AT).cancelled
    # Both stores agree on the resolved view.
    assert [i.start for i in first.instances()] == [i.start for i in second.instances()]


# ---------------------------------------------------------------------------
# Version override precedence
# ---------------------------------------------------------------------------


def test_newer_version_overrides_earlier_exception(index):
    index.import_ics(MOVED_V2_ICS, source="v2.ics")
    moved = index.get_instance(UID, MOVED_FROM)
    assert moved.start == datetime(2026, 1, 12, 15, 0)
    assert moved.end == datetime(2026, 1, 12, 15, 45)
    assert moved.summary == "Weekly standup (moved again)"
    assert moved.location == "Room B"  # v2 overrides even the inherited location
    assert moved.current.sequence == 4
    assert len(moved.revisions) == 2
    # History is preserved and ordered oldest-first.
    ranks = [r.sequence for r in moved.history]
    assert ranks == [2, 4]


def test_sequence_takes_precedence_over_import_order():
    idx = InstanceIndex()
    old = Event()
    old.add("UID", UID)
    old.add("DTSTAMP", datetime(2026, 1, 10, tzinfo=timezone.utc))
    old.add("RECURRENCE-ID", MOVED_FROM)
    old.add("DTSTART", MOVED_TO)
    old.add("SEQUENCE", 5)
    idx.add_event(old)

    newer_but_lower_sequence = Event()
    newer_but_lower_sequence.add("UID", UID)
    newer_but_lower_sequence.add("DTSTAMP", datetime(2026, 1, 20, tzinfo=timezone.utc))
    newer_but_lower_sequence.add("RECURRENCE-ID", MOVED_FROM)
    newer_but_lower_sequence.add("DTSTART", datetime(2026, 1, 12, 18, 0))
    newer_but_lower_sequence.add("SEQUENCE", 1)
    idx.add_event(newer_but_lower_sequence)

    moved = idx.get_instance(UID, MOVED_FROM)
    # SEQUENCE is the revision counter: seq 5 stays authoritative.
    assert moved.start == MOVED_TO
    assert moved.current.sequence == 5


def test_later_document_order_wins_without_sequence():
    idx = InstanceIndex()

    def exception(at, start, summary, stamp):
        event = Event()
        event.add("UID", UID)
        event.add("DTSTAMP", stamp)
        event.add("RECURRENCE-ID", at)
        event.add("DTSTART", start)
        event.add("SUMMARY", summary)
        return event

    stamp = datetime(2026, 1, 2, tzinfo=timezone.utc)
    idx.add_event(exception(MOVED_FROM, datetime(2026, 1, 12, 14, 0), "first", stamp))
    idx.add_event(exception(MOVED_FROM, datetime(2026, 1, 12, 16, 0), "second", stamp))
    moved = idx.get_instance(UID, MOVED_FROM)
    assert moved.start == datetime(2026, 1, 12, 16, 0)
    assert moved.summary == "second"


def test_newer_reinstatement_overrides_cancellation(index):
    # A later CONFIRMED version with a higher sequence brings the instance back.
    reinstated = Event()
    reinstated.add("UID", UID)
    reinstated.add("DTSTAMP", datetime(2026, 1, 10, tzinfo=timezone.utc))
    reinstated.add("RECURRENCE-ID", CANCELLED_AT)
    reinstated.add("DTSTART", datetime(2026, 1, 19, 9, 0))
    reinstated.add("DTEND", datetime(2026, 1, 19, 9, 30))
    reinstated.add("STATUS", "CONFIRMED")
    reinstated.add("SEQUENCE", 9)
    idx = index
    idx.add_event(reinstated)
    instance = idx.get_instance(UID, CANCELLED_AT)
    assert instance.cancelled is False
    assert instance.active is True
    assert instance.status == "CONFIRMED"
    assert instance.start == datetime(2026, 1, 19, 9, 0)
    assert len(idx.cancelled_instances()) == 0
    assert CANCELLED_AT in [i.original_start for i in idx.active_instances()]


# ---------------------------------------------------------------------------
# All-day and timezone identities
# ---------------------------------------------------------------------------


def test_all_day_date_identity():
    ics = _ics(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "BEGIN:VEVENT",
            "UID:allday@example.com",
            "DTSTAMP:20260101T000000Z",
            "DTSTART;VALUE=DATE:20260105",
            "SUMMARY:All-day series",
            "RRULE:FREQ=DAILY;COUNT=3",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "UID:allday@example.com",
            "DTSTAMP:20260102T000000Z",
            "RECURRENCE-ID;VALUE=DATE:20260106",
            "DTSTART;VALUE=DATE:20260107",
            "SUMMARY:Moved all-day",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "UID:allday@example.com",
            "DTSTAMP:20260103T000000Z",
            "RECURRENCE-ID;VALUE=DATE:20260107",
            "STATUS:CANCELLED",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    idx = InstanceIndex.from_ics(ics)
    moved = idx.get_instance("allday@example.com", date(2026, 1, 6))
    assert isinstance(moved.original_start, date)
    assert not isinstance(moved.original_start, datetime)
    assert moved.start == date(2026, 1, 7)
    assert moved.summary == "Moved all-day"
    cancelled = idx.get_instance("allday@example.com", date(2026, 1, 7))
    assert cancelled.cancelled
    assert isinstance(cancelled.original_start, date)


@pytest.mark.skipif(ZoneInfo is None, reason="zoneinfo unavailable")
def test_aware_identity_matches_same_instant_in_other_tz():
    ics = _ics(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "BEGIN:VEVENT",
            "UID:tz@example.com",
            "DTSTAMP:20260101T000000Z",
            "DTSTART;TZID=America/New_York:20260105T090000",
            "RRULE:FREQ=WEEKLY",
            "SUMMARY:TZ meeting",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "UID:tz@example.com",
            "DTSTAMP:20260102T000000Z",
            "RECURRENCE-ID;TZID=America/New_York:20260112T090000",
            "DTSTART;TZID=America/New_York:20260112T140000",
            "SUMMARY:TZ moved",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    idx = InstanceIndex.from_ics(ics)
    ny = datetime(2026, 1, 12, 9, 0, tzinfo=ZoneInfo("America/New_York"))
    utc_equivalent = datetime(2026, 1, 12, 14, 0, tzinfo=timezone.utc)
    by_ny = idx.get_instance("tz@example.com", ny)
    by_utc = idx.get_instance("tz@example.com", utc_equivalent)
    assert by_ny is not None and by_utc is not None
    assert by_ny is by_utc
    assert by_ny.start.hour == 14
    # The effective time keeps the parsed New York timezone.
    assert by_ny.start.tzinfo is not None


# ---------------------------------------------------------------------------
# Operations API (producers of reschedule / cancellation)
# ---------------------------------------------------------------------------


def _master_index():
    idx = InstanceIndex()
    master = Event()
    master.add("UID", UID)
    master.add("DTSTAMP", datetime(2026, 1, 1, tzinfo=timezone.utc))
    master.add("DTSTART", ORIGINAL_MON)
    master.add("DTEND", datetime(2026, 1, 5, 9, 30))
    master.add("RRULE", "FREQ=WEEKLY;BYDAY=MO")
    master.add("SUMMARY", "Weekly standup")
    master.add("LOCATION", "Room A")
    master.add("SEQUENCE", 1)
    idx.add_event(master)
    return idx


def test_reschedule_operation_preserves_identity_and_sets_new_time():
    idx = _master_index()
    instance = idx.reschedule(
        UID,
        MOVED_FROM,
        datetime(2026, 1, 12, 15, 0),
        datetime(2026, 1, 12, 15, 45),
        summary="Rescheduled via API",
    )
    assert instance.original_start == MOVED_FROM
    assert instance.start == datetime(2026, 1, 12, 15, 0)
    assert instance.summary == "Rescheduled via API"
    assert instance.sequence == 2  # master seq 1 + 1
    ical = instance.to_ical().decode()
    assert "RECURRENCE-ID:20260112T090000" in ical
    assert "DTSTART:20260112T150000" in ical
    assert "SEQUENCE:2" in ical
    # The master stays untouched.
    assert idx.get_group(UID).master.DTSTART == ORIGINAL_MON


def test_cancel_operation_records_tombstone():
    idx = _master_index()
    instance = idx.cancel(UID, CANCELLED_AT, reason="Public holiday")
    assert instance.cancelled
    assert instance.status == "CANCELLED"
    assert len(idx.cancelled_instances()) == 1
    ical = instance.to_ical().decode()
    assert "STATUS:CANCELLED" in ical
    assert f"RECURRENCE-ID:{CANCELLED_AT:%Y%m%dT%H%M%S}" in ical
    assert "COMMENT:Public holiday" in ical
    # Re-importing the exported state into a new index keeps the tombstone.
    exported = idx.to_ical()
    rebuilt = InstanceIndex.from_ics(exported)
    assert rebuilt.get_instance(UID, CANCELLED_AT).cancelled


def test_reschedule_then_cancel_uses_latest_version():
    idx = _master_index()
    idx.reschedule(UID, MOVED_FROM, datetime(2026, 1, 12, 16, 0))
    cancelled = idx.cancel(UID, MOVED_FROM)
    assert cancelled.cancelled
    assert cancelled.current.sequence == 3
    # A later reschedule with explicit higher sequence revives the time view
    # only if it is not cancelled; use reinstate for that.
    revived = idx.reinstate(UID, MOVED_FROM, datetime(2026, 1, 12, 17, 0))
    assert not revived.cancelled
    assert revived.start == datetime(2026, 1, 12, 17, 0)


# ---------------------------------------------------------------------------
# Export / merge / access styles / package API
# ---------------------------------------------------------------------------


def test_export_calendar_roundtrip(index):
    calendar = index.to_calendar()
    assert isinstance(calendar, Calendar)
    events = calendar.walk("VEVENT")
    # master + one winning component per identity (3 identities)
    assert len(events) == 3
    rebuilt = InstanceIndex.from_calendar(calendar)
    assert len(rebuilt) == 3
    assert rebuilt.get_instance(UID, MOVED_FROM).start == MOVED_TO
    assert rebuilt.get_instance(UID, CANCELLED_AT).cancelled

    materialized = index.to_calendar(materialized=True)
    assert len(materialized.walk("VEVENT")) == 3
    moved = InstanceIndex.from_calendar(materialized).get_instance(UID, MOVED_FROM)
    assert moved.summary == "Weekly standup (moved)"
    assert moved.location == "Room A"


def test_merge_combines_indexes_and_dedupes():
    base = InstanceIndex.from_ics(MASTER_ONLY_ICS)
    extras_ics = _ics(
        ["BEGIN:VCALENDAR", "VERSION:2.0"]
        + MOVED_LINES
        + CANCELLED_LINES
        + CALENDAR_END
    )
    extras = InstanceIndex.from_ics(extras_ics)
    report = base.merge(extras)
    assert report.revisions_added == 2
    assert len(base) == 3
    assert base.get_instance(UID, MOVED_FROM).start == MOVED_TO
    assert base.get_instance(UID, CANCELLED_AT).cancelled
    # Merging again is a no-op.
    again = base.merge(extras)
    assert again.revisions_added == 0
    assert again.duplicates_skipped == 2


def test_dict_style_and_contains_access(index):
    assert UID in index
    assert (UID, MOVED_FROM) in index
    assert InstanceIdentity(UID, MOVED_FROM) in index
    assert index[UID] is index.get_group(UID)
    assert index[(UID, MOVED_FROM)].start == MOVED_TO
    assert index[InstanceIdentity(UID, CANCELLED_AT)].cancelled
    assert "nope" not in index
    with pytest.raises(KeyError):
        index["missing-uid"]
    with pytest.raises(KeyError):
        index[(UID, datetime(2030, 1, 1))]


def test_module_level_constructors_and_aliases():
    for factory in (
        build_instance_index,
        index_calendar,
        sync_calendar,
        organize_instances,
    ):
        created = factory(SERIES_ICS)
        assert isinstance(created, InstanceIndex)
        assert created.get_instance(UID, CANCELLED_AT).cancelled
    assert SyncInstanceIndex is InstanceIndex
    assert InstancesInstanceIndex is InstanceIndex
    assert icalendar.InstanceIndex is InstanceIndex
    assert icalendar.CalendarSync is InstanceIndex
    calendar = Calendar.from_ical(SERIES_ICS)
    via_method = calendar.instance_index(source="method")
    assert isinstance(via_method, InstanceIndex)
    assert via_method.get_instance(UID, MOVED_FROM).location == "Room A"


def test_event_recurrence_id_and_status_properties():
    calendar = Calendar.from_ical(SERIES_ICS)
    by_rid = {}
    master = None
    for event in calendar.walk("VEVENT"):
        if event.recurrence_id is None:
            master = event
        else:
            by_rid[event.recurrence_id] = event
    assert master is not None and master.recurrence_id is None
    assert master.status is None
    moved_event = by_rid[MOVED_FROM]
    assert moved_event.recurrence_id == MOVED_FROM
    assert moved_event.status is None
    cancelled_event = by_rid[CANCELLED_AT]
    assert cancelled_event.status == "CANCELLED"


def test_empty_and_minimal_calendars():
    empty = InstanceIndex.from_ics(
        b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
    )
    assert len(empty) == 0
    assert empty.uids == []
    assert empty.instances() == []
    assert empty.active_instances() == []
    assert empty.cancelled_instances() == []
    assert empty.get_instance("whatever", datetime(2026, 1, 1)) is None
    # A calendar with only a master event works.
    only_master = InstanceIndex.from_ics(MASTER_ONLY_ICS)
    assert len(only_master) == 1
    assert only_master.active_instances()[0].summary == "Weekly standup"


def test_report_is_serializable(index):
    report = index.import_ics(SERIES_ICS)
    data = report.to_dict()
    assert data["duplicates_skipped"] == 3
    assert json.dumps(data)  # JSON serializable


def test_identity_key_canonicalization():
    assert identity_key(datetime(2026, 1, 12, 9, 0)) == identity_key(
        datetime(2026, 1, 12, 9, 0)
    )
    ny = datetime(2026, 1, 12, 9, 0, tzinfo=timezone(timedelta(hours=-5)))
    utc = datetime(2026, 1, 12, 14, 0, tzinfo=timezone.utc)
    assert identity_key(ny) == identity_key(utc)
    assert identity_key(date(2026, 1, 12)) != identity_key(datetime(2026, 1, 12))
    assert identity_key(None) == ("none",)


def test_dict_state_roundtrip_and_convenience_aliases(index):
    state = index.to_dict()
    assert isinstance(state, dict)
    restored = InstanceIndex.from_dict(state)
    assert restored.get_instance(UID, MOVED_FROM).start == MOVED_TO
    assert restored.get_instance(UID, CANCELLED_AT).cancelled

    moved = index.get_instance(UID, MOVED_FROM)
    assert moved.time == MOVED_TO
    assert moved.meeting_time == MOVED_TO
    assert index.all_instances == index.instances(include_cancelled=True)
    assert index.meetings == index.active_instances()


def test_constructor_events_and_method_aliases():
    calendar = Calendar.from_ical(SERIES_ICS)
    events = calendar.walk("VEVENT")
    by_events = InstanceIndex(events=events)
    assert len(by_events) == 3
    assert by_events.get_instance(UID, CANCELLED_AT).cancelled

    aliased = InstanceIndex()
    aliased.add(SERIES_ICS)  # generic add accepts ICS bytes
    assert len(aliased) == 3
    aliased.sync(MASTER_ONLY_ICS)  # idempotent master
    assert aliased.get_instance(UID, MOVED_FROM).start == MOVED_TO
    assert aliased.get_instance(UID, CANCELLED_AT).cancelled
    report = aliased.add_calendar(Calendar.from_ical(SERIES_ICS))
    assert report.revisions_added == 0
    assert report.duplicates_skipped == 3
    assert len(aliased.cancelled_instances()) == 1


def test_sync_calendars_function_merges_feeds():
    merged = organize_instances(SERIES_ICS)
    from icalendar.instance_index import sync_calendars

    extras_ics = _ics(
        ["BEGIN:VCALENDAR", "VERSION:2.0"] + MOVED_LINES + CANCELLED_LINES + CALENDAR_END
    )
    combined = sync_calendars(MASTER_ONLY_ICS, extras_ics)
    assert len(combined) == 3
    assert combined.get_instance(UID, MOVED_FROM).start == MOVED_TO
    assert combined.get_instance(UID, CANCELLED_AT).cancelled
    # The single-calendar helpers agree.
    assert index_calendar(SERIES_ICS).get_instance(UID, CANCELLED_AT).cancelled
    assert sync_calendar(SERIES_ICS).get_instance(UID, MOVED_FROM).summary == (
        "Weekly standup (moved)"
    )
    assert merged is not None
