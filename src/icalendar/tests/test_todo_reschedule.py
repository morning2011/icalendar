"""Business tests for rescheduling VTODOs.

When a todo is rescheduled, the library must preserve the different ways in
which a VTODO expresses its deadline:

* ``DTSTART`` + ``DUE``
* ``DTSTART`` + ``DURATION``
* ``DUE`` without ``DTSTART``
* ``DURATION`` without ``DTSTART``

Editing must never leave both ``DUE`` and ``DURATION`` in the serialized
component, a parse/serialize round trip must reproduce the intended due time
and duration, and all other VTODO properties (and subcomponents) must be
preserved.
"""

from datetime import date, datetime, timedelta

import pytest

from icalendar import Calendar, Todo
from icalendar.error import IncompleteComponent, InvalidCalendar


DUE_TODO_ICS = """BEGIN:VTODO
UID:due-style-todo
DTSTAMP:20250101T000000Z
CREATED:20241201T000000Z
DTSTART:20260101T090000
DUE:20260101T170000
SUMMARY:Write the quarterly report
DESCRIPTION:Finish the numbers and send to the manager
STATUS:IN-PROGRESS
PRIORITY:1
CATEGORIES:work,urgent
X-CUSTOM-FIELD:keep-me
BEGIN:VALARM
TRIGGER:-PT1H
ACTION:DISPLAY
DESCRIPTION:Report due soon
END:VALARM
END:VTODO
"""

DURATION_TODO_ICS = """BEGIN:VTODO
UID:duration-style-todo
DTSTAMP:20250101T000000Z
DTSTART:20260101T090000
DURATION:PT8H
SUMMARY:Deep work block
STATUS:NEEDS-ACTION
CATEGORIES:focus
END:VTODO
"""

DUE_ONLY_TODO_ICS = """BEGIN:VTODO
UID:due-only-todo
DTSTAMP:20250101T000000Z
DUE;VALUE=DATE:20260101
SUMMARY:Pay rent on the first
STATUS:NEEDS-ACTION
END:VTODO
"""

DURATION_ONLY_TODO_ICS = """BEGIN:VTODO
UID:duration-only-todo
DTSTAMP:20250101T000000Z
DURATION:P5D
SUMMARY:Task spanning five days
STATUS:NEEDS-ACTION
END:VTODO
"""


def timing_lines(ics_bytes: bytes) -> list[str]:
    """Return the serialized timing property lines of a VTODO serialization."""
    return [
        line
        for line in ics_bytes.decode().splitlines()
        if line.startswith(("DTSTART", "DUE", "DURATION"))
    ]


def round_trip(todo: Todo) -> Todo:
    """Serialize and re-parse a todo."""
    return Todo.from_ical(todo.to_ical())


