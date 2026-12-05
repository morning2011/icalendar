"""Aggregation of FREEBUSY periods into occupied intervals per category.

A resource booking service derives the occupied intervals of a resource
from a ``VFREEBUSY`` view:

- PERIOD values may be given by start/end or by start/duration,
- periods carry different ``FBTYPE`` categories,
- overlapping and adjacent periods have to be merged,
- each category has to be merged independently, and
- the serialized result must restore the same occupation after re-reading.
"""

from datetime import datetime, timedelta, timezone

import pytest

from icalendar import FBTYPE, Calendar, FreeBusy, vPeriod

UTC = timezone.utc


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2024, 1, 1, hour, minute, tzinfo=UTC)


def make_period(start, end_or_duration, fbtype=None) -> vPeriod:
    period = vPeriod((start, end_or_duration))
    if fbtype is not None:
        period.FBTYPE = fbtype
    return period


def spans(periods):
    """Render periods as ``(start, end)`` hour/minute pairs."""
    return [
        (period.start.strftime("%H:%M"), period.end.strftime("%H:%M"))
        for period in periods
    ]


@pytest.fixture
def free_busy() -> FreeBusy:
    """A FREEBUSY component mixing categories, durations and adjacency."""
    fb = FreeBusy()
    # BUSY, duration based: 10:00 for one hour
    fb.add("FREEBUSY", make_period(at(10), timedelta(hours=1), FBTYPE.BUSY), encode=0)
    # BUSY, start/end based, touching the previous one: 11:00-12:00
    fb.add("FREEBUSY", make_period(at(11), at(12), FBTYPE.BUSY), encode=0)
    # BUSY, overlapping pair in the afternoon: 14:00-15:00 + 14:30-16:00
    fb.add("FREEBUSY", make_period(at(14), at(15), FBTYPE.BUSY), encode=0)
    fb.add("FREEBUSY", make_period(at(14, 30), at(16), FBTYPE.BUSY), encode=0)
    # BUSY-TENTATIVE covering the same time as the first BUSY merge result,
    # which must stay independent.
    fb.add(
        "FREEBUSY",
        make_period(at(10), at(12), FBTYPE.BUSY_TENTATIVE),
        encode=0,
    )
    # BUSY-UNAVAILABLE, duration based: 18:00 for two hours
    fb.add(
        "FREEBUSY",
        make_period(at(18), timedelta(hours=2), FBTYPE.BUSY_UNAVAILABLE),
        encode=0,
    )
    # No FBTYPE given: defaults to BUSY, separate interval.
    fb.add("FREEBUSY", make_period(at(20), at(21)), encode=0)
    return fb


def test_periods_are_grouped_by_fbtype(free_busy):
    """Each category is collected independently, defaulting to BUSY."""
    grouped = free_busy.freebusy_periods()
    assert set(grouped) == {
        FBTYPE.BUSY,
        FBTYPE.BUSY_TENTATIVE,
        FBTYPE.BUSY_UNAVAILABLE,
    }
    assert len(grouped[FBTYPE.BUSY]) == 5
    assert len(grouped[FBTYPE.BUSY_TENTATIVE]) == 1
    assert len(grouped[FBTYPE.BUSY_UNAVAILABLE]) == 1


def test_merging_handles_duration_and_explicit_periods(free_busy):
    """Start/duration and start/end periods merge on their real spans."""
    merged = free_busy.merged_periods()
    assert spans(merged[FBTYPE.BUSY]) == [
        ("10:00", "12:00"),
        ("14:00", "16:00"),
        ("20:00", "21:00"),
    ]
    assert spans(merged[FBTYPE.BUSY_UNAVAILABLE]) == [("18:00", "20:00")]


def test_categories_are_merged_independently(free_busy):
    """Identical spans of different FBTYPEs are never joined together."""
    merged = free_busy.merged_periods()
    assert spans(merged[FBTYPE.BUSY_TENTATIVE]) == [("10:00", "12:00")]
    assert ("10:00", "12:00") in spans(merged[FBTYPE.BUSY])
    # Every returned period reports the category it belongs to, even the
    # ones that were created while extending another period.
    for fbtype, periods in merged.items():
        assert all(fbtype == period.FBTYPE for period in periods)


def test_adjacent_periods_are_joined_by_default():
    """Boundary-touching periods form one continuous occupation."""
    first = make_period(at(10), at(11))
    second = make_period(at(11), at(12))
    assert first.is_adjacent(second)
    merged = vPeriod.merge([first, second])
    assert spans(merged) == [("10:00", "12:00")]


def test_adjacent_periods_can_be_kept_separate(free_busy):
    """With join_adjacent=False, touching periods remain two periods."""
    merged = free_busy.merged_periods(join_adjacent=False)
    assert spans(merged[FBTYPE.BUSY]) == [
        ("10:00", "11:00"),
        ("11:00", "12:00"),
        ("14:00", "16:00"),
        ("20:00", "21:00"),
    ]


