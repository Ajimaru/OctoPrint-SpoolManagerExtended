"""Filament usage from Bambu .gcode.3mf files, and the spool temperature offsets."""

import io
import logging
import zipfile
from unittest import mock

import pytest

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel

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


class FakeSettings:
    def __init__(self, **values):
        self.values = values

    def get_boolean(self, path, *args, **kwargs):
        return bool(self.values.get(path[0]))


@pytest.fixture
def plugin():
    instance = SpoolmanagerPlugin.__new__(SpoolmanagerPlugin)
    instance._logger = logging.getLogger("test.bambu3mf")
    instance._printer = mock.Mock()
    instance._printer_profile_manager = mock.Mock()
    instance._printer_profile_manager.get_current_or_default.return_value = {
        "extruder": {"count": 2}
    }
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


# --- temperature offsets --------------------------------------------------------------


def spool_with_offsets(tool=5, bed=-3, enclosure=2):
    spool = SpoolModel()
    spool.offsetTemperature = tool
    spool.offsetBedTemperature = bed
    spool.offsetEnclosureTemperature = enclosure
    return spool


ALL_OFFSETS = {
    SettingsKeys.SETTINGS_KEY_TOOL_OFFSET_ENABLED: True,
    SettingsKeys.SETTINGS_KEY_BED_OFFSET_ENABLED: True,
    SettingsKeys.SETTINGS_KEY_ENCLOSURE_OFFSET_ENABLED: True,
}


def test_spool_offsets_are_applied(plugin):
    plugin._settings = FakeSettings(**ALL_OFFSETS)

    plugin.set_temp_offsets(1, spool_with_offsets())

    plugin._printer.set_temperature_offset.assert_called_once_with(
        {"tool1": 5, "bed": -3, "chamber": 2}
    )


def test_only_enabled_and_known_offsets_are_applied(plugin):
    plugin._settings = FakeSettings(
        **{SettingsKeys.SETTINGS_KEY_BED_OFFSET_ENABLED: True}
    )

    plugin.set_temp_offsets(0, spool_with_offsets(bed=None))
    plugin.set_temp_offsets(0, None)

    plugin._printer.set_temperature_offset.assert_not_called()


def test_offsets_are_cleared_for_every_tool(plugin):
    plugin._settings = FakeSettings(**ALL_OFFSETS)

    plugin.clear_temp_offsets()

    plugin._printer.set_temperature_offset.assert_called_once_with(
        {"tool0": 0, "tool1": 0, "bed": 0, "chamber": 0}
    )


def test_nothing_to_clear_without_enabled_offsets(plugin):
    plugin._settings = FakeSettings()

    plugin.clear_temp_offsets()

    plugin._printer.set_temperature_offset.assert_not_called()
