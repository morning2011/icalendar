"""Calendar synchronization helpers.

This module is the conventional entry point for the recurring-meeting
instance index.  The full implementation lives in
:mod:`icalendar.instance_index`; everything public is re-exported here so
that ``from icalendar.sync import InstanceIndex`` works as well as
``from icalendar.instance_index import InstanceIndex``.

See :mod:`icalendar.instance_index` for the full documentation and examples.
"""

from icalendar.instance_index import (
    CalendarGroup,
    CalendarSync,
    EventIndex,
    EventInstance,
    EventSeries,
    ImportReport,
    Instance,
    InstanceIdentity,
    InstanceIndex,
    InstanceKey,
    InstanceRevision,
    InstanceStore,
    MeetingIndex,
    MeetingInstance,
    MeetingSeries,
    Revision,
    build_instance_index,
    identity_key,
    index_calendar,
    organize_instances,
    sync_calendar,
    sync_calendars,
)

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