def test_fully_contained_periods_are_absorbed():
    """A period inside another one does not create a new interval."""
    periods = [
        make_period(at(10), at(14)),
        make_period(at(11), at(12)),
    ]
    assert spans(vPeriod.merge(periods)) == [("10:00", "14:00")]


def test_merge_sorts_unsorted_periods():
    """The input order does not affect the merged result."""
    periods = [
        make_period(at(14), at(15)),
        make_period(at(10), at(11)),
        make_period(at(11), at(12)),
    ]
    assert spans(vPeriod.merge(periods)) == [
        ("10:00", "12:00"),
        ("14:00", "15:00"),
    ]


def test_merge_freebusy_replaces_properties(free_busy):
    """merge_freebusy writes one property per merged interval."""
    free_busy.merge_freebusy()
    merged = free_busy.merged_periods()
    assert spans(merged[FBTYPE.BUSY]) == [
        ("10:00", "12:00"),
        ("14:00", "16:00"),
        ("20:00", "21:00"),
    ]
    # Every written period carries its category.
    written = free_busy["FREEBUSY"]
    for period in written if isinstance(written, list) else [written]:
        assert period.FBTYPE in {
            FBTYPE.BUSY,
            FBTYPE.BUSY_TENTATIVE,
            FBTYPE.BUSY_UNAVAILABLE,
        }


def test_merged_output_round_trips(free_busy):
    """Re-reading the serialized component restores the same occupation."""
    free_busy.merge_freebusy()
    serialized = free_busy.to_ical()

    re_read = FreeBusy.from_ical(serialized)
    before = {
        fbtype: spans(periods) for fbtype, periods in free_busy.merged_periods().items()
    }
    after = {
        fbtype: spans(periods) for fbtype, periods in re_read.merged_periods().items()
    }
    assert before == after
    # And the merged component itself parses to the same merged spans.
    assert after[FBTYPE.BUSY] == [
        ("10:00", "12:00"),
        ("14:00", "16:00"),
        ("20:00", "21:00"),
    ]


def test_naive_datetimes_round_trip_without_timezone():
    """Naive periods stay naive and keep their merged boundaries."""
    fb = FreeBusy()
    start = datetime(2024, 1, 1, 10)
    fb.add(
        "FREEBUSY",
        make_period(start, timedelta(hours=1), FBTYPE.BUSY),
        encode=0,
    )
    fb.add(
        "FREEBUSY",
        make_period(datetime(2024, 1, 1, 11), datetime(2024, 1, 1, 12), FBTYPE.BUSY),
        encode=0,
    )
    fb.merge_freebusy()
    re_read = FreeBusy.from_ical(fb.to_ical())
    (period,) = re_read.merged_periods()[FBTYPE.BUSY]
    assert period.start == datetime(2024, 1, 1, 10)
    assert period.end == datetime(2024, 1, 1, 12)
    assert period.start.tzinfo is None


def test_empty_freebusy_has_no_periods():
    """A FREEBUSY without any FREEBUSY properties aggregates to nothing."""
    assert FreeBusy().freebusy_periods() == {}
    assert FreeBusy().merged_periods() == {}


def test_multiple_values_in_one_property_line_are_merged():
    """Comma-separated periods on one line are handled as well."""
    fb = FreeBusy.from_ical(
        b"BEGIN:VFREEBUSY\r\n"
        b"FREEBUSY;FBTYPE=BUSY:20240101T100000Z/PT1H,"
        b"20240101T110000Z/20240101T120000Z\r\n"
        b"END:VFREEBUSY\r\n"
    )
    assert spans(fb.merged_periods()[FBTYPE.BUSY]) == [("10:00", "12:00")]


def test_calendar_merges_across_all_freebusy_components():
    """The calendar aggregates every VFREEBUSY component in one view."""
    calendar = Calendar()

    first = FreeBusy()
    first.add("FREEBUSY", make_period(at(10), at(11), FBTYPE.BUSY), encode=0)
    second = FreeBusy()
    second.add(
        "FREEBUSY",
        make_period(at(11), timedelta(hours=1), FBTYPE.BUSY),
        encode=0,
    )
    second.add(
        "FREEBUSY",
        make_period(at(13), at(14), FBTYPE.BUSY_TENTATIVE),
        encode=0,
    )
    calendar.add_component(first)
    calendar.add_component(second)

    merged = calendar.merged_freebusy()
    assert spans(merged[FBTYPE.BUSY]) == [("10:00", "12:00")]
    assert spans(merged[FBTYPE.BUSY_TENTATIVE]) == [("13:00", "14:00")]


def test_non_adjacent_periods_are_not_joined():
    """Periods with a gap between them stay separate."""
    periods = [
        make_period(at(10), at(11)),
        make_period(at(12), at(13)),
    ]
    assert not periods[0].is_adjacent(periods[1])
    assert spans(vPeriod.merge(periods)) == [("10:00", "11:00"), ("12:00", "13:00")]
