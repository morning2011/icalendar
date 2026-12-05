"""Meeting instance indexing.

Thin alias module for :mod:`icalendar.instance_index`, provided for callers
that prefer ``from icalendar.instances import InstanceIndex``.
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
