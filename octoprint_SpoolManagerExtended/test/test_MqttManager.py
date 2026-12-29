# Tests for the MQTT publishing of the selected spools and its Home Assistant
# discovery, on top of the shared mqttcore. Topics and unique ids must stay as they
# were, so existing Home Assistant entities keep their history.
#
# Run with:  .venv/bin/python -m pytest
# octoprint_SpoolManagerExtended/test/test_MqttManager.py -v

import json
import logging

import pytest

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin, mqttcore
from octoprint_SpoolManagerExtended.common.EventBusKeys import EventBusKeys
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.MqttManager import MqttManager
from octoprint_SpoolManagerExtended.test.test_mqttcore import (
    Clock,
    FakeManager,
    FakeMqtt,
)

BASE = "octoprint/plugin/SpoolManagerExtended/printer_1"
CONFIG = "homeassistant/sensor/spoolmanager_printer_1/"


class FakeSettings:
    def __init__(self, **values):
        self.values = {
            SettingsKeys.SETTINGS_KEY_MQTT_ENABLED: True,
            SettingsKeys.SETTINGS_KEY_MQTT_DISCOVERY_ENABLED: True,
            SettingsKeys.SETTINGS_KEY_MQTT_DISCOVERY_PREFIX: "homeassistant",
            SettingsKeys.SETTINGS_KEY_MQTT_TOPIC_BASE: (
                "octoprint/plugin/SpoolManagerExtended"
            ),
            SettingsKeys.SETTINGS_KEY_MQTT_INSTANCE_NAME: "Printer 1",
            SettingsKeys.SETTINGS_KEY_MQTT_RETAIN: True,
            SettingsKeys.SETTINGS_KEY_MQTT_APPEND_INSTANCE: True,
            SettingsKeys.SETTINGS_KEY_MQTT_QOS: 0,
            SettingsKeys.SETTINGS_KEY_MQTT_INTERVAL: 0,
            SettingsKeys.SETTINGS_KEY_SELECTED_SPOOLS_DATABASE_IDS: [],
        }
        self.values.update(values)
        self.globals = {}
        self.saved = False

    def get(self, keys):
        return self.values.get(keys[0])

    def get_boolean(self, keys):
        return bool(self.values.get(keys[0]))

    def set(self, keys, value):
        self.values[keys[0]] = value

    def save(self):
        self.saved = True

    def global_get(self, path):
        return self.globals.get(tuple(path))


class FakeProfiles:
    def __init__(self, tools=1):
        self.tools = tools

    def get_current_or_default(self):
        return {"extruder": {"count": self.tools}}


class FakeSpool:
    def __init__(self, databaseId, name):
        self.databaseId = databaseId
        self.displayName = name
        self.material = "PLA"
        self.colorName = "Red"
        self.remainingWeight = 812.345
        self.created = "2026-01-01 10:00:00"


class FakePlugin:
    _plugin_version = "2.0.0"

    def __init__(self, mqtt, tools=1, **settings):
        self._settings = FakeSettings(**settings)
        self._printer_profile_manager = FakeProfiles(tools)
        self._plugin_manager = FakeManager(mqtt)
        self.spools = []
        # what is known of selected spools that cannot be read now, by tool
        self.lastKnownSpools = {}

    def loadSelectedSpools(self):
        return list(self.spools)

    def _lastKnownSpoolOfTool(self, toolIndex):
        return self.lastKnownSpools.get(toolIndex)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def mqtt():
    return FakeMqtt()


def make(mqtt, clock, tools=1, **settings):
    plugin = FakePlugin(mqtt, tools, **settings)
    manager = MqttManager(
        plugin,
        logging.getLogger("test.sme.mqtt"),
        clock=clock,
        wallClock=clock,
        rng=lambda: 0.0,
    )
    # Started without the timer; the tests tick by hand.
    manager.ensureInstanceName()
    manager._core.start(
        plugin._plugin_manager,
        manager.identity(),
        manager._isEnabled(),
        retain=True,
        lwt="octoprint/mqtt",
    )
    return plugin, manager


def settle(manager, clock):
    clock.advance(mqttcore.REPUBLISH_DELAY)
    manager.tick()


def states(mqtt, topic):
    return [payload for sent, payload, _, _ in mqtt.sent if sent == topic]


# ~~ topics and discovery stay as before


