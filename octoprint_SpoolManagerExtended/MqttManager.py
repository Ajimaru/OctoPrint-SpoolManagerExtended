"""Publish the selected spool per tool via MQTT, with optional Home Assistant
discovery. Read-only: the plugin takes no commands over MQTT.
"""

import json
import threading
import time

from octoprint.util import RepeatedTimer

from octoprint_SpoolManagerExtended.common.EventBusKeys import EventBusKeys
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.mqttcore import (
    DEFAULT_PREFIX,
    Identity,
    MqttCore,
    cleanTopic,
    coerceFloat,
    coerceInt,
    defaultInstanceName,
    lwtTopic,
)

DEFAULT_TOPIC_BASE = "octoprint/plugin/SpoolManagerExtended"
NODE = "spoolmanager"
PRODUCT = "SpoolManager"
MODEL = "OctoPrint-SpoolManager"
SUPPORT_URL = "https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended"
TICK_INTERVAL = 1.0
INTERVAL_MAX = 3600.0


# Read-only MQTT support: publishes the selected spool per tool as retained state topics
# and (optionally) Home Assistant autodiscovery configs via the OctoPrint-MQTT plugin.
# It subscribes only to announcements (Home Assistant's birth message, the broker
# connection, its own status and discovery topics) to publish again; nothing received
# over MQTT can change a spool.
class MqttManager:
    """Publish the selected spools and their state via OctoPrint-MQTT."""

    # object-id -> (display name, extra discovery config attributes)
    SENSOR_DEFINITIONS = {
        "spool_name": (
            "Spool",
            {
                "value_template": "{{ value_json.spoolName if value_json.spoolName else "
                "'none' }}",
                "icon": "mdi:printer-3d-nozzle",
            },
        ),
        "material": (
            "Material",
            {
                "value_template": "{{ value_json.material if value_json.material else "
                "'none' }}",
                "icon": "mdi:dna",
            },
        ),
        "color_name": (
            "Color",
            {
                "value_template": "{{ value_json.colorName if value_json.colorName else "
                "'none' }}",
                "icon": "mdi:palette",
            },
        ),
        "remaining_weight": (
            "Remaining weight",
            {
                "value_template": "{{ value_json.remainingWeight }}",
                "unit_of_measurement": "g",
                "state_class": "measurement",
                "icon": "mdi:weight-gram",
            },
        ),
    }

    STATE_PAYLOAD_KEYS = [
        "spoolName",
        "material",
        "colorName",
        "remainingWeight",
        "databaseId",
    ]

    def __init__(self, plugin, logger, clock=time.monotonic, **coreOptions):
        self._plugin = plugin
        self._logger = logger
        self._clock = clock
        self._core = MqttCore(
            logger, stateTopics=self._stateTopics, clock=clock, **coreOptions
        )
        # Guards the per-tool publish times and the states held back by the interval.
        self._lock = threading.Lock()
        self._lastSentAt = {}
        self._lastSentPayloads = {}
        self._pendingPayloads = {}
        self._timer = None

    ################################################################### settings accessors

    def _setting(self, key):
        return self._plugin._settings.get([key])

    def _boolean(self, key):
        return bool(self._plugin._settings.get_boolean([key]))

    def _isEnabled(self):
        return self._boolean(SettingsKeys.SETTINGS_KEY_MQTT_ENABLED)

    def isOperational(self):
        """Return whether OctoPrint-MQTT is available and publishing is enabled."""
        return self._core.available and self._core.enabled

    def isMqttPluginAvailable(self):
        """Return whether the OctoPrint-MQTT plugin is available."""
        return self._core.available

    def _defaultInstanceName(self):
        return defaultInstanceName(
            self._plugin._settings.global_get(["appearance", "name"])
        )

    def instanceName(self):
        """Return the configured MQTT instance name, or the default."""
        name = self._setting(SettingsKeys.SETTINGS_KEY_MQTT_INSTANCE_NAME)
        if name and name.strip():
            return name.strip()
        return self._defaultInstanceName()

    def ensureInstanceName(self):
        """Store the default instance name once, so topics survive a later rename."""
        # Stored once, so the topics and entity ids don't follow a later rename of the
        # instance title by themselves.
        if not (
            self._setting(SettingsKeys.SETTINGS_KEY_MQTT_INSTANCE_NAME) or ""
        ).strip():
            self._plugin._settings.set(
                [SettingsKeys.SETTINGS_KEY_MQTT_INSTANCE_NAME],
                self._defaultInstanceName(),
            )
            self._plugin._settings.save()

    def identity(self):
        """Return the MQTT identity (topics, instance name) built from the settings."""
        return Identity(
            NODE,
            cleanTopic(
                self._setting(SettingsKeys.SETTINGS_KEY_MQTT_TOPIC_BASE),
                DEFAULT_TOPIC_BASE,
            ),
            self.instanceName(),
            append=self._boolean(SettingsKeys.SETTINGS_KEY_MQTT_APPEND_INSTANCE),
            prefix=self._setting(SettingsKeys.SETTINGS_KEY_MQTT_DISCOVERY_PREFIX)
            or DEFAULT_PREFIX,
            discovery=self._boolean(SettingsKeys.SETTINGS_KEY_MQTT_DISCOVERY_ENABLED),
        )

    def _qos(self):
        return coerceInt(self._setting(SettingsKeys.SETTINGS_KEY_MQTT_QOS), 0, 0, 2)

    def _interval(self):
        return coerceFloat(
            self._setting(SettingsKeys.SETTINGS_KEY_MQTT_INTERVAL),
            0.0,
            0.0,
            INTERVAL_MAX,
        )

    def _getToolCount(self):
        printerProfile = self._plugin._printer_profile_manager.get_current_or_default()
        try:
            profileToolCount = printerProfile["extruder"]["count"]
        except (KeyError, TypeError):
            profileToolCount = 1
        selectedIds = (
            self._plugin._settings.get(
                [SettingsKeys.SETTINGS_KEY_SELECTED_SPOOLS_DATABASE_IDS]
            )
            or []
        )
        return max(profileToolCount, len(selectedIds), 1)

    ############################################################################ lifecycle

    def initialize(self):
        """Takes the OctoPrint-MQTT helpers and subscribes; call from initialize()."""
        self.ensureInstanceName()
        self._core.start(
            self._plugin._plugin_manager,
            self.identity(),
            self._isEnabled(),
            qos=self._qos(),
            retain=self._boolean(SettingsKeys.SETTINGS_KEY_MQTT_RETAIN),
            lwt=lwtTopic(self._plugin._settings.global_get),
        )
        self._timer = RepeatedTimer(TICK_INTERVAL, self.tick, daemon=True)
        self._timer.start()

    def reconfigure(self):
        """Takes changed settings; the next tick moves the topics."""
        self._core.reconfigure(
            self.identity(),
            self._isEnabled(),
            qos=self._qos(),
            retain=self._boolean(SettingsKeys.SETTINGS_KEY_MQTT_RETAIN),
        )

    def shutdown(self):
        """Stop the timer and publishing."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._core.shutdown()

    def statusInfo(self):
        """Return the MQTT connection status for the settings dialog."""
        return self._core.statusInfo()

    ############################################################### topic/payload building

    @staticmethod
    def _stateTopic(identity, toolIndex):
        return "%s/tool%d" % (identity.topic, toolIndex)

    def _stateTopics(self, identity):
        return [
            self._stateTopic(identity, toolIndex)
            for toolIndex in range(self._getToolCount())
        ]

    def _buildStatePayload(self, identity, toolIndex, eventPayload):
        statePayload = {key: None for key in self.STATE_PAYLOAD_KEYS}
        if eventPayload is not None:
            for key in self.STATE_PAYLOAD_KEYS:
                if key in eventPayload:
                    statePayload[key] = eventPayload[key]
        remainingWeight = statePayload.get("remainingWeight")
        if remainingWeight is not None:
            try:
                statePayload["remainingWeight"] = round(float(remainingWeight), 1)
            except (TypeError, ValueError):
                statePayload["remainingWeight"] = None
        statePayload["toolIndex"] = toolIndex
        statePayload["instance"] = identity.slug
        return statePayload

    def _buildDiscoveryPayload(self, identity, toolIndex, objectId):
        displayName, extraConfig = self.SENSOR_DEFINITIONS[objectId]
        stateTopic = self._stateTopic(identity, toolIndex)
        version = self._plugin._plugin_version
        configPayload = {
            "name": "Tool %d %s" % (toolIndex, displayName),
            "unique_id": "%s_tool%d_%s" % (identity.deviceId, toolIndex, objectId),
            "state_topic": stateTopic,
            # Available while OctoPrint runs and the tool has a spool selected.
            "availability": [
                {"topic": identity.statusTopic},
                {
                    "topic": stateTopic,
                    "value_template": "{{ 'online' if value_json.databaseId is not none "
                    "else 'offline' }}",
                },
            ],
            "availability_mode": "all",
            "device": identity.device(PRODUCT, MODEL, version),
            "origin": {
                "name": MODEL,
                "sw_version": version,
                "support_url": SUPPORT_URL,
            },
        }
        configPayload.update(extraConfig)
        return configPayload

    def desiredConfigs(self, identity):
        """Config topic to JSON payload of every entity; empty while discovery is off."""
        if not identity.discovery:
            return {}
        configs = {}
        for toolIndex in range(self._getToolCount()):
            for objectId in self.SENSOR_DEFINITIONS:
                topic = identity.configTopic(
                    "sensor", "tool%d_%s" % (toolIndex, objectId)
                )
                configs[topic] = json.dumps(
                    self._buildDiscoveryPayload(identity, toolIndex, objectId),
                    sort_keys=True,
                )
        return configs

    ####################################################################### public actions

    def publishToolState(self, toolIndex, eventPayload, force=False):
        """Publishes a tool's state; within the minimum interval only the latest waits."""
        if not self.isOperational():
            return
        identity = self._core.identity
        payload = self._buildStatePayload(identity, toolIndex, eventPayload)
        with self._lock:
            if not force and self._lastSentPayloads.get(toolIndex) == payload:
                self._pendingPayloads.pop(toolIndex, None)
                return
            lastSentAt = self._lastSentAt.get(toolIndex)
            interval = self._interval()
            if (
                not force
                and interval > 0
                and lastSentAt is not None
                and self._clock() - lastSentAt < interval
            ):
                self._pendingPayloads[toolIndex] = payload
                return
            self._sendState(identity, toolIndex, payload)

    def _sendState(self, identity, toolIndex, payload):
        # Lock held. A state the broker can't take now waits for the next tick.
        if self._core.publish(self._stateTopic(identity, toolIndex), payload):
            self._lastSentAt[toolIndex] = self._clock()
            self._lastSentPayloads[toolIndex] = payload
            self._pendingPayloads.pop(toolIndex, None)
        else:
            self._pendingPayloads[toolIndex] = payload

    def publishAllStates(self, force=False):
        """Publish the state of every tool's spool."""
        if not self.isOperational():
            return
        try:
            selectedSpools = self._plugin.loadSelectedSpools()
        except Exception:
            self._logger.exception("Could not load selected spools for MQTT publishing")
            selectedSpools = []
        toolCount = max(self._getToolCount(), len(selectedSpools))
        for toolIndex in range(toolCount):
            spoolModel = (
                selectedSpools[toolIndex] if toolIndex < len(selectedSpools) else None
            )
            if spoolModel is None:
                # None as well while the database cannot be reached. A spool that was not
                # read since the start keeps the state the broker has of it.
                spoolModel = self._plugin._lastKnownSpoolOfTool(toolIndex)
                if spoolModel is not None and spoolModel.created is None:
                    continue
            eventPayload = None
            if spoolModel is not None:
                eventPayload = {
                    "databaseId": spoolModel.databaseId,
                    "spoolName": spoolModel.displayName,
                    "material": spoolModel.material,
                    "colorName": spoolModel.colorName,
                    "remainingWeight": spoolModel.remainingWeight,
                }
            self.publishToolState(toolIndex, eventPayload, force=force)

    def handleEvent(self, eventKey, eventPayload):
        """Publish the changed spool after selection or weight events."""
        if not self.isOperational():
            return
        if eventKey in (
            EventBusKeys.EVENT_BUS_SPOOL_SELECTED,
            EventBusKeys.EVENT_BUS_SPOOL_WEIGHT_UPDATED_AFTER_PRINT,
            EventBusKeys.EVENT_BUS_SPOOL_WEIGHT_MEASURED,
        ):
            toolIndex = eventPayload.get("toolId")
            if toolIndex is not None:
                self.publishToolState(toolIndex, eventPayload)
        elif eventKey == EventBusKeys.EVENT_BUS_SPOOL_DESELECTED:
            toolIndex = eventPayload.get("toolId")
            if toolIndex is not None:
                self.publishToolState(toolIndex, None)
        # spool_added / spool_deleted are not tool related -> nothing to publish

    def tick(self):
        """Runs once a second: keeps the broker in step and sends held-back states."""
        # RepeatedTimer ends its thread on an exception, so none may escape.
        try:
            identity = self._core.identity
            desired = self.desiredConfigs(identity) if identity is not None else None
            if self._core.tick(desired, True):
                with self._lock:
                    self._lastSentPayloads = {}
                self.publishAllStates(force=True)
            self._sendPending()
        except Exception:
            self._logger.exception("MQTT tick failed")

    def _sendPending(self):
        if not self.isOperational():
            with self._lock:
                self._pendingPayloads = {}
            return
        identity = self._core.identity
        interval = self._interval()
        now = self._clock()
        with self._lock:
            for toolIndex, payload in list(self._pendingPayloads.items()):
                lastSentAt = self._lastSentAt.get(toolIndex)
                if lastSentAt is None or now - lastSentAt >= interval:
                    self._sendState(identity, toolIndex, payload)
