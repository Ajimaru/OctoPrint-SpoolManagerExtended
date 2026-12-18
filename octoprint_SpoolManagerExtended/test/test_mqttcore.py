"""Tests for the shared MQTT core (utils/mqttcore.py)."""

import logging

import pytest

from octoprint_SpoolManagerExtended import mqttcore
from octoprint_SpoolManagerExtended.mqttcore import (
    Identity,
    MqttCore,
    cleanTopic,
    coerceFloat,
    coerceInt,
    defaultInstanceName,
    lwtTopic,
    slugify,
)


def matches(pattern, topic):
    """MQTT wildcard match for subscriptions in tests."""
    pattern, topic = pattern.split("/"), topic.split("/")
    for index, part in enumerate(pattern):
        if part == "#":
            return True
        if index >= len(topic) or (part != "+" and part != topic[index]):
            return False
    return len(pattern) == len(topic)


class FakeMqtt:
    """OctoPrint-MQTT's helpers with a broker that keeps retained messages."""

    def __init__(self):
        self.connected = True
        self.sent = []
        self.retained = {}
        self.subscriptions = []
        self.fail = False

    def publish(self, topic, payload, retained=None, qos=0, allow_queueing=False):
        assert allow_queueing is False
        if self.fail:
            raise RuntimeError("boom")
        if not self.connected:
            return False
        self.sent.append((topic, payload, retained, qos))
        if retained:
            if payload == "":
                self.retained.pop(topic, None)
            else:
                self.retained[topic] = payload
        return True

    def subscribe(self, topic, callback, args=None, kwargs=None):
        self.subscriptions.append((topic, callback))

    def deliver(self, topic, payload, retained=False):
        for pattern, callback in self.subscriptions:
            if matches(pattern, topic):
                callback(topic, payload, retained=retained, qos=0)

    def topics(self):
        return [topic for topic, _, _, _ in self.sent]

    def clear(self):
        self.sent = []


class FakeManager:
    def __init__(self, mqtt):
        self.mqtt = mqtt

    def get_helpers(self, name, *helpers):
        if self.mqtt is None:
            return None
        available = {
            "mqtt_publish": self.mqtt.publish,
            "mqtt_subscribe": self.mqtt.subscribe,
        }
        return {key: available[key] for key in helpers if key in available}


class Clock:
    def __init__(self):
        self.value = 1000.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


def identity(**fields):
    values = dict(node="test", base="octoprint/test", instance="K9", discovery=True)
    values.update(fields)
    return Identity(**values)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def mqtt():
    return FakeMqtt()


@pytest.fixture
def core(mqtt, clock):
    core = MqttCore(
        logging.getLogger("test.mqttcore"),
        stateTopics=lambda identity: [identity.topic],
        clock=clock,
        wallClock=clock,
        rng=lambda: 0.0,
    )
    core.start(
        FakeManager(mqtt),
        identity(),
        True,
        lwt="octoprint/mqtt",
        legacyTopics=["old/topic"],
    )
    return core


def config(identity, objectId="a"):
    return {identity.configTopic("sensor", objectId): '{"name": "%s"}' % objectId}


def settle(core, clock, desired=None, reliable=True):
    """Runs past the start delay; returns whether the plugin had to republish."""
    clock.advance(mqttcore.REPUBLISH_DELAY)
    return core.tick(desired, reliable)


# ~~ helpers


@pytest.mark.parametrize(
    "value, slug",
    [
        ("K9", "k9"),
        ("A1 mini", "a1_mini"),
        ("U1/Box+#", "u1_box"),
        ("  ", "octoprint"),
        (None, "octoprint"),
        ("Küche", "k_che"),
        ("__x__", "x"),
    ],
)
def test_slugify(value, slug):
    assert slugify(value) == slug


def test_clean_topic():
    assert cleanTopic(" /a/b/ ", "d") == "a/b"
    assert cleanTopic("a/+/#", "d") == "a"
    assert cleanTopic("", "d") == "d"
    assert cleanTopic(None, "d") == "d"


def test_coercion_never_raises():
    assert coerceInt("2", 0, 0, 2) == 2
    assert coerceInt("7", 0, 0, 2) == 2
    assert coerceInt("x", 1, 0, 2) == 1
    assert coerceInt(None, 1, 0, 2) == 1
    assert coerceFloat("0.5", 1.0, 0.1, 60) == 0.5
    assert coerceFloat("nan", 1.0, 0.1, 60) == 1.0
    assert coerceFloat("inf", 1.0, 0.1, 60) == 1.0
    assert coerceFloat(500, 1.0, 0.1, 60) == 60