def test_topics_and_unique_ids_are_unchanged(mqtt, clock):
    plugin, manager = make(mqtt, clock)
    plugin.spools = [FakeSpool(7, "Galaxy black")]
    settle(manager, clock)

    state = states(mqtt, BASE + "/tool0")[-1]
    assert state["databaseId"] == 7
    assert state["spoolName"] == "Galaxy black"
    assert state["remainingWeight"] == 812.3
    assert state["instance"] == "printer_1"

    config = json.loads(mqtt.retained[CONFIG + "tool0_remaining_weight/config"])
    assert config["unique_id"] == "spoolmanager_printer_1_tool0_remaining_weight"
    assert config["state_topic"] == BASE + "/tool0"
    assert config["device"]["identifiers"] == ["spoolmanager_printer_1"]
    assert config["device"]["name"] == "SpoolManager (Printer 1)"
    assert config["availability_mode"] == "all"
    assert config["availability"][0] == {"topic": BASE + "/status"}
    assert "databaseId" in config["availability"][1]["value_template"]
    assert sorted(
        topic.split("/")[3] for topic in mqtt.retained if topic.startswith(CONFIG)
    ) == [
        "tool0_color_name",
        "tool0_material",
        "tool0_remaining_weight",
        "tool0_spool_name",
    ]
    assert mqtt.retained[BASE + "/status"] == "online"


def test_without_the_instance_name_the_topics_stay_on_the_base(mqtt, clock):
    _, manager = make(mqtt, clock, mqttAppendInstance=False)
    settle(manager, clock)
    assert "octoprint/plugin/SpoolManagerExtended/tool0" in mqtt.retained


def test_the_instance_name_is_stored_on_the_first_start(mqtt, clock, monkeypatch):
    monkeypatch.setattr(mqttcore.socket, "gethostname", lambda: "octopi")
    plugin, manager = make(mqtt, clock, mqttInstanceName="")
    assert plugin._settings.values["mqttInstanceName"] == "octopi"
    assert plugin._settings.saved

    plugin._settings.globals[("appearance", "name")] = "Workshop"
    plugin._settings.values["mqttInstanceName"] = ""
    plugin._settings.saved = False
    manager.ensureInstanceName()
    assert plugin._settings.values["mqttInstanceName"] == "Workshop"

    plugin._settings.saved = False
    manager.ensureInstanceName()
    assert not plugin._settings.saved


def test_fewer_tools_remove_their_entities(mqtt, clock):
    plugin, manager = make(mqtt, clock, tools=2)
    settle(manager, clock)
    assert CONFIG + "tool1_spool_name/config" in mqtt.retained

    plugin._printer_profile_manager.tools = 1
    manager.tick()

    assert CONFIG + "tool1_spool_name/config" not in mqtt.retained
    assert CONFIG + "tool0_spool_name/config" in mqtt.retained


def test_nothing_is_published_while_mqtt_is_off(mqtt, clock):
    _, manager = make(mqtt, clock, mqttEnabled=False)
    settle(manager, clock)
    manager.handleEvent(
        EventBusKeys.EVENT_BUS_SPOOL_SELECTED, {"toolId": 0, "databaseId": 1}
    )
    assert mqtt.sent == []


# ~~ state messages


def test_a_selection_is_published_at_once(mqtt, clock):
    _, manager = make(mqtt, clock)
    settle(manager, clock)

    manager.handleEvent(
        EventBusKeys.EVENT_BUS_SPOOL_SELECTED,
        {"toolId": 0, "databaseId": 3, "spoolName": "Silk", "remainingWeight": 500},
    )
    assert states(mqtt, BASE + "/tool0")[-1]["spoolName"] == "Silk"

    manager.handleEvent(EventBusKeys.EVENT_BUS_SPOOL_DESELECTED, {"toolId": 0})
    assert states(mqtt, BASE + "/tool0")[-1]["databaseId"] is None


def test_an_unchanged_state_is_not_sent_again(mqtt, clock):
    _, manager = make(mqtt, clock)
    settle(manager, clock)
    event = {"toolId": 0, "databaseId": 3, "remainingWeight": 500}
    manager.handleEvent(EventBusKeys.EVENT_BUS_SPOOL_WEIGHT_MEASURED, event)
    count = len(states(mqtt, BASE + "/tool0"))

    manager.handleEvent(EventBusKeys.EVENT_BUS_SPOOL_WEIGHT_MEASURED, event)

    assert len(states(mqtt, BASE + "/tool0")) == count


def test_the_minimum_interval_sends_only_the_latest_value(mqtt, clock):
    _, manager = make(mqtt, clock, mqttInterval="10")
    settle(manager, clock)
    clock.advance(10)
    sent = len(states(mqtt, BASE + "/tool0"))

    for weight in (500, 490, 480):
        manager.handleEvent(
            EventBusKeys.EVENT_BUS_SPOOL_WEIGHT_MEASURED,
            {"toolId": 0, "databaseId": 3, "remainingWeight": weight},
        )
        clock.advance(1)
        manager.tick()
    assert [s["remainingWeight"] for s in states(mqtt, BASE + "/tool0")[sent:]] == [500]

    clock.advance(10)
    manager.tick()
    assert [s["remainingWeight"] for s in states(mqtt, BASE + "/tool0")[sent:]] == [
        500,
        480,
    ]


