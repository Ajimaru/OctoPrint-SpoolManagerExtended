/**
 * Knockout view model of a single spool, shared by the table, the sidebar and
 * the dialogs.
 */
// SpoolItem extraction adopted from mdziekon/OctoPrint-SpoolManager PR #11 (GH-10):
// the item view model no longer lives inside the edit dialog and no longer mutates
// dialog state (note editor / autoUpdateEnabled are handled by the dialog itself,
// catalogs are passed in explicitly). The model body carries our local features
// (multi-color, finish, split date/time inputs, QR & tool selection, density
// autosuggest via SpoolmanDB-derived mapping).
// eslint-disable-next-line no-unused-vars -- used by the plugin's other JS files
const SpoolItem = (function () {
    /**
     * Note: depends on sources concatenation order as defined in __init__.py & performed by Octoprint.
     * If it ever fails because of architectural change in Octoprint,
     * consider moving these "imports" to a closure ensured to run after everything loads.
     */
    var MATERIALS_DENSITY_MAP = SPOOLMANAGER_CONSTANTS.MATERIALS_DENSITY_MAPPING;
    var FORMAT_DATETIME_LOCAL =
        SPOOLMANAGER_CONSTANTS.DATES.DISPLAY_FORMATS.DATETIME_LOCAL;
    var FORMAT_DATE = SPOOLMANAGER_CONSTANTS.DATES.DISPLAY_FORMATS.DATE;
    var PARSE_FORMAT_DATETIME = SPOOLMANAGER_CONSTANTS.DATES.PARSE_FORMATS.DATETIME;
    var PARSE_FORMAT_DATE = SPOOLMANAGER_CONSTANTS.DATES.PARSE_FORMATS.DATE;
    var FILAMENT_STATS_CALC_MODES = SPOOLMANAGER_CONSTANTS.FILAMENT_STATS_CALC_MODES;
    var SPOOL_DIALOG_SELECTOR = SPOOLMANAGER_CONSTANTS.DOM_SELECTORS.SPOOL_DIALOG;
    var normalizeMaterialKey = SPOOLMANAGER_UTILS.normalizeMaterialKey;

    var DEFAULT_COLOR = SPOOLMANAGER_CONSTANTS.COLORS.DEFAULT;

    /**
     * Return a value as number, or 0.
     *
     * @param {*} x - Value.
     * @returns {number} Number.
     */
    function _getValueOrZero(x) {
        if (!x) {
            x = 0;
        }
        return parseFloat(x);
    }

    /**
     * One spool with an observable per field, shared by table, sidebar, edit dialog and wizard.
     *
     * @constructor
     * @param {Object} spoolData - Spool as sent by the server.
     * @param {Object} params - `catalogs` for the vendor, material and color lists.
     */
    function SpoolItem(spoolData, params) {
        var isEditable = params != null && params.isEditable == true;
        var catalogs = params != null ? params.catalogs : null;

        // Init Item

        // if we use the Item for Editing we need to initialise the widget-model as well , e.g. Option-Values, Suggestion-List
        // if we just use this Item in readonly-mode we need simple ko.observer

        this.selectedFromQRCode = ko.observable(false);
        this.selectedForTool = ko.observable(0); // Default Tool 0
        this.isFilteredForSelection = ko.observable(false);
        // - list all attributes
        this.version = ko.observable();
        this.isSpoolVisible = ko.observable(false);
        this.hasNoData = ko.observable();
        this.databaseId = ko.observable();
        this.isTemplate = ko.observable();
        this.isActive = ko.observable();
        this.isInActive = ko.observable();
        this.displayName = ko.observable();
        this.density = ko.observable();
        this.diameter = ko.observable();
        this.diameterTolerance = ko.observable();
        this.flowRateCompensation = ko.observable();
        this.temperature = ko.observable();
        this.minTemperature = ko.observable();
        this.maxTemperature = ko.observable();
        this.bedTemperature = ko.observable();
        this.minBedTemperature = ko.observable();
        this.maxBedTemperature = ko.observable();
        this.enclosureTemperature = ko.observable();
        // Drying values and TD, carried by most vendor RFID tags (since V12).
        this.dryingTemperature = ko.observable();
        this.dryingTime = ko.observable();
        this.td = ko.observable();
        this.offsetTemperature = ko.observable();
        this.offsetBedTemperature = ko.observable();
        this.offsetEnclosureTemperature = ko.observable();
        this.absoluteTemperature = ko.pureComputed(function () {
            var temperature = parseFloat(this.temperature());
            var offset = parseFloat(this.offsetTemperature());
            return isNaN(temperature) ? null : temperature + (isNaN(offset) ? 0 : offset);
        }, this);
        this.absoluteBedTemperature = ko.pureComputed(function () {
            var temperature = parseFloat(this.bedTemperature());
            var offset = parseFloat(this.offsetBedTemperature());
            return isNaN(temperature) ? null : temperature + (isNaN(offset) ? 0 : offset);
        }, this);
        this.absoluteEnclosureTemperature = ko.pureComputed(function () {
            var temperature = parseFloat(this.enclosureTemperature());
            var offset = parseFloat(this.offsetEnclosureTemperature());
            return isNaN(temperature) ? null : temperature + (isNaN(offset) ? 0 : offset);
        }, this);
        this.colorName = ko.observable();
        this.color = ko.observable();
        // "finish" is the persisted value; the dropdown works on finishSelection,
        // free text (selection "custom") on finishCustomText
        this.finishSelection = ko.observable();
        this.finishCustomText = ko.observable();
        this.finish = ko.computed({
            read: function () {
                if (this.finishSelection() === "custom") {
                    return this.finishCustomText();
                }
                return this.finishSelection();
            },
            write: function (value) {
                var predefinedFinishes = [
                    "silk",
                    "matt",
                    "glossy",
                    "satin",
                    "sparkle",
                    "marble",
                    "metal",
                    "glow"
                ];
                if (!value) {
                    this.finishSelection(undefined);
                    this.finishCustomText(undefined);
                } else if (predefinedFinishes.indexOf(value) !== -1) {
                    this.finishSelection(value);
                    this.finishCustomText(undefined);
                } else {
                    this.finishSelection("custom");
                    this.finishCustomText(value);
                }
            },
            owner: this
        });
        this.totalWeight = ko.observable();
        this.spoolWeight = ko.observable();
        this.remainingWeight = ko.observable();
        this.remainingPercentage = ko.observable();
        this.totalLength = ko.observable();
        this.usedLength = ko.observable();
        this.usedLengthPercentage = ko.observable();
        this.remainingLength = ko.observable();
        this.remainingLengthPercentage = ko.observable();
        this.usedWeight = ko.observable();
        this.usedPercentage = ko.observable();
        this.code = ko.observable();
        // Stable RFID matching key derived from the tag UID, separate from `code` - see
        // U1RfidManager.deriveRfidTagKey(). Not user-editable.
        this.rfidTagKey = ko.observable();
        this.batchNumber = ko.observable();
        this.noteText = ko.observable();
        this.noteDeltaFormat = ko.observable();
        this.noteHtml = ko.observable();

        this.firstUse = ko.observable();
        this.lastUse = ko.observable();
        this.firstUseKO = ko.observable();
        this.lastUseKO = ko.observable();
        this.purchasedOn = ko.observable();
        this.purchasedOnKO = ko.observable();

        // Split date/time bindings for the native inputs. A single datetime-local input
        // reports an empty value until BOTH date and time are filled in, so a date-only
        // entry was silently lost on save. Separate date + time inputs avoid that; a
        // missing time defaults to 00:00.
        /**
         * Create a computed for the date part of a date-time observable.
         *
         * @param {Function} dateTimeKO - Date-time observable.
         * @returns {Function} Writable computed.
         */
        var createDatePartKO = function (dateTimeKO) {
            return ko.pureComputed({
                read: function () {
                    var value = dateTimeKO();
                    return value ? value.split("T")[0] : "";
                },
                write: function (newDate) {
                    if (!newDate) {
                        dateTimeKO(null);
                        return;
                    }
                    var value = dateTimeKO();
                    var timePart =
                        value && value.indexOf("T") != -1 ? value.split("T")[1] : "00:00";
                    dateTimeKO(newDate + "T" + timePart);
                }
            });
        };
        /**
         * Create a computed for the time part of a date-time observable.
         *
         * @param {Function} dateTimeKO - Date-time observable.
         * @returns {Function} Writable computed.
         */
        var createTimePartKO = function (dateTimeKO) {
            return ko.pureComputed({
                read: function () {
                    var value = dateTimeKO();
                    return value && value.indexOf("T") != -1 ? value.split("T")[1] : "";
                },
                write: function (newTime) {
                    var value = dateTimeKO();
                    if (!value) {
                        // time without a date is meaningless - wait for a date
                        return;
                    }
                    var datePart = value.split("T")[0];
                    dateTimeKO(datePart + "T" + (newTime ? newTime : "00:00"));
                }
            });
        };
        this.firstUseDateKO = createDatePartKO(this.firstUseKO);
        this.firstUseTimeKO = createTimePartKO(this.firstUseKO);
        this.lastUseDateKO = createDatePartKO(this.lastUseKO);
        this.lastUseTimeKO = createTimePartKO(this.lastUseKO);

        this.purchasedFrom = ko.observable();
        this.cost = ko.observable();
        this.costUnit = ko.observable();

        // Vendor/material/labels are plain observables in both modes: the edit dialog binds
        // them to a native <input list=...> + <datalist>, so no widget wrapper is involved.
        this.vendor = ko.observable();
        this.material = ko.observable();
        // The variant on top of the base material (Silk, Matte, SnapSpeed, Basic, ...).
        // Kept apart from material on purpose: density lookup and the material filter work
        // on the base name, so folding the variant into it would break both.
        this.materialCharacteristic = ko.observable();
        this.labels = ko.observableArray();
        this.allLabels = ko.observableArray();

        if (isEditable == true) {
            // Editing mode: bind to the dialog's picker widgets. Widget creation only happens
            // here (never for read-only table items) - adopted from mdziekon/OctoPrint-SpoolManager
            // PR #11 (GH-10), so the table items cannot reach into the dialog's DOM nodes.

            // Multi-color support (issue #19): "color" holds the composed value
            // ("#hex", "#hex;#hex[;#hex]" or "rainbow"), the pickers hold the parts.
            var spoolItemInstance = this;
            this.colorCount = ko.observable(1);
            this.isRainbow = ko.observable(false);
            this.isTransparent = ko.observable(false);
            // true = transparent without any base tint ("transparent"),
            // false = transparent with a chosen base color ("transparent:#hex")
            this.transparentUntinted = ko.observable(false);
            // "transparent without a base tint" is the "completely colorless" checkbox in the
            // dialog (bound to transparentUntinted); it used to be pick-a-color's translucent
            // swatch, which went away with the widget.
            var colorViewModel = SpoolManagerExtendedComponentFactory.createColorPicker(
                "spmx-filament-color-picker",
                DEFAULT_COLOR
            );
            var colorViewModel2 = SpoolManagerExtendedComponentFactory.createColorPicker(
                "filament-color-picker2",
                "#0000ff"
            );
            var colorViewModel3 = SpoolManagerExtendedComponentFactory.createColorPicker(
                "filament-color-picker3",
                "#ffff00"
            );
            var pickerColors = [
                colorViewModel.selectedColor,
                colorViewModel2.selectedColor,
                colorViewModel3.selectedColor
            ];
            var applyingColor = false;
            /** Compose the spool color code from base and additional colors. */
            var composeColor = function () {
                if (applyingColor == true) {
                    return;
                }
                var colors = [];
                for (var i = 0; i < spoolItemInstance.colorCount(); i++) {
                    colors.push(pickerColors[i]() || DEFAULT_COLOR);
                }
                spoolItemInstance.color(
                    SPOOLMANAGER_UTILS.composeSpoolColor({
                        isRainbow: spoolItemInstance.isRainbow() == true,
                        isTransparent: spoolItemInstance.isTransparent() == true,
                        isUntinted: spoolItemInstance.transparentUntinted() == true,
                        colors: colors
                    })
                );
            };
            // picking a real base color after "translucent" turns it into a tinted transparent
            /**
             * Take a newly picked base color.
             *
             * @param {string} newValue - Color code.
             */
            var onBaseColorPicked = function (newValue) {
                if (applyingColor == true) {
                    // color is being loaded programmatically, keep the untinted flag as set
                    return;
                }
                if (newValue && spoolItemInstance.transparentUntinted() == true) {
                    spoolItemInstance.transparentUntinted(false);
                }
                composeColor();
            };
            pickerColors[0].subscribe(onBaseColorPicked);
            pickerColors[1].subscribe(onBaseColorPicked);
            pickerColors[2].subscribe(onBaseColorPicked);
            this.colorCount.subscribe(composeColor);
            this.isRainbow.subscribe(composeColor);
            this.isTransparent.subscribe(composeColor);
            this.transparentUntinted.subscribe(composeColor);
            // unchecking the transparent checkbox also clears the untinted flag
            this.isTransparent.subscribe(function (newValue) {
                if (newValue == false) {
                    spoolItemInstance.transparentUntinted(false);
                }
            });
            // rainbow and transparent are mutually exclusive
            this.isRainbow.subscribe(function (newValue) {
                if (newValue == true && spoolItemInstance.isTransparent() == true) {
                    spoolItemInstance.isTransparent(false);
                }
            });
            this.isTransparent.subscribe(function (newValue) {
                if (newValue == true && spoolItemInstance.isRainbow() == true) {
                    spoolItemInstance.isRainbow(false);
                }
            });
            /** pushes a stored color value into the picker widgets/flags */
            this.applyColorToEditor = function (colorValue) {
                applyingColor = true;
                try {
                    var parts = SPOOLMANAGER_UTILS.parseSpoolColor(colorValue);
                    spoolItemInstance.isRainbow(parts.isRainbow);
                    spoolItemInstance.isTransparent(parts.isTransparent);
                    spoolItemInstance.transparentUntinted(parts.isUntinted);
                    if (parts.isRainbow) {
                        spoolItemInstance.colorCount(1);
                        pickerColors[0](DEFAULT_COLOR);
                    } else {
                        spoolItemInstance.colorCount(Math.min(parts.colors.length, 3));
                        for (var i = 0; i < 3; i++) {
                            if (i < parts.colors.length && parts.colors[i]) {
                                pickerColors[i](parts.colors[i]);
                            }
                        }
                    }
                } finally {
                    applyingColor = false;
                }
            };
            this.color(DEFAULT_COLOR); // needed
            pickerColors[0](DEFAULT_COLOR);
            pickerColors[1]("#0000ff");
            pickerColors[2]("#ffff00");

            var firstUseViewModel =
                SpoolManagerExtendedComponentFactory.createDateTimePicker(
                    "firstUse-date-picker"
                );
            var lastUseViewModel =
                SpoolManagerExtendedComponentFactory.createDateTimePicker(
                    "lastUse-date-picker"
                );
            var purchasedOnViewModel =
                SpoolManagerExtendedComponentFactory.createDateTimePicker(
                    "purchasedOn-date-picker",
                    false
                );
            // Labels are chips with an input next to them. What is still in the input when it
            // loses the focus counts as well, so a click on "Save" does not drop it.
            this.newLabel = ko.observable("");
            this.visibleLabels = ko.pureComputed(function () {
                return SPOOLMANAGER_UTILS.visibleLabels(spoolItemInstance.labels());
            });
            this.suggestedLabels = ko.pureComputed(function () {
                var usedLabels = spoolItemInstance.labels();
                return SPOOLMANAGER_UTILS.visibleLabels(
                    spoolItemInstance.allLabels()
                ).filter(function (label) {
                    return usedLabels.indexOf(label) < 0;
                });
            });
            /** Turns the typed text into a label. */
            this.addNewLabel = function () {
                spoolItemInstance.labels(
                    SPOOLMANAGER_UTILS.addLabel(
                        spoolItemInstance.labels(),
                        spoolItemInstance.newLabel()
                    )
                );
                spoolItemInstance.newLabel("");
            };
            /**
             * Enter adds the label instead of sending the form.
             *
             * @param {Object} viewModel - Bound view model.
             * @param {KeyboardEvent} event - Pressed key.
             * @returns {boolean} True for every other key, which then does what it always does.
             */
            this.onNewLabelKeydown = function (viewModel, event) {
                if (event.key !== "Enter") {
                    return true;
                }
                spoolItemInstance.addNewLabel();
                return false;
            };
            /**
             * Takes a label off the spool.
             *
             * @param {string} label - Label.
             */
            this.removeLabel = function (label) {
                spoolItemInstance.labels.remove(label);
            };

            this.firstUse = firstUseViewModel.currentDateTime;
            this.lastUse = lastUseViewModel.currentDateTime;
            this.purchasedOn = purchasedOnViewModel.currentDateTime;
        }

        // Autosuggest for "density" (data source: SpoolmanDB-derived mapping, see common/constants.js).
        // Guarded so it only fires for the item currently open in the edit dialog.
        var densitySuggestItem = this;
        this.material.subscribe(function (newMaterial) {
            if ($(SPOOL_DIALOG_SELECTOR).is(":visible") == false) {
                return;
            }
            if (densitySuggestItem.isSpoolVisible() != true) {
                return;
            }
            if (!newMaterial) {
                return;
            }
            var density = MATERIALS_DENSITY_MAP[normalizeMaterialKey(newMaterial)];
            if (density) {
                densitySuggestItem.density(density);
            }
        });

        // Non-persistent fields (these exist only in this view model for weight-calculation)
        this.totalCombinedWeight = ko.observable();
        this.remainingCombinedWeight = ko.observable();
        this.drivenScope = ko.observable();
        this.drivenScopeOptions = ko.observableArray([
            {
                text: gettext("Filament Amount"),
                value: FILAMENT_STATS_CALC_MODES.FILAMENT
            },
            {
                text: gettext("Spool Weight"),
                value: FILAMENT_STATS_CALC_MODES.SPOOL
            },
            {
                text: gettext("Combined Weight"),
                value: FILAMENT_STATS_CALC_MODES.COMBINED
            }
        ]);

        // Fill Item with data
        this.update(spoolData, {catalogs: catalogs});
    }

    /**
     * Fills the observables from a server answer.
     *
     * @param {Object} data - Spool as sent by the server.
     * @param {Object} params - `catalogs`.
     */
    SpoolItem.prototype.update = function (data, params) {
        var updateData = data || {};
        var catalogs = params != null ? params.catalogs : null;

        // update latest all catalog
        // (vendors/materials are no longer mirrored here: the edit dialog's datalists bind
        //  straight to the dialog-level spoolDialog.allVendors / allMaterials arrays)
        if (catalogs != null) {
            // a copy, the catalog itself is shared by all spools
            this.allLabels(catalogs.labels.slice());
        }

        this.selectedFromQRCode(updateData.selectedFromQRCode);
        this.selectedForTool(updateData.selectedForTool);
        this.hasNoData(data == null);
        this.version(updateData.version);
        this.databaseId(updateData.databaseId);
        this.isTemplate(updateData.isTemplate);
        this.isActive(updateData.isActive);
        this.isInActive(!updateData.isActive);
        this.displayName(updateData.displayName);
        this.vendor(updateData.vendor);

        this.material(updateData.material);
        this.materialCharacteristic(updateData.materialCharacteristic);
        this.density(updateData.density);
        this.diameter(updateData.diameter);
        this.diameterTolerance(updateData.diameterTolerance);
        this.finish(updateData.finish);
        // first update color code, and then update the color name
        var rawColor = updateData.color == null ? DEFAULT_COLOR : updateData.color;
        if (this.applyColorToEditor != null) {
            this.applyColorToEditor(rawColor);
        }
        this.color(rawColor);
        // if no custom color name present, use predefined name
        if (updateData.colorName == null || updateData.colorName.length == 0) {
            var preDefinedColorName = SPOOLMANAGER_UTILS.colorNameForSpoolColor(rawColor);
            if (preDefinedColorName != null) {
                this.colorName(preDefinedColorName);
            }
        } else {
            this.colorName(updateData.colorName);
        }

        this.flowRateCompensation(updateData.flowRateCompensation);
        this.temperature(updateData.temperature);
        this.minTemperature(updateData.minTemperature);
        this.maxTemperature(updateData.maxTemperature);
        this.bedTemperature(updateData.bedTemperature);
        this.minBedTemperature(updateData.minBedTemperature);
        this.maxBedTemperature(updateData.maxBedTemperature);
        this.enclosureTemperature(updateData.enclosureTemperature);
        this.dryingTemperature(updateData.dryingTemperature);
        this.dryingTime(updateData.dryingTime);
        this.td(updateData.td);
        this.offsetTemperature(updateData.offsetTemperature);
        this.offsetBedTemperature(updateData.offsetBedTemperature);
        this.offsetEnclosureTemperature(updateData.offsetEnclosureTemperature);
        this.totalWeight(parseFloat(updateData.totalWeight));
        this.spoolWeight(parseFloat(updateData.spoolWeight));
        this.remainingWeight(parseFloat(updateData.remainingWeight));
        this.remainingPercentage(updateData.remainingPercentage);
        this.code(updateData.code);
        this.rfidTagKey(updateData.rfidTagKey);
        this.batchNumber(updateData.batchNumber);
        this.usedPercentage(updateData.usedPercentage);

        this.totalLength(updateData.totalLength);
        this.usedLength(updateData.usedLength);
        this.usedLengthPercentage(updateData.usedLengthPercentage);
        this.remainingLength(updateData.remainingLength);
        this.remainingLengthPercentage(updateData.remainingLengthPercentage);
        this.usedWeight(parseFloat(updateData.usedWeight));

        this.firstUse(updateData.firstUse);
        this.lastUse(updateData.lastUse);
        this.purchasedOn(updateData.purchasedOn);
        if (updateData.firstUse) {
            let convertedDateTime = moment(data.firstUse, PARSE_FORMAT_DATETIME).format(
                FORMAT_DATETIME_LOCAL
            );
            this.firstUseKO(convertedDateTime);
        } else {
            this.firstUseKO(null);
        }
        if (updateData.lastUse) {
            let convertedDateTime = moment(data.lastUse, PARSE_FORMAT_DATETIME).format(
                FORMAT_DATETIME_LOCAL
            );
            this.lastUseKO(convertedDateTime);
        } else {
            this.lastUseKO(null);
        }
        if (updateData.purchasedOn) {
            let convertedDateTime = moment(data.purchasedOn, PARSE_FORMAT_DATE).format(
                FORMAT_DATE
            );
            this.purchasedOnKO(convertedDateTime);
        } else {
            this.purchasedOnKO(null);
        }

        this.purchasedFrom(updateData.purchasedFrom);

        this.cost(updateData.cost);
        this.costUnit(updateData.costUnit);

        // always replaced: the dialogs reuse one item, and the labels of the spool before
        // must not end up on a spool that has none
        this.labels(SPOOLMANAGER_UTILS.parseLabels(updateData.labels));
        if (this.newLabel != null) {
            this.newLabel("");
        }

        // assign content to the Note-Section
        // fill Obseravbles
        this.noteText(updateData.noteText);
        this.noteDeltaFormat(updateData.noteDeltaFormat);
        if (updateData.noteHtml != null) {
            // Notes saved before the link normalisation landed can still contain href="web.de",
            // which the browser resolves against OctoPrint's own URL. Repairing it on the way
            // into the table leaves stored rows untouched (no migration needed) - a note re-saved
            // through the edit dialog is cleaned permanently by the Quill link override.
            this.noteHtml(SPOOLMANAGER_UTILS.repairNoteHtmlLinks(updateData.noteHtml));
        } else {
            // Plain text is bound as HTML too, so it is escaped first.
            this.noteHtml(SPOOLMANAGER_UTILS.noteTextToHtml(updateData.noteText));
        }

        // Calculate derived fields (these exists only in this view model)
        this.totalCombinedWeight(
            _getValueOrZero(updateData.totalWeight) +
                _getValueOrZero(updateData.spoolWeight)
        );
        this.remainingCombinedWeight(
            _getValueOrZero(updateData.remainingWeight) +
                _getValueOrZero(updateData.spoolWeight)
        );
    };

    return SpoolItem;
})();
