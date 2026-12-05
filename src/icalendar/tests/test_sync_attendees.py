"""Tests for synchronizing attendees when importing updated invitations.

When an updated invitation is imported, the attendees are merged by their
identity: the delegation relations are updated while the RSVP, the
delegation chain, multi-value parameters, the parameter order and
unrelated parameters such as the media type are preserved.
"""

import textwrap

import pytest

from icalendar import Event, Journal, Todo, vCalAddress


def parse_event(ics: str) -> Event:
    """Parse a VEVENT from a string."""
    return Event.from_ical(textwrap.dedent(ics).strip())


EXISTING_INVITATION = """
BEGIN:VEVENT
UID:sync-attendees-test-1
DTSTAMP:20261201T000000Z
DTSTART:20261210T100000Z
SUMMARY:Sync test
ATTENDEE;CN=Alice;RSVP=TRUE;PARTSTAT=ACCEPTED;DELEGATED-TO="mailto:bob@example.com":mailto:alice@example.com
ATTENDEE;CN=Bob;PARTSTAT=ACCEPTED;DELEGATED-FROM="mailto:alice@example.com":mailto:bob@example.com
END:VEVENT
"""

UPDATED_INVITATION = """
BEGIN:VEVENT
UID:sync-attendees-test-1
DTSTAMP:20261202T000000Z
DTSTART:20261210T100000Z
SUMMARY:Sync test
ATTENDEE;CN=Alice;DELEGATED-TO="mailto:bob@example.com","mailto:carol@example.com":mailto:alice@example.com
ATTENDEE;CN=Carol;DELEGATED-FROM="mailto:alice@example.com":mailto:carol@example.com
END:VEVENT
"""


@pytest.fixture()
def event():
    """The event that was imported first."""
    return parse_event(EXISTING_INVITATION)


@pytest.fixture()
def update():
    """The updated invitation that is imported afterwards."""
    return parse_event(UPDATED_INVITATION)


def test_get_attendees_returns_all_attendees_in_order(event):
    attendees = event.get_attendees()
    assert [attendee.email for attendee in attendees] == [
        "alice@example.com",
        "bob@example.com",
    ]


def test_get_attendees_without_attendees():
    assert Event().get_attendees() == []


def test_get_attendees_with_a_single_attendee():
    event = Event()
    event.add("ATTENDEE", "mailto:alice@example.com")
    attendees = event.get_attendees()
    assert len(attendees) == 1
    assert attendees[0].email == "alice@example.com"


def test_sync_adds_new_attendees_and_keeps_existing_ones(event, update):
    event.sync_attendees(update)
    assert [attendee.email for attendee in event.get_attendees()] == [
        "alice@example.com",
        "bob@example.com",
        "carol@example.com",
    ]


def test_sync_updates_delegation_and_preserves_the_chain(event, update):
    """The new delegation is added, the existing one is kept."""
    event.sync_attendees(update)
    alice = event.get_attendees()[0]
    assert alice.params["DELEGATED-TO"] == [
        "mailto:bob@example.com",
        "mailto:carol@example.com",
    ]


def test_sync_preserves_rsvp_and_partstat(event, update):
    """The RSVP and the receipt attribution of the reply stay untouched."""
    event.sync_attendees(update)
    alice = event.get_attendees()[0]
    assert alice.params["RSVP"] == "TRUE"
    assert alice.RSVP is True
    assert alice.params["PARTSTAT"] == "ACCEPTED"


def test_sync_preserves_delegator_and_receipt_of_other_attendees(event, update):
    """Bob delegated to nobody and his reply is not touched."""
    event.sync_attendees(update)
    bob = event.get_attendees()[1]
    assert bob.params["DELEGATED-FROM"] == "mailto:alice@example.com"
    assert bob.params["PARTSTAT"] == "ACCEPTED"
    assert "DELEGATED-TO" not in bob.params


def test_sync_second_import_keeps_identities_distinguishable(event, update):
    """Importing the update twice does not duplicate or collapse anything.

    The delegator, the original attendee and the receipt attribution
    remain distinguishable.
    """
    event.sync_attendees(update)
    event.sync_attendees(parse_event(UPDATED_INVITATION))
    attendees = event.get_attendees()
    assert [attendee.email for attendee in attendees] == [
        "alice@example.com",
        "bob@example.com",
        "carol@example.com",
    ]
    alice, bob, carol = attendees
    assert alice.params["DELEGATED-TO"] == [
        "mailto:bob@example.com",
        "mailto:carol@example.com",
    ]
    assert alice.params["PARTSTAT"] == "ACCEPTED"
    assert alice.params["RSVP"] == "TRUE"
    assert bob.params["DELEGATED-FROM"] == "mailto:alice@example.com"
    assert bob.params["PARTSTAT"] == "ACCEPTED"
    assert carol.params["DELEGATED-FROM"] == "mailto:alice@example.com"
    assert "PARTSTAT" not in carol.params