def test_a_state_the_broker_missed_goes_out_later(mqtt, clock):
    _, manager = make(mqtt, clock)
    settle(manager, clock)
    mqtt.connected = False
    manager.handleEvent(
        EventBusKeys.EVENT_BUS_SPOOL_SELECTED, {"toolId": 0, "databaseId": 3}
    )

    mqtt.connected = True
    manager.tick()

    assert states(mqtt, BASE + "/tool0")[-1]["databaseId"] == 3


def test_qos_and_retain_follow_the_settings(mqtt, clock):
    plugin, manager = make(mqtt, clock)
    plugin._settings.values["mqttQos"] = "1"
    plugin._settings.values["mqttRetain"] = False
    manager.reconfigure()
    settle(manager, clock)

    topic, _, retained, qos = [s for s in mqtt.sent if s[0] == BASE + "/tool0"][-1]
    assert (retained, qos) == (False, 1)


def test_a_home_assistant_restart_republishes_the_states(mqtt, clock):
    plugin, manager = make(mqtt, clock)
    plugin.spools = [FakeSpool(7, "Galaxy black")]
    settle(manager, clock)
    sent = len(states(mqtt, BASE + "/tool0"))

    mqtt.deliver("homeassistant/status", b"online")
    clock.advance(mqttcore.REPUBLISH_DELAY)
    manager.tick()

    assert len(states(mqtt, BASE + "/tool0")) == sent + 1


def test_an_outage_of_the_database_empties_no_tool(mqtt, clock):
    plugin, manager = make(mqtt, clock, tools=3)
    plugin.spools = [None, None, None]
    neverRead = FakeSpool(8, None)
    neverRead.created = None
    plugin.lastKnownSpools = {0: FakeSpool(7, "Galaxy black"), 1: neverRead}

    settle(manager, clock)

    assert states(mqtt, BASE + "/tool0")[-1]["spoolName"] == "Galaxy black"
    # the broker still has what was published before the restart
    assert states(mqtt, BASE + "/tool1") == []
    assert states(mqtt, BASE + "/tool2")[-1]["databaseId"] is None


def test_a_new_instance_name_moves_the_topics(mqtt, clock):
    plugin, manager = make(mqtt, clock)
    settle(manager, clock)

    plugin._settings.values["mqttInstanceName"] = "Box"
    manager.reconfigure()
    manager.tick()

    assert BASE + "/tool0" not in mqtt.retained
    assert BASE + "/status" not in mqtt.retained
    assert "octoprint/plugin/SpoolManagerExtended/box/tool0" in mqtt.retained


def test_shutdown_marks_the_instance_offline(mqtt, clock):
    _, manager = make(mqtt, clock)
    settle(manager, clock)
    manager.shutdown()
    assert mqtt.retained[BASE + "/status"] == "offline"


# ~~ plugin wiring


def test_the_plugin_shuts_down_before_octoprint_mqtt():
    plugin = SpoolmanagerPlugin()
    assert plugin.get_sorting_key("ShutdownPlugin.on_shutdown") == 1
    assert plugin.get_sorting_key("StartupPlugin.on_after_startup") is None


def test_mqtt_settings_defaults():
    plugin = SpoolmanagerPlugin()
    plugin._plugin_version = "2.0.0"
    plugin.get_plugin_data_folder = lambda: "/tmp"
    defaults = plugin.get_settings_defaults()
    assert defaults[SettingsKeys.SETTINGS_KEY_MQTT_ENABLED] is False
    assert defaults[SettingsKeys.SETTINGS_KEY_MQTT_APPEND_INSTANCE] is True
    assert defaults[SettingsKeys.SETTINGS_KEY_MQTT_QOS] == 0
    assert defaults[SettingsKeys.SETTINGS_KEY_MQTT_INTERVAL] == 0
    assert defaults[SettingsKeys.SETTINGS_KEY_MQTT_TOPIC_BASE] == (
        "octoprint/plugin/SpoolManagerExtended"
    )


def test_the_settings_template_includes_the_shared_tab():
    import os

    import jinja2

    folder = os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates")
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(folder),
        autoescape=True,
        extensions=["jinja2.ext.i18n"],
    )
    env.install_null_translations(newstyle=True)
    pane = env.get_template("SpoolManager_mqtt_tab.jinja2").render(
        mqtt_id="spmx",
        mqtt_texts={"description": "d", "interval": "i", "discovery": "x"},
        help=lambda text: text,
    )
    for binding in (
        "checked: enabled",
        "value: base",
        "checked: append",
        "value: qos",
        "value: interval",
        "checked: discovery",
        "value: prefix",
    ):
        assert binding in pane

    with open(
        os.path.join(folder, "SpoolManager_settings.jinja2"), encoding="utf-8"
    ) as f:
        settings = f.read()
    assert '{% include "SpoolManager_mqtt_tab.jinja2" %}' in settings
    assert 'data-bind="with: mqtt"' in settings
