"""Filament usage from Bambu .gcode.3mf files."""

import io
import logging
import zipfile

import pytest

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin

SLICE_INFO = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <plate>
    <metadata key="index" value="1"/>
    <filament id="1" used_m="1.03" used_g="3.08"/>
  </plate>
  <plate>
    <metadata key="index" value="2"/>
    <filament id="1" used_m="2.5" used_g="7.5"/>
    <filament id="3" used_m="0.5" used_g="1.5"/>
    <filament id="x" used_m="9" used_g="9"/>
  </plate>
</config>
"""


@pytest.fixture
def plugin():
    instance = SpoolmanagerPlugin.__new__(SpoolmanagerPlugin)
    instance._logger = logging.getLogger("test.bambu3mf")
    return instance


def three_mf(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    buffer.seek(0)
    return buffer


# --- Bambu .gcode.3mf ------------------------------------------------------------------


def test_first_plate_by_default(plugin):
    result = plugin._parseFilamentLengthsFromBambu3mf(
        three_mf({"Metadata/slice_info.config": SLICE_INFO})
    )

    assert result == {"tool0": {"length": 1030.0}}


def test_selected_plate_and_tool_numbering(plugin):
    result = plugin._parseFilamentLengthsFromBambu3mf(
        three_mf({"metadata/SLICE_INFO.config": SLICE_INFO}), plate="2"
    )

    assert result == {"tool0": {"length": 2500.0}, "tool2": {"length": 500.0}}


def test_invalid_plate_falls_back_to_the_first(plugin):
    result = plugin._parseFilamentLengthsFromBambu3mf(
        three_mf({"Metadata/slice_info.config": SLICE_INFO}), plate="third"
    )

    assert result == {"tool0": {"length": 1030.0}}


def test_plate_without_index_is_used(plugin):
    config = '<config><plate><filament id="2" used_m="0.25"/></plate></config>'

    result = plugin._parseFilamentLengthsFromBambu3mf(
        three_mf({"Metadata/slice_info.config": config}), plate=5
    )

    assert result == {"tool1": {"length": 250.0}}


@pytest.mark.parametrize(
    "archive",
    [
        three_mf({"3D/3dmodel.model": "<model/>"}),
        three_mf({"Metadata/slice_info.config": "<config><plate/></config>"}),
        three_mf({"Metadata/slice_info.config": "not xml"}),
        io.BytesIO(b"plain gcode, no zip"),
    ],
)
def test_files_without_usage_give_nothing(plugin, archive):
    assert plugin._parseFilamentLengthsFromBambu3mf(archive) is None