class TestRescheduleDueStyle:
    """A todo with DTSTART + DUE keeps the DTSTART + DUE combination."""

    def test_reschedule_moves_due_and_keeps_start(self):
        todo = Todo.from_ical(DUE_TODO_ICS)
        new_due = datetime(2026, 2, 1, 17, 0)

        result = todo.reschedule(new_due)

        assert result is todo  # mutated in place, fluent return
        assert todo.DTSTART == datetime(2026, 1, 1, 9, 0)
        assert todo.DUE == new_due
        assert "DURATION" not in todo
        assert "DUE" in todo

    def test_serialization_has_due_without_duration(self):
        todo = Todo.from_ical(DUE_TODO_ICS)
        todo.reschedule(datetime(2026, 2, 1, 17, 0))

        lines = timing_lines(todo.to_ical())
        assert lines == [
            "DTSTART:20260101T090000",
            "DUE:20260201T170000",
        ]
        assert not any(line.startswith("DURATION") for line in lines)

    def test_round_trip_due_and_duration_match_intent(self):
        todo = Todo.from_ical(DUE_TODO_ICS)
        new_due = datetime(2026, 2, 1, 17, 0)
        todo.reschedule(new_due)

        reloaded = round_trip(todo)

        assert reloaded.start == datetime(2026, 1, 1, 9, 0)
        assert reloaded.end == new_due
        assert reloaded.duration == new_due - datetime(2026, 1, 1, 9, 0)
        assert "DURATION" not in reloaded
        assert "DUE" in reloaded

    def test_other_vtodo_fields_and_alarm_are_preserved(self):
        todo = Todo.from_ical(DUE_TODO_ICS)
        todo.reschedule(datetime(2026, 2, 1, 17, 0))
        reloaded = round_trip(todo)

        assert reloaded["UID"] == "due-style-todo"
        assert str(reloaded["SUMMARY"]) == "Write the quarterly report"
        assert str(reloaded["DESCRIPTION"]) == (
            "Finish the numbers and send to the manager"
        )
        assert reloaded["STATUS"] == "IN-PROGRESS"
        assert int(reloaded["PRIORITY"]) == 1
        assert str(reloaded["X-CUSTOM-FIELD"]) == "keep-me"
        assert reloaded.get("CREATED").dt.replace(tzinfo=None) == datetime(
            2024, 12, 1, 0, 0
        )
        assert list(reloaded["CATEGORIES"]) == ["work", "urgent"]
        alarms = reloaded.walk("VALARM")
        assert len(alarms) == 1
        trigger = alarms[0]["TRIGGER"]
        trigger_value = trigger.td if hasattr(trigger, "td") else trigger.dt
        assert trigger_value == timedelta(hours=-1)


class TestRescheduleDurationStyle:
    """A todo with DTSTART + DURATION keeps the DTSTART + DURATION combination."""

    def test_reschedule_to_new_due_keeps_duration_and_shifts_start(self):
        todo = Todo.from_ical(DURATION_TODO_ICS)
        new_due = datetime(2026, 3, 1, 12, 0)

        todo.reschedule(new_due)

        assert "DUE" not in todo
        assert todo.DURATION == timedelta(hours=8)
        assert todo.DTSTART == datetime(2026, 3, 1, 4, 0)
        assert todo.end == new_due
        assert todo.duration == timedelta(hours=8)

    def test_serialization_has_duration_without_due(self):
        todo = Todo.from_ical(DURATION_TODO_ICS)
        todo.reschedule(datetime(2026, 3, 1, 12, 0))

        lines = timing_lines(todo.to_ical())
        assert lines == [
            "DTSTART:20260301T040000",
            "DURATION:PT8H",
        ]
        assert not any(line.startswith("DUE") for line in lines)

    def test_round_trip_preserves_due_time_and_duration(self):
        todo = Todo.from_ical(DURATION_TODO_ICS)
        todo.reschedule(datetime(2026, 3, 1, 12, 0))

        reloaded = round_trip(todo)

        assert reloaded.duration == timedelta(hours=8)
        assert reloaded.end == datetime(2026, 3, 1, 12, 0)
        assert reloaded.start == datetime(2026, 3, 1, 4, 0)
        assert "DURATION" in reloaded
        assert "DUE" not in reloaded

    def test_new_duration_with_locked_start(self):
        todo = Todo.from_ical(DURATION_TODO_ICS)
        todo.reschedule(duration=timedelta(hours=2))

        assert todo.DTSTART == datetime(2026, 1, 1, 9, 0)
        assert todo.DURATION == timedelta(hours=2)
        assert todo.end == datetime(2026, 1, 1, 11, 0)
        assert "DUE" not in todo

        reloaded = round_trip(todo)
        assert reloaded.duration == timedelta(hours=2)
        assert reloaded.end == datetime(2026, 1, 1, 11, 0)

    def test_fields_preserved(self):
        todo = Todo.from_ical(DURATION_TODO_ICS)
        todo.reschedule(datetime(2026, 3, 1, 12, 0))
        reloaded = round_trip(todo)
        assert reloaded["UID"] == "duration-style-todo"
        assert str(reloaded["SUMMARY"]) == "Deep work block"
        assert reloaded["STATUS"] == "NEEDS-ACTION"
        assert [str(c) for c in reloaded["CATEGORIES"]] == ["focus"]