def test_default_instance_name(monkeypatch):
    monkeypatch.setattr(mqttcore.socket, "gethostname", lambda: "octopi")
    assert defaultInstanceName(" K9 ") == "K9"
    assert defaultInstanceName("") == "octopi"


def test_lwt_topic_follows_octoprint_mqtt():
    assert lwtTopic(lambda path: None) == "octoPrint/mqtt"
    settings = {"baseTopic": "octoprint/", "lwTopic": "will"}
    assert lwtTopic(lambda path: settings.get(path[-1])) == "octoprint/will"
    assert lwtTopic(lambda path: False if path[-1] == "lwActive" else None) is None


def test_identity_topics():
    value = identity(prefix="ha/")
    assert value.topic == "octoprint/test/k9"
    assert value.statusTopic == "octoprint/test/k9/status"
    assert value.deviceId == "test_k9"
    assert value.birthTopic == "ha/status"
    assert value.configWildcard == "ha/+/test_k9/+/config"
    assert value.configTopic("sensor", "x") == "ha/sensor/test_k9/x/config"
    assert value.isConfigTopic("ha/sensor/test_k9/x/config")
    assert not value.isConfigTopic("ha/sensor/test_k99/x/config")
    assert not value.isConfigTopic("other/sensor/test_k9/x/config")
    assert identity(append=False).topic == "octoprint/test"
    assert identity() == identity()
    assert identity() != identity(prefix="other")


def test_device_block():
    assert identity().device("Product", "Model", "1.0") == {
        "identifiers": ["test_k9"],
        "name": "Product (K9)",
        "manufacturer": "OctoPrint",
        "model": "Model",
        "sw_version": "1.0",
    }


# ~~ start and subscriptions


def test_subscribes_birth_status_configs_and_the_last_will(core, mqtt):
    assert sorted(topic for topic, _ in mqtt.subscriptions) == sorted(
        [
            "homeassistant/status",
            "octoprint/test/k9/status",
            "homeassistant/+/test_k9/+/config",
            "octoprint/mqtt",
        ]
    )


def test_nothing_goes_out_before_the_start_delay(core, mqtt, clock):
    assert core.tick(config(identity())) is False
    assert mqtt.sent == []

    assert settle(core, clock, config(identity())) is True
    assert mqtt.topics() == [
        "old/topic",
        "octoprint/test/k9/status",
        "homeassistant/sensor/test_k9/a/config",
    ]
    assert mqtt.retained == {
        "octoprint/test/k9/status": "online",
        "homeassistant/sensor/test_k9/a/config": '{"name": "a"}',
    }


def test_unchanged_configs_are_not_sent_again(core, mqtt, clock):
    settle(core, clock, config(identity()))
    mqtt.clear()
    assert core.tick(config(identity())) is False
    assert mqtt.sent == []


def test_an_offline_broker_at_start_gets_everything_later(core, mqtt, clock):
    mqtt.connected = False
    assert settle(core, clock, config(identity())) is True
    assert mqtt.sent == []

    mqtt.connected = True
    # Nothing was lost: the start-up publish of the plugin is still pending.
    assert core.tick(config(identity())) is False
    assert "homeassistant/sensor/test_k9/a/config" in mqtt.retained


def test_an_outage_after_the_start_republishes_everything(core, mqtt, clock):
    settle(core, clock, config(identity()))
    mqtt.connected = False
    assert core.publish("octoprint/test/k9", "{}") is False

    mqtt.connected = True
    mqtt.retained.clear()
    assert core.tick(config(identity())) is False
    assert core.publish("octoprint/test/k9", "{}") is True
    assert core.tick(config(identity())) is True
    assert "homeassistant/sensor/test_k9/a/config" in mqtt.retained


def test_nothing_is_published_before_the_start_delay(core, mqtt, clock):
    assert core.publish("octoprint/test/k9", "{}") is False
    assert mqtt.sent == []


def test_triggers_before_the_first_message_are_ignored(core, mqtt, clock):
    mqtt.connected = False
    settle(core, clock, config(identity()))
    mqtt.connected = True
    mqtt.deliver("octoprint/mqtt", b"connected", retained=True)
    core.tick(config(identity()))
    mqtt.clear()

    clock.advance(10)
    assert core.tick(config(identity())) is False
    assert mqtt.sent == []


