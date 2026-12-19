"""Use the Snapmaker U1 as RFID reader: match the tags it reports to spools."""

import json
import threading
import time

from octoprint_SpoolManagerExtended.common import RfidKeyCollision
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys

try:
    import websocket  # provided by websocket-client
except ImportError:  # pragma: no cover - dependency is declared in setup.py
    websocket = None


# Snapmaker U1 as a self-reporting RFID reader.
#
# The U1 running the paxx12 Extended Firmware exposes a Moonraker-compatible JSON-RPC
# API. Its `filament_detect` object holds the per-channel RFID state, so the printer can
# tell us which spool sits in which of its channels - channel N maps to tool N of THIS
# OctoPrint instance. It is deliberately NOT a hand scanner for other printers: a spool
# physically sits in the U1, so it belongs to the U1. OctoScale covers the hand-scanner
# case.
#
# The host is never configured by hand - it is derived from the MoonrakerConnector's
# active connection, the same way the connector's own _get_connector_params() does it.
#
# Read-only: this only ever selects a spool, it never writes weights or filament data
# back to the printer.


# Fields of filament_detect.info[channel] that carry filament metadata. Used to prefill
# the wizard/edit dialog when a tag is unknown. `CARD_UID`/`CARD_TYPE` are orthogonal -
# they say a tag is physically present, not what it contains.
_TAG_METADATA_FIELDS = [
    "VENDOR",
    "MANUFACTURER",
    "MAIN_TYPE",
    "SUB_TYPE",
    "RGB_1",
    "RGB_2",
    "RGB_3",
    "RGB_4",
    "RGB_5",
    "ALPHA",
    "COLOR_NUMS",
    "HOTEND_MIN_TEMP",
    "HOTEND_MAX_TEMP",
    "BED_TEMP",
    "WEIGHT",
    "OFFICIAL",
    "CARD_TYPE",
]

# Values the firmware uses for "not set". Prefilling those would write `0 °C` or a vendor
# literally called "NONE" into a spool, which is worse than leaving the field empty.
_EMPTY_STRING_VALUES = {"", "NONE", "None", "none"}


def normalizeCardUid(cardUid):
    """
    Turns the firmware's CARD_UID into a stable hex string ("A1B2C3D4").

    CARD_UID is a *byte array* (list[int]) per the firmware spec - an empty channel
    reports plain `0`, which makes it look like an integer, so both shapes are handled.
    This is the single place UID normalization happens: lookup and teaching must produce
    identical strings or nothing will ever match.

    Returns None when no tag is present.
    """
    if cardUid is None:
        return None

    # list/tuple of byte ints - the documented shape
    if isinstance(cardUid, (list, tuple)):
        byteValues = []
        for entry in cardUid:
            try:
                byteValues.append(int(entry) & 0xFF)
            except (TypeError, ValueError):
                return None
        if not byteValues or all(value == 0 for value in byteValues):
            return None
        return "".join("%02X" % value for value in byteValues)

    # defensive: a firmware build reporting a plain integer
    if isinstance(cardUid, int):
        if cardUid == 0:
            return None
        hexValue = "%X" % cardUid
        if len(hexValue) % 2:
            hexValue = "0" + hexValue
        return hexValue

    if isinstance(cardUid, str):
        cleaned = cardUid.strip().replace(":", "").replace("-", "").upper()
        if not cleaned or all(character == "0" for character in cleaned):
            return None
        return cleaned

    return None


RFID_TAG_KEY_LENGTH = 4

# Byte lengths a real tag UID can have: 4 or 7 for NFC-A (one or two anticollision cascade
# levels), 8 for NFC-V. Nothing else is a valid UID.
_PLAUSIBLE_UID_BYTE_COUNTS = (4, 7, 8)

# Hex lengths of the UIDs (7 and 8 bytes) whose key is the whole UID rather than its
# RFID_TAG_KEY_LENGTH suffix - see deriveRfidTagKey(). Exact hex lengths, never
# len() // 2: an odd-length string from normalizeCardUid()'s free-text path must not
# pass as a 7- or 8-byte UID.
_FULL_UID_KEY_HEX_LENGTHS = (14, 16)


