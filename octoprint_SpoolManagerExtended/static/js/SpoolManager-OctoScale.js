/**
 * Shared OctoScale helpers, used by both the Add Spool Wizard and the classic edit dialog.
 *
 * Two independent pieces of state, deliberately kept apart because the two panels are opened
 * at different times and each has to stop its own polling:
 *   SpoolManagerOctoScaleWeighing - live weight readout + tare + "use this value"
 *   SpoolManagerOctoScaleTagWriter - NFC tag detection, overwrite warning, write + verify
 *
 * Both poll through the plugin backend (see the /octoscale/* routes): the device serves plain
 * HTTP without CORS headers, so the browser cannot reach it directly.
 *
 * Polling only runs while a panel is actually visible. Every start() is paired with a stop(),
 * and stop() is also called from the dialogs' hide handlers - a forgotten interval would keep
 * hitting the device (and the log) for as long as the browser tab stays open.
 */

const OCTOSCALE_WEIGHT_POLL_INTERVAL_MS = 1000;
const OCTOSCALE_NFC_POLL_INTERVAL_MS = 1200;
const OCTOSCALE_WRITE_STATUS_POLL_INTERVAL_MS = 500;
// The firmware self-clears its write status once read as done - if that never arrives
// (device rebooted mid-write, lost the flag, etc.) stop polling rather than spin forever.
const OCTOSCALE_WRITE_STATUS_TIMEOUT_MS = 20000;

// Individual requests to the device occasionally take seconds or drop out entirely while the
// reader is polling (cause unconfirmed - the device is a dual-core ESP32-S3 with NFC and web
// server on separate cores, so it is not core contention; WiFi power-save is the likelier
// candidate). Reporting the first failure would make the readout flicker between a value and
// "no connection" although weighing and writing work fine, so a couple of consecutive failures
// are tolerated before an error is shown - and the last known value stays on screen meanwhile.
const OCTOSCALE_TOLERATED_CONSECUTIVE_FAILURES = 3;

// The device reports how much it still trusts its stored zero point alongside every weight
// (backend field "zeroState"; null when the firmware is too old to send one). Only "ok"
// means the zero point was confirmed at boot - the other three are shown as a hint next to
// the readout. The weight itself stays valid in all of them, so none of this blocks a
// reading or the "use this value" button.
//
// The texts state what the device observed, not why: the firmware reports that the zero
// point deviates, and deliberately does not name a cause (a load left on the scale, drift,
// a knocked sensor all look alike from there). Do not tighten these into an explanation.
// Getters: gettext only exists once OctoPrint has started, after this script ran.
const OCTOSCALE_ZERO_STATE_WARNINGS = {
    get unverified() {
        return gettext(
            "Zero point not verified - the scale had no stored zero point to compare against at startup."
        );
    },
    get suspect() {
        return gettext(
            "Zero point may be off - at startup the scale read a different zero point than the stored one. It was kept, not re-tared."
        );
    },
    get unstable() {
        return gettext(
            "Zero point not verified - the reading at startup was too unsteady to check it."
        );
    }
};

// Shown wherever a firmware that is too old blocks something. The required version is
// filled in from the backend answer rather than hardcoded, so raising the minimum stays a
// one-line change in common/OctoScaleFirmware.py.
/**
 * Return the message for an OctoScale firmware that is too old.
 *
 * @returns {string} Message.
 */
function octoscaleFirmwareTooOldReason() {
    return gettext(
        "The OctoScale firmware is too old for this plugin. Update the device firmware, then" +
            " re-check it in the SpoolManager settings."
    );
}

// Shown when no version could be read at all. States the situation and its consequence
// without demanding anything: nothing is blocked here, and the most common cause is a
// device that is simply switched off.
/**
 * Return the message for an OctoScale firmware that could not be checked.
 *
 * @returns {string} Message.
 */
function octoscaleFirmwareUnverifiedReason() {
    return gettext(
        "OctoScale firmware not verified - the device did not answer. Weighing and NFC may not" +
            " work until it is reachable."
    );
}

/**
 * Adds firmwareTooOld() to a viewmodel that has an apiClient, plus a refresh function to
 * call when the viewmodel becomes active. Shared by the weighing and tag-writer viewmodels
 * so both read one verdict from one place.
 *
 * Only "tooOld" blocks: an unknown verdict (device unreachable, unreadable answer) leaves
 * everything enabled on purpose, so a device that was off when OctoPrint started does not
 * lock the user out with no way back. The backend gate fails open the same way - see
 * _getOctoScaleBaseUrlChecked in SpoolManagerAPI.py.
 */
function octoScaleAttachFirmwareVerdict(self) {
    self.firmwareStatus = ko.observable("unknown");
    self.firmwareVersion = ko.observable(null);
    self.firmwareRequiredVersion = ko.observable(null);
    self.firmwareChecking = ko.observable(false);
    // Whether the backend considers OctoScale configured at all. Starts false so nothing
    // is claimed before the first answer arrives - an unconfigured install must never be
    // told about hardware it does not have.
    self.firmwareDeviceConfigured = ko.observable(false);

    self.firmwareTooOld = ko.pureComputed(function () {
        return self.firmwareStatus() === "tooOld";
    });

    // "We could not read a version" - the device was off, unreachable, or answered with
    // something unparseable. Deliberately NOT a block (see OctoScaleFirmware.py): it is
    // shown so the silence is explained, not to stop anyone from trying.
    self.firmwareUnverified = ko.pureComputed(function () {
        return (
            self.firmwareDeviceConfigured() === true &&
            self.firmwareStatus() === "unknown"
        );
    });

    self.firmwareUnverifiedReason = ko.pureComputed(function () {
        if (self.firmwareUnverified() !== true) {
            return null;
        }
        return octoscaleFirmwareUnverifiedReason();
    });

    self.firmwareTooOldReason = ko.pureComputed(function () {
        if (self.firmwareTooOld() !== true) {
            return null;
        }
        var have = self.firmwareVersion();
        var need = self.firmwareRequiredVersion();
        if (have && need) {
            return _.sprintf(
                gettext(
                    "OctoScale firmware %(have)s is too old - %(need)s or newer is required. Update the device firmware."
                ),
                {have: have, need: need}
            );
        }
        return octoscaleFirmwareTooOldReason();
    });

    /**
     * recheck=false reads the cached verdict and never waits on the device; recheck=true is
     * the explicit "ask it again" behind the Re-check buttons, which can take a few seconds
     * against a device that is still off.
     */
    self.refreshFirmwareVerdict = function (recheck) {
        if (self.apiClient == null || self.apiClient.getOctoScaleFirmwareStatus == null) {
            return;
        }
        self.firmwareChecking(true);
        self.apiClient.getOctoScaleFirmwareStatus(
            recheck === true,
            function (responseData) {
                self.firmwareChecking(false);
                if (responseData == null || responseData.success !== true) {
                    return;
                }
                self.firmwareStatus(responseData.status || "unknown");
                self.firmwareVersion(responseData.firmwareVersion || null);
                self.firmwareRequiredVersion(responseData.requiredVersion || null);
                // Both flags must hold: "enabled but no address" is not something to nag
                // about in a spool dialog either.
                self.firmwareDeviceConfigured(
                    responseData.enabled === true && responseData.configured === true
                );
            }
        );
    };

    /** Asks the device for its firmware version again (the Re-check buttons). */
    self.recheckFirmware = function () {
        self.refreshFirmwareVerdict(true);
    };
}

/**
 * Live weight readout with tare and "use this value", polled through the plugin while
 * its panel is visible.
 *
 * @constructor
 * @param {Object} apiClient - SpoolManagerExtendedAPIClient.
 * @param {Object} pluginSettings - The plugin's settings observables.
 */