class TestRescheduleWithoutDtstart:
    """Todos without DTSTART keep their distinct property combination."""

    def test_due_only_date_todo_stays_due_only(self):
        todo = Todo.from_ical(DUE_ONLY_TODO_ICS)

        todo.reschedule(date(2026, 2, 1))

        assert "DTSTART" not in todo
        assert "DURATION" not in todo
        assert todo["DUE"].dt == date(2026, 2, 1)
        assert timing_lines(todo.to_ical()) == ["DUE;VALUE=DATE:20260201"]

    def test_due_only_round_trip_gives_due_and_zero_duration(self):
        todo = Todo.from_ical(DUE_ONLY_TODO_ICS)
        todo.reschedule(date(2026, 2, 1))

        reloaded = round_trip(todo)

        assert "DTSTART" not in reloaded
        assert "DURATION" not in reloaded
        assert reloaded.end == date(2026, 2, 1)
        assert reloaded.duration == timedelta(0)
        with pytest.raises(IncompleteComponent):
            _ = reloaded.start
        assert str(reloaded["SUMMARY"]) == "Pay rent on the first"

    def test_due_only_rescheduled_to_datetime(self):
        todo = Todo.from_ical(DUE_ONLY_TODO_ICS)
        todo.reschedule(datetime(2026, 2, 1, 9, 30))

        reloaded = round_trip(todo)
        assert "DTSTART" not in reloaded
        assert reloaded.end == datetime(2026, 2, 1, 9, 30)
        assert reloaded.duration == timedelta(0)

    def test_duration_only_todo_keeps_duration_combination(self):
        todo = Todo.from_ical(DURATION_ONLY_TODO_ICS)

        todo.reschedule(duration=timedelta(days=3))

        assert "DTSTART" not in todo
        assert "DUE" not in todo
        assert todo.DURATION == timedelta(days=3)
        assert timing_lines(todo.to_ical()) == ["DURATION:P3D"]

        reloaded = round_trip(todo)
        assert reloaded.duration == timedelta(days=3)
        assert "DTSTART" not in reloaded
        assert "DUE" not in reloaded
        assert str(reloaded["SUMMARY"]) == "Task spanning five days"

    def test_duration_only_getter_returns_explicit_duration(self):
        todo = Todo.from_ical(DURATION_ONLY_TODO_ICS)
        assert todo.duration == timedelta(days=5)
        with pytest.raises(IncompleteComponent):
            _ = todo.end
        with pytest.raises(IncompleteComponent):
            _ = todo.start


class TestNoConflictingFields:
    """Across every edit path, DUE and DURATION are never both serialized."""

    @pytest.mark.parametrize(
        "ics,edit",
        [
            (DUE_TODO_ICS, lambda t: t.reschedule(datetime(2026, 5, 1, 12))),
            (DUE_TODO_ICS, lambda t: t.set_end(datetime(2026, 5, 1, 12))),
            (
                DUE_TODO_ICS,
                lambda t: t.set_end(datetime(2026, 5, 1, 12), locked="duration"),
            ),
            (DUE_TODO_ICS, lambda t: setattr(t, "duration", timedelta(hours=2))),
            (
                DUE_TODO_ICS,
                lambda t: t.set_duration(timedelta(hours=2)),
            ),
            (
                DURATION_TODO_ICS,
                lambda t: t.reschedule(datetime(2026, 5, 1, 12)),
            ),
            (
                DURATION_TODO_ICS,
                lambda t: t.set_end(datetime(2026, 5, 1, 12)),
            ),
            (
                DURATION_TODO_ICS,
                lambda t: t.set_end(datetime(2026, 5, 1, 12), locked="duration"),
            ),
            (
                DURATION_TODO_ICS,
                lambda t: t.set_duration(timedelta(hours=3), locked="end"),
            ),
            (DUE_ONLY_TODO_ICS, lambda t: t.reschedule(date(2026, 5, 1))),
            (
                DURATION_ONLY_TODO_ICS,
                lambda t: t.reschedule(duration=timedelta(days=2)),
            ),
        ],
    )
    def test_never_both_due_and_duration(self, ics, edit):
        todo = Todo.from_ical(ics)
        edit(todo)
        lines = timing_lines(todo.to_ical())
        has_due = any(line.startswith("DUE") for line in lines)
        has_duration = any(line.startswith("DURATION") for line in lines)
        assert not (has_due and has_duration), lines
        # The result must still parse and expose a consistent schedule.
        reloaded = Todo.from_ical(todo.to_ical())
        assert reloaded is not None