def test_sync_matches_attendees_case_insensitively():
    event = parse_event(
        """
        BEGIN:VEVENT
        UID:sync-attendees-test-2
        DTSTAMP:20261201T000000Z
        ATTENDEE;CN=Alice:MAILTO:Alice@Example.COM
        END:VEVENT
        """
    )
    incoming = vCalAddress("mailto:alice@example.com")
    incoming.params["DELEGATED-TO"] = "mailto:dan@example.com"
    event.sync_attendees([incoming])
    attendees = event.get_attendees()
    assert len(attendees) == 1
    assert attendees[0].params["CN"] == "Alice"
    assert attendees[0].params["DELEGATED-TO"] == "mailto:dan@example.com"


def test_sync_merges_multi_value_parameters():
    """Multi-value parameters such as MEMBER are merged, not replaced."""
    event = parse_event(
        """
        BEGIN:VEVENT
        UID:sync-attendees-test-3
        DTSTAMP:20261201T000000Z
        ATTENDEE;MEMBER="mailto:g1@example.com","mailto:g2@example.com":mailto:alice@example.com
        END:VEVENT
        """
    )
    incoming = vCalAddress("mailto:alice@example.com")
    incoming.params["MEMBER"] = ["mailto:g2@example.com", "mailto:g3@example.com"]
    event.sync_attendees([incoming])
    assert event.get_attendees()[0].params["MEMBER"] == [
        "mailto:g1@example.com",
        "mailto:g2@example.com",
        "mailto:g3@example.com",
    ]


def test_sync_preserves_parameter_order_and_unrelated_parameters():
    """Existing parameters keep their order and unrelated parameters such
    as the media type are left alone; new parameters are appended."""
    event = parse_event(
        """
        BEGIN:VEVENT
        UID:sync-attendees-test-4
        DTSTAMP:20261201T000000Z
        ATTENDEE;FMTTYPE=text/html;CN=Alice;RSVP=TRUE:mailto:alice@example.com
        END:VEVENT
        """
    )
    incoming = vCalAddress("mailto:alice@example.com")
    incoming.params["CN"] = "Alice Cooper"
    incoming.params["DELEGATED-TO"] = "mailto:bob@example.com"
    incoming.params["X-REFERRER"] = "mailto:bob@example.com"
    event.sync_attendees([incoming])
    alice = event.get_attendees()[0]
    assert list(alice.params.keys()) == [
        "FMTTYPE",
        "CN",
        "RSVP",
        "DELEGATED-TO",
        "X-REFERRER",
    ]
    assert alice.params["FMTTYPE"] == "text/html"
    assert alice.params["CN"] == "Alice"
    assert alice.params["RSVP"] == "TRUE"


def test_sync_does_not_mutate_the_source(event, update):
    before = update.to_ical()
    event.sync_attendees(update)
    assert update.to_ical() == before


def test_sync_accepts_a_single_attendee():
    event = Event()
    attendee = vCalAddress("mailto:alice@example.com")
    attendee.params["RSVP"] = "TRUE"
    event.sync_attendees(attendee)
    attendees = event.get_attendees()
    assert len(attendees) == 1
    assert attendees[0].params["RSVP"] == "TRUE"
    # the synced attendee is a copy, not the same object
    assert attendees[0] is not attendee


def test_sync_accepts_plain_addresses():
    event = Event()
    event.sync_attendees(["mailto:alice@example.com"])
    attendees = event.get_attendees()
    assert len(attendees) == 1
    assert isinstance(attendees[0], vCalAddress)
    assert attendees[0].email == "alice@example.com"


def test_sync_serializes_delegation_lists(event, update):
    """The merged event can be serialized and parsed again."""
    event.sync_attendees(update)
    reparsed = Event.from_ical(event.to_ical())
    alice = reparsed.get_attendees()[0]
    assert alice.params["DELEGATED-TO"] == [
        "mailto:bob@example.com",
        "mailto:carol@example.com",
    ]
    assert alice.params["RSVP"] == "TRUE"


@pytest.mark.parametrize("component_class", [Event, Todo, Journal])
def test_sync_works_for_all_components_with_attendees(component_class):
    component = component_class()
    component.add("ATTENDEE", "mailto:alice@example.com")
    incoming = vCalAddress("mailto:bob@example.com")
    incoming.params["DELEGATED-FROM"] = "mailto:alice@example.com"
    component.sync_attendees([incoming])
    assert [attendee.email for attendee in component.get_attendees()] == [
        "alice@example.com",
        "bob@example.com",
    ]