// eslint-disable-next-line no-unused-vars -- used by the plugin's other JS files
function SpoolManagerOctoScaleWeighing(apiClient, pluginSettings) {
    var self = this;

    self.apiClient = apiClient;
    // only used to pick the unit of the readout label; currentWeight() stays in grams
    self.pluginSettings = pluginSettings;

    octoScaleAttachFirmwareVerdict(self);

    self.isActive = ko.observable(false);
    self.currentWeight = ko.observable(null);
    self.errorMessage = ko.observable(null);
    self.isTaring = ko.observable(false);
    // null while there is no reading, or when the firmware sends no zero-point state
    self.zeroState = ko.observable(null);

    var pollTimerId = null;

    self.hasReading = ko.pureComputed(function () {
        return self.currentWeight() != null;
    });

    self.zeroStateWarning = ko.pureComputed(function () {
        var state = self.zeroState();
        if (state == null) {
            return null;
        }
        // "ok" and any state this version does not know stay silent - a warning nobody can
        // act on is worse than none
        return OCTOSCALE_ZERO_STATE_WARNINGS[state] || null;
    });

    self.currentWeightText = ko.pureComputed(function () {
        var weight = self.currentWeight();
        if (weight == null) {
            return "--";
        }
        // the device always reports grams (responseData.grams); only the label converts
        return SPOOLMANAGER_UTILS.formatWeightForDisplay(
            Math.round(weight * 10) / 10,
            self.pluginSettings
        );
    });

    var consecutiveFailures = 0;

    /** Reads one weight; a few failures in a row are tolerated before an error shows. */
    var readWeight = function () {
        self.apiClient.getOctoScaleWeight(function (responseData) {
            // a late answer arriving after the panel was closed must not revive the display
            if (self.isActive() == false) {
                return;
            }
            if (responseData && responseData.success === true) {
                consecutiveFailures = 0;
                self.currentWeight(responseData.grams);
                self.zeroState(
                    responseData.zeroState != null ? responseData.zeroState : null
                );
                self.errorMessage(null);
                return;
            }

            consecutiveFailures++;
            if (consecutiveFailures < OCTOSCALE_TOLERATED_CONSECUTIVE_FAILURES) {
                // single hiccup: keep showing the last reading instead of flickering
                return;
            }
            self.currentWeight(null);
            self.zeroState(null);
            self.errorMessage(
                responseData && responseData.error
                    ? responseData.error
                    : gettext("Could not read the weight.")
            );
        });
    };

    /** Starts polling the weight. */
    self.start = function () {
        if (pollTimerId != null) {
            return;
        }
        self.isActive(true);
        self.errorMessage(null);
        consecutiveFailures = 0;
        // Asynchronous, so polling starts immediately rather than waiting on it. A verdict
        // that arrives as "tooOld" stops the poll below; until then the backend refuses
        // each call anyway, so nothing can slip through the gap.
        self.refreshFirmwareVerdict();
        readWeight();
        pollTimerId = setInterval(readWeight, OCTOSCALE_WEIGHT_POLL_INTERVAL_MS);
    };

    // A too-old firmware makes every /weight call a 409, so polling it once a second would
    // only produce noise. Stop the timer and leave the reason on screen instead.
    self.firmwareTooOld.subscribe(function (tooOld) {
        if (tooOld === true && pollTimerId != null) {
            clearInterval(pollTimerId);
            pollTimerId = null;
            self.currentWeight(null);
            self.errorMessage(self.firmwareTooOldReason());
        }
    });

    // Weighing and tare both need a device that works; the button bindings read this.
    self.canWeigh = ko.pureComputed(function () {
        return self.firmwareTooOld() !== true;
    });

    /** Stops polling the weight. */
    self.stop = function () {
        if (pollTimerId != null) {
            clearInterval(pollTimerId);
            pollTimerId = null;
        }
        self.isActive(false);
        self.currentWeight(null);
        self.zeroState(null);
        self.errorMessage(null);
    };

    /** Starts or stops polling. */
    self.toggle = function () {
        if (self.isActive()) {
            self.stop();
        } else {
            self.start();
        }
    };

    /** Zeroes the scale. */
    self.tare = function () {
        self.isTaring(true);
        self.apiClient.tareOctoScale(function (responseData) {
            self.isTaring(false);
            if (!responseData || responseData.success !== true) {
                self.errorMessage(
                    responseData && responseData.error
                        ? responseData.error
                        : gettext("Could not tare the scale.")
                );
            } else {
                self.errorMessage(null);
            }
        });
    };
}

// Diff field definitions shared by tagValueDiff() below: logical field -> label/unit/
// how to read the current value off a SpoolItem. Mirrors _buildFullSpoolPayload() in
// TagFormats.py field-for-field, since that's exactly what a write would put on the tag.
// Date fields (firstUse/lastUse/purchasedOn) are handled separately (see epoch-day
// conversion in tagValueDiff) since SpoolItem stores them as formatted strings, not the
// epoch-day ints the tag/firmware use.
// Labels are getters: gettext only exists once OctoPrint has started, after this script ran.
var OCTOSCALE_TAG_DIFF_FIELDS = [
    {
        key: "material",
        get label() {
            return gettext("Material");
        }
    },
    {
        key: "vendor",
        get label() {
            return gettext("Vendor");
        }
    },
    // Hex colours are the same colour whatever the case: the firmware echoes "#FD7412"
    // where the spool holds "#fd7412", which would otherwise show up as a change on every
    // single write of an unmodified spool.
    //
    // /nfcprobe reports colour twice: "color" is deliberately narrow (the primary colour as
    // #RRGGBB, empty for rainbow and bare transparent, which have none), while "colorFull"
    // is the documented field a consumer can rely on - it carries the full colour grammar
    // for every format and can be written back verbatim.
    //
    // Diffing "color" therefore reported a correctly-written multi-colour tag as changed:
    // the tag holds "transparent:#FF0000;#0000FF;#FFFF00" but "color" only ever returned
    // "#FF0000", so every unmodified spool looked modified. (An earlier version of this
    // comment claimed "color" was empty for those spools - it was not; it held the primary
    // colour. Same fix, wrong reason recorded.)
    //
    // colorFull carries the same composed value the read-tag path (/octoscale/readTag)
    // already produces via _octoscaleComposeColorString() server-side, so this makes
    // tagValueDiff agree with it. Falls back to "color" for firmware that predates
    // colorFull.
    //
    // Field contract (empty vs absent colorFull, the falsyness trap below, gate tables):
    // https://github.com/Ajimaru/OctoScale/wiki/Development-Guide#colour-fields
    //
    // The "!= null" test is load-bearing - do NOT simplify it to "colorFull ? ... : ...".
    // The firmware always emits colorFull, empty string included, and an empty one means
    // "this spool has no colour" (bare transparent, rainbow with no slots). A falsy test
    // treats that as missing and falls through to "color", which for some formats still
    // holds a value the grammar deliberately dropped - reviving a colour the tag does not
    // claim. Absent (pre-colorFull firmware) and empty (no colour) must stay distinct here;
    // everywhere else the two mean the same thing and may be treated alike.
    {
        key: "color",
        get label() {
            return gettext("Color");
        },
        caseInsensitive: true,
        readTagValue: function (tagValues) {
            return tagValues.colorFull != null ? tagValues.colorFull : tagValues.color;
        }
    },
    {
        key: "colorName",
        get label() {
            return gettext("Color name");
        }
    },
    {
        key: "diameter",
        get label() {
            return gettext("Diameter");
        },
        unit: "mm"
    },
    {
        key: "diameterTolerance",
        get label() {
            return gettext("Diameter tolerance");
        },
        unit: "mm"
    },
    {
        key: "density",
        get label() {
            return gettext("Density");
        },
        unit: "g/cm³"
    },
    {
        key: "totalWeight",
        get label() {
            return gettext("Total weight");
        },
        unit: "g"
    },
    {
        key: "spoolWeight",
        get label() {
            return gettext("Spool weight");
        },
        unit: "g"
    },
    {
        key: "usedWeight",
        get label() {
            return gettext("Used weight");
        },
        unit: "g"
    },
    {
        key: "temperature",
        get label() {
            return gettext("Nozzle temperature");
        },
        unit: "°C"
    },
    {
        key: "minTemperature",
        get label() {
            return gettext("Min nozzle temperature");
        },
        unit: "°C"
    },
    {
        key: "maxTemperature",
        get label() {
            return gettext("Max nozzle temperature");
        },
        unit: "°C"
    },
    {
        key: "bedTemperature",
        get label() {
            return gettext("Bed temperature");
        },
        unit: "°C"
    },
    {
        key: "minBedTemperature",
        get label() {
            return gettext("Min bed temperature");
        },
        unit: "°C"
    },
    {
        key: "maxBedTemperature",
        get label() {
            return gettext("Max bed temperature");
        },
        unit: "°C"
    },
    {
        key: "enclosureTemperature",
        get label() {
            return gettext("Enclosure temperature");
        },
        unit: "°C"
    },
    // The firmware has no "not set" sentinel for these three - 0 means "no offset", same
    // as an unconfigured spool (see TagFormats.py's _buildFullSpoolPayload). So the tag
    // reports 0 where the spool has nothing set, and without zeroIsUnset every spool
    // without offsets diffed as "0 °C -> (not set)" three times.
    {
        key: "offsetTemperature",
        get label() {
            return gettext("Nozzle temperature offset");
        },
        unit: "°C",
        zeroIsUnset: true
    },
    {
        key: "offsetBedTemperature",
        get label() {
            return gettext("Bed temperature offset");
        },
        unit: "°C",
        zeroIsUnset: true
    },
    {
        key: "offsetEnclosureTemperature",
        get label() {
            return gettext("Enclosure temperature offset");
        },
        unit: "°C",
        zeroIsUnset: true
    },
    {
        key: "dryingTemperature",
        get label() {
            return gettext("Drying temperature");
        },
        unit: "°C"
    },
    // The tag carries minutes, SpoolManager stores hours - so the tag value has to be
    // divided before it can be compared with, or shown next to, the spool's own value.
    // Without this a spool set to 8 h would diff against its own tag as "480 h -> 8 h".
    // True for both formats that carry the field: OpenPrintTag (spec key 58) and our own
    // Extended format (Classic v5 / NTAG v3 / NFC-V v4), which stores minutes for exactly
    // this reason - it keeps the firmware free of any unit conversion.
    {
        key: "dryingTime",
        get label() {
            return gettext("Drying time");
        },
        unit: "h",
        tagValueDivisor: 60
    },
    // No unit: TD is a dimensionless opacity number (0.1-100), not a length. No divisor
    // either: the Extended format stores td*100 on the tag, but that encoding ends at the
    // byte boundary - /nfcprobe echoes the plain float (confirmed against the firmware),
    // so there is nothing to undo here.
    {
        key: "td",
        get label() {
            return gettext("Transmission distance (TD)");
        }
    },
    // Compared with what a write puts on the tag, not with the displayed value. Every write
    // saves first, and DatabaseManager.saveSpool() stores totalWeight - usedWeight with a
    // missing usedWeight counted as 0; the spool data the dialog loads (Transformer) leaves
    // remainingWeight empty in that case. So an unused spool diffed as "1000 g -> NaN g"
    // against the 1000 g it had just written itself.
    {
        key: "remainingWeight",
        get label() {
            return gettext("Remaining weight");
        },
        unit: "g",
        readSpoolValue: function (spoolItem) {
            var total = parseFloat(spoolItem.totalWeight());
            if (isNaN(total)) {
                return spoolItem.remainingWeight();
            }
            var used = parseFloat(spoolItem.usedWeight());
            return total - (isNaN(used) ? 0 : used);
        }
    },
    {
        key: "totalLength",
        get label() {
            return gettext("Total length");
        },
        unit: "mm"
    },
    {
        key: "usedLength",
        get label() {
            return gettext("Used length");
        },
        unit: "mm"
    },
    {
        key: "code",
        get label() {
            return gettext("Code");
        }
    },
    {
        key: "batchNumber",
        get label() {
            return gettext("Batch number");
        }
    },
    {
        key: "purchasedFrom",
        get label() {
            return gettext("Purchased from");
        }
    },
    {
        key: "finish",
        get label() {
            return gettext("Finish");
        }
    },
    // shortenedOnTag: some formats keep only the start of the name (TigerTag: 28 bytes),
    // see readTagCompareRows.
    {
        key: "displayName",
        get label() {
            return gettext("Display name");
        },
        shortenedOnTag: true
    },
    {
        key: "cost",
        get label() {
            return gettext("Cost");
        }
    }
];