class TestLockingEditApi:
    """The explicit set_start/set_end/set_duration locking API."""

    def test_duration_setter_default_locks_start(self):
        todo = Todo.from_ical(DUE_TODO_ICS)
        todo.duration = timedelta(hours=4)

        assert todo.DTSTART == datetime(2026, 1, 1, 9, 0)
        assert "DUE" not in todo
        assert todo.DURATION == timedelta(hours=4)
        assert todo.end == datetime(2026, 1, 1, 13, 0)

    def test_set_duration_locked_end_moves_start(self):
        todo = Todo.from_ical(DUE_TODO_ICS)
        todo.set_duration(timedelta(hours=3), locked="end")

        # The DUE property is replaced by DURATION, but the end instant is
        # preserved: DTSTART moves so that DUE's old instant = start + duration.
        assert "DUE" not in todo
        assert todo.DTSTART == datetime(2026, 1, 1, 14, 0)
        assert todo.DURATION == timedelta(hours=3)
        assert todo.end == datetime(2026, 1, 1, 17, 0)

    def test_set_end_locked_duration_keeps_duration(self):
        todo = Todo.from_ical(DURATION_TODO_ICS)
        todo.set_end(datetime(2026, 1, 2, 12, 0), locked="duration")

        assert todo.DURATION == timedelta(hours=8)
        assert todo.DTSTART == datetime(2026, 1, 2, 4, 0)
        assert "DUE" not in todo
        assert todo.end == datetime(2026, 1, 2, 12, 0)

    def test_set_start_auto_detects_due(self):
        todo = Todo.from_ical(DUE_TODO_ICS)
        todo.set_start(datetime(2025, 12, 31, 8, 0))

        assert todo.DTSTART == datetime(2025, 12, 31, 8, 0)
        assert todo.DUE == datetime(2026, 1, 1, 17, 0)
        assert "DURATION" not in todo
        assert todo.duration == timedelta(hours=33)

    def test_set_start_auto_detects_duration(self):
        todo = Todo.from_ical(DURATION_TODO_ICS)
        todo.set_start(datetime(2026, 1, 1, 6, 0))

        assert todo.DTSTART == datetime(2026, 1, 1, 6, 0)
        assert todo.DURATION == timedelta(hours=8)
        assert todo.end == datetime(2026, 1, 1, 14, 0)
        assert "DUE" not in todo

    def test_set_duration_none_converts_to_explicit_duration(self):
        todo = Todo.from_ical(DUE_TODO_ICS)
        todo.set_duration(None)

        assert "DURATION" in todo
        assert "DUE" not in todo
        assert todo.duration == timedelta(hours=8)

    def test_invalid_locked_values_raise_value_error(self):
        todo = Todo.from_ical(DUE_TODO_ICS)
        with pytest.raises(
            ValueError, match="locked must be 'start' or 'end', not 'bogus'"
        ):
            todo.set_duration(timedelta(hours=1), locked="bogus")
        with pytest.raises(
            ValueError,
            match="locked must be 'duration', 'end', or None, not 'bogus'",
        ):
            todo.set_start(datetime(2026, 1, 1, 9), locked="bogus")
        with pytest.raises(
            ValueError, match="locked must be 'start' or 'duration', not 'bogus'"
        ):
            todo.set_end(datetime(2026, 1, 1, 9), locked="bogus")
        with pytest.raises(ValueError, match="preserve must be"):
            todo.reschedule(datetime(2026, 1, 1), preserve="bogus")

    def test_duration_setter_rejects_bad_type(self):
        todo = Todo.from_ical(DUE_TODO_ICS)
        with pytest.raises(TypeError, match="Use timedelta, not str"):
            todo.duration = "PT1H"
        with pytest.raises(TypeError, match="Use timedelta, not int"):
            todo.set_duration(3600)

    def test_date_start_with_time_duration_rejected(self):
        todo = Todo()
        todo.DTSTART = date(2026, 1, 1)
        with pytest.raises(InvalidCalendar, match="DURATION must be of days"):
            todo.duration = timedelta(hours=2)
        todo.duration = timedelta(days=1)
        assert todo.DURATION == timedelta(days=1)

    def test_set_duration_without_start_raises(self):
        todo = Todo()
        with pytest.raises(IncompleteComponent):
            todo.duration = timedelta(hours=2)


