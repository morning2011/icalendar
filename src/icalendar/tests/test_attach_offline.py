"""Tests for ``ATTACH`` properties that can either reference a URI or carry
inline binary content.

An attachment can be exported offline in two equivalent shapes:

* a URI reference (the default): ``ATTACH;FMTTYPE=...:<uri>``
* inline binary: ``ATTACH;ENCODING=BASE64;VALUE=BINARY;FMTTYPE=...:<base64>``

Reading either shape back must preserve the original semantics: the URI stays
a URI and the binary octets stay bytes, including empty attachments and byte
sequences that are not valid text.
"""

import base64

import pytest

from icalendar import Calendar, Event, vBinary, vUri


BINARY_DATA = bytes(range(256))
BINARY_PAYLOAD = base64.b64encode(BINARY_DATA).decode()


def _event_with_attach(attach_line: str) -> Event:
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:attach-test\r\n"
        "DTSTAMP:20230101T000000Z\r\n"
        f"{attach_line}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    return Calendar.from_ical(ics).walk("VEVENT")[0]


def test_binary_attach_is_parsed_as_vbinary():
    event = _event_with_attach(
        "ATTACH;FMTTYPE=application/octet-stream;ENCODING=BASE64;"
        f"VALUE=BINARY:{BINARY_PAYLOAD}"
    )
    attach = event["ATTACH"]
    assert isinstance(attach, vBinary)
    assert attach.params["ENCODING"] == "BASE64"
    assert attach.params["VALUE"] == "BINARY"
    assert attach.params["FMTTYPE"] == "application/octet-stream"


def test_binary_attach_decodes_to_original_bytes():
    event = _event_with_attach(f"ATTACH;ENCODING=BASE64;VALUE=BINARY:{BINARY_PAYLOAD}")
    assert event.decoded("ATTACH") == BINARY_DATA


def test_binary_attach_round_trips_through_serialization():
    event = _event_with_attach(
        f"ATTACH;FMTTYPE=image/png;ENCODING=BASE64;VALUE=BINARY:{BINARY_PAYLOAD}"
    )
    serialized = event.to_ical()
    assert b"ENCODING=BASE64" in serialized
    assert b"VALUE=BINARY" in serialized

    parsed = Event.from_ical(serialized)
    attach = parsed["ATTACH"]
    assert isinstance(attach, vBinary)
    assert parsed.decoded("ATTACH") == BINARY_DATA


def test_binary_attach_without_value_parameter_is_detected():
    """Some producers send ENCODING=BASE64 without VALUE=BINARY."""
    event = _event_with_attach(f"ATTACH;ENCODING=BASE64:{BINARY_PAYLOAD}")
    attach = event["ATTACH"]
    assert isinstance(attach, vBinary)
    assert event.decoded("ATTACH") == BINARY_DATA


def test_uri_attach_is_parsed_as_vuri():
    event = _event_with_attach(
        "ATTACH;FMTTYPE=application/pdf:http://example.com/file.pdf"
    )
    attach = event["ATTACH"]
    assert isinstance(attach, vUri)
    assert str(attach) == "http://example.com/file.pdf"
    assert "ENCODING" not in attach.params
    assert "VALUE" not in attach.params


def test_explicit_value_uri_attach_is_parsed_as_vuri():
    event = _event_with_attach("ATTACH;VALUE=URI:mailto:files@example.com")
    attach = event["ATTACH"]
    assert isinstance(attach, vUri)
    assert str(attach) == "mailto:files@example.com"


def test_uri_attach_round_trips_without_binary_parameters():
    event = _event_with_attach(
        "ATTACH;FMTTYPE=application/pdf:http://example.com/file.pdf"
    )
    parsed = Event.from_ical(event.to_ical())
    attach = parsed["ATTACH"]
    assert isinstance(attach, vUri)
    assert str(attach) == "http://example.com/file.pdf"
    assert "ENCODING" not in attach.params
    assert "VALUE" not in attach.params


def test_empty_binary_attach_is_not_lost():
    event = Event()
    event.add("UID", "empty")
    event.add("ATTACH", vBinary(b""))
    serialized = event.to_ical()
    assert b"ATTACH;ENCODING=BASE64;VALUE=BINARY:" in serialized

    parsed = Event.from_ical(serialized)
    attach = parsed["ATTACH"]
    assert isinstance(attach, vBinary)
    assert parsed.decoded("ATTACH") == b""


def test_adding_raw_bytes_creates_binary_attach():
    event = Event()
    event.add("UID", "raw-bytes")
    event.add(
        "ATTACH",
        BINARY_DATA,
        parameters={"FMTTYPE": "application/octet-stream"},
    )
    parsed = Event.from_ical(event.to_ical())
    attach = parsed["ATTACH"]
    assert isinstance(attach, vBinary)
    assert attach.params["ENCODING"] == "BASE64"
    assert attach.params["VALUE"] == "BINARY"
    assert attach.params["FMTTYPE"] == "application/octet-stream"
    assert parsed.decoded("ATTACH") == BINARY_DATA


def test_adding_empty_bytes_creates_empty_binary_attach():
    event = Event()
    event.add("UID", "raw-empty")
    event.add("ATTACH", b"")
    parsed = Event.from_ical(event.to_ical())
    assert isinstance(parsed["ATTACH"], vBinary)
    assert parsed.decoded("ATTACH") == b""


def test_adding_string_keeps_uri_attach():
    event = Event()
    event.add("UID", "uri-string")
    event.add("ATTACH", "http://example.com/doc.txt")
    parsed = Event.from_ical(event.to_ical())
    attach = parsed["ATTACH"]
    assert isinstance(attach, vUri)
    assert str(attach) == "http://example.com/doc.txt"


def test_mixed_uri_and_binary_attaches():
    event = Event()
    event.add("UID", "mixed")
    event.add(
        "ATTACH",
        vUri("http://example.com/a.pdf"),
        parameters={"FMTTYPE": "application/pdf"},
    )
    event.add(
        "ATTACH",
        vBinary(BINARY_DATA),
        parameters={"FMTTYPE": "application/octet-stream"},
    )

    parsed = Event.from_ical(event.to_ical())
    attaches = parsed["ATTACH"]
    assert isinstance(attaches, list)
    assert isinstance(attaches[0], vUri)
    assert isinstance(attaches[1], vBinary)

    decoded = parsed.decoded("ATTACH")
    assert decoded[0] == "http://example.com/a.pdf"
    assert decoded[1] == BINARY_DATA


def test_binary_media_type_is_preserved_on_round_trip():
    event = Event()
    event.add("UID", "fmttype")
    event.add("ATTACH", vBinary(b"gif89a"), parameters={"FMTTYPE": "image/gif"})
    parsed = Event.from_ical(event.to_ical())
    assert parsed["ATTACH"].params["FMTTYPE"] == "image/gif"
    assert parsed.decoded("ATTACH") == b"gif89a"


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"plain text",
        b"\x00\x01\x02\x03\xff\xfe",
        bytes(range(256)),
    ],
)
def test_binary_content_keeps_exact_semantics(data):
    event = Event()
    event.add("UID", "semantics")
    event.add("ATTACH", vBinary(data))
    parsed = Event.from_ical(event.to_ical())
    assert parsed.decoded("ATTACH") == data