// firstUse/lastUse/purchasedOn are compared separately: the tag carries epoch-day ints,
// SpoolItem carries formatted strings (see PARSE_FORMAT_DATETIME/PARSE_FORMAT_DATE).
var OCTOSCALE_TAG_DIFF_DATE_FIELDS = [
    {
        key: "firstUse",
        // Optional companion field carrying the time of day (see octoScaleTagDateText).
        minuteOfDayKey: "firstUseMinuteOfDay",
        get label() {
            return gettext("First use");
        },
        format: SPOOLMANAGER_CONSTANTS.DATES.PARSE_FORMATS.DATETIME
    },
    {
        key: "lastUse",
        minuteOfDayKey: "lastUseMinuteOfDay",
        get label() {
            return gettext("Last use");
        },
        format: SPOOLMANAGER_CONSTANTS.DATES.PARSE_FORMATS.DATETIME
    },
    {
        key: "purchasedOn",
        minuteOfDayKey: "purchasedOnMinuteOfDay",
        get label() {
            return gettext("Purchased on");
        },
        format: SPOOLMANAGER_CONSTANTS.DATES.PARSE_FORMATS.DATE
    }
];

var OCTOSCALE_EPOCH_DATE_MS = Date.UTC(1970, 0, 1);

/**
 * The day and the time of day are two separate fields on the tag: the day has always been
 * there, the minute-of-day is optional and may be absent (older firmware, older tag, or a
 * value that never had a time). Missing or sentinel means midnight, which is exactly the
 * behaviour that existed before the field was introduced.
 */
function octoScaleTagDateText(tagValues, field) {
    var epochDays = tagValues[field.key];
    if (epochDays == null || epochDays === -1) {
        return null;
    }

    var offsetMs = 0;
    if (field.minuteOfDayKey) {
        var minuteOfDay = tagValues[field.minuteOfDayKey];
        // 0xFFFF is the firmware's uint16 "not set" sentinel; anything outside a real day
        // is treated the same way rather than shifting the date into the next one.
        if (typeof minuteOfDay === "number" && minuteOfDay >= 0 && minuteOfDay < 1440) {
            offsetMs = minuteOfDay * 60000;
        }
    }

    return moment(OCTOSCALE_EPOCH_DATE_MS + epochDays * 86400000 + offsetMs)
        .utc()
        .format(field.format);
}

/**
 * The firmware's "extended" payload uses -1 (numbers) / "" (strings) as its "field not
 * present on this tag" sentinel (confirmed against main.cpp/pn5180nfc.h's SpoolTagData -
 * every numeric extended field is populated this way, including on weaker formats like
 * OpenSpool/OpenPrintTag that don't carry every field) - normalize that to null so those
 * fields read as "not set" instead of showing up as a spurious diff against -1.
 */
function octoScaleNormalizeTagValue(rawValue, divisor) {
    if (rawValue === "") {
        return null;
    }
    if (typeof rawValue === "number" && rawValue === -1) {
        return null;
    }
    // Some fields are stored on the tag in a different unit than SpoolManager keeps them -
    // drying time is minutes there, hours here (see OCTOSCALE_TAG_DIFF_FIELDS). Convert
    // before anything compares or displays the value, or a spool would diff against its own
    // tag.
    if (divisor && typeof divisor === "number" && divisor !== 0) {
        var numeric = parseFloat(rawValue);
        if (!isNaN(numeric)) {
            return numeric / divisor;
        }
    }
    return rawValue;
}

/**
 * Loosely-typed equality: the tag sends JSON numbers/strings, SpoolItem may hold either
 * depending on the field - normalize both sides before comparing so e.g. 195 vs "195" or
 * 0.2 vs "0.2" don't show up as spurious diffs.
 * NaN counts as "not set": SpoolItem parses numeric fields with parseFloat(), so an empty
 * database value arrives as NaN - and diffed as a value it showed "(not set) -> NaN g".
 */
function octoScaleIsEmptyDiffValue(value) {
    return value == null || value === "" || (typeof value === "number" && isNaN(value));
}

/**
 * True when the tag holds the start of the spool's own text and nothing else - what a
 * format with a short text slot returns for a longer name.
 */
function octoScaleIsShortenedCopy(tagValue, currentValue) {
    if (typeof tagValue !== "string" || typeof currentValue !== "string") {
        return false;
    }
    return (
        tagValue.length > 0 &&
        tagValue.length < currentValue.length &&
        currentValue.indexOf(tagValue) === 0
    );
}

/**
 * Whether a tag value and the spool's value differ for the overwrite comparison.
 *
 * @param {*} tagValue - Value on the tag.
 * @param {*} currentValue - Value of the spool.
 * @param {boolean} caseInsensitive - Compare text without case.
 * @returns {boolean} True when they differ.
 */
function octoScaleValuesDiffer(tagValue, currentValue, caseInsensitive) {
    var tagEmpty = octoScaleIsEmptyDiffValue(tagValue);
    var currentEmpty = octoScaleIsEmptyDiffValue(currentValue);
    if (tagEmpty && currentEmpty) {
        return false;
    }
    if (tagEmpty !== currentEmpty) {
        return true;
    }
    if (typeof tagValue === "number" || typeof currentValue === "number") {
        var tagNum = parseFloat(tagValue);
        var currentNum = parseFloat(currentValue);
        if (!isNaN(tagNum) && !isNaN(currentNum)) {
            return Math.abs(tagNum - currentNum) > 1e-9;
        }
    }
    var tagText = String(tagValue);
    var currentText = String(currentValue);
    if (caseInsensitive) {
        // Only for fields where case carries no meaning (hex colours). Vendor and colour
        // *name* are deliberately left case-sensitive: there a changed capitalization is a
        // real edit the user should see.
        return tagText.toLowerCase() !== currentText.toLowerCase();
    }
    return tagText !== currentText;
}

/**
 * Plain-text rendering for a diff row's value: appends the unit if given and the value
 * is numeric, falls back to "(not set)" for null/empty so the diff never shows a blank cell.
 */
function octoScaleFormatDiffValue(value, unit) {
    if (octoScaleIsEmptyDiffValue(value)) {
        return gettext("(not set)");
    }
    // Drop floating-point noise from computed values (e.g. total - used weight).
    if (typeof value === "number" && isFinite(value)) {
        value = parseFloat(value.toPrecision(12));
    }
    if (unit && (typeof value === "number" || !isNaN(parseFloat(value)))) {
        return value + " " + unit;
    }
    return String(value);
}

/**
 * Takes the tag key a teach-in just saved over into the open form of the same spool. The
 * teach-in saves the spool on the server, so without this the next save from the form ran
 * into the "modified elsewhere" dialog - and choosing the form's values there deleted the
 * key again.
 *
 * Only when the teach-in was the one save since the form was loaded. With another one in
 * between, such as a weight booked by the scale, the form keeps its version and the conflict
 * dialog comes as it should.
 *
 * @param {Object} spoolItem - SpoolItem in the form.
 * @param {Object} result - Answer of the teach-in.
 * @returns {boolean} True if the form now has the key.
 */
function octoScaleAdoptTaughtKey(spoolItem, result) {
    if (result == null || result.taught !== true || result.version == null) {
        return false;
    }
    // a spool without a version counts as 1, see DatabaseManager.saveSpool()
    var formVersion = spoolItem.version() == null ? 1 : Number(spoolItem.version());
    if (formVersion + 1 !== Number(result.version)) {
        return false;
    }
    spoolItem.rfidTagKey(result.rfidTagKey);
    spoolItem.version(result.version);
    return true;
}

/**
 * NFC tag detection, overwrite warnings, vendor tag reading, writing and verifying.
 *
 * @constructor
 * @param {Object} apiClient - SpoolManagerExtendedAPIClient.
 * @param {Object} pluginSettings - The plugin's settings observables.
 */
