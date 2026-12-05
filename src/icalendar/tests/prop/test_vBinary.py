"""Test vBinary"""

import base64

import pytest

from icalendar import vBinary
from icalendar.parser import Parameters


def test_text():
    txt = b"This is gibberish"
    txt_ical = b"VGhpcyBpcyBnaWJiZXJpc2g="
    assert vBinary(txt).to_ical() == txt_ical
    assert vBinary.from_ical(txt_ical) == txt


def test_binary():
    txt = b"Binary data \x13 \x56"
    txt_ical = b"QmluYXJ5IGRhdGEgEyBW"
    assert vBinary(txt).to_ical() == txt_ical
    assert vBinary.from_ical(txt_ical) == txt


def test_param():
    assert isinstance(vBinary("txt").params, Parameters)
    assert vBinary("txt").params == {"VALUE": "BINARY", "ENCODING": "BASE64"}


def test_long_data():
    """Long data should not have line breaks, as that would interfere"""
    txt = b"a" * 99
    txt_ical = b"YWFh" * 33
    assert vBinary(txt).to_ical() == txt_ical
    assert vBinary.from_ical(txt_ical) == txt


def test_repr():
    instance = vBinary("value")
    assert repr(instance) == "vBinary(b'dmFsdWU=')"


def test_from_ical():
    with pytest.raises(ValueError, match="Not valid base 64 encoding."):
        vBinary.from_ical("value")
    with pytest.raises(ValueError, match="Not valid base 64 encoding."):
        vBinary.from_ical("áèਮ")


def test_obj_is_always_bytes():
    """The stored object must be raw octets, never decoded text."""
    assert isinstance(vBinary(b"bytes").obj, bytes)
    assert isinstance(vBinary("string").obj, bytes)


def test_arbitrary_binary_octets_survive():
    """Bytes that are not valid UTF-8 must not be mangled into text."""
    data = bytes(range(256))
    binary = vBinary(data)
    assert binary.obj == data
    assert base64.b64decode(binary.to_ical()) == data
    assert vBinary.from_ical(binary.to_ical()) == data


def test_empty_binary_is_not_lost():
    """An empty attachment keeps its parameters and round-trips."""
    binary = vBinary(b"")
    assert binary.obj == b""
    assert binary.params == {"VALUE": "BINARY", "ENCODING": "BASE64"}
    assert binary.to_ical() == b""
    assert vBinary.from_ical(b"") == b""


def test_from_ical_accepts_vbinary_instance():
    """Passing a vBinary to from_ical returns its raw bytes."""
    binary = vBinary(b"\x00\xff\x10")
    assert vBinary.from_ical(binary) == b"\x00\xff\x10"


def test_str_and_bytes_inputs_are_equivalent():
    assert vBinary("hello") == vBinary(b"hello")
    assert vBinary("hello").obj == b"hello"
