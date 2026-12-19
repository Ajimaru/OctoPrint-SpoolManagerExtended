"""Formatting and conversion helpers of StringUtils."""

import datetime
from datetime import timedelta

import pytest

from octoprint_SpoolManagerExtended.common import StringUtils


def test_multiple_replace():
    assert StringUtils.multiple_replace("a-b_c", {"-": " ", "_": "."}) == "a b.c"


@pytest.mark.parametrize(
    "seconds, text",
    [(0, ""), (59, "59s"), (61, "1m1s"), (3723, "1h2m"), (90061, "1d1h")],
)
def test_seconds_to_text(seconds, text):
    assert StringUtils.secondsToText(seconds) == text


def test_format_time_delta():
    delta = timedelta(days=5, hours=8, minutes=4, seconds=2)

    assert StringUtils.formatTimeDelta(delta) == "05d 08h 04m 02s"
    assert StringUtils.formatTimeDelta(delta, "{H}h {S}s") == "128h 242s"
    assert StringUtils.formatTimeDelta(3600) == ""


@pytest.mark.parametrize(
    "delta, text",
    [
        (timedelta(weeks=1, days=2, hours=3, minutes=4, seconds=5), "1w 2d 3h 4m 5s"),
        (timedelta(days=2, hours=3), "2d 3h 0m 0s"),
        (timedelta(hours=3, seconds=5), "3h 0m 5s"),
        (timedelta(minutes=4, seconds=5), "4m 5s"),
        (timedelta(seconds=5), "5s"),
        (timedelta(0), ""),
    ],
)
def test_compact_time_delta(delta, text):
    assert StringUtils.compactTimeDeltaFormatter(delta) == text


def test_compact_time_delta_needs_a_timedelta():
    assert StringUtils.compactTimeDeltaFormatter(60) == ""


def test_format_save():
    assert StringUtils.formatSave("{:.1f}", 2.25, "-") == "2.2"
    assert StringUtils.formatSave("{:.1f}", None, "-") == "-"


def test_format_date_time(capsys):
    assert (
        StringUtils.formatDateTime(datetime.datetime(2024, 3, 12, 14, 45))
        == "12.03.2024 14:45"
    )
    assert StringUtils.formatDateTime(datetime.date(2024, 3, 12)) == "12.03.2024"
    assert StringUtils.formatDateTime(None) == ""
    assert StringUtils.formatDateTime("12.03.2024") == ""
    assert "error formatting type" in capsys.readouterr().out


@pytest.mark.parametrize(
    "value, as_float, as_int",
    [(1.25, "1.2", "1"), ("7", "7.0", "7"), ("abc", "", ""), (None, "", "")],
)
def test_number_formatting(value, as_float, as_int):
    assert StringUtils.formatFloat(value) == as_float
    assert StringUtils.formatInt(value) == as_int


def test_date_parsing():
    assert StringUtils.transformToDateTimeOrNone("12.03.2013") == datetime.datetime(
        2013, 3, 12
    )
    assert StringUtils.transformToDateTimeOrNone("12.03.2013 14:45") == datetime.datetime(
        2013, 3, 12, 14, 45
    )
    assert StringUtils.transformToDateTimeOrNone("") is None
    assert StringUtils.transformFromIsoToDateTimeOrNone(
        "2013-03-12"
    ) == datetime.datetime(2013, 3, 12)
    assert StringUtils.transformFromIsoToDateTimeOrNone(
        "2013-03-12T14:45"
    ) == datetime.datetime(2013, 3, 12, 14, 45)
    assert StringUtils.transformFromIsoToDateTimeOrNone(None) is None


def test_empty_checks():
    assert StringUtils.isEmpty(None) and StringUtils.isEmpty(" ")
    assert StringUtils.isNotEmpty(0) and StringUtils.isNotEmpty("x")


def test_byte_and_text_conversions():
    assert StringUtils.to_bytes(None) is None
    assert StringUtils.to_bytes("ä") == "ä".encode()
    assert StringUtils.to_bytes(12) == b"12"
    assert StringUtils.to_bytes(b"raw") == b"raw"
    assert StringUtils.to_unicode(None) is None
    assert StringUtils.to_unicode("ä".encode()) == "ä"
    assert StringUtils.to_unicode(3.5) == "3.5"
    assert StringUtils.to_native_str(b"x") == "x"