// eslint-disable-next-line no-unused-vars -- used by the plugin's other JS files
function SpoolManagerOctoScaleTagWriter(apiClient, pluginSettings) {
    var self = this;

    self.apiClient = apiClient;
    // Only used to decide whether the "read tag" affordance is offered at all; the backend
    // enforces the same setting, this just avoids showing a button that would be refused.
    self.pluginSettings = pluginSettings;

    octoScaleAttachFirmwareVerdict(self);

    self.isActive = ko.observable(false);
    self.tagPresent = ko.observable(false);
    self.tagSpoolId = ko.observable(null); // spool id already stored on the tag, if any
    self.tagSpoolDisplayName = ko.observable(null);
    // Backend verdict (see UnverifiableSpoolId.py): the id above was read out of the tag area
    // that carries no magic/NDEF/CRC, and it matches no spool here - so it cannot be confirmed
    // to be ours and cannot be reconciled by the user either. Defaults to false, which is also
    // what older backends that never send the field produce.
    self.spoolIdIsUnverifiable = ko.observable(false);
    // Raw idSource from the firmware (see the endpoint comment in SpoolManagerAPI.py).
    // "" for older firmware that does not report it.
    self.tagIdSource = ko.observable("");
    // Set by the backend (/octoscale/nfc) when the tag on the reader is a TigerTag or
    // OpenPrintTag this plugin wrote itself (SpoolModel.rfidTagKeySource "ownWrite"). Such a
    // tag carries no SpoolManager id, so ownWriteSpoolId/ownWriteSpoolDisplayName name the
    // spool it was written for instead. All three stay at their defaults on older backends.
    self.tagIsOwnWrite = ko.observable(false);
    self.ownWriteSpoolId = ko.observable(null);
    self.ownWriteSpoolDisplayName = ko.observable(null);
    self.tagValues = ko.observable(null); // raw "extended" payload of the tag currently on the reader, if any
    self.errorMessage = ko.observable(null);
    self.isWriting = ko.observable(false);
    self.writeSucceeded = ko.observable(false);
    self.overwriteConfirmed = ko.observable(false);
    // Set once the user confirmed overwriting a tag that looks like a manufacturer tag.
    // Reset on every tag change, exactly like overwriteConfirmed - a confirmation given
    // for one tag must never carry over to the next one placed on the reader.
    self.foreignTagConfirmed = ko.observable(false);

    // Tag type as detected by the firmware: exactly one of "mifareClassic1k", "ntag",
    // "nfcv", "unknown" (verified against the firmware source - NTAG213/215/216 are NOT
    // distinguished in this field, that detail lives in formatLabel/capacityBytes
    // instead). writeFormat/formatLabel are the format the firmware will actually pick
    // (see common/TagFormats.py's formatForTagType for the same mapping, used server-side
    // only as a fallback until the device's own answer arrives).
    self.tagType = ko.observable(null);
    self.tagTypeName = ko.observable(null); // coarse protocol class, e.g. "NFC-A"/"NFC-V"
    self.writeFormat = ko.observable(null);
    // NOT a chip label despite reading like one for NTAG/NFC-V ("NTAG215", ...): for Mifare
    // Classic specifically this is always "Extended" - the only write format that chip
    // supports - regardless of what is actually on the tag (blank, ours, or a foreign
    // vendor tag alike). Use product (below) to show/identify the physical chip.
    self.formatLabel = ko.observable(null);
    // The actual chip identification, e.g. "Mifare Classic 1K" - unlike formatLabel, this
    // does not collapse every Mifare Classic tag to the same string. May be null on older
    // firmware; UI falls back to formatLabel/tagTypeName in that case (see chipLabel below).
    self.product = ko.observable(null);
    self.hasExtendedData = ko.observable(false); // tag already carries an extended payload

    // What the firmware makes of the data already on the tag: "empty", "foreign" or ""
    // (unknown/not reported). "foreign" means it found data in a format it does not
    // recognize - almost certainly another vendor's tag. Only reported for Mifare Classic
    // and NTAG; NFC-V and older firmware answer "", which is why isPossiblyForeignTag
    // below keeps a heuristic of its own rather than trusting this field alone.
    self.tagOccupancy = ko.observable("");

    // Result of the last completed write, once the async write finishes.
    self.writeFormatUsed = ko.observable(null);
    self.writeBytesWritten = ko.observable(null);
    self.writeDroppedFields = ko.observableArray([]);
    // Fields the format cannot hold at all, as opposed to writeDroppedFields (cut for lack
    // of room). Only ever populated for fields the spool actually had a value in, so the
    // list names what was really lost rather than everything the format happens to omit.
    self.writeUnsupportedFields = ko.observableArray([]);
    // Human-readable warning from the firmware (e.g. tag too small for the chosen
    // format), null when the write had no caveats.
    self.writeWarning = ko.observable(null);

    // UID of the tag currently on the reader, as last reported by /octoscale/nfc. Used as a
    // fallback source for the OpenPrintTag auto-teach-in below when /nfcwritestatus itself
    // doesn't carry a uid (older firmware) - see teachRfidTagKeyIfNeeded().
    self.tagUid = ko.observable(null);

    // Outcome of the last auto-teach-in attempt (see teachRfidTagKeyIfNeeded below); null
    // until a teach-in has actually been attempted. Never blocks/delays writeSucceeded -
    // teach-in is a convenience on top of a write that already completed.
    self.teachInResult = ko.observable(null); // {taught, reason, existingKey, newKey, conflictingSpoolId, conflictingSpoolDisplayName} or null
    self.isTeachingIn = ko.observable(false);
    // Called with (databaseId, answer) once a key was saved on a spool. Set by the edit dialog,
    // whose form would otherwise keep the version from before, see octoScaleAdoptTaughtKey().
    self.onKeyTaught = null;

    // The spool the tag should point to. Set by the caller before starting.
    self.targetDatabaseId = ko.observable(null);
    // The SpoolItem being edited, for diffing tagValues() against - set by the caller
    // before starting alongside targetDatabaseId. Only used for the diff display; nothing
    // here writes back to it.
    self.targetSpoolItem = ko.observable(null);

    // Whether this spool's material/vendor/diameter would resolve against TigerTag's
    // curated id tables, checked proactively (before a write is attempted) so a mismatch
    // surfaces here rather than only as an unexplained failure on the OctoScale device's
    // own display - the plugin has no visibility into that error at all otherwise (see
    // the incident this addresses: vendor "Hobby King", not in TigerTag's ~130-brand
    // table, failed the firmware's "all required" check with nothing shown in
    // SpoolManager itself). null until checked; {wouldSucceed, unresolvedFields} after.
    self.tigerTagResolution = ko.observable(null);
    self.isCheckingTigerTagResolution = ko.observable(false);

    // Rendered warning text for an unresolvable spool, built here rather than in a
    // data-bind expression: the field list needs quotes around each value, and a string
    // containing a double quote inside a double-quoted data-bind attribute terminates the
    // attribute early. That produced malformed markup, which made Knockout abort binding
    // for the whole dialog - every conditional block then rendered raw, all at once, with
    // empty values. Keep complex expressions out of the template.
    self.tigerTagResolutionWarning = ko.pureComputed(function () {
        var resolution = self.tigerTagResolution();
        if (resolution == null || resolution.wouldSucceed !== false) {
            return "";
        }
        var fields = resolution.unresolvedFields || [];
        var names = fields.map(function (field) {
            return field.value ? field.label + " (" + field.value + ")" : field.label;
        });
        return _.sprintf(
            fields.length === 1
                ? gettext(
                      "This spool cannot be written as TigerTag: %(fields)s does not match a TigerTag entry. The write will fail on the device."
                  )
                : gettext(
                      "This spool cannot be written as TigerTag: %(fields)s do not match a TigerTag entry. The write will fail on the device."
                  ),
            {fields: names.join(", ")}
        );
    });

    /** Checks whether the spool's material, brand and diameter map onto TigerTag ids. */
    self.checkTigerTagResolution = function () {
        var databaseId = self.targetDatabaseId();
        if (databaseId == null) {
            self.tigerTagResolution(null);
            return;
        }
        self.isCheckingTigerTagResolution(true);
        self.apiClient.getTigerTagResolution(databaseId, function (responseData) {
            self.isCheckingTigerTagResolution(false);
            if (self.isActive() == false) {
                return;
            }
            self.tigerTagResolution(
                responseData && responseData.success === true ? responseData : null
            );
        });
    };

    var pollTimerId = null;

    // A tag that already carries a *different* spool id would be silently re-labelled by a
    // write, so the user has to confirm first.
    // The spool the tag on the reader belongs to: the id written on it, or - for a
    // TigerTag/OpenPrintTag this plugin wrote, which carries none - the spool it was written
    // for. Without the fallback, exempting such tags from the vendor-tag protections (see
    // hasForeignExtendedPayload) would let one spool's tag be overwritten for another with
    // no question asked at all.
    self.tagOwnerSpoolId = ko.pureComputed(function () {
        var existingId = self.tagSpoolId();
        if (existingId != null) {
            return existingId;
        }
        return self.tagIsOwnWrite() === true ? self.ownWriteSpoolId() : null;
    });

    self.needsOverwriteConfirmation = ko.pureComputed(function () {
        var existingId = self.tagOwnerSpoolId();
        if (existingId == null) {
            return false;
        }
        return existingId != self.targetDatabaseId();
    });

    // A manufacturer tag (Bambu, Creality, Anycubic, ...) carries no SpoolManager id and no
    // OctoScale payload, so before this existed it was indistinguishable from a blank tag
    // and canWrite() happily allowed a write that destroys it irreversibly.
    //
    // Two sources, deliberately kept side by side:
    //  - the firmware's own verdict (occupancy "foreign"), which is precise but only
    //    reported for Mifare Classic and NTAG,
    //  - a heuristic for everything else: NFC-V, and any firmware too old to send the
    //    field at all. It also flags genuinely blank tags, which is the right direction to
    //    err in for a safeguard - a needless confirmation costs a click, a missing one
    //    costs the tag.
    // occupancy "empty" is the firmware positively confirming the tag is blank, so it wins
    // over the heuristic and no warning is shown.
    // A tag carrying a verified payload that is not ours: TigerTag or OpenPrintTag, both
    // formats this plugin can write itself. The firmware says so via idSource
    // "extendedNoId" - a format whose magic checked out, but which holds no SpoolManager id.
    //
    // Nothing else available here can express that. hasExtendedData is true for our own
    // Extended tags as well, and occupancy is not computed at all once a tag is recognized
    // as extended (the firmware's "!extendedCacheHasExtended" guard), so it arrives as "".
    // Measured on a real TigerTag: hasExtendedData true, occupancy "", tagSpoolId null.
    //
    // Except when this plugin wrote that payload itself (tagIsOwnWrite): then there is no
    // manufacturer data on the tag to protect, and re-writing it is the ordinary update. The
    // backend applies the same exemption to its own vendor-tag guard in writeOctoScaleTag.
    self.hasForeignExtendedPayload = ko.pureComputed(function () {
        return (
            self.tagPresent() == true &&
            self.tagIdSource() === "extendedNoId" &&
            self.tagIsOwnWrite() !== true
        );
    });

    self.isPossiblyForeignTag = ko.pureComputed(function () {
        if (self.tagPresent() != true) {
            return false;
        }
        // Checked before occupancy: a foreign extended payload reports occupancy "" (see
        // above), so the empty-occupancy branch below would otherwise wave it through. This
        // is how a TigerTag used to reach a write with no confirmation at all - verified
        // against a physical tag, not inferred.
        if (self.hasForeignExtendedPayload()) {
            return true;
        }
        var occupancy = self.tagOccupancy();
        if (occupancy === "foreign") {
            return true;
        }
        if (occupancy === "empty") {
            return false;
        }
        return (
            self.hasExtendedData() !== true &&
            self.tagSpoolId() == null &&
            self.tagType() != null &&
            self.tagType() != "unknown"
        );
    });

    // True when the firmware itself flagged the tag - lets the UI say "is a vendor tag"
    // instead of the hedged "may be one" the heuristic can only justify.
    self.isConfirmedForeignTag = ko.pureComputed(function () {
        return self.tagPresent() == true && self.tagOccupancy() === "foreign";
    });

    // The subset of "foreign" tags that are almost certainly NOT a manufacturer's.
    //
    // occupancy "foreign" is a weaker statement than it reads: the firmware only means "the CC
    // says NDEF but the data area holds something that is not an empty NDEF message", i.e.
    // "carries data". A tag written by OctoScale's own legacy /nfcwriteid path - bare
    // space-padded ASCII digits, no magic - lands in that branch just as a Bambu tag does.
    //
    // When the backend additionally tells us the id is unverifiable, we have a tag holding a
    // plain number and nothing else. Calling that "a manufacturer tag (Bambu, Creality, ...)"
    // is simply false, and the vendor-tag protections built on that claim then trap the user:
    // the id triggers an overwrite confirmation while the foreign verdict demands a vendor
    // confirmation that the (default-off) vendor-write setting refuses to accept - with no way
    // out of the dialog. This computed exists to keep those protections for real vendor tags
    // while letting this case through a single honest confirmation.
    self.hasUnverifiableLegacyId = ko.pureComputed(function () {
        return (
            self.tagPresent() == true &&
            self.spoolIdIsUnverifiable() === true &&
            self.hasExtendedData() !== true
        );
    });

    // What the "Tag detected: ..." UI actually wants: the physical chip, not the write
    // format. product is the accurate source; for Mifare Classic, formatLabel would always
    // read "Extended" here regardless of the chip's actual contents (see the notes on
    // formatLabel above), which is exactly the confusion this computed exists to avoid.
    // formatLabel remains a reasonable fallback for NTAG/NFC-V on firmware too old to send
    // product, since there it does describe the chip (e.g. "NTAG215").
    //
    // A vendor tag (Bambu, Snapmaker, ...) sits on the exact same chips SpoolManager itself
    // writes to - "Mifare Classic 1K" alone tells the user nothing about whose data is
    // actually on it, which is a more useful thing to know than the chip when it's a vendor
    // tag. isConfirmedForeignTag (the firmware's own verdict) is preferred over the
    // isPossiblyForeignTag heuristic here: this is a label, not a write-blocking safeguard,
    // so it should only claim "Vendor tag" when actually sure - a hedged guess belongs in
    // foreignTagWarningText, not stated as fact in the tag-detected line.
    self.chipLabel = ko.pureComputed(function () {
        var chip = self.product() || self.formatLabel() || self.tagTypeName() || null;
        if (self.isConfirmedForeignTag() !== true) {
            return chip;
        }
        return chip ? chip + " · " + gettext("Vendor tag") : gettext("Vendor tag");
    });

    // The firmware names the fields as they appear in the write payload
    // ("dryingTemperature"); the diff table already holds the labels a user knows, so reuse
    // those rather than showing raw keys.
    self.writeUnsupportedFieldLabels = ko.pureComputed(function () {
        var labelsByKey = {};
        // Companion fields carrying only the time of day for one of the date fields
        // (firstUseMinuteOfDay, ...). They are not fields a user ever sees or sets, and
        // the date they belong to is already listed in its own right - naming them
        // separately would just repeat "First use" in raw-key form, which is exactly how
        // they used to show up here.
        var timeOfDayKeys = {};
        OCTOSCALE_TAG_DIFF_FIELDS.forEach(function (field) {
            labelsByKey[field.key] = field.label;
        });
        OCTOSCALE_TAG_DIFF_DATE_FIELDS.forEach(function (field) {
            labelsByKey[field.key] = field.label;
            if (field.minuteOfDayKey) {
                timeOfDayKeys[field.minuteOfDayKey] = true;
            }
        });
        return self
            .writeUnsupportedFields()
            .filter(function (key) {
                return timeOfDayKeys[key] !== true;
            })
            .map(function (key) {
                return labelsByKey[key] || key;
            });
    });

    self.foreignTagWarningText = ko.pureComputed(function () {
        if (self.isPossiblyForeignTag() != true) {
            return "";
        }
        if (self.hasUnverifiableLegacyId()) {
            // overwriteWarningText already describes this tag accurately. Repeating the
            // manufacturer-tag claim next to it would contradict that text and misstate what is
            // on the tag.
            return "";
        }
        if (self.hasForeignExtendedPayload()) {
            // Name the actual formats. The generic text below guesses at "Bambu, Creality",
            // which is wrong here - the firmware verified this payload's magic and told us
            // exactly what it is.
            return gettext(
                "This tag holds a TigerTag or OpenPrintTag payload - filament data written" +
                    " for other tools to read, with no SpoolManager spool id on it. Writing" +
                    " would replace that data irreversibly."
            );
        }
        if (self.isConfirmedForeignTag()) {
            return gettext(
                "This tag holds data in a format OctoScale does not recognize - most likely a manufacturer tag (Bambu, Creality, ...). Writing would destroy it irreversibly."
            );
        }
        return gettext(
            "This tag may be a manufacturer tag (Bambu, Creality, ...) rather than a blank one. Writing would destroy it irreversibly."
        );
    });

    // True once a tag on the reader is confirmed to already belong to the spool being
    // edited - the update case, as opposed to a blank tag or one belonging to another spool.
    self.isOwnSpoolTag = ko.pureComputed(function () {
        var existingId = self.tagSpoolId();
        return (
            existingId != null &&
            existingId == self.targetDatabaseId() &&
            self.hasExtendedData() === true
        );
    });

    // Full before/after diff between the tag's extended payload and the spool currently
    // being edited, field-for-field against what a write would actually put on the tag
    // (see _buildFullSpoolPayload() in TagFormats.py / OCTOSCALE_TAG_DIFF_FIELDS above).
    // Only meaningful (and only shown) for isOwnSpoolTag() - an unrelated/foreign tag's
    // values aren't "changes", they're just a different tag.
    self.tagValueDiff = ko.pureComputed(function () {
        var tagValues = self.tagValues();
        var spoolItem = self.targetSpoolItem();
        if (!tagValues || !spoolItem) {
            return [];
        }

        var diffs = [];

        OCTOSCALE_TAG_DIFF_FIELDS.forEach(function (field) {
            // Most fields read straight off the raw /nfcprobe payload by key; a field can
            // override this (see the "color" entry above) when the raw key alone does not
            // carry the value a write actually produced.
            var rawTagValue = field.readTagValue
                ? field.readTagValue(tagValues)
                : tagValues[field.key];
            if (rawTagValue === undefined) {
                return;
            }
            var tagValue = octoScaleNormalizeTagValue(rawTagValue, field.tagValueDivisor);
            // The spool side can be overridden the same way (see "remainingWeight").
            var currentValue = field.readSpoolValue
                ? field.readSpoolValue(spoolItem)
                : typeof spoolItem[field.key] === "function"
                  ? spoolItem[field.key]()
                  : null;
            if (field.zeroIsUnset) {
                tagValue = parseFloat(tagValue) === 0 ? null : tagValue;
                currentValue = parseFloat(currentValue) === 0 ? null : currentValue;
            }
            if (!octoScaleValuesDiffer(tagValue, currentValue, field.caseInsensitive)) {
                return;
            }
            diffs.push({
                label: field.label,
                oldValueText: octoScaleFormatDiffValue(tagValue, field.unit),
                newValueText: octoScaleFormatDiffValue(currentValue, field.unit)
            });
        });

        OCTOSCALE_TAG_DIFF_DATE_FIELDS.forEach(function (field) {
            var hasDayField = Object.prototype.hasOwnProperty.call(tagValues, field.key);
            if (!hasDayField) {
                // The minute-of-day field is meaningless without its day field.
                return;
            }
            var tagValueText = octoScaleTagDateText(tagValues, field);
            var currentValueText =
                typeof spoolItem[field.key] === "function"
                    ? spoolItem[field.key]()
                    : null;
            if (!octoScaleValuesDiffer(tagValueText, currentValueText)) {
                return;
            }
            diffs.push({
                label: field.label,
                oldValueText: tagValueText || gettext("(not set)"),
                newValueText: currentValueText || gettext("(not set)")
            });
        });

        return diffs;
    });

    self.overwriteWarningText = ko.pureComputed(function () {
        var existingId = self.tagOwnerSpoolId();
        if (existingId == null) {
            return "";
        }
        var displayName =
            self.tagSpoolId() != null
                ? self.tagSpoolDisplayName()
                : self.ownWriteSpoolDisplayName();
        if (displayName) {
            return _.sprintf(
                gettext("This tag already belongs to '%(spool)s' (id %(id)s)."),
                {
                    spool: displayName,
                    id: existingId
                }
            );
        }
        if (self.tagSpoolId() == null) {
            // only reachable through ownWriteSpoolId: the spool exists, it just has no name
            return _.sprintf(gettext("This tag already belongs to spool id %(id)s."), {
                id: existingId
            });
        }
        if (self.spoolIdIsUnverifiable()) {
            // Deliberately not phrased as a fact about the tag's owner. The number was read out
            // of the tag area that carries no format marker, so it is not established that
            // OctoScale ever wrote it - and it points at no spool here either. Stating "this tag
            // carries spool id N" would present a guess as a finding.
            return _.sprintf(
                gettext(
                    "This tag holds the number %(id)s in an area that carries no format marker, so it cannot be confirmed as a" +
                        " SpoolManager tag id - and no spool with that id exists in this database." +
                        " Overwriting is safe unless you recognise the tag as belonging to something" +
                        " else."
                ),
                {id: existingId}
            );
        }
        return _.sprintf(
            gettext(
                "This tag already carries spool id %(id)s, which is not in this database."
            ),
            {id: existingId}
        );
    });

    // Reflects the settings toggle, mirroring tagReadingEnabled below. Read live rather than
    // captured once, same reasoning: the setting can change while a dialog is open, and the
    // backend enforces it independently anyway (see writeOctoScaleTag).
    self.vendorTagWriteEnabled = ko.pureComputed(function () {
        var settings = self.pluginSettings;
        if (settings == null || settings.octoScaleVendorTagWriteEnabled == null) {
            return false;
        }
        var value = settings.octoScaleVendorTagWriteEnabled;
        return (typeof value === "function" ? value() : value) === true;
    });

    // True when the proactive TigerTag id check (see checkTigerTagResolution) has already
    // established that the firmware would refuse this write. Unlike the overwrite/foreign
    // confirmations below, this is not something a click can resolve - no amount of
    // confirming makes an unlisted vendor resolvable - so it blocks the button outright
    // rather than only the write itself, and the warning next to it explains why.
    self.isBlockedByTigerTagResolution = ko.pureComputed(function () {
        var resolution = self.tigerTagResolution();
        return resolution != null && resolution.wouldSucceed === false;
    });

    // Why canWrite() is false, in the user's terms. Only consulted when a write was actually
    // attempted - the button being disabled is self-explanatory, a click that does nothing is
    // not. Mirrors canWrite()'s order so the reason names the guard that actually stopped it.
    self.blockedWriteReason = ko.pureComputed(function () {
        // First, because it is the one blocker no action in this dialog can resolve.
        if (self.firmwareTooOld()) {
            return self.firmwareTooOldReason();
        }
        if (self.targetDatabaseId() == null) {
            return gettext(
                "Save the spool first - it needs a database id before a tag can be written."
            );
        }
        if (self.tagPresent() != true) {
            return gettext("No tag on the reader.");
        }
        if (self.isBlockedByTigerTagResolution()) {
            return gettext(
                "This spool's vendor or material cannot be resolved to TigerTag ids, so the" +
                    " firmware would refuse the write."
            );
        }
        if (
            self.isPossiblyForeignTag() &&
            self.vendorTagWriteEnabled() != true &&
            self.hasUnverifiableLegacyId() != true
        ) {
            return gettext(
                "Writing over a suspected manufacturer tag is disabled in the SpoolManager" +
                    " settings."
            );
        }
        return null;
    });

    self.canWrite = ko.pureComputed(function () {
        if (self.firmwareTooOld()) {
            return false;
        }
        if (self.isWriting() || self.targetDatabaseId() == null) {
            return false;
        }
        if (self.tagPresent() != true) {
            return false;
        }
        if (self.isBlockedByTigerTagResolution()) {
            return false;
        }
        if (self.needsOverwriteConfirmation() && self.overwriteConfirmed() != true) {
            return false;
        }
        // Mostly independent of the id-based confirmation above: a manufacturer tag usually
        // carries no id at all, so needsOverwriteConfirmation() often never fires for it. The
        // exception is the legacy case handled below, where both fire at once.
        if (self.isPossiblyForeignTag()) {
            // A tag whose only content is an unverifiable number is not a vendor tag, so the
            // vendor-write setting must not gate it - that setting exists to protect
            // manufacturer data, and there is none here. Blocking on it left the user with two
            // confirmations they could satisfy and a third they could not, i.e. no way to write
            // the tag at all. The confirmation itself still applies: something is on the tag,
            // and overwriting it is still the user's call.
            if (
                self.vendorTagWriteEnabled() != true &&
                self.hasUnverifiableLegacyId() != true
            ) {
                return false;
            }
            if (self.foreignTagConfirmed() != true) {
                return false;
            }
        }
        return true;
    });

    // Same hard blockers as canWrite(), but without the two confirmation flags - those are
    // exactly what a "Write tag" click still has to resolve (see writeTagWithConfirmation()
    // in SpoolManager-EditSpoolDialog.js), so the button must stay enabled while they're
    // still unconfirmed rather than being disabled until a confirmation nothing yet asked
    // for.
    self.canAttemptWrite = ko.pureComputed(function () {
        return (
            self.firmwareTooOld() != true &&
            self.isWriting() != true &&
            self.targetDatabaseId() != null &&
            self.tagPresent() === true &&
            self.isBlockedByTigerTagResolution() != true
        );
    });

    var consecutiveFailures = 0;

    /** Reads whether the reader is ready and which tag lies on it. */
    var readNfcStatus = function () {
        self.apiClient.getOctoScaleNfcStatus(function (responseData) {
            if (self.isActive() == false) {
                return;
            }
            if (responseData && responseData.success === true) {
                consecutiveFailures = 0;
                var previousSpoolId = self.tagOwnerSpoolId();
                var previousUid = self.tagUid();
                self.tagPresent(responseData.present === true);
                self.tagUid(responseData.present === true ? responseData.uid : null);
                self.tagSpoolId(
                    responseData.present === true ? responseData.spoolId : null
                );
                self.tagSpoolDisplayName(
                    responseData.present === true ? responseData.spoolDisplayName : null
                );
                self.spoolIdIsUnverifiable(
                    responseData.present === true &&
                        responseData.spoolIdIsUnverifiable === true
                );
                self.tagIdSource(
                    responseData.present === true ? responseData.idSource || "" : ""
                );
                var isOwnWrite =
                    responseData.present === true && responseData.ownWrite === true;
                self.tagIsOwnWrite(isOwnWrite);
                self.ownWriteSpoolId(isOwnWrite ? responseData.ownWriteSpoolId : null);
                self.ownWriteSpoolDisplayName(
                    isOwnWrite ? responseData.ownWriteSpoolDisplayName || null : null
                );
                self.tagType(responseData.present === true ? responseData.tagType : null);
                self.tagTypeName(
                    responseData.present === true ? responseData.tagTypeName : null
                );
                self.writeFormat(
                    responseData.present === true ? responseData.writeFormat : null
                );
                self.formatLabel(
                    responseData.present === true ? responseData.formatLabel : null
                );
                self.product(responseData.present === true ? responseData.product : null);
                self.hasExtendedData(
                    responseData.present === true && responseData.hasExtendedData === true
                );
                self.tagValues(
                    responseData.present === true ? responseData.extended || null : null
                );
                self.tagOccupancy(
                    responseData.present === true ? responseData.occupancy || "" : ""
                );
                // a different tag on the reader invalidates a confirmation given for the previous one
                if (previousSpoolId != self.tagOwnerSpoolId()) {
                    self.overwriteConfirmed(false);
                }
                // The foreign-tag confirmation has to key off the UID instead: a
                // manufacturer tag carries no spool id, so tagSpoolId() stays null across a
                // tag swap and the check above would never notice it changed.
                if (previousUid != self.tagUid()) {
                    self.foreignTagConfirmed(false);
                    // ...and a read result belongs to the tag it was read from. Showing it
                    // next to a different tag would invite applying the wrong values.
                    self.readTagResult(null);
                    self.readTagError(null);
                }
                self.errorMessage(null);
                return;
            }

            consecutiveFailures++;
            if (consecutiveFailures < OCTOSCALE_TOLERATED_CONSECUTIVE_FAILURES) {
                // hold the current tag state through a hiccup rather than claiming the tag vanished
                return;
            }
            self.tagPresent(false);
            self.errorMessage(
                responseData && responseData.error
                    ? responseData.error
                    : gettext("Could not read the NFC status.")
            );
        });
    };

    /**
     * Starts watching the reader for a spool.
     *
     * @param {number} databaseId - Spool to write.
     * @param {Object} spoolItem - SpoolItem of that spool.
     */
    self.start = function (databaseId, spoolItem) {
        // Fully reset first, reusing stop()'s reset list rather than keeping a second,
        // separately-maintained one here - the two had drifted apart (stop() cleared
        // tagValues/tagSpoolId/hasExtendedData/writeFormat/... that start() didn't touch
        // at all), so reopening the NFC panel after a previous write/read on this or
        // another spool kept showing the old result - "Tag written and verified", a
        // populated-looking but stale diff table, a leftover teach-in outcome - all at
        // once next to the fresh "place a tag" prompt. Calling stop() here means any
        // observable added to its reset list in the future is automatically covered here
        // too, instead of requiring the same fix twice.
        self.stop();

        self.targetDatabaseId(databaseId);
        self.targetSpoolItem(spoolItem || null);
        // Only worth checking when TigerTag is actually the format that would be used -
        // no point warning about a format the user isn't writing (see checkTigerTagResolution
        // above for why this check exists at all).
        if (
            self.pluginSettings &&
            self.pluginSettings.octoScaleNtagFormat &&
            self.pluginSettings.octoScaleNtagFormat() === "tigerTag"
        ) {
            self.checkTigerTagResolution();
        }
        self.isActive(true);
        consecutiveFailures = 0;
        self.refreshFirmwareVerdict();
        readNfcStatus();
        pollTimerId = setInterval(readNfcStatus, OCTOSCALE_NFC_POLL_INTERVAL_MS);
    };

    var writeStatusTimerId = null;
    var writeStatusElapsedMs = 0;

    /** Stops polling the result of a write. */
    var stopWriteStatusPolling = function () {
        if (writeStatusTimerId != null) {
            clearInterval(writeStatusTimerId);
            writeStatusTimerId = null;
        }
        writeStatusElapsedMs = 0;
    };

    /** Stops watching the reader and any write polling. */
    self.stop = function () {
        if (pollTimerId != null) {
            clearInterval(pollTimerId);
            pollTimerId = null;
        }
        stopWriteStatusPolling();
        self.isActive(false);
        self.isWriting(false);
        self.tagPresent(false);
        self.tagUid(null);
        self.tagSpoolId(null);
        self.tagSpoolDisplayName(null);
        self.tagType(null);
        self.tagTypeName(null);
        self.writeFormat(null);
        self.formatLabel(null);
        self.product(null);
        self.hasExtendedData(false);
        self.spoolIdIsUnverifiable(false);
        self.tagIdSource("");
        self.tagIsOwnWrite(false);
        self.ownWriteSpoolId(null);
        self.ownWriteSpoolDisplayName(null);
        self.tagValues(null);
        self.targetSpoolItem(null);
        self.overwriteConfirmed(false);
        self.foreignTagConfirmed(false);
        self.tagOccupancy("");
        self.errorMessage(null);
        self.teachInResult(null);
        self.isTeachingIn(false);
        self.isReadingTag(false);
        self.readTagResult(null);
        self.readTagError(null);
        // The result of the last completed write - without these, reopening the panel
        // (start() calls this reset first, see there) kept showing "Tag written and
        // verified" plus its unsupported-fields/dropped-fields/warning sub-lines from a
        // previous write, alongside the fresh "place a tag" prompt.
        self.writeSucceeded(false);
        self.writeFormatUsed(null);
        self.writeBytesWritten(null);
        self.writeDroppedFields([]);
        self.writeUnsupportedFields([]);
        self.writeWarning(null);
        self.tigerTagResolution(null);
    };

    /** Confirms overwriting a tag that holds another spool. */
    self.confirmOverwrite = function () {
        self.overwriteConfirmed(true);
    };

    /** Confirms overwriting a manufacturer tag; refused while vendor tag writing is off. */
    self.confirmForeignTagOverwrite = function () {
        // Defence in depth alongside the vendorTagWriteEnabled check in canWrite() above:
        // even if some caller reaches this directly, the flag it would set must never
        // become true while the setting says vendor tags are never to be written. The
        // unverifiable-legacy-id case is exempt for the same reason it is in canWrite(): that
        // setting guards manufacturer data, and such a tag holds none - keeping it here would
        // make the confirmation a no-op and reinstate the dead end.
        if (
            self.vendorTagWriteEnabled() != true &&
            self.hasUnverifiableLegacyId() != true
        ) {
            return;
        }
        self.foreignTagConfirmed(true);
    };

    // --- reading a vendor tag -------------------------------------------------------
    // Reflects the settings toggle. Read live rather than captured once: the setting can be
    // switched while a dialog is open, and the backend enforces it independently anyway.
    self.tagReadingEnabled = ko.pureComputed(function () {
        var settings = self.pluginSettings;
        if (settings == null || settings.octoScaleTagReadingEnabled == null) {
            return false;
        }
        var value = settings.octoScaleTagReadingEnabled;
        return (typeof value === "function" ? value() : value) === true;
    });
    self.isReadingTag = ko.observable(false);
    self.readTagResult = ko.observable(null); // the whole /octoscale/readTag answer
    self.readTagError = ko.observable(null);

    self.canReadTag = ko.pureComputed(function () {
        return (
            self.firmwareTooOld() !== true &&
            self.tagReadingEnabled() === true &&
            self.tagPresent() === true &&
            self.isReadingTag() !== true &&
            self.isWriting() !== true
        );
    });

    // Offered for any tag on the reader, not just a suspected vendor one.
    //
    // This was originally gated on isPossiblyForeignTag(), on the reasoning that reading is
    // the constructive alternative to overwriting a manufacturer tag. That turned out too
    // narrow: it also hides the button for a tag SpoolManager wrote itself, so "show me
    // what is actually on this tag" was impossible - including for verifying a write.
    // Reading never modifies anything, so there is no reason to withhold it.
    self.shouldOfferTagRead = ko.pureComputed(function () {
        return self.tagReadingEnabled() === true && self.tagPresent() === true;
    });

    self.readTagValues = ko.pureComputed(function () {
        var result = self.readTagResult();
        if (result == null || result.parsed !== true || result.fields == null) {
            return [];
        }
        // Reuses the write path's field table and formatting: the keys the backend emits
        // are deliberately the same ones a write would put on the tag.
        //
        // No tagValueDivisor here, unlike tagValueDiff above: these values come from
        // /octoscale/readTag, which already converted them into SpoolManager's own units.
        // Dividing again would turn 8 hours into 8 minutes.
        var rows = [];
        OCTOSCALE_TAG_DIFF_FIELDS.forEach(function (field) {
            if (!Object.prototype.hasOwnProperty.call(result.fields, field.key)) {
                return;
            }
            rows.push({
                label: field.label,
                valueText: octoScaleFormatDiffValue(
                    octoScaleNormalizeTagValue(result.fields[field.key]),
                    field.unit
                )
            });
        });
        return rows;
    });

    /** Reads the vendor tag on the reader and shows the spool fields it describes. */
    self.readTag = function () {
        if (self.canReadTag() == false) {
            return;
        }
        self.isReadingTag(true);
        self.readTagResult(null);
        self.readTagError(null);

        self.apiClient.readOctoScaleTag(function (responseData) {
            if (self.isActive() == false) {
                return;
            }
            self.isReadingTag(false);
            if (!responseData || responseData.success !== true) {
                self.readTagError(
                    responseData && responseData.error
                        ? responseData.error
                        : gettext("Could not read the tag.")
                );
                return;
            }
            self.readTagResult(responseData);
            if (responseData.parsed !== true) {
                self.readTagError(
                    responseData.error || gettext("This tag's format was not recognized.")
                );
            }
        });
    };

    // Per-field tag-vs-database comparison for the "which values do you want to import"
    // checkbox dialog on an existing spool (see showReadTagImportDialog in
    // SpoolManager-EditSpoolDialog.js). Unlike tagValueDiff above (which diffs a tag
    // against the spool a *write* would target), this diffs an imported *read* against
    // targetSpoolItem - same underlying data, opposite direction of travel, hence separate
    // fields (tagValueText/dbValueText, not old/new - a checked-in tag isn't "old").
    //
    // Only fields the tag's read result actually carries appear as rows: several
    // OCTOSCALE_TAG_DIFF_FIELDS entries (spoolWeight, usedWeight, remainingWeight, code,
    // ...) are pure SpoolManager bookkeeping no vendor tag stores, so genericFilamentToSpoolFields()
    // (the backend function behind /octoscale/readTag) never emits them - nothing to import,
    // so no row.
    self.readTagCompareRows = ko.pureComputed(function () {
        var result = self.readTagResult();
        var spoolItem = self.targetSpoolItem();
        if (result == null || result.parsed !== true || result.fields == null) {
            return [];
        }
        var fields = result.fields;

        var rows = [];
        OCTOSCALE_TAG_DIFF_FIELDS.forEach(function (field) {
            if (!Object.prototype.hasOwnProperty.call(fields, field.key)) {
                return;
            }
            // No tagValueDivisor here, mirroring readTagValues above: /octoscale/readTag
            // already converts into SpoolManager's own units (e.g. drying time in hours),
            // unlike the live NFC poll behind tagValueDiff which sends the tag's raw units.
            var tagValue = octoScaleNormalizeTagValue(fields[field.key]);
            // Same spool-side override as tagValueDiff: an unused spool has no stored
            // remainingWeight, and a TigerTag's remaining amount would otherwise be
            // compared against "(not set)" instead of the full spool.
            var currentValue =
                spoolItem == null
                    ? null
                    : field.readSpoolValue
                      ? field.readSpoolValue(spoolItem)
                      : typeof spoolItem[field.key] === "function"
                        ? spoolItem[field.key]()
                        : null;
            var differs = octoScaleValuesDiffer(
                tagValue,
                currentValue,
                field.caseInsensitive
            );
            // A cut copy of the spool's own name is not a different name. Rows that differ
            // are pre-selected for import, and taking this one would shorten the name.
            if (
                differs &&
                field.shortenedOnTag &&
                octoScaleIsShortenedCopy(tagValue, currentValue)
            ) {
                differs = false;
            }
            rows.push({
                key: field.key,
                label: field.label,
                tagValueText: octoScaleFormatDiffValue(tagValue, field.unit),
                dbValueText: octoScaleFormatDiffValue(currentValue, field.unit),
                differs: differs
            });
        });

        // density is not a tag field (see applySelectedTagFieldsToSpoolItem's comment) -
        // it is looked up from the material name, so it only makes sense as a row (and only
        // as an actionable one) when the tag actually carries a material.
        if (fields["material"] != null) {
            var suggestedDensity =
                SPOOLMANAGER_CONSTANTS.MATERIALS_DENSITY_MAPPING[
                    SPOOLMANAGER_UTILS.normalizeMaterialKey(fields["material"])
                ];
            if (suggestedDensity) {
                var currentDensity =
                    spoolItem != null && typeof spoolItem.density === "function"
                        ? spoolItem.density()
                        : null;
                rows.push({
                    key: "density",
                    label: gettext("Density (from material)"),
                    tagValueText: octoScaleFormatDiffValue(suggestedDensity, "g/cm³"),
                    dbValueText: octoScaleFormatDiffValue(currentDensity, "g/cm³"),
                    differs: octoScaleValuesDiffer(
                        suggestedDensity,
                        currentDensity,
                        false
                    )
                });
            }
        }

        return rows;
    });

    /** Clears the result of the last tag read. */
    self.clearReadTagResult = function () {
        self.readTagResult(null);
        self.readTagError(null);
    };

    /**
     * A written tag's format is only ever teach-in relevant if it's an OpenPrintTag format -
     * extended/OpenSpool already carry the database id on the tag, so auto-writing rfidTagKey
     * for them would be surprising. Matched loosely (substring, case-insensitive) against
     * both the setting value ("openPrintTag") and the TagFormats id ("nfcvOpenPrintTag"),
     * since the exact string the firmware echoes back in /nfcwritestatus's "format" field
     * isn't guaranteed to match either spelling precisely.
     */
    var isOpenPrintTagFormat = function (formatString) {
        if (!formatString) {
            return false;
        }
        return formatString.toLowerCase().indexOf("openprinttag") !== -1;
    };

    /**
     * TigerTag is in the same boat as OpenPrintTag: the spec has no database id field (see
     * TagFormats.py's TigerTag section), so without this a spool written with TigerTag was
     * readable and correctly parsed, but never findable by scanning the tag again - the
     * OctoScale reader would report "not assigned to a spool" even though the write
     * succeeded, because nothing ever taught it the UID -> databaseId mapping. Matched the
     * same loose way as isOpenPrintTagFormat, against the TagFormats id ("ntagTigerTag").
     */
    var isTigerTagFormat = function (formatString) {
        if (!formatString) {
            return false;
        }
        return formatString.toLowerCase().indexOf("tigertag") !== -1;
    };

    /**
     * Asks the server to save the tag's key on the spool and shows what came of it.
     *
     * @param {string} uid - UID of the tag.
     * @param {boolean} force - Whether to replace a key that is in the way.
     */
    var requestTeachIn = function (uid, force) {
        var databaseId = self.targetDatabaseId();
        self.isTeachingIn(true);
        self.apiClient.teachOctoScaleRfidTagKey(
            databaseId,
            uid,
            force,
            function (responseData) {
                self.isTeachingIn(false);
                // Before the check below: the spool was saved, whether or not the panel that
                // shows the result is still open.
                if (
                    responseData &&
                    responseData.taught === true &&
                    typeof self.onKeyTaught === "function"
                ) {
                    self.onKeyTaught(databaseId, responseData);
                }
                if (self.isActive() == false) {
                    return;
                }
                if (responseData && responseData.success === true) {
                    self.teachInResult(responseData);
                } else {
                    self.teachInResult({
                        taught: false,
                        reason: "error",
                        error:
                            (responseData && responseData.error) ||
                            gettext("Could not teach in the tag UID.")
                    });
                }
            }
        );
    };

    /**
     * After a successful OpenPrintTag/TigerTag write, teaches the spool's rfidTagKey from
     * the tag's UID automatically (see POST /octoscale/teachRfidTagKey) - neither format's
     * tags carry a database id, so without this the user would have to copy the UID in by
     * hand. Prefers the UID of the tag actually written (statusData.uid, newer firmware);
     * falls back to the UID last seen on the reader via /octoscale/nfc otherwise. Never
     * blocks or delays writeSucceeded - this runs after the write is already reported done.
     */
    self.teachRfidTagKeyIfNeeded = function (statusData) {
        self.teachInResult(null);
        if (
            !isOpenPrintTagFormat(statusData.format) &&
            !isTigerTagFormat(statusData.format)
        ) {
            return;
        }
        var uid = statusData.uid || self.tagUid();
        if (!uid) {
            return;
        }

        requestTeachIn(uid, false);
    };

    /**
     * Re-attempts a teach-in that was blocked by an existing/conflicting rfidTagKey, this
     * time overriding it. Only meaningful after teachInResult() reports "existingKeyDiffers"
     * or "collision" - the UI offers this as an explicit "Assign anyway" action.
     */
    self.forceTeachRfidTagKey = function () {
        var uid = self.tagUid();
        if (!uid || self.targetDatabaseId() == null) {
            return;
        }
        requestTeachIn(uid, true);
    };

    /**
     * Writes are async on the firmware: writeOctoScaleTag only starts the write (device
     * answers 202), the actual result is polled via getOctoScaleWriteStatus until "done".
     * Everything describing the outcome of one write attempt. Cleared both before a new
     * attempt and whenever an attempt fails: a failed write used to leave the *previous*
     * write's "verified", unsupported-fields and teach-in lines on screen underneath the
     * new error message, which read as if both had happened.
     */
    var clearWriteOutcome = function () {
        self.writeSucceeded(false);
        self.writeFormatUsed(null);
        self.writeBytesWritten(null);
        self.writeDroppedFields([]);
        self.writeUnsupportedFields([]);
        self.writeWarning(null);
        self.teachInResult(null);
    };

    /** Writes the spool onto the tag on the reader and polls until it is written and verified. */
    self.writeTag = function () {
        if (self.canWrite() == false) {
            // This used to return silently, which is how a blocked write looked exactly like a
            // dead button: the user clicked "Overwrite anyway", nothing happened, and nothing
            // said why. Reaching here means a guard is still unsatisfied - name the likeliest
            // one rather than leaving the click unanswered.
            if (self.isWriting() != true) {
                self.errorMessage(
                    self.blockedWriteReason() ||
                        gettext(
                            "Cannot write this tag right now - a confirmation is still pending."
                        )
                );
            }
            return;
        }
        self.isWriting(true);
        self.errorMessage(null);
        clearWriteOutcome();

        self.apiClient.writeOctoScaleTag(
            self.targetDatabaseId(),
            function (responseData) {
                if (self.isActive() == false) {
                    return;
                }
                if (!responseData || responseData.success !== true) {
                    self.isWriting(false);
                    clearWriteOutcome();
                    self.errorMessage(
                        responseData && responseData.error
                            ? responseData.error
                            : gettext("Could not write the tag.")
                    );
                    // The firmware refused rather than failed. "foreign tag" is its own
                    // safeguard against destroying a vendor tag - surfacing the confirm button
                    // turns a dead end into a decision the user can make. "write in progress"
                    // is transient and just needs another attempt.
                    if (responseData && responseData.overridable === true) {
                        self.foreignTagConfirmed(false);
                    }
                    return;
                }

                // Accepted (202) - now poll /nfcwritestatus until the firmware reports done.
                writeStatusElapsedMs = 0;
                writeStatusTimerId = setInterval(function () {
                    if (self.isActive() == false) {
                        stopWriteStatusPolling();
                        return;
                    }
                    writeStatusElapsedMs += OCTOSCALE_WRITE_STATUS_POLL_INTERVAL_MS;
                    if (writeStatusElapsedMs >= OCTOSCALE_WRITE_STATUS_TIMEOUT_MS) {
                        stopWriteStatusPolling();
                        self.isWriting(false);
                        clearWriteOutcome();
                        self.errorMessage(
                            gettext("OctoScale did not report a write result in time.")
                        );
                        return;
                    }

                    self.apiClient.getOctoScaleWriteStatus(function (statusData) {
                        if (self.isActive() == false) {
                            stopWriteStatusPolling();
                            return;
                        }
                        if (!statusData || statusData.success !== true) {
                            // transient read failure while polling - keep trying until the timeout
                            return;
                        }
                        if (statusData.done !== true) {
                            return;
                        }

                        stopWriteStatusPolling();
                        self.isWriting(false);
                        if (statusData.ok === true) {
                            self.writeSucceeded(true);
                            self.errorMessage(null);
                            self.writeFormatUsed(statusData.format || null);
                            self.writeBytesWritten(
                                statusData.bytesWritten != null
                                    ? statusData.bytesWritten
                                    : null
                            );
                            self.writeDroppedFields(statusData.droppedFields || []);
                            self.writeUnsupportedFields(
                                statusData.unsupportedFields || []
                            );
                            self.writeWarning(statusData.warning || null);
                            self.teachRfidTagKeyIfNeeded(statusData);
                        } else {
                            clearWriteOutcome();
                            var message =
                                statusData.error || gettext("Could not write the tag.");
                            // failureReason is only present when the firmware made a
                            // capacity decision (currently OpenPrintTag only) - point the
                            // user at the two ways out instead of leaving them with just
                            // the raw byte counts from the firmware's error string.
                            if (statusData.failureReason === "tagTooSmall") {
                                message +=
                                    " " +
                                    gettext(
                                        "Choose a different tag format (Extended uses less" +
                                            " space) or a larger NFC-V tag."
                                    );
                            }
                            self.errorMessage(message);
                        }
                    });
                }, OCTOSCALE_WRITE_STATUS_POLL_INTERVAL_MS);
            },
            self.foreignTagConfirmed() === true
        );
    };
}
