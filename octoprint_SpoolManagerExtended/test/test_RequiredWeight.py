"""Whether the selected spools hold enough filament for the sliced job."""

import logging
import math
import types
from unittest import mock

import pytest

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.InterruptedPrint import InterruptedPrint


class FakePrinter:
    def __init__(self, state="OPERATIONAL"):
        self.state = state

    def is_printing(self):
        return self.state == "PRINTING"

    def is_paused(self):
        return self.state == "PAUSED"


class FakeSettings:
    def __init__(self, safetyLength=0):
        self.safetyLength = safetyLength

    def get_int(self, path, *args, **kwargs):
        assert path == [SettingsKeys.SETTINGS_KEY_SAFETY_LENGTH]
        return self.safetyLength


@pytest.fixture
def plugin(tmp_path):
    instance = SpoolmanagerPlugin.__new__(SpoolmanagerPlugin)
    instance._logger = logging.getLogger("test.requiredweight")
    instance._settings = FakeSettings()
    instance._printer = FakePrinter()
    instance._interruptedPrint = InterruptedPrint(instance._logger, str(tmp_path))
    instance._sendMessageToClient = mock.Mock()
    instance._readingFilamentMetaData = mock.Mock()
    instance._unslicedJobFile = None
    instance.metaDataFilamentLengths = []
    return instance


def spool(
    name="PLA", diameter=1.75, density=1.24, total=1000.0, used=0.0, remaining=None
):
    return types.SimpleNamespace(
        displayName=name,
        diameter=diameter,
        density=density,
        totalWeight=total,
        usedWeight=used,
        remainingWeight=remaining,
    )


def weight(length, diameter=1.75, density=1.24):
    return length * math.pi * (diameter / 2.0) ** 2 / 1000 * density


def messages(plugin):
    return [c.args[1] for c in plugin._sendMessageToClient.call_args_list]


def test_job_without_filament_figures(plugin):
    result = plugin._evaluateRequiredWeight([spool()])

    assert result["metaDataMissing"] is True
    assert "jobFileNotSliced" not in result


def test_unsliced_project_file_is_reported(plugin):
    plugin._unslicedJobFile = ("box.3mf", "box.gcode.3mf")

    result = plugin._evaluateRequiredWeight([spool()])

    assert result["jobFileNotSliced"] is True
    assert (result["jobFilePath"], result["slicedJobFilePath"]) == (
        "box.3mf",
        "box.gcode.3mf",
    )


def test_enough_filament_and_an_empty_tool(plugin):
    plugin.metaDataFilamentLengths = [10000.0, 2000.0]

    result = plugin._evaluateRequiredWeight([spool(used=100.0)])

    first, second = result["detailedSpoolResult"]
    assert first["requiredWeight"] == pytest.approx(weight(10000.0))
    assert first["remainingWeight"] == 900.0
    assert first["notEnough"] is False and first["spoolSelected"] is True
    assert second == {
        "toolIndex": 1,
        "requiredLength": 2000.0,
        "spoolSelected": False,
        "spoolName": "not selected",
    }
    assert result["notEnough"] is False and result["attributesMissing"] is False


@pytest.mark.parametrize("stored, expected", [(850.0, 850.0), (0.0, 0.0), (None, 900.0)])
def test_remaining_weight_is_the_stored_one(plugin, stored, expected):
    plugin.metaDataFilamentLengths = [1000.0]

    result = plugin._evaluateRequiredWeight([spool(used=100.0, remaining=stored)])

    (detail,) = result["detailedSpoolResult"]
    assert detail["remainingWeight"] == expected


def test_not_enough_including_the_safety_length(plugin):
    plugin.metaDataFilamentLengths = [10000.0]
    plugin._settings = FakeSettings(safetyLength=500)
    remaining = weight(10200.0)

    result = plugin._evaluateRequiredWeight(
        [spool(name="Almost empty", total=remaining, used=None)], warnUser=True
    )

    (detail,) = result["detailedSpoolResult"]
    assert detail["requiredWeight"] == pytest.approx(weight(10500.0))
    assert detail["notEnough"] is True and result["notEnough"] is True
    assert messages(plugin) == ["Filament not enough!"]


@pytest.mark.parametrize(
    "state, length",
    [
        ("PRINTING", 600.0),
        ("PAUSED", 600.0),
        # that print has ended, and the same file is about to be printed anew
        ("OPERATIONAL", 1000.0),
    ],
)
def test_a_print_that_went_on_without_a_connection_needs_the_rest(plugin, state, length):
    plugin.metaDataFilamentLengths = [1000.0, 500.0]
    plugin._interruptedPrint.keep("box.gcode.3mf", 0.4, 0.0, {0: 400.0})
    plugin._printer = FakePrinter(state)

    result = plugin._evaluateRequiredWeight([spool(), spool()])

    first, second = result["detailedSpoolResult"]
    assert (first["requiredLength"], second["requiredLength"]) == (length, 500.0)
    assert first["requiredWeight"] == pytest.approx(weight(length))


def test_what_is_booked_may_be_more_than_the_print_needs(plugin):
    # the file was sliced anew
    plugin.metaDataFilamentLengths = [300.0]
    plugin._interruptedPrint.keep("box.gcode.3mf", 0.4, 0.0, {0: 400.0})
    plugin._printer = FakePrinter("PRINTING")

    (detail,) = plugin._evaluateRequiredWeight([spool()])["detailedSpoolResult"]

    assert (detail["requiredLength"], detail["notEnough"]) == (0.0, False)


def test_missing_spool_attributes_are_reported(plugin):
    plugin.metaDataFilamentLengths = [1000.0]

    result = plugin._evaluateRequiredWeight(
        [spool(name="Unknown", diameter=None, density=None, total=None)], warnUser=True
    )

    assert result["attributesMissing"] is True
    assert result["detailedSpoolResult"] == []
    text = plugin._sendMessageToClient.call_args.args[2]
    assert "diameter, density, total weight" in text and "'Unknown'" in text


def test_values_that_are_not_numbers_are_reported(plugin):
    plugin.metaDataFilamentLengths = [1000.0]

    result = plugin._evaluateRequiredWeight(
        [spool(diameter="thin", density="light", total="much", used="some")],
        warnUser=True,
    )

    assert result["attributesMissing"] is True
    text = plugin._sendMessageToClient.call_args.args[2]
    assert "diameter, density, totalweight, used weight" in text


def test_problems_are_silent_without_warning(plugin):
    plugin.metaDataFilamentLengths = [1000.0, 1000.0, 99999.0]

    result = plugin._evaluateRequiredWeight(
        [spool(diameter=None), spool(density="x"), spool(total=1.0)]
    )

    assert result["attributesMissing"] is True and result["notEnough"] is True
    plugin._sendMessageToClient.assert_not_called()


def test_single_tool_check(plugin):
    plugin.metaDataFilamentLengths = [1000.0, 2000.0]

    result = plugin._evaluateRequiredWeight([spool(), spool()], forToolIndex=1)

    assert [d["toolIndex"] for d in result["detailedSpoolResult"]] == [1]
    plugin._readingFilamentMetaData.assert_called_once_with()