class TestPreserveOption:
    def test_force_duration_representation_from_due_todo(self):
        todo = Todo.from_ical(DUE_TODO_ICS)
        todo.reschedule(datetime(2026, 2, 1, 12, 0), preserve="duration")

        assert "DUE" not in todo
        assert "DURATION" in todo
        # The original 8 hour duration is anchored at the new due time.
        assert todo.DURATION == timedelta(hours=8)
        assert todo.end == datetime(2026, 2, 1, 12, 0)
        assert round_trip(todo).end == datetime(2026, 2, 1, 12, 0)

    def test_force_due_representation_from_duration_todo(self):
        todo = Todo.from_ical(DURATION_TODO_ICS)
        todo.reschedule(datetime(2026, 2, 1, 12, 0), preserve="due")

        assert "DURATION" not in todo
        assert todo.DUE == datetime(2026, 2, 1, 12, 0)
        assert todo.DTSTART == datetime(2026, 1, 1, 9, 0)
        reloaded = round_trip(todo)
        assert reloaded.DUE == datetime(2026, 2, 1, 12, 0)
        assert "DURATION" not in reloaded


class TestCallStyles:
    """The reschedule entry point accepts the common keyword spellings."""

    def test_new_due_keyword_alias(self):
        todo = Todo.from_ical(DUE_TODO_ICS)
        todo.reschedule(new_due=datetime(2026, 10, 1, 12, 0))
        reloaded = round_trip(todo)
        assert reloaded.end == datetime(2026, 10, 1, 12, 0)
        assert "DURATION" not in reloaded

    def test_new_duration_and_new_start_aliases(self):
        todo = Todo.from_ical(DURATION_TODO_ICS)
        todo.reschedule(new_start=datetime(2026, 1, 2, 9, 0), new_duration=timedelta(hours=3))
        assert todo.DTSTART == datetime(2026, 1, 2, 9, 0)
        assert todo.DURATION == timedelta(hours=3)
        assert todo.end == datetime(2026, 1, 2, 12, 0)

    def test_end_keyword_alias(self):
        todo = Todo.from_ical(DUE_ONLY_TODO_ICS)
        todo.reschedule(end=date(2026, 11, 1))
        assert round_trip(todo).end == date(2026, 11, 1)


class TestCalendarLevelRoundTrip:
    def test_reschedule_inside_calendar(self):
        calendar = Calendar()
        calendar.add("PRODID", "-//Test//Test//EN")
        calendar.add("VERSION", "2.0")
        todo = Todo.from_ical(DUE_TODO_ICS)
        calendar.add_component(todo)

        todo.reschedule(datetime(2026, 7, 4, 10, 0))

        reloaded_calendar = Calendar.from_ical(calendar.to_ical())
        reloaded_todo = reloaded_calendar.walk("VTODO")[0]
        assert reloaded_todo.DUE == datetime(2026, 7, 4, 10, 0)
        assert "DURATION" not in reloaded_todo
        assert str(reloaded_todo["SUMMARY"]) == "Write the quarterly report"