def test_without_octoprint_mqtt_nothing_happens(clock):
    core = MqttCore(logging.getLogger("test"), clock=clock)
    core.start(FakeManager(None), identity(), True)
    assert core.publish("a", "b") is False
    assert settle(core, clock, config(identity())) is False
    assert core.statusInfo()["pluginInstalled"] is False


def test_without_subscribe_publishing_still_works(mqtt, clock):
    manager = FakeManager(mqtt)
    manager.get_helpers = lambda name, *helpers: {"mqtt_publish": mqtt.publish}
    core = MqttCore(logging.getLogger("test"), clock=clock, rng=lambda: 0.0)
    core.start(manager, identity(), True)
    assert settle(core, clock, config(identity())) is True
    assert "octoprint/test/k9/status" in mqtt.retained


# ~~ republish triggers


def test_home_assistant_birth_triggers_a_full_publish(core, mqtt, clock):
    settle(core, clock, config(identity()))
    mqtt.clear()

    mqtt.deliver("homeassistant/status", b"offline")
    assert core.tick(config(identity())) is False
    mqtt.deliver("homeassistant/status", b"online")
    assert core.tick(config(identity())) is False
    clock.advance(mqttcore.REPUBLISH_DELAY)
    assert core.tick(config(identity())) is True
    assert "homeassistant/sensor/test_k9/a/config" in mqtt.topics()


def test_only_the_retained_last_will_triggers(core, mqtt, clock):
    settle(core, clock, config(identity()))
    mqtt.clear()

    # Live messages on a shared last-will topic come from other instances.
    mqtt.deliver("octoprint/mqtt", b"connected", retained=False)
    mqtt.deliver("octoprint/mqtt", b"disconnected", retained=True)
    clock.advance(10)
    assert core.tick(config(identity())) is False

    mqtt.deliver("octoprint/mqtt", b"connected", retained=True)
    clock.advance(mqttcore.REPUBLISH_DELAY)
    assert core.tick(config(identity())) is True


def test_our_own_retained_status_triggers_only_after_a_reconnect(core, mqtt, clock):
    settle(core, clock, config(identity()))
    # The echo of our own publish, even if a broker flags it retained.
    mqtt.deliver("octoprint/test/k9/status", b"online", retained=True)
    clock.advance(10)
    assert core.tick(config(identity())) is False

    mqtt.deliver("octoprint/test/k9/status", b"online", retained=True)
    clock.advance(mqttcore.REPUBLISH_DELAY)
    assert core.tick(config(identity())) is True


# ~~ stale configs


def test_a_stale_config_on_the_broker_is_cleared_once(core, mqtt, clock):
    stale = "homeassistant/sensor/test_k9/task_9/config"
    mqtt.deliver(stale, b'{"name": "old"}', retained=True)
    mqtt.deliver("homeassistant/sensor/other_k9/x/config", b"{}", retained=True)
    settle(core, clock, config(identity()))

    assert (stale, "", True, 0) in mqtt.sent
    mqtt.deliver(stale, b"", retained=False)
    mqtt.clear()
    core.tick(config(identity()))
    assert mqtt.sent == []


def test_stale_configs_wait_until_the_plugin_knows_its_entities(core, mqtt, clock):
    stale = "homeassistant/sensor/test_k9/heater_chamber/config"
    mqtt.deliver(stale, b"{}", retained=True)
    settle(core, clock, config(identity()), reliable=False)
    assert stale not in [topic for topic, payload, _, _ in mqtt.sent if payload == ""]

    core.tick(config(identity()), reliable=True)
    assert (stale, "", True, 0) in mqtt.sent


def test_a_removed_entity_is_cleared(core, mqtt, clock):
    both = {**config(identity(), "a"), **config(identity(), "b")}
    settle(core, clock, both)
    mqtt.clear()

    core.tick(config(identity(), "a"))

    assert mqtt.sent == [("homeassistant/sensor/test_k9/b/config", "", True, 0)]


def test_a_changed_entity_is_sent_again(core, mqtt, clock):
    settle(core, clock, config(identity()))
    mqtt.clear()

    core.tick({identity().configTopic("sensor", "a"): '{"name": "renamed"}'})

    assert mqtt.sent == [
        ("homeassistant/sensor/test_k9/a/config", '{"name": "renamed"}', True, 0)
    ]