def isPlausibleTagUid(normalizedUid):
    """
    True when a normalized hex UID has a length a real tag can actually have.

    This exists because a reader can report success on a *partial* UID: the OctoScale
    firmware's NFC-A anticollision runs in two cascade levels, and an abort in the second
    one leaves a 3-byte fragment of a 7-byte UID that is still reported as a good read.
    Such a fragment is not merely cosmetic - it derives a DIFFERENT rfidTagKey than the
    same tag's full UID ("04A1B2" -> "A1B2" instead of "04A1B2C3D4E5F6"), so storing
    it would bind the spool to a key the tag will never present again, and the tag
    would never be found.

    deriveRfidTagKey() alone cannot catch this: it only requires 4 hex characters, which a
    truncated UID has. Callers that persist a derived key must check this first.
    """
    if not normalizedUid:
        return False
    return (len(normalizedUid) // 2) in _PLAUSIBLE_UID_BYTE_COUNTS


def deriveRfidTagKey(normalizedUid):
    """
    Derives the stable per-spool matching key from an already-normalized hex UID
    (see normalizeCardUid()): the whole UID for 7- and 8-byte UIDs, the last
    RFID_TAG_KEY_LENGTH hex characters for everything else.

    4-byte UIDs - PRELIMINARY: Snapmaker spools carry two physical RFID tags, one per
    side, and the U1 reader only sees whichever side faces it. Live testing (4/4
    spools, both sides read and compared) showed the full 8-character CARD_UID differs
    between the two tags of the same physical spool, but the last 4 hex characters
    were identical on both - that suffix is what this function extracts, and what
    loadSpoolByRfidTagKey() matches on instead of the full UID. Only 16 bits of key
    space (65536 possible values): a COLLISION IS POSSIBLE if many spools get taught
    in - an accepted limitation for typical collection sizes; the teach-in flow warns
    if the derived key already resolves to a different spool rather than silently
    overwriting.

    7- and 8-byte UIDs (NTAG stickers, NFC-V tags) are matched on the whole UID.
    Observed on real hardware: seven of eight NTAG stickers seen shared their last
    three UID bytes, so all seven derived the same 4-character suffix key and resolved
    to the one spool that had been taught in with any of them - on the U1 that
    auto-selected the wrong spool for a tool. A spool is expected to carry a single
    such tag, so there is no second side a suffix would have to bridge. Keys taught in
    under the old suffix rule no longer match these tags; such a tag reports as unknown
    and has to be taught in again. Deliberately no suffix fallback: that fallback is
    exactly what picked the wrong spool.

    This key is intentionally NOT stored in SpoolModel.code - code is a free-text
    bar/QR-code field a spool may already use for its own, unrelated serial number.
    """
    if not normalizedUid or len(normalizedUid) < RFID_TAG_KEY_LENGTH:
        return None
    if len(normalizedUid) in _FULL_UID_KEY_HEX_LENGTHS:
        return normalizedUid
    return normalizedUid[-RFID_TAG_KEY_LENGTH:]


def extractTagMetadata(channelInfo):
    """
    Picks the filament metadata out of one filament_detect.info entry, dropping values
    the firmware uses as "unset" so they never end up prefilled.
    """
    metadata = {}
    if not isinstance(channelInfo, dict):
        return metadata

    for fieldName in _TAG_METADATA_FIELDS:
        if fieldName not in channelInfo:
            continue
        value = channelInfo[fieldName]
        if value is None:
            continue
        if isinstance(value, str) and value.strip() in _EMPTY_STRING_VALUES:
            continue
        # numeric 0 means "not set" for temperatures/weight, but is meaningful for
        # ALPHA (fully transparent) and COLOR_NUMS
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value == 0
            and fieldName not in ("ALPHA", "COLOR_NUMS")
        ):
            continue
        metadata[fieldName] = value
    return metadata


