"""Shared MQTT plumbing on top of the OctoPrint-MQTT plugin.

Per-instance topics, a retained online/offline status topic, Home Assistant
discovery configs kept in step with the broker, and a full republish after Home
Assistant or the broker restarts. Keep this file identical in
SpoolManagerExtended, TempETA and MaintenanceManagerProPlus.
"""

import collections
import math
import random
import re
import socket
import threading
import time

STATUS_ONLINE = "online"
STATUS_OFFLINE = "offline"
DEFAULT_PREFIX = "homeassistant"
QOS_LEVELS = (0, 1, 2)

# OctoPrint-MQTT's defaults; its settings don't hand them to other plugins.
MQTT_PLUGIN_BASE_TOPIC = "octoPrint/"
MQTT_PLUGIN_LW_TOPIC = "mqtt"
LWT_CONNECTED = b"connected"
BIRTH_ONLINE = b"online"

# Seconds before the full publish after a start or a reconnect, plus a random
# share, so several instances don't answer Home Assistant all at once.
REPUBLISH_DELAY = 2.0
REPUBLISH_JITTER = 3.0
# After a topic change new configs wait, so old ones with the same id go first.
SWITCH_DELAY = 3.0
# Our own retained status comes back right after we publish it.
OWN_ECHO_WINDOW = 5.0


def slugify(value):
    """Lower-case letters, digits and underscores, as used in topics and ids."""
    slug = re.sub(r"[^a-z0-9_]+", "_", str(value or "").strip().lower())
    return slug.strip("_") or "octoprint"


def cleanTopic(value, default):
    """A topic without wildcards and without surrounding blanks or slashes."""
    topic = str(value or "")
    for char in ("+", "#", "\x00"):
        topic = topic.replace(char, "")
    topic = topic.strip().strip("/").strip()
    return topic or default


def defaultInstanceName(appearanceName):
    """The title from Settings > Appearance, else the host name."""
    name = str(appearanceName or "").strip()
    return name or socket.gethostname()


def coerceInt(value, default, low, high):
    """A setting as an int within [low, high]; hand-edited values never raise."""
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, number))


def coerceFloat(value, default, low, high):
    """A setting as a float within [low, high]; hand-edited values never raise."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(low, min(high, number))


def lwtTopic(globalGet):
    """OctoPrint-MQTT's last-will topic, or None when it publishes none."""

    def setting(name, default):
        try:
            value = globalGet(["plugins", "mqtt", "publish", name])
        except Exception:
            value = None
        return default if value is None else value

    if not setting("lwActive", True):
        return None
    topic = str(setting("lwTopic", MQTT_PLUGIN_LW_TOPIC) or "")
    if not topic:
        return None
    return str(setting("baseTopic", MQTT_PLUGIN_BASE_TOPIC) or "") + topic


class Identity:
    """Where an instance publishes; equal identities use the same topics."""

    __slots__ = ("node", "base", "instance", "slug", "append", "prefix", "discovery")

    def __init__(
        self,
        node,
        base,
        instance,
        append=True,
        prefix=DEFAULT_PREFIX,
        discovery=False,
    ):
        self.node = node
        self.base = base
        self.instance = str(instance or "").strip()
        self.slug = slugify(self.instance)
        self.append = bool(append)
        self.prefix = cleanTopic(prefix, DEFAULT_PREFIX)
        self.discovery = bool(discovery)

    def _key(self):
        return (
            self.node,
            self.base,
            self.instance,
            self.append,
            self.prefix,
            self.discovery,
        )

    def __eq__(self, other):
        return isinstance(other, Identity) and self._key() == other._key()

    def __hash__(self):
        return hash(self._key())

    def __repr__(self):
        return f"Identity{self._key()!r}"

    @property
    def topic(self):
        """The state topic; the other topics of the instance sit below it."""
        return f"{self.base}/{self.slug}" if self.append else self.base

    @property
    def statusTopic(self):
        """Availability topic of this instance (``<topic>/status``)."""
        return f"{self.topic}/status"

    @property
    def deviceId(self):
        """Home Assistant device id built from node and slug."""
        return f"{self.node}_{self.slug}"

    @property
    def birthTopic(self):
        """Home Assistant birth/status topic (``<prefix>/status``)."""
        return f"{self.prefix}/status"

    @property
    def configWildcard(self):
        """Subscription pattern matching all discovery configs of this device."""
        return f"{self.prefix}/+/{self.deviceId}/+/config"

    def configTopic(self, component, objectId):
        """Return the discovery config topic for a component and object id."""
        return f"{self.prefix}/{component}/{self.deviceId}/{objectId}/config"

    def isConfigTopic(self, topic):
        """Return whether ``topic`` is a discovery config topic of this device."""
        head = f"{self.prefix}/"
        if not topic.startswith(head):
            return False
        parts = topic[len(head) :].split("/")
        return len(parts) == 4 and parts[1] == self.deviceId and parts[3] == "config"

    def device(self, product, model, version):
        """The Home Assistant device block of this instance."""
        return {
            "identifiers": [self.deviceId],
            "name": f"{product} ({self.instance or self.slug})",
            "manufacturer": "OctoPrint",
            "model": model,
            "sw_version": version,
        }