# ~~ reconfigure


def test_a_new_base_clears_the_old_topics(core, mqtt, clock):
    settle(core, clock, config(identity()))
    mqtt.clear()

    moved = identity(base="new/base")
    core.reconfigure(moved, True)
    assert core.tick(config(moved)) is True

    sent = mqtt.sent
    assert ("octoprint/test/k9/status", "", True, 0) in sent
    assert ("octoprint/test/k9", "", True, 0) in sent
    # Same device, same config topics: they are sent again with the new topics.
    assert mqtt.retained["new/base/k9/status"] == "online"
    assert "homeassistant/sensor/test_k9/a/config" in mqtt.retained


def test_a_new_prefix_clears_the_old_configs_first(core, mqtt, clock):
    settle(core, clock, config(identity()))
    mqtt.clear()

    moved = identity(prefix="ha")
    core.reconfigure(moved, True)
    core.tick(config(moved))
    assert ("homeassistant/sensor/test_k9/a/config", "", True, 0) in mqtt.sent
    assert "ha/sensor/test_k9/a/config" not in mqtt.retained

    clock.advance(mqttcore.SWITCH_DELAY)
    core.tick(config(moved))
    assert "ha/sensor/test_k9/a/config" in mqtt.retained
    assert ("ha/status", core._onBirth) in mqtt.subscriptions


def test_turning_discovery_off_removes_the_configs(core, mqtt, clock):
    settle(core, clock, config(identity()))

    core.reconfigure(identity(discovery=False), True)
    core.tick({})

    assert "homeassistant/sensor/test_k9/a/config" not in mqtt.retained
    assert mqtt.retained["octoprint/test/k9/status"] == "online"


def test_turning_mqtt_off_clears_everything_and_stops(core, mqtt, clock):
    settle(core, clock, config(identity()))
    mqtt.retained["octoprint/test/k9"] = "{}"

    core.reconfigure(identity(), False)
    assert core.tick(config(identity())) is False

    assert mqtt.retained == {}
    assert core.publish("octoprint/test/k9", "{}") is False


def test_turning_retain_off_clears_the_retained_states(core, mqtt, clock):
    settle(core, clock, config(identity()))
    mqtt.retained["octoprint/test/k9"] = "{}"

    core.reconfigure(identity(), True, retain=False)
    assert core.tick(config(identity())) is True

    assert "octoprint/test/k9" not in mqtt.retained
    core.publish("octoprint/test/k9", "{}")
    assert mqtt.sent[-1] == ("octoprint/test/k9", "{}", False, 0)


def test_qos_and_retain_are_passed_on(core, mqtt, clock):
    core.reconfigure(identity(), True, qos=2, retain=False)
    settle(core, clock, config(identity()))

    core.publish("x", "y")
    assert mqtt.sent[-1] == ("x", "y", False, 2)
    core.publish("x", "y", retained=True)
    assert mqtt.sent[-1] == ("x", "y", True, 2)


def test_an_unknown_qos_falls_back_to_zero(core, mqtt, clock):
    core.reconfigure(identity(), True, qos=5)
    settle(core, clock)
    core.publish("x", "y")
    assert mqtt.sent[-1][3] == 0


# ~~ status and shutdown


def test_status_info(core, mqtt, clock):
    assert core.statusInfo()["connected"] is None
    settle(core, clock, config(identity()))
    clock.advance(4)

    info = core.statusInfo()
    assert info == {
        "pluginInstalled": True,
        "enabled": True,
        "connected": True,
        "lastPublishAge": 4.0,
        "discovery": True,
        "entities": 1,
        "topic": "octoprint/test/k9",
    }

    mqtt.connected = False
    core.publish("x", "y")
    assert core.statusInfo()["connected"] is False


def test_a_failing_publish_is_logged_once(core, mqtt, clock, caplog):
    settle(core, clock)
    mqtt.fail = True
    with caplog.at_level(logging.WARNING, logger="test.mqttcore"):
        assert core.publish("x", "y") is False
        assert core.publish("x", "y") is False
    assert [record.levelname for record in caplog.records] == ["WARNING"]


def test_shutdown_marks_the_instance_offline(core, mqtt, clock):
    settle(core, clock, config(identity()))

    core.shutdown()

    assert mqtt.retained["octoprint/test/k9/status"] == "offline"
    assert core.publish("x", "y") is False
    assert core.tick(config(identity())) is False