class U1RfidManager:
    """Follow the Snapmaker U1's RFID reports via Moonraker and select matching spools."""

    # detection chain stages, in order - the UI shows which one failed
    STAGE_CONNECTOR = "connector"
    STAGE_MOONRAKER = "moonraker"
    STAGE_PRINTER = "printer"
    STAGE_FILAMENT_DETECT = "filamentDetect"

    RECONNECT_MIN_SECONDS = 2
    RECONNECT_MAX_SECONDS = 60

    def __init__(self, plugin, logger):
        self._plugin = plugin
        self._logger = logger

        self._thread = None
        self._stopEvent = threading.Event()
        self._websocket = None
        self._lock = threading.RLock()

        # last CARD_UID seen per channel, for 0 -> UID edge detection
        self._lastUidByChannel = {}
        # last *unknown* UID per channel, so the user can pick it up later
        self._unknownTagByChannel = {}

        self._connected = False
        self._lastError = None
        self._requestId = 0

        # detection chain result, refreshed on every evaluation
        self._chain = {
            self.STAGE_CONNECTOR: False,
            self.STAGE_MOONRAKER: False,
            self.STAGE_PRINTER: False,
            self.STAGE_FILAMENT_DETECT: False,
        }
        self._chainMessage = "Not checked yet"
        self._printerInfo = {}
        self._activeHost = None
        self._activePort = None

    ############################################################################ lifecycle

    def initialize(self):
        """Start the background connection, if websocket-client is installed."""
        if websocket is None:
            self._lastError = (
                "Python package 'websocket-client' is missing, U1 RFID support disabled"
            )
            self._logger.warning(self._lastError)
            return
        self.refresh()

    def shutdown(self):
        """Stop the background connection."""
        self._stopEvent.set()
        self._closeSocket()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3)
        self._thread = None

    def refresh(self):
        """
        Re-evaluates the detection chain and starts/stops the reader accordingly. Called
        on startup, after settings changes and whenever the printer connection changes -
        without this a connection switch would leave the reader talking to the old host.
        """
        self.evaluateDetectionChain()

        shouldRun = self._isEnabled() and self.isSupported()
        if shouldRun:
            self._start()
        else:
            self._stop()

    ################################################################### settings accessors

    def _isEnabled(self):
        return self._plugin._settings.get_boolean(
            [SettingsKeys.SETTINGS_KEY_U1RFID_ENABLED]
        )

    ###################################################################### detection chain

    def _getConnectorParams(self):
        """
        Host/port of the active Moonraker printer, or None.

        Mirrors OctoPrint-MoonrakerConnector's own _get_connector_params(): read
        `connection_state` off the printer and check its `connector` field. Needs
        OctoPrint 2.0 (ConnectedPrinter); on 1.x there is no connection_state and the
        chain simply stops at the connector stage.
        """
        printer = getattr(self._plugin, "_printer", None)
        if printer is None:
            return None
        connectionState = getattr(printer, "connection_state", None)
        if connectionState is None:
            return None
        if callable(connectionState):
            try:
                connectionState = connectionState()
            except Exception:
                return None
        if not isinstance(connectionState, dict):
            return None
        if connectionState.get("connector") != "moonraker":
            return None
        host = connectionState.get("host")
        if not host:
            return None
        port = connectionState.get("port") or 7125
        try:
            port = int(port)
        except (TypeError, ValueError):
            port = 7125
        return {"host": host, "port": port, "apikey": connectionState.get("apikey")}

    def _isConnectorPluginAvailable(self):
        pluginManager = getattr(self._plugin, "_plugin_manager", None)
        if pluginManager is None:
            return False
        plugins = getattr(pluginManager, "plugins", None) or {}
        connector = plugins.get("moonraker_connector")
        if connector is None:
            return False
        return getattr(connector, "enabled", True)

    def evaluateDetectionChain(self):
        """
        Runs the four detection stages. Capability decides, model only informs: the
        feature unlocks on `filament_detect` being present, so U1-like hardware and
        future models keep working. Never a firmware version check - the paxx12 version
        is not exposed over the API at all.

        That is a statement about THIS device, not a project-wide rule: OctoScale does
        publish a version over /version and is gated on it (see
        common/OctoScaleFirmware.py). Here there is nothing to gate on, so capability
        detection is the only option available.
        """
        chain = {
            self.STAGE_CONNECTOR: False,
            self.STAGE_MOONRAKER: False,
            self.STAGE_PRINTER: False,
            self.STAGE_FILAMENT_DETECT: False,
        }
        message = ""
        printerInfo = {}
        host = None
        port = None

        if websocket is None:
            self._applyChain(
                chain,
                "Python package 'websocket-client' is missing",
                printerInfo,
                None,
                None,
            )
            return

        if not self._isConnectorPluginAvailable():
            message = (
                "MoonrakerConnector plugin not installed or disabled (requires "
                "OctoPrint 2.0)"
            )
            self._applyChain(chain, message, printerInfo, None, None)
            return
        chain[self.STAGE_CONNECTOR] = True

        params = self._getConnectorParams()
        if params is None:
            message = "The active printer is not a Moonraker printer"
            self._applyChain(chain, message, printerInfo, None, None)
            return
        chain[self.STAGE_MOONRAKER] = True
        host = params["host"]
        port = params["port"]

        printerInfo = self._fetchPrinterInfo(host, port)
        if printerInfo:
            chain[self.STAGE_PRINTER] = True

        hasFilamentDetect = self._probeFilamentDetect(host, port)
        if not hasFilamentDetect:
            message = (
                "Printer does not expose 'filament_detect' - RFID reading requires the "
                "Extended Firmware"
            )
            self._applyChain(chain, message, printerInfo, host, port)
            return
        chain[self.STAGE_FILAMENT_DETECT] = True

        self._applyChain(chain, "", printerInfo, host, port)

    def _applyChain(self, chain, message, printerInfo, host, port):
        with self._lock:
            self._chain = chain
            self._chainMessage = message
            self._printerInfo = printerInfo or {}
            self._activeHost = host
            self._activePort = port

    def _httpGet(self, host, port, path, timeoutSeconds=5):
        import requests

        url = "http://%s:%s%s" % (host, port, path)
        try:
            response = requests.get(url, timeout=timeoutSeconds)
            if response.status_code != 200:
                return None
            return response.json()
        except Exception as exception:
            self._logger.debug("U1 RFID: GET %s failed: %s" % (url, exception))
            return None

    def _fetchPrinterInfo(self, host, port):
        """Model/name/firmware for the settings status - informative, never a gate.

        The firmware string here is the printer's, not the paxx12 reader's, so it says
        nothing about whether RFID reading will work. Contrast OctoScale, whose /version
        does describe the device being gated - see common/OctoScaleFirmware.py.
        """
        payload = self._httpGet(host, port, "/machine/system_info")
        if not payload:
            return {}
        productInfo = (
            (payload.get("result") or {}).get("system_info", {}).get("product_info", {})
        )
        if not isinstance(productInfo, dict):
            return {}
        return {
            "machineType": productInfo.get("machine_type"),
            "deviceName": productInfo.get("device_name"),
            "firmwareVersion": productInfo.get("firmware_version"),
        }

    def _probeFilamentDetect(self, host, port):
        payload = self._httpGet(host, port, "/printer/objects/list")
        if not payload:
            return False
        objects = (payload.get("result") or {}).get("objects") or []
        return "filament_detect" in objects

    #################################################################### status for the UI

    def isSupported(self):
        """Return whether the printer reports RFID filament detection."""
        with self._lock:
            return bool(self._chain.get(self.STAGE_FILAMENT_DETECT))

    def isOperational(self):
        """Return whether U1 RFID support is enabled and supported."""
        return self._isEnabled() and self.isSupported()

    def getStatus(self):
        """Return the connection chain and per-channel tag state for the settings."""
        with self._lock:
            channels = []
            for channel in sorted(
                set(
                    list(self._lastUidByChannel.keys())
                    + list(self._unknownTagByChannel.keys())
                )
            ):
                uid = self._lastUidByChannel.get(channel)
                unknown = self._unknownTagByChannel.get(channel)
                channels.append(
                    {
                        "channel": channel,
                        "uid": uid,
                        "unknownUid": (unknown or {}).get("uid"),
                        "spoolName": (unknown or {}).get("spoolName"),
                        "metadata": (unknown or {}).get("metadata", {}),
                    }
                )
            return {
                "enabled": self._isEnabled(),
                "supported": bool(self._chain.get(self.STAGE_FILAMENT_DETECT)),
                "connected": self._connected,
                "host": self._activeHost,
                "port": self._activePort,
                "chain": dict(self._chain),
                "chainMessage": self._chainMessage,
                "printerInfo": dict(self._printerInfo),
                "lastError": self._lastError,
                "channels": channels,
            }

    def getUnknownTags(self):
        """Return the tags read per channel that match no spool."""
        with self._lock:
            return {
                str(channel): dict(entry)
                for channel, entry in self._unknownTagByChannel.items()
            }

    def testConnection(self):
        """
        Settings "Test connection" button: re-runs the chain and, on success, reports all
        channels with their tags so it is immediately visible whether tags are read at
        all. Short timeout, never blocks the UI.
        """
        self.evaluateDetectionChain()
        status = self.getStatus()
        if not status["supported"]:
            return {
                "ok": False,
                "message": status["chainMessage"] or "Printer not usable for RFID",
                "status": status,
            }

        payload = self._httpGet(
            status["host"],
            status["port"],
            "/printer/objects/query?filament_detect",
            timeoutSeconds=5,
        )
        if not payload:
            return {
                "ok": False,
                "message": "U1 at %s is not reachable" % status["host"],
                "status": status,
            }

        filamentDetect = (
            (payload.get("result") or {}).get("status", {}).get("filament_detect", {})
        )
        channels = []
        for index, channelInfo in enumerate(filamentDetect.get("info", []) or []):
            uid = normalizeCardUid((channelInfo or {}).get("CARD_UID"))
            spoolModel = self._findSpoolByUid(uid) if uid else None
            # run the same "unset" filtering the prefill uses, otherwise an empty channel
            # shows the firmware's literal "NONE" placeholders in the settings table
            metadata = extractTagMetadata(channelInfo)
            channels.append(
                {
                    "channel": index,
                    "uid": uid,
                    "rfidTagKey": deriveRfidTagKey(uid) if uid else None,
                    "cardType": metadata.get("CARD_TYPE"),
                    "vendor": metadata.get("VENDOR") or metadata.get("MANUFACTURER"),
                    "material": metadata.get("MAIN_TYPE"),
                    "spoolName": spoolModel.displayName if spoolModel else None,
                    "databaseId": spoolModel.databaseId if spoolModel else None,
                }
            )
        return {
            "ok": True,
            "message": "Connected",
            "status": status,
            "channels": channels,
        }

    ##################################################################### websocket reader

    def _start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stopEvent.clear()
        self._thread = threading.Thread(
            target=self._run, name="SpoolManager-U1Rfid", daemon=True
        )
        self._thread.start()
        self._logger.info(
            "U1 RFID: reader started for %s:%s" % (self._activeHost, self._activePort)
        )

    def _stop(self):
        if self._thread is None:
            return
        self._logger.info("U1 RFID: stopping reader")
        self._stopEvent.set()
        self._closeSocket()
        self._thread = None

    def _closeSocket(self):
        socketRef = self._websocket
        self._websocket = None
        self._connected = False
        if socketRef is not None:
            try:
                socketRef.close()
            except Exception:
                pass

    def _run(self):
        backoff = self.RECONNECT_MIN_SECONDS
        while not self._stopEvent.is_set():
            host = self._activeHost
            port = self._activePort
            if not host:
                break
            try:
                self._connectAndListen(host, port)
                backoff = self.RECONNECT_MIN_SECONDS
            except Exception as exception:
                self._lastError = str(exception)
                self._logger.debug("U1 RFID: connection lost: %s" % exception)
            finally:
                self._closeSocket()

            if self._stopEvent.is_set():
                break
            # the U1 is not always on - back off instead of hammering it
            self._stopEvent.wait(backoff)
            backoff = min(backoff * 2, self.RECONNECT_MAX_SECONDS)

    def _connectAndListen(self, host, port):
        url = "ws://%s:%s/websocket" % (host, port)
        socketRef = websocket.create_connection(url, timeout=10)
        socketRef.settimeout(35)
        self._websocket = socketRef
        self._connected = True
        self._lastError = None
        self._logger.info("U1 RFID: connected to %s" % url)

        self._send(
            socketRef,
            "server.connection.identify",
            {
                "client_name": "OctoPrint-SpoolManager",
                "version": str(getattr(self._plugin, "_plugin_version", "")),
                "type": "agent",
                "url": "https://github.com/Ajimaru/OctoPrint-SpoolManager",
            },
        )
        self._send(
            socketRef,
            "printer.objects.subscribe",
            {"objects": {"filament_detect": None}},
        )

        while not self._stopEvent.is_set():
            try:
                rawMessage = socketRef.recv()
            except websocket.WebSocketTimeoutException:
                continue
            if not rawMessage:
                break
            try:
                message = json.loads(rawMessage)
            except ValueError:
                continue
            self._handleMessage(message)

    def _send(self, socketRef, method, params):
        self._requestId += 1
        socketRef.send(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": method,
                    "params": params,
                    "id": self._requestId,
                }
            )
        )

    def _handleMessage(self, message):
        status = None
        if message.get("method") == "notify_status_update":
            params = message.get("params") or []
            if params and isinstance(params[0], dict):
                status = params[0]
        elif "result" in message:
            result = message.get("result") or {}
            status = result.get("status")

        if not isinstance(status, dict):
            return
        filamentDetect = status.get("filament_detect")
        if not isinstance(filamentDetect, dict):
            return
        infoList = filamentDetect.get("info")
        if not isinstance(infoList, list):
            return

        for index, channelInfo in enumerate(infoList):
            self._handleChannel(index, channelInfo)

    def _handleChannel(self, channel, channelInfo):
        uid = normalizeCardUid((channelInfo or {}).get("CARD_UID"))
        previousUid = self._lastUidByChannel.get(channel)

        if uid is None:
            # Tag gone: only forget the remembered state. No auto-deselect - the U1
            # briefly unloads during a filament change, which would otherwise clear a
            # perfectly valid selection.
            if previousUid is not None:
                self._lastUidByChannel.pop(channel, None)
            return

        if uid == previousUid:
            return

        self._lastUidByChannel[channel] = uid
        self._logger.info("U1 RFID: tag %s detected in channel %d" % (uid, channel))
        self._onTagDetected(channel, uid, channelInfo)

    ##################################################################### spool resolution

    def _findSpoolByUid(self, uid):
        # Matches on the rfidTagKey, not on the raw UID - for a 4-byte UID that key is
        # only the last 4 hex chars (two physical tags per Snapmaker spool), for 7/8-byte
        # UIDs the whole UID. See deriveRfidTagKey().
        if not uid:
            return None
        rfidTagKey = deriveRfidTagKey(uid)
        if not rfidTagKey:
            return None
        try:
            return self._plugin._databaseManager.loadSpoolByRfidTagKey(rfidTagKey)
        except Exception as exception:
            self._logger.exception("U1 RFID: spool lookup failed: %s" % exception)
            return None

    def _selectedSpoolForChannel(self, channel):
        # channel N -> tool N, like the selection below. None when no spool is selected
        # for that tool or anything goes wrong - the popup then just leaves the offer out.
        try:
            databaseIds = (
                self._plugin._settings.get(
                    [SettingsKeys.SETTINGS_KEY_SELECTED_SPOOLS_DATABASE_IDS]
                )
                or []
            )
            if channel < 0 or channel >= len(databaseIds):
                return None
            databaseId = databaseIds[channel]
            if databaseId is None:
                return None
            spoolModel = self._plugin._databaseManager.loadSpool(databaseId)
        except Exception:
            self._logger.exception(
                "U1 RFID: could not load the spool selected for tool %d" % channel
            )
            return None
        if spoolModel is None:
            return None
        return {
            "databaseId": spoolModel.databaseId,
            "displayName": spoolModel.displayName,
            # an already assigned key would be replaced - the dialog says so
            "rfidTagKey": getattr(spoolModel, "rfidTagKey", None),
        }

    def _onTagDetected(self, channel, uid, channelInfo):
        spoolModel = self._findSpoolByUid(uid)

        if spoolModel is None:
            metadata = extractTagMetadata(channelInfo)
            rfidTagKey = deriveRfidTagKey(uid)
            with self._lock:
                self._unknownTagByChannel[channel] = {
                    "uid": uid,
                    "rfidTagKey": rfidTagKey,
                    "channel": channel,
                    "metadata": metadata,
                    "timestamp": time.time(),
                }
            self._logger.info(
                "U1 RFID: tag %s (channel %d) is not assigned to any spool"
                % (uid, channel)
            )
            self._plugin._sendDataToClient(
                {
                    "action": "u1RfidUnknownTag",
                    "channel": channel,
                    "uid": uid,
                    "rfidTagKey": rfidTagKey,
                    "metadata": metadata,
                    # Typical case: a spool picked for this tool (sidebar, QR code,
                    # OctoScale) whose tag was never assigned - the popup offers to
                    # assign it to exactly that spool.
                    "selectedSpool": self._selectedSpoolForChannel(channel),
                }
            )
            return

        with self._lock:
            self._unknownTagByChannel.pop(channel, None)

        # channel N -> tool N, always on this very instance
        result = self._plugin.selectSpoolForTool(channel, spoolModel.databaseId)
        self._plugin._sendDataToClient(
            {
                "action": "u1RfidSpoolSelected",
                "channel": channel,
                "uid": uid,
                "databaseId": spoolModel.databaseId,
                "spoolName": spoolModel.displayName,
                "status": result.get("status"),
                "toolIndex": result.get("toolIndex"),
                # Whether this spool is the only one the scanned tag could mean. This path
                # selects a spool for a tool on its own, without anyone confirming it, so
                # a tie resolved silently by newest-first ordering is worth saying out
                # loud - see common/RfidKeyCollision.py.
                "match": self._describeMatch(uid),
            }
        )

    def _describeMatch(self, uid):
        # None on any doubt: a failed count must not read as "checked, and it is unique".
        #
        # Only the ambiguity half is answerable here. This path is fed by the printer's
        # own RFID reader, which reports a UID and nothing else - there is no parsed
        # format and no firmware idSource to say whether the tag belongs to another
        # ecosystem. describeMatch() therefore answers foreignTag False - "not checked",
        # not "checked and fine". Non-Snapmaker tags do reach this reader: an
        # OctoScale-written NTAG sticker on a third-party spool was read here and, while
        # such tags were still matched by UID suffix, resolved to an unrelated spool (see
        # deriveRfidTagKey()).
        rfidTagKey = deriveRfidTagKey(uid) if uid else None
        if not rfidTagKey:
            return None
        try:
            matchingSpoolCount = self._plugin._databaseManager.countSpoolsByRfidTagKey(
                rfidTagKey
            )
        except Exception:
            self._logger.exception("U1 RFID: could not count spools for a tag key")
            return None
        return RfidKeyCollision.describeMatch(
            matchingSpoolCount=matchingSpoolCount,
        )