class MqttCore:
    """Publishing, status and discovery for one plugin instance.

    The OctoPrint-MQTT callbacks only queue what arrived; tick() does the work on
    the caller's timer thread. Every publish goes out without OctoPrint-MQTT's
    queue, whose flush ignores the retained flag of each message.
    """

    def __init__(
        self,
        logger,
        stateTopics=None,
        clock=time.monotonic,
        wallClock=time.time,
        rng=random.random,
    ):
        self._logger = logger
        # Retained topics the plugin publishes for an identity; cleared on a move.
        self._stateTopics = stateTopics or (lambda identity: [])
        self._clock = clock
        self._wallClock = wallClock
        self._rng = rng
        self._lock = threading.RLock()
        self._inbox = collections.deque()

        self._publish = None
        self._subscribe = None
        # Never unsubscribed: OctoPrint-MQTT shares one broker subscription per
        # topic between plugins, so dropping ours could cut off another plugin.
        self._subscribed = set()
        self._lwtTopic = None

        self._identity = None
        self._enabled = False
        self._qos = 0
        self._retain = True
        self._pending = None

        # Retained topics as we last sent them, and configs the broker reported.
        self._published = {}
        self._known = set()
        self._desired = {}
        self._toClear = set()

        self._fullDue = None
        self._quietUntil = 0.0
        self._notBefore = 0.0
        self._lastStatusAt = None
        self._connected = None
        # Set by the first message the broker took; until then nothing was lost.
        self._wasConnected = False
        self._lastPublishAt = None
        self._failing = False
        self._closed = False

    # ~~ setup

    def start(
        self,
        pluginManager,
        identity,
        enabled,
        qos=0,
        retain=True,
        lwt=None,
        legacyTopics=(),
    ):
        """Takes the helpers and subscribes; call from the plugin's initialize()."""
        helpers = None
        try:
            helpers = pluginManager.get_helpers("mqtt", "mqtt_publish", "mqtt_subscribe")
        except Exception as error:
            self._logger.debug("Could not query the MQTT plugin helpers: %s", error)
        helpers = helpers or {}
        with self._lock:
            self._publish = helpers.get("mqtt_publish")
            self._subscribe = helpers.get("mqtt_subscribe")
            self._identity = identity
            self._enabled = bool(enabled)
            self._qos = qos if qos in QOS_LEVELS else 0
            self._retain = bool(retain)
            self._lwtTopic = lwt
            self._toClear |= {topic for topic in legacyTopics if topic}
            # Retained messages from the broker come in meanwhile.
            self._quietUntil = self._clock() + REPUBLISH_DELAY
            self._fullDue = self._quietUntil
            self._ensureSubscriptions()
        if self._publish is None:
            self._logger.info(
                "OctoPrint-MQTT is not available, nothing is published via MQTT"
            )

    def reconfigure(self, identity, enabled, qos=0, retain=True):
        """Takes changed settings; the next tick moves the topics."""
        qos = qos if qos in QOS_LEVELS else 0
        with self._lock:
            self._pending = (identity, bool(enabled), qos, bool(retain))

    @property
    def identity(self):
        """The identity in use; a reconfigure takes effect with the next tick."""
        with self._lock:
            return self._identity

    @property
    def enabled(self):
        """Whether publishing is currently enabled."""
        with self._lock:
            return self._enabled

    @property
    def available(self):
        """Whether the OctoPrint-MQTT publish helper is available."""
        return self._publish is not None

    # ~~ OctoPrint-MQTT callbacks (network thread: queue only)

    def _queue(self, kind, topic, payload, kwargs):
        retained = bool(kwargs.get("retained"))
        self._inbox.append((kind, topic, payload, retained, self._clock()))

    def _onBirth(self, topic, payload, *args, **kwargs):
        self._queue("birth", topic, payload, kwargs)

    def _onLwt(self, topic, payload, *args, **kwargs):
        self._queue("lwt", topic, payload, kwargs)

    def _onStatus(self, topic, payload, *args, **kwargs):
        self._queue("status", topic, payload, kwargs)

    def _onConfig(self, topic, payload, *args, **kwargs):
        self._queue("config", topic, payload, kwargs)

    # ~~ publishing

    def publish(self, topic, payload, retained=None):
        """Sends one message; False when MQTT is off or the broker is unreachable."""
        with self._lock:
            if self._closed or not self._enabled or self._publish is None:
                return False
            if self._clock() < self._quietUntil:
                return False
            if retained is None:
                retained = self._retain
            return self._send(topic, payload, retained)

    def tick(self, desired=None, reliable=True):
        """Keeps the broker in step; True when the plugin should republish states.

        desired maps config topics to payloads (JSON strings); reliable tells
        whether the plugin knows all its entities, so stale configs may go.
        """
        with self._lock:
            if self._closed:
                return False
            now = self._clock()
            self._drainInbox(now)
            if self._pending is not None:
                self._applyPending(now)
            if desired is not None:
                self._desired = dict(desired)
            if self._publish is None:
                return False
            if not self._enabled or not self._identity.discovery:
                self._desired = {}
            if now < self._quietUntil:
                return False
            self._clearStale(reliable or not self._desired)
            if not self._enabled:
                return False
            republish = False
            if self._fullDue is not None and now >= self._fullDue:
                self._fullDue = None
                self._forgetPublished()
                republish = True
            if now >= self._notBefore:
                self._sendRetained(now)
            return republish

    def statusInfo(self):
        """What the settings dialog shows about the connection."""
        with self._lock:
            identity = self._identity
            entities = 0
            if identity is not None:
                entities = sum(
                    1 for topic in self._published if identity.isConfigTopic(topic)
                )
            age = None
            if self._lastPublishAt is not None:
                age = max(0.0, self._wallClock() - self._lastPublishAt)
            return {
                "pluginInstalled": self._publish is not None,
                "enabled": self._enabled,
                "connected": self._connected,
                "lastPublishAge": age,
                "discovery": bool(
                    self._enabled and identity is not None and identity.discovery
                ),
                "entities": entities,
                "topic": identity.topic if identity is not None else None,
            }

    def shutdown(self):
        """Marks the instance offline; nothing is published afterwards."""
        with self._lock:
            if self._closed:
                return
            if self._enabled and self._identity is not None and self._publish:
                self._send(self._identity.statusTopic, STATUS_OFFLINE, True)
            self._closed = True

    # ~~ internals (lock held)

    def _send(self, topic, payload, retained):
        try:
            result = self._publish(
                topic, payload, retained=retained, qos=self._qos, allow_queueing=False
            )
        except Exception as error:
            if not self._failing:
                self._logger.warning("Publishing to MQTT failed: %s", error)
            self._failing = True
            return False
        self._failing = False
        if result is False:
            if self._connected is not False:
                self._logger.debug("MQTT broker not connected, publishing later")
            self._connected = False
            return False
        if self._connected is False and self._wasConnected and self._fullDue is None:
            # Back after an outage: retained states may be gone with the broker.
            self._fullDue = self._clock()
        self._connected = True
        self._wasConnected = True
        self._lastPublishAt = self._wallClock()
        return True

    def _drainInbox(self, now):
        identity = self._identity
        while self._inbox:
            kind, topic, payload, retained, arrived = self._inbox.popleft()
            if identity is None:
                continue
            if not isinstance(payload, bytes):
                payload = str(payload or "").encode("utf-8")
            if kind == "config":
                if identity.isConfigTopic(topic):
                    if payload:
                        self._known.add(topic)
                    else:
                        self._known.discard(topic)
                continue
            if kind == "birth":
                trigger = topic == identity.birthTopic
                trigger = trigger and payload.strip() == BIRTH_ONLINE
            elif kind == "lwt":
                # A last-will topic may be shared by several instances: live
                # messages come from the others, the retained one after our connect.
                trigger = topic == self._lwtTopic and retained
                trigger = trigger and payload.strip() == LWT_CONNECTED
            else:
                echo = self._lastStatusAt is not None and (
                    arrived - self._lastStatusAt <= OWN_ECHO_WINDOW
                )
                trigger = topic == identity.statusTopic and retained and not echo
            # Before our first message got through, the start-up publish is due anyway.
            if trigger and self._wasConnected:
                self._connected = True
                if self._fullDue is None:
                    jitter = self._rng() * REPUBLISH_JITTER
                    self._fullDue = arrived + REPUBLISH_DELAY + jitter

    def _applyPending(self, now):
        identity, enabled, qos, retain = self._pending
        self._pending = None
        old, oldEnabled, oldRetain = self._identity, self._enabled, self._retain
        self._identity = identity
        self._enabled = enabled
        self._qos = qos
        self._retain = retain

        if old is not None and oldEnabled:
            if not enabled or old.topic != identity.topic:
                self._toClear.add(old.statusTopic)
                self._toClear |= set(self._stateTopics(old))
            moved = old.prefix != identity.prefix or old.deviceId != identity.deviceId
            if not enabled or moved:
                self._toClear |= {
                    topic
                    for topic in set(self._published) | self._known
                    if old.isConfigTopic(topic)
                }
            if moved:
                self._notBefore = now + SWITCH_DELAY
            if enabled and oldRetain and not retain:
                self._toClear |= set(self._stateTopics(identity))
        if old is None or old.configWildcard != identity.configWildcard:
            self._known = set()
        self._ensureSubscriptions()
        changed = old != identity or not oldEnabled or oldRetain != retain
        if enabled and changed:
            self._forgetPublished()
            self._fullDue = now

    def _forgetPublished(self):
        # Everything goes out again; our configs stay known, so stale ones still go.
        identity = self._identity
        if identity is not None:
            self._known |= {t for t in self._published if identity.isConfigTopic(t)}
        self._published = {}

    def _clearStale(self, allowed):
        identity = self._identity
        stale = set(self._toClear)
        if allowed and identity is not None:
            configs = {
                topic
                for topic in set(self._published) | self._known
                if identity.isConfigTopic(topic)
            }
            stale |= configs - set(self._desired)
        for topic in sorted(stale):
            if not self._send(topic, "", True):
                self._toClear |= stale
                return
            self._toClear.discard(topic)
            self._known.discard(topic)
            self._published.pop(topic, None)

    def _sendRetained(self, now):
        statusTopic = self._identity.statusTopic
        wanted = [(statusTopic, STATUS_ONLINE)]
        wanted += [(topic, self._desired[topic]) for topic in sorted(self._desired)]
        for topic, payload in wanted:
            if self._published.get(topic) == payload:
                continue
            if topic == statusTopic:
                self._lastStatusAt = now
            if not self._send(topic, payload, True):
                return
            self._published[topic] = payload

    def _ensureSubscriptions(self):
        # Messages on topics of an earlier identity are ignored in _drainInbox().
        if self._subscribe is None or self._identity is None:
            return
        wanted = [
            ("birth", self._identity.birthTopic, self._onBirth),
            ("status", self._identity.statusTopic, self._onStatus),
            ("config", self._identity.configWildcard, self._onConfig),
        ]
        if self._lwtTopic:
            wanted.append(("lwt", self._lwtTopic, self._onLwt))
        for kind, topic, callback in wanted:
            if (kind, topic) in self._subscribed:
                continue
            try:
                self._subscribe(topic, callback)
            except Exception as error:
                self._logger.warning("Subscribing to %s failed: %s", topic, error)
                continue
            self._subscribed.add((kind, topic))
