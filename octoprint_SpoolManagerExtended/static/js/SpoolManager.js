/**
 * View model of SpoolManagerExtended: spool table, sidebar, selection, settings page,
 * print start check, OctoScale and RFID settings, database and migration actions, and the
 * messages from the server.
 *
 * Author: Ajimaru, based on work of OllisGit
 * License: AGPLv3
 */

// Builds a CSS background value for a spool color field.
// Supported values: single hex ("#ff0000"), multi-color ("#ff0000;#0000ff",
// up to three colors, rendered as a diagonally split box), the keyword
// "rainbow" (rendered as a rainbow gradient, see upstream issue #19) and
// "transparent"/"transparent:#hex" (rendered as a checkerboard, optionally
// tinted with the base color).
// Typed into a vendor key field to delete the stored key. Needed because the fields never
// show what is saved (the values are admin-restricted), so an empty field has to mean
// "leave it alone" - which leaves no way to clear one without a word of its own.
const OCTOSCALE_TAG_KEY_CLEAR_WORD = "clear";

// Attached to window because OctoPrint wraps packed plugin JS in a closure,
// but the knockout bindings in the templates need global access.
/**
 * Return the CSS background of a spool color, multi-color as gradient.
 *
 * @param {*} color - Color code or observable.
 * @returns {string} CSS value.
 */
window.spmSpoolColorCss = function (color) {
    var colorValue = ko.utils.unwrapObservable(color);
    if (!colorValue) {
        return "";
    }
    // value format is parsed in one place only, see SPOOLMANAGER_UTILS.parseSpoolColor
    var colorParts = SPOOLMANAGER_UTILS.parseSpoolColor(colorValue);
    if (colorParts.isRainbow) {
        return "linear-gradient(135deg, #ff2d2d 0%, #ff9a00 20%, #ffe600 40%, #16c172 60%, #2f7bff 80%, #a044ff 100%)";
    }
    var checkerboard =
        "repeating-conic-gradient(#c8c8c8 0% 25%, #ffffff 0% 50%) 50% / 8px 8px";
    if (colorParts.isTransparent && colorParts.isUntinted) {
        return checkerboard;
    }
    var transparentTint = colorParts.isTransparent ? colorParts.colors[0] : null;
    var colors = colorParts.colors;
    var singleOrGradient;
    if (colors.length === 1) {
        singleOrGradient = colors[0];
    } else {
        var stops = [];
        var step = 100 / colors.length;
        for (var i = 0; i < colors.length; i++) {
            stops.push(colors[i] + " " + (i * step).toFixed(1) + "%");
            stops.push(colors[i] + " " + ((i + 1) * step).toFixed(1) + "%");
        }
        singleOrGradient = "linear-gradient(135deg, " + stops.join(", ") + ")";
    }
    if (transparentTint != null) {
        // semi-opaque tint layered over the checkerboard
        var tinted = [];
        var tintStep = 100 / colors.length;
        for (var j = 0; j < colors.length; j++) {
            var rgb = tinycolor(colors[j]).setAlpha(0.55).toRgbString();
            tinted.push(rgb + " " + (j * tintStep).toFixed(1) + "%");
            tinted.push(rgb + " " + ((j + 1) * tintStep).toFixed(1) + "%");
        }
        return "linear-gradient(135deg, " + tinted.join(", ") + "), " + checkerboard;
    }
    return singleOrGradient;
};

/**
 * Why the local spools cannot be copied into an external database. What is wrong with the
 * local database comes first: nobody should delete the external spools for a copy that is
 * not possible anyway.
 *
 * @param {Object} numbers - `localSpools`, `localScheme`, `pluginScheme` and
 *     `externalSpools`; `-` stands for a database without the tables of the plugin.
 * @returns {string} The reason, empty if they can be copied.
 */
function spoolManagerExtendedCopyProblem(numbers) {
    var localScheme = Number(numbers.localScheme);
    var pluginScheme = Number(numbers.pluginScheme);
    if (!(Number(numbers.localSpools) > 0)) {
        return gettext("There are no local spools or templates to copy.");
    }
    if (localScheme < pluginScheme) {
        return gettext(
            "The local database has an older scheme than this plugin. Select it, save the settings and upgrade its scheme first."
        );
    }
    if (localScheme > pluginScheme) {
        return gettext("The local database has a newer scheme than this plugin.");
    }
    if (Number(numbers.externalSpools) > 0) {
        return gettext(
            "The external database already holds spools or templates, so the local ones cannot be copied into it."
        );
    }
    return "";
}

$(function () {
    ///////////////////////////////////////////////////////////////////////////////////////////////////////// VIEW MODEL
    /**
     * Spool table, sidebar, dialogs and the plugin's settings page.
     *
     * @constructor
     * @param {Array} parameters - loginStateViewModel, settingsViewModel, printerStateViewModel,
     *     filesViewModel and printerProfilesViewModel.
     */
    function SpoolManagerExtendedViewModel(parameters) {
        var PLUGIN_ID = "SpoolManagerExtended"; // from setup.py plugin_identifier

        var self = this;

        // assign the injected parameters, e.g.:
        self.loginStateViewModel = parameters[0];
        self.loginState = parameters[0];
        self.settingsViewModel = parameters[1];
        self.printerStateViewModel = parameters[2];
        self.filesViewModel = parameters[3];
        self.printerProfilesViewModel = parameters[4];

        self.pluginSettings = null;

        self.apiClient = new SpoolManagerExtendedAPIClient(PLUGIN_ID, BASEURL);
        self.spoolDialog = new SpoolManagerExtendedEditSpoolDialog();
        self.addSpoolWizard = new SpoolManagerAddSpoolWizard();

        //////////////////////////////////////////////////////////////////////////////////////////////// HELPER FUNCTION

        /**
         * Load the table settings stored in the browser.
         *
         * @returns {boolean} False without local storage.
         */
        var loadSettingsFromBrowserStore = function () {
            // TODO maybe in a separate js-file
            // load all settings from browser storage
            if (!Modernizr.localstorage) {
                // damn!!!
                return false;
            }
            // Table visibility
            self.initTableVisibilities();

            var storageKey = "spoolmanager.table.selectedPageSize";
            if (localStorage[storageKey] == null) {
                localStorage[storageKey] = "25"; // default page size
            } else {
                // localStorage only stores strings; the page-size options are numbers
                // (except "all"), so convert back or the select shows the default (PR #8 fix)
                var storedPageSize = localStorage[storageKey];
                self.spoolItemTableHelper.selectedPageSize(
                    storedPageSize == "all" ? "all" : Number(storedPageSize)
                );
            }
            self.spoolItemTableHelper.selectedPageSize.subscribe(function (newValue) {
                localStorage[storageKey] = newValue;
            });
        };

        // Modal while the plugin downloads/analyzes a printer-storage file.
        // The bambu library reports no download progress (its ftpsclient.download_file
        // hands file.write straight to retrbinary, without the callback its upload
        // counterpart has), so the dialog shows an indeterminate bar plus an elapsed
        // counter rather than a percentage.
        self.printerFileAnalysisDialog = {
            fileName: ko.observable(""),
            fileSizeText: ko.observable(""),
            elapsedText: ko.observable("")
        };
        // Small downloads (and every cache hit) finish in well under a second - showing
        // the modal only after this delay keeps it from flashing up for those.
        var PRINTER_FILE_ANALYSIS_DIALOG_DELAY_MS = 1000;
        self.printerFileAnalysisShowTimer = null;
        self.printerFileAnalysisElapsedTimer = null;
        self.printerFileAnalysisVisible = false;

        /**
         * Format a file size for the upload analysis list.
         *
         * @param {number} bytes - Size.
         * @returns {string} Size text.
         */
        var formatAnalysisFileSize = function (bytes) {
            if (bytes == null || isNaN(bytes)) {
                return "";
            }
            var units = ["B", "KB", "MB", "GB"];
            var value = bytes;
            var unitIndex = 0;
            while (value >= 1024 && unitIndex < units.length - 1) {
                value = value / 1024;
                unitIndex++;
            }
            return value.toFixed(unitIndex === 0 ? 0 : 1) + " " + units[unitIndex];
        };

        /**
         * Shows the notice that a file on the printer is being analysed.
         *
         * @param {string} path - File path.
         * @param {number} size - File size in bytes.
         */
        self.showPrinterFileAnalysisStarted = function (path, size) {
            // a second start without a finish would otherwise leak the first timer
            self.hidePrinterFileAnalysisToast();

            var fileName = (path || "").split("/").pop();
            self.printerFileAnalysisDialog.fileName(fileName);
            self.printerFileAnalysisDialog.fileSizeText(formatAnalysisFileSize(size));
            self.printerFileAnalysisDialog.elapsedText("0 s");

            var startedAt = Date.now();
            self.printerFileAnalysisShowTimer = setTimeout(function () {
                self.printerFileAnalysisShowTimer = null;
                self.printerFileAnalysisVisible = true;
                $("#spmx-dialog_spoolManager_printerFileAnalysis").modal({
                    backdrop: "static",
                    keyboard: false,
                    show: true
                });
                self.printerFileAnalysisElapsedTimer = setInterval(function () {
                    var seconds = Math.round((Date.now() - startedAt) / 1000);
                    self.printerFileAnalysisDialog.elapsedText(seconds + " s");
                }, 1000);
            }, PRINTER_FILE_ANALYSIS_DIALOG_DELAY_MS);
        };
        /** Removes the file analysis notice. */
        self.hidePrinterFileAnalysisToast = function () {
            if (self.printerFileAnalysisShowTimer != null) {
                clearTimeout(self.printerFileAnalysisShowTimer);
                self.printerFileAnalysisShowTimer = null;
            }
            if (self.printerFileAnalysisElapsedTimer != null) {
                clearInterval(self.printerFileAnalysisElapsedTimer);
                self.printerFileAnalysisElapsedTimer = null;
            }
            if (self.printerFileAnalysisVisible) {
                self.printerFileAnalysisVisible = false;
                $("#spmx-dialog_spoolManager_printerFileAnalysis").modal("hide");
            }
        };

        /**
         * Typs: error
         * Thin delegate: the actual toast (including the dedupe logic) lives in common/dialogs.js
         * so that other files can raise the same kind of notification without a viewmodel reference.
         */
        self.showPopUp = function (popupType, popupTitle, message, autoclose) {
            SPOOLMANAGER_DIALOGS.notify({
                title: popupTitle,
                message: message,
                type: popupType,
                autoclose: autoclose
            });
        };

        // found here: https://stackoverflow.com/questions/19491336/how-to-get-url-parameter-using-jquery-or-plain-javascript?rq=1
        /**
         * Return a parameter of the page URL.
         *
         * @param {string} sParam - Parameter name.
         * @returns {string|boolean|undefined} Value; true without value.
         */
        var getUrlParameter = function getUrlParameter(sParam) {
            var sPageURL = window.location.search.substring(1),
                sURLVariables = sPageURL.split("&"),
                sParameterName,
                i;

            for (i = 0; i < sURLVariables.length; i++) {
                sParameterName = sURLVariables[i].split("=");

                if (sParameterName[0] === sParam) {
                    return sParameterName[1] === undefined
                        ? true
                        : decodeURIComponent(sParameterName[1]);
                }
            }
        };

        /** Reloads the QR code preview in the settings with the chosen colors. */
        self.reloadQRCodePreviewImage = function () {
            var imageDom = $("#spmx-settings-qrimage-preview");
            var currentSrc = imageDom.attr("src");
            currentSrc = currentSrc + "&" + new Date().getTime();
            imageDom.attr("src", currentSrc);
        };

        /** Generate HTML-Image Attributes for the QR-Code */
        self.generateQRCodeImageSourceAttribute = function (
            databaseId,
            spoolDisplayName,
            showHtmlView,
            withColors
        ) {
            var requestParameters = "";
            if (withColors) {
                requestParameters =
                    "?" +
                    "fillColor=" +
                    encodeURIComponent(self.pluginSettings.qrCodeFillColor()) +
                    "&" +
                    "backgroundColor=" +
                    encodeURIComponent(self.pluginSettings.qrCodeBackgroundColor());

                if (self.pluginSettings.qrCodeUseURLPrefix() == true) {
                    requestParameters =
                        requestParameters +
                        "&" +
                        "useURLPrefix=true" +
                        "&" +
                        "urlPrefix=" +
                        encodeURIComponent(self.pluginSettings.qrCodeURLPrefix());
                }
            }

            var source = "";
            if (showHtmlView == "htmlView") {
                // built from PLUGIN_ID, not spelled out: these two were missed by the
                // rename because the identifier only appears as a path fragment here,
                // which left the QR preview and every spool's QR code pointing at 404
                source =
                    PLUGIN_BASEURL +
                    PLUGIN_ID +
                    "/generateQRCodeView/" +
                    databaseId +
                    "" +
                    requestParameters;
            } else {
                source =
                    PLUGIN_BASEURL +
                    PLUGIN_ID +
                    "/generateQRCode/" +
                    databaseId +
                    "" +
                    requestParameters;
            }
            var title = _.sprintf(gettext("QR code for %(spool)s"), {
                spool: spoolDisplayName
            });
            return {
                src: source,
                href: source,
                title: title
            };
        };

        ///////////////////////////////////////////////////// START: SETTINGS
        self.pluginNotWorking = ko.observable(undefined);
        // external database still on an old scheme, needs the upgrade button in the settings (Storage tab)
        self.schemeUpgradeNeeded = ko.observable(false);

        self.downloadDatabaseUrl = ko.observable();
        self.databaseConnectionProblemDialog =
            new SpoolManagerExtendedDatabaseConnectionProblemDialog();

        self.databaseMetaData = {
            localSchemeVersionFromDatabaseModel: ko.observable(),
            localSpoolItemCount: ko.observable(),
            externalSchemeVersionFromDatabaseModel: ko.observable(),
            externalSpoolItemCount: ko.observable(),
            schemeVersionFromPlugin: ko.observable(),
            // "internal" or "external": the database in use, whatever the radio shows
            activeDatabase: ko.observable()
        };
        self.showInternalSuccessMessage = ko.observable(false);
        self.showInternalDatabaseErrorMessage = ko.observable(false);
        self.showExternalSuccessMessage = ko.observable(false);
        self.showExternalDatabaseErrorMessage = ko.observable(false);
        self.showUpdateSchemeMessage = ko.observable(false);
        self.externalDatabaseErrorMessage = ko.observable("");
        self.internalDatabaseErrorMessage = ko.observable("");
        self.databaseSuccessMessage = ko.observable("");
        self.showLocalBusyIndicator = ko.observable(false);
        self.showExternalBusyIndicator = ko.observable(false);
        self.databaseTestInProgress = ko.observable(false);
        // the database selected in the dialog is tested, emptied or copied to
        self.databaseBusy = ko.observable(false);
        self.databaseLoading = ko.observable(false);
        // Counts up whenever the outcome of the last action on a database is cleared: an
        // answer to a request sent before that is not about what the dialog shows now.
        var databaseRevision = 0;
        // The database settings (as JSON) the numbers of the external database belong to,
        // and those in use, which are in the dialog when it opens.
        var externalNumbersOf = ko.observable("");
        var savedDatabaseSettings = "";
        self.databaseInUse = ko.observable("Internal");

        // Migration from a previous "SpoolManager" install (before the rename). Set from
        // the backend's initialData push; drives the hint in the settings and the banners.
        self.legacyMigrationAvailable = ko.observable(false);
        // drives the sidebar/tab banner: true only while nothing has been migrated yet.
        // The settings buttons stay on legacyMigrationAvailable, so the second migration
        // can still be started after the first one retired the banner.
        self.legacyMigrationPending = ko.observable(false);
        // one per migration kind - each is reversible on its own, from its own tab
        self.legacyDatabaseUndoAvailable = ko.observable(false);
        self.legacySettingsUndoAvailable = ko.observable(false);
        // the settings button lives in the General tab and greys out without a legacy
        // settings namespace, which can happen even when a legacy database exists
        self.legacySettingsAvailable = ko.observable(false);
        self.legacyMigrationInProgress = ko.observable(false);
        self.legacyMigrationResultText = ko.observable("");

        /** Clears the outcome of the last action on a database, e.g. of a connection test. */
        var forgetDatabaseResult = function () {
            databaseRevision += 1;
            self.showInternalSuccessMessage(false);
            self.showInternalDatabaseErrorMessage(false);
            self.showExternalSuccessMessage(false);
            self.showExternalDatabaseErrorMessage(false);
            self.externalDatabaseErrorMessage("");
            self.internalDatabaseErrorMessage("");
            self.databaseSuccessMessage(gettext("Database connection successful"));
        };

        /** Clears the database status messages in the settings. */
        self.resetDatabaseMessages = function () {
            forgetDatabaseResult();
            self.showUpdateSchemeMessage(false);
            self.schemeUpgradeResultText("");
            self.legacyMigrationResultText("");
        };

        /**
         * Shows what went wrong with a database.
         *
         * @param {boolean} isExternal - The external database, else the local one.
         * @param {string} errorMessage - Text.
         */
        var showDatabaseError = function (isExternal, errorMessage) {
            if (isExternal) {
                self.showExternalDatabaseErrorMessage(true);
                self.externalDatabaseErrorMessage(errorMessage);
            } else {
                self.showInternalDatabaseErrorMessage(true);
                self.internalDatabaseErrorMessage(errorMessage);
            }
        };

        /**
         * Shows spool counts, scheme versions and problems of the databases.
         *
         * @param {Object} metaDataResponse - Answer of the database routes.
         * @param {boolean} [isOutdated] - The dialog describes another external database by
         *     now: only what does not depend on it is shown.
         */
        self.handleDatabaseMetaDataResponse = function (metaDataResponse, isOutdated) {
            var metadata = metaDataResponse["metadata"];
            console.log(metadata);

            if (metadata != null) {
                self.databaseMetaData.localSchemeVersionFromDatabaseModel(
                    metadata["localSchemeVersionFromDatabaseModel"]
                );
                self.databaseMetaData.localSpoolItemCount(
                    metadata["localSpoolItemCount"]
                );
                self.databaseMetaData.schemeVersionFromPlugin(
                    metadata["schemeVersionFromPlugin"]
                );
                self.databaseMetaData.activeDatabase(metadata["activeDatabase"]);
                if (isOutdated == true) {
                    return;
                }

                var errorMessage = metadata["errorMessage"];
                if (errorMessage != null && errorMessage.length != 0) {
                    showDatabaseError(self.pluginSettings.useExternal(), errorMessage);
                }
                var success = metadata["success"];
                if (success != null && success == true) {
                    self.showExternalSuccessMessage(
                        true && self.pluginSettings.useExternal()
                    );
                    self.showInternalSuccessMessage(
                        true && !self.pluginSettings.useExternal()
                    );
                } else {
                    self.showExternalSuccessMessage(
                        false && self.pluginSettings.useExternal()
                    );
                    self.showInternalSuccessMessage(
                        false && !self.pluginSettings.useExternal()
                    );
                }

                self.databaseMetaData.externalSchemeVersionFromDatabaseModel(
                    metadata["externalSchemeVersionFromDatabaseModel"]
                );
                self.databaseMetaData.externalSpoolItemCount(
                    metadata["externalSpoolItemCount"]
                );

                if (
                    self.databaseMetaData.schemeVersionFromPlugin() !=
                    self.databaseMetaData.externalSchemeVersionFromDatabaseModel()
                ) {
                    self.showUpdateSchemeMessage(true);
                }
            }
        };

        /**
         * The database settings from the dialog, to test or use them before saving.
         *
         * @returns {Object} Database settings.
         */
        self.buildDatabaseSettings = function () {
            var databaseSettings = {
                useExternal: self.pluginSettings.useExternal(),
                databaseType: self.pluginSettings.databaseType(),
                databaseHost: self.pluginSettings.databaseHost(),
                databasePort: self.pluginSettings.databasePort(),
                databaseName: self.pluginSettings.databaseName(),
                databaseUser: self.pluginSettings.databaseUser(),
                databasePassword: self.pluginSettings.databasePassword()
            };
            return databaseSettings;
        };

        /**
         * Shows the answer to a request about the database selected in the dialog.
         *
         * @param {Object} [responseData] - Answer; none when the request failed.
         * @param {number} revision - `databaseRevision` when the request was sent.
         * @param {string} settings - The database settings it was sent for, as JSON.
         * @returns {boolean} Whether it still is about the database in the dialog.
         */
        var showDatabaseAnswer = function (responseData, revision, settings) {
            var isCurrent = revision == databaseRevision;
            if (responseData && responseData.metadata) {
                self.handleDatabaseMetaDataResponse(responseData, !isCurrent);
                if (isCurrent) {
                    externalNumbersOf(settings);
                }
            } else if (isCurrent) {
                showDatabaseError(
                    self.pluginSettings.useExternal(),
                    gettext("The request failed. See octoprint.log for details.")
                );
            }
            return isCurrent;
        };

        /** Tests the connection to the database selected in the dialog. */
        self.testDatabaseConnection = function () {
            self.resetDatabaseMessages();
            self.databaseBusy(true);
            self.databaseTestInProgress(true);
            var revision = databaseRevision;
            var databaseSettings = self.buildDatabaseSettings();

            self.apiClient.testDatabaseConnection(
                databaseSettings,
                function (responseData) {
                    self.databaseBusy(false);
                    self.databaseTestInProgress(false);
                    showDatabaseAnswer(
                        responseData,
                        revision,
                        ko.toJSON(databaseSettings)
                    );
                }
            );
        };

        /**
         * Ends copying or deleting: shows the outcome and the current numbers of the
         * selected database. A failure may have changed the database as well.
         *
         * @param {boolean} isExternal - The external database, else the local one.
         * @param {boolean} success - Whether it worked.
         * @param {string} message - The outcome. After a failure the reason that comes with
         *     the numbers is shown instead, if there is one.
         */
        var finishDatabaseAction = function (isExternal, success, message) {
            self.spoolItemTableHelper.reloadItems();
            self.resetDatabaseMessages();
            var revision = databaseRevision;
            var databaseSettings = self.buildDatabaseSettings();

            self.apiClient.testDatabaseConnection(
                databaseSettings,
                function (responseData) {
                    self.databaseBusy(false);
                    var isCurrent = showDatabaseAnswer(
                        responseData,
                        revision,
                        ko.toJSON(databaseSettings)
                    );
                    if (success) {
                        if (isCurrent) {
                            self.databaseSuccessMessage(message);
                        }
                        return;
                    }
                    self.showExternalSuccessMessage(false);
                    self.showInternalSuccessMessage(false);
                    if (
                        !self.showExternalDatabaseErrorMessage() &&
                        !self.showInternalDatabaseErrorMessage()
                    ) {
                        showDatabaseError(isExternal, message);
                    }
                }
            );
        };

        // - OctoScale connection test (settings dialog)
        self.octoScaleTestBusy = ko.observable(false);
        self.octoScaleTestSuccess = ko.observable(false);
        self.octoScaleTestFailed = ko.observable(false);
        self.octoScaleTestResultMessage = ko.observable("");

        // - OctoScale firmware verdict. "unknown" is the starting point and is NOT a
        // problem state: it only means nobody has read a version yet, and nothing is
        // blocked on it (the backend fails open the same way, see OctoScaleFirmware.py).
        self.octoScaleFirmwareStatus = ko.observable("unknown");
        self.octoScaleFirmwareVersion = ko.observable(null);
        self.octoScaleFirmwareRequired = ko.observable(null);
        self.octoScaleFirmwareChecking = ko.observable(false);

        // Mirrors firmwareDeviceConfigured in SpoolManager-OctoScale.js: nothing is said
        // about firmware until the backend confirms there is a device to say it about.
        self.octoScaleFirmwareConfigured = ko.observable(false);

        // The single truth the banner and every disabled button read from.
        self.octoScaleFirmwareTooOld = ko.pureComputed(function () {
            return self.octoScaleFirmwareStatus() === "tooOld";
        });

        // No version could be read. Blocks nothing - it exists so a silent panel has an
        // explanation, which is what a switched-off device otherwise looks like.
        self.octoScaleFirmwareUnverified = ko.pureComputed(function () {
            return (
                self.octoScaleFirmwareConfigured() === true &&
                self.octoScaleFirmwareStatus() === "unknown"
            );
        });

        /**
         * Take the OctoScale firmware check result.
         *
         * @param {Object} responseData - Server response.
         */
        var applyFirmwareVerdict = function (responseData) {
            if (responseData == null) {
                return;
            }
            var status = responseData.firmwareStatus || responseData.status;
            if (status) {
                self.octoScaleFirmwareStatus(status);
            }
            self.octoScaleFirmwareVersion(responseData.firmwareVersion || null);
            self.octoScaleFirmwareRequired(responseData.requiredVersion || null);
            // Only the status endpoint reports these; testConnection does not, and there
            // the user just proved there is a device by testing it.
            if (responseData.enabled != null) {
                self.octoScaleFirmwareConfigured(
                    responseData.enabled === true && responseData.configured === true
                );
            }
        };

        /** Tests the OctoScale address from the dialog. */
        self.testOctoScaleConnection = function () {
            self.octoScaleTestSuccess(false);
            self.octoScaleTestFailed(false);
            self.octoScaleTestResultMessage("");
            self.octoScaleTestBusy(true);

            // the URL comes from the input field, so an address can be tested before it is saved
            self.apiClient.testOctoScaleConnection(
                self.pluginSettings.octoScaleUrl(),
                function (responseData) {
                    self.octoScaleTestBusy(false);
                    if (responseData && responseData.success === true) {
                        self.octoScaleTestSuccess(true);
                        self.octoScaleTestResultMessage(
                            responseData.version ? "(" + responseData.version + ")" : ""
                        );
                        // A too-old device still answered, so this stays a successful
                        // connection - the firmware banner below says what is wrong.
                        applyFirmwareVerdict(responseData);
                    } else {
                        self.octoScaleTestFailed(true);
                        self.octoScaleTestResultMessage(
                            responseData && responseData.error
                                ? responseData.error
                                : gettext("Connection failed.")
                        );
                        // An address that does not answer tells us nothing about its
                        // firmware, so the verdict goes back to "unknown" rather than
                        // keeping a verdict measured on some earlier device.
                        //
                        // octoScaleFirmwareConfigured is left alone on purpose: the failed
                        // test already shows its own error right here, and flipping this
                        // would stack a second "not verified" line underneath saying the
                        // same thing in weaker words.
                        self.octoScaleFirmwareStatus("unknown");
                        self.octoScaleFirmwareVersion(null);
                    }
                }
            );
        };

        /**
         * Reads the verdict the backend already holds. Called when the settings dialog
         * opens; recheck=true is the "Re-check" button, which is the way back for a device
         * that was switched on after OctoPrint had already started.
         */
        self.refreshOctoScaleFirmwareStatus = function (recheck) {
            if (self.apiClient == null) {
                return;
            }
            self.octoScaleFirmwareChecking(true);
            self.apiClient.getOctoScaleFirmwareStatus(
                recheck === true,
                function (responseData) {
                    self.octoScaleFirmwareChecking(false);
                    applyFirmwareVerdict(responseData);
                }
            );
        };

        /** Asks the OctoScale for its firmware version again. */
        self.recheckOctoScaleFirmware = function () {
            self.refreshOctoScaleFirmwareStatus(true);
        };

        // Collapsed by default - purely a "what does each format actually write" reference
        // under the NFC tag format capacity table, no persistence needed.
        self.nfcFormatFieldsExpanded = ko.observable(false);

        // Same idea for the reading side: which vendor tags can be read and which fields
        // come off them. Kept separate from the writing reference above because the two
        // answer different questions - what we put on a tag vs. what we can get off one.
        self.vendorTagFormatsExpanded = ko.observable(false);

        // Vendor keys for the tag formats protected by a manufacturer secret. Stored as one
        // settings dict, so each field is a plain observable here and they are folded back
        // into the dict on save (see onSettingsBeforeSave below).
        //
        // The saved values are admin-restricted and never sent back to the browser, so these
        // fields start empty even when a key is stored. That is why the status line next to
        // them matters: without it "empty field" and "no key saved" look identical.
        self.octoScaleTagKeyBambuSalt = ko.observable("");
        self.octoScaleTagKeyStatuses = ko.observable({});

        /**
         * Status text of a vendor tag key.
         *
         * @param {string} keyName - Key name.
         * @returns {string} Text.
         */
        self.octoScaleTagKeyStatusText = function (keyName) {
            var status = (self.octoScaleTagKeyStatuses() || {})[keyName];
            if (status === "ok") {
                return gettext("Key stored and valid.");
            }
            if (status === "invalid") {
                // The case this whole status line exists for: a typo otherwise looks exactly
                // like an empty field, because both end in a parser that stays silent.
                return gettext(
                    gettext(
                        "The stored key does not match the expected checksum - probably a typo. This format stays switched off."
                    )
                );
            }
            return gettext("No key stored - this format stays switched off.");
        };

        /**
         * CSS class for the status of a vendor tag key.
         *
         * @param {string} keyName - Key name.
         * @returns {string} Class.
         */
        self.octoScaleTagKeyStatusCss = function (keyName) {
            var status = (self.octoScaleTagKeyStatuses() || {})[keyName];
            return {
                "text-success": status === "ok",
                "text-error": status === "invalid",
                "muted": status !== "ok" && status !== "invalid"
            };
        };

        /** Loads which vendor tag keys are stored. */
        self.loadOctoScaleTagKeyStatus = function () {
            if (!self.apiClient) {
                return;
            }
            self.apiClient.getOctoScaleTagKeyStatus(function (responseData) {
                if (responseData && responseData.success === true) {
                    self.octoScaleTagKeyStatuses(responseData.statuses || {});
                }
            });
        };

        self.spoolmanDbRefreshBusy = ko.observable(false);
        self.spoolmanDbRefreshResult = ko.observable(null);
        /** Loads the state of the cached SpoolmanDB data. */
        self.refreshSpoolmanDbStatus = function () {
            if (
                !self.pluginSettings ||
                !self.pluginSettings.spoolmanDbEnabled ||
                self.pluginSettings.spoolmanDbEnabled() !== true
            ) {
                self.spoolmanDbRefreshResult(null);
                return;
            }
            self.apiClient.getSpoolmanDbVendors(function (response) {
                self.spoolmanDbRefreshResult(
                    response && response.cache ? response.cache : response
                );
            });
        };
        /** Downloads the SpoolmanDB data again. */
        self.refreshSpoolmanDb = function () {
            self.spoolmanDbRefreshBusy(true);
            self.spoolmanDbRefreshResult(null);
            self.apiClient.refreshSpoolmanDb(function (response) {
                self.spoolmanDbRefreshBusy(false);
                self.spoolmanDbRefreshResult(
                    response && response.cache ? response.cache : response
                );
            });
        };

        self.tigerTagIdsRefreshBusy = ko.observable(false);
        self.tigerTagIdsRefreshResult = ko.observable(null);
        /** Loads the state of the cached TigerTag id tables. */
        self.refreshTigerTagIdsStatus = function () {
            if (
                !self.pluginSettings ||
                !self.pluginSettings.tigerTagIdsAutoUpdateEnabled ||
                self.pluginSettings.tigerTagIdsAutoUpdateEnabled() !== true
            ) {
                self.tigerTagIdsRefreshResult(null);
                return;
            }
            self.apiClient.getTigerTagIdsStatus(function (response) {
                self.tigerTagIdsRefreshResult(
                    response && response.status ? response.status : response
                );
            });
        };
        /** Downloads the TigerTag id tables again. */
        self.refreshTigerTagIds = function () {
            self.tigerTagIdsRefreshBusy(true);
            self.tigerTagIdsRefreshResult(null);
            self.apiClient.refreshTigerTagIds(function (response) {
                self.tigerTagIdsRefreshBusy(false);
                self.tigerTagIdsRefreshResult(
                    response && response.status ? response.status : response
                );
            });
        };

        /**
         * The external database in the dialog, to name it in a question.
         *
         * @returns {string} Its name as HTML.
         */
        var externalDatabaseName = function () {
            return (
                "<b>" +
                SPOOLMANAGER_DIALOGS.escapeHtml(self.pluginSettings.databaseName()) +
                "</b>"
            );
        };

        /**
         * Deletes all spools and templates in a database after asking.
         *
         * @param {string} databaseType - `internal` or `external`.
         */
        self.deleteDatabaseAction = function (databaseType) {
            var isExternal = databaseType == "external";
            SPOOLMANAGER_DIALOGS.confirmDanger({
                title: gettext("Delete spools"),
                message: isExternal
                    ? _.sprintf(
                          gettext(
                              "All spools and templates in the external database %(database)s will be deleted, also for every other OctoPrint using it. This cannot be undone."
                          ),
                          {database: externalDatabaseName()}
                      )
                    : gettext(
                          "All spools and templates in the local database will be deleted. This cannot be undone."
                      ),
                question: gettext("Do you really want to delete them?"),
                cancel: gettext("Keep spools"),
                proceed: gettext("Delete spools")
            }).then(function (confirmed) {
                if (confirmed != true) {
                    return;
                }
                var databaseSettings = self.buildDatabaseSettings();
                databaseSettings.useExternal = isExternal;
                self.resetDatabaseMessages();
                self.databaseBusy(true);

                self.apiClient.callDeleteDatabase(
                    databaseType,
                    databaseSettings,
                    function (responseData) {
                        var metaData = responseData && responseData.metadata;
                        finishDatabaseAction(
                            isExternal,
                            !!metaData,
                            metaData
                                ? _.sprintf(
                                      ngettext(
                                          "Deleted %(count)s spool.",
                                          "Deleted %(count)s spools.",
                                          metaData.deletedSpoolCount
                                      ),
                                      {count: metaData.deletedSpoolCount}
                                  )
                                : gettext(
                                      "Deleting failed. See octoprint.log for details."
                                  )
                        );
                    }
                );
            });
        };

        // Why the local spools cannot be copied into the database in the dialog. Spools in
        // it are a reason without a connection test as well.
        self.copyProblem = ko.pureComputed(function () {
            var settings = ko.toJSON(self.buildDatabaseSettings());
            var externalSpools =
                externalNumbersOf() == settings
                    ? Number(self.databaseMetaData.externalSpoolItemCount())
                    : 0;
            if (
                self.pluginSettings.useExternal() != true ||
                !(self.showExternalSuccessMessage() || externalSpools > 0)
            ) {
                return "";
            }
            return spoolManagerExtendedCopyProblem({
                localSpools: self.databaseMetaData.localSpoolItemCount(),
                localScheme: self.databaseMetaData.localSchemeVersionFromDatabaseModel(),
                pluginScheme: self.databaseMetaData.schemeVersionFromPlugin(),
                externalSpools: externalSpools
            });
        });

        /** Copies all spools from the internal into the external database after asking. */
        self.copySpools = function () {
            SPOOLMANAGER_DIALOGS.confirm({
                title: gettext("Copy spools from internal database"),
                message: _.sprintf(
                    gettext(
                        "All spools and templates of the local database are copied into the external database %(database)s. They keep their numbers."
                    ),
                    {database: externalDatabaseName()}
                ),
                question: gettext("Do you want to copy them?"),
                cancel: gettext("Cancel"),
                proceed: gettext("Copy spools")
            }).then(function (confirmed) {
                if (confirmed != true) {
                    return;
                }
                self.resetDatabaseMessages();
                self.databaseBusy(true);
                self.apiClient.callCopyDatabase(
                    self.buildDatabaseSettings(),
                    function (responseData) {
                        var copyResult = (responseData && responseData.metadata) || {};
                        var success = copyResult.success == true;
                        finishDatabaseAction(
                            true,
                            success,
                            success
                                ? _.sprintf(
                                      ngettext(
                                          "Copied %(count)s spool.",
                                          "Copied %(count)s spools.",
                                          copyResult.copySpoolCount
                                      ),
                                      {count: copyResult.copySpoolCount}
                                  )
                                : gettext(
                                      "Copying failed. See octoprint.log for details."
                                  )
                        );
                    }
                );
            });
        };

        // - external database scheme upgrade (issue #30/#49 follow-up: scheme V8, auto-upgrade only runs for local SQLite)
        self.isExternalSchemeOutdated = ko.pureComputed(function () {
            if (self.pluginSettings.useExternal() != true) {
                return false;
            }
            var externalVersion = Number(
                self.databaseMetaData.externalSchemeVersionFromDatabaseModel()
            );
            var pluginVersion = Number(self.databaseMetaData.schemeVersionFromPlugin());
            return (
                isNaN(externalVersion) == false &&
                isNaN(pluginVersion) == false &&
                externalVersion < pluginVersion
            );
        });
        // - local SQLite scheme upgrade: the auto-upgrade normally runs at startup, but if the local
        //   database file was restored/replaced at an old scheme version the user needs a way to re-trigger it
        self.isLocalSchemeOutdated = ko.pureComputed(function () {
            if (self.pluginSettings.useExternal() == true) {
                return false;
            }
            var localVersion = Number(
                self.databaseMetaData.localSchemeVersionFromDatabaseModel()
            );
            var pluginVersion = Number(self.databaseMetaData.schemeVersionFromPlugin());
            return (
                isNaN(localVersion) == false &&
                isNaN(pluginVersion) == false &&
                localVersion < pluginVersion
            );
        });
        self.isSelectedSchemeOutdated = ko.pureComputed(function () {
            return (
                self.isExternalSchemeOutdated() == true ||
                self.isLocalSchemeOutdated() == true
            );
        });
        // The upgrade always works on the database in use. The radio may show the other
        // one before the settings are saved - upgrading from there hit the database in use
        // instead, so the button is only offered when the selection is the one in use.
        self.isSelectedDatabaseInUse = ko.pureComputed(function () {
            var selectedDatabase =
                self.pluginSettings.useExternal() == true ? "external" : "internal";
            return self.databaseMetaData.activeDatabase() == selectedDatabase;
        });
        self.isSchemeUpgradeAvailable = ko.pureComputed(function () {
            return (
                self.isSelectedSchemeOutdated() == true &&
                self.isSelectedDatabaseInUse() == true
            );
        });
        self.isSchemeUpgradeAfterSave = ko.pureComputed(function () {
            return (
                self.isSelectedSchemeOutdated() == true &&
                self.isSelectedDatabaseInUse() == false
            );
        });
        self.schemeUpgradeInProgress = ko.observable(false);
        self.schemeUpgradeResultText = ko.observable("");

        /**
         * Downloads a URL and resolves only when the browser received a non-empty file.
         * Rejects (so callers can abort) on HTTP error or an empty response body.
         * Shared by the scheme-upgrade flow and the pre-import backup flow.
         */
        self.downloadBackupFile = function (url, downloadFileName) {
            return fetch(url)
                .then(function (response) {
                    if (response.ok == false) {
                        return response.text().then(function (text) {
                            throw new Error(
                                text ||
                                    _.sprintf(
                                        gettext(
                                            "Backup download failed (HTTP %(status)s)"
                                        ),
                                        {status: response.status}
                                    )
                            );
                        });
                    }
                    return response.blob();
                })
                .then(function (blob) {
                    if (blob == null || blob.size == 0) {
                        throw new Error(
                            gettext(
                                "Backup download failed (empty file), operation aborted."
                            )
                        );
                    }
                    var link = document.createElement("a");
                    link.href = URL.createObjectURL(blob);
                    link.download = downloadFileName;
                    document.body.appendChild(link);
                    link.click();
                    document.body.removeChild(link);
                    URL.revokeObjectURL(link.href);
                });
        };

        /**
         * Downloads a dump of the external MySQL / MariaDB database in use.
         *
         * @returns {Promise} Settled like that of downloadBackupFile.
         */
        var downloadDatabaseDump = function () {
            var now = new Date();
            /**
             * Pad a number below ten with a leading zero.
             *
             * @param {number} value - Number to pad.
             * @returns {string} Two-digit number.
             */
            var pad = function (value) {
                return (value < 10 ? "0" : "") + value;
            };
            var dumpFileName =
                "SpoolManager-mysql-backup-" +
                now.getFullYear() +
                pad(now.getMonth() + 1) +
                pad(now.getDate()) +
                "-" +
                pad(now.getHours()) +
                pad(now.getMinutes()) +
                ".sql";
            return self.downloadBackupFile(
                self.apiClient.getDatabaseDumpExportUrl(),
                dumpFileName
            );
        };

        /** Downloads a dump of the external database, or shows why that failed. */
        self.downloadDatabaseDumpAction = function () {
            self.showExternalDatabaseErrorMessage(false);
            // The test still counts for copying, only its message goes.
            self.databaseSuccessMessage("");
            self.databaseBusy(true);
            downloadDatabaseDump()
                .catch(function (error) {
                    showDatabaseError(true, error.message);
                })
                .then(function () {
                    self.databaseBusy(false);
                });
        };

        /**
         * Creates the pre-import safety backup of the ACTIVE database and downloads it, then calls
         * onReady(). The MANDATORY backup (.db/.sql) must download successfully or the import is
         * aborted via onError(message). OPTIONAL backups (.csv) are best-effort: a failed optional
         * download is logged but does NOT block the import (browsers can throttle multiple
         * auto-downloads). See the createImportBackup route.
         */
        self.runPreImportBackupThenImport = function (onReady, onError) {
            self.apiClient.callCreateImportBackup(function (success, data) {
                if (success != true) {
                    var msg = gettext("Backup before import failed.");
                    if (
                        data != null &&
                        data.responseText != null &&
                        data.responseText != ""
                    ) {
                        msg = data.responseText;
                    }
                    onError(msg);
                    return;
                }
                var mandatoryFile = data != null ? data["mandatoryBackupFile"] : null;
                var optionalFiles =
                    data != null && data["optionalBackupFiles"]
                        ? data["optionalBackupFiles"]
                        : [];
                if (mandatoryFile == null || mandatoryFile == "") {
                    onError(gettext("No backup was created, import aborted."));
                    return;
                }

                // 1) download the mandatory backup - failure aborts the import
                self.downloadBackupFile(
                    self.apiClient.getDatabaseBackupDownloadUrl(mandatoryFile),
                    mandatoryFile
                )
                    .then(function () {
                        // 2) best-effort: download optional backups, ignoring their failures.
                        // Chained sequentially with a small gap so browsers don't drop the second download.
                        var chain = Promise.resolve();
                        optionalFiles.forEach(function (fileName) {
                            chain = chain
                                .then(function () {
                                    return new Promise(function (resolve) {
                                        setTimeout(resolve, 300);
                                    });
                                })
                                .then(function () {
                                    return self.downloadBackupFile(
                                        self.apiClient.getDatabaseBackupDownloadUrl(
                                            fileName
                                        ),
                                        fileName
                                    );
                                })
                                .catch(function (optError) {
                                    if (window.console) {
                                        console.warn(
                                            "Optional backup download failed (import continues):",
                                            fileName,
                                            optError
                                        );
                                    }
                                });
                        });
                        return chain;
                    })
                    .then(function () {
                        onReady();
                    })
                    .catch(function (error) {
                        // only the mandatory download reaches here (optional errors are swallowed above)
                        onError(
                            "" + (error != null && error.message ? error.message : error)
                        );
                    });
            });
        };

        /** Upgrades the database scheme after a backup. */
        self.upgradeDatabaseSchemeAction = function () {
            var isExternal = self.pluginSettings.useExternal() == true;
            var confirmMessage = isExternal
                ? gettext(
                      "A SQL dump backup is downloaded first. " +
                          "If the backup download fails, the upgrade is aborted."
                  )
                : gettext(
                      "A copy of the database file is downloaded first. " +
                          "If the backup download fails, the upgrade is aborted."
                  );

            SPOOLMANAGER_DIALOGS.confirm({
                title: isExternal
                    ? gettext("Upgrade external database scheme")
                    : gettext("Upgrade local database scheme"),
                message: confirmMessage,
                question: gettext("Upgrade the database scheme now?"),
                cancel: gettext("Cancel"),
                proceed: gettext("Upgrade")
            }).then(function (confirmed) {
                if (confirmed != true) {
                    return;
                }
                self._runDatabaseSchemeUpgrade(isExternal);
            });
        };

        // Actual upgrade routine, split off so the confirmation above can stay asynchronous.
        /**
         * Upgrade the database schema after downloading a backup.
         *
         * @param {boolean} isExternal - Whether the external database is upgraded.
         */
        self._runDatabaseSchemeUpgrade = function (isExternal) {
            self.resetDatabaseMessages();
            self.schemeUpgradeResultText("");
            self.schemeUpgradeInProgress(true);

            /**
             * Show the numbers that come with the result, but not the message of a
             * connection test: nobody tested it.
             *
             * @param {Object} [responseData] - Server response.
             */
            var showNumbers = function (responseData) {
                if (responseData == null || responseData["metadata"] == null) {
                    return;
                }
                self.handleDatabaseMetaDataResponse(responseData);
                self.showExternalSuccessMessage(false);
                self.showInternalSuccessMessage(false);
            };

            /**
             * Show the result of the schema upgrade.
             *
             * @param {Object} responseData - Server response.
             */
            var handleUpgradeResponse = function (responseData) {
                self.schemeUpgradeInProgress(false);
                var result = responseData != null ? responseData["result"] : null;
                if (result != null && result["success"] == true) {
                    self.schemeUpgradeResultText(
                        _.sprintf(
                            gettext(
                                "Database scheme upgraded to version %(version)s. The backup was downloaded."
                            ),
                            {version: result["toVersion"]}
                        )
                    );
                    showNumbers(responseData);
                    // a full reload makes sure all cached viewmodels (sidebar, dialogs) pick up the repaired database
                    SPOOLMANAGER_DIALOGS.confirm({
                        title: gettext("Database scheme upgraded"),
                        message: _.sprintf(
                            gettext(
                                "The database scheme was upgraded to version %(version)s."
                            ),
                            {
                                version: SPOOLMANAGER_DIALOGS.escapeHtml(
                                    result["toVersion"]
                                )
                            }
                        ),
                        question: gettext("A page reload is recommended. Reload now?"),
                        cancel: gettext("Later"),
                        proceed: gettext("Reload now")
                    }).then(function (reloadConfirmed) {
                        if (reloadConfirmed == true) {
                            location.reload();
                        }
                    });
                    return;
                } else {
                    var errorMessage =
                        result != null && result["errorMessage"] != null
                            ? result["errorMessage"]
                            : gettext(
                                  "Scheme upgrade failed. See octoprint.log for details."
                              );
                    self.showExternalDatabaseErrorMessage(true);
                    self.externalDatabaseErrorMessage(errorMessage);
                }
                showNumbers(responseData);
            };

            // shared helper (self.downloadBackupFile): downloads a URL, rejects on empty/failed download
            var downloadBackupFile = self.downloadBackupFile;

            /**
             * Stop the upgrade because the backup download failed.
             *
             * @param {*} error - Error.
             */
            var handleDownloadError = function (error) {
                self.schemeUpgradeInProgress(false);
                self.showExternalDatabaseErrorMessage(true);
                self.externalDatabaseErrorMessage(
                    "" + (error != null && error.message ? error.message : error)
                );
            };

            // local SQLite: create the .db backup on the server, download it, and only then migrate.
            // If the backup creation or download fails, the migration is aborted (same guarantee as external).
            if (isExternal == false) {
                self.apiClient.callCreateDatabaseBackup(function (backupResponse) {
                    var backupFileName =
                        backupResponse != null ? backupResponse["backupFileName"] : null;
                    if (backupFileName == null) {
                        handleDownloadError(
                            new Error(
                                gettext(
                                    "Could not create the database backup, upgrade aborted."
                                )
                            )
                        );
                        return;
                    }
                    downloadBackupFile(
                        self.apiClient.getDatabaseBackupDownloadUrl(backupFileName),
                        backupFileName
                    )
                        .then(function () {
                            // backup is on disk and downloaded, run the migration (no second backup)
                            self.apiClient.callUpgradeDatabaseScheme(
                                {backupDownloaded: true, useExternal: false},
                                handleUpgradeResponse
                            );
                        })
                        .catch(handleDownloadError);
                });
                return;
            }

            // external: download the backup dump; the migration only starts after a successful download
            downloadDatabaseDump()
                .then(function () {
                    // backup is on disk, run the migration
                    self.apiClient.callUpgradeDatabaseScheme(
                        {backupDownloaded: true, useExternal: true},
                        handleUpgradeResponse
                    );
                })
                .catch(handleDownloadError);
        };

        // - Migration from a previous "SpoolManager" install (before the rename).
        // Split in two: the database dialog copies files, the settings dialog compares
        // values field by field. Each button does exactly one thing.
        self.legacyDatabasePreview = ko.observable(null);
        self.legacyDatabaseFiles = ko.observableArray([]);
        self.legacySettingsRows = ko.observableArray([]);

        self.legacyDatabaseRemainingWeightText = ko.pureComputed(function () {
            var preview = self.legacyDatabasePreview();
            if (preview == null || preview.totalRemainingWeight == null) {
                return "";
            }
            return Math.round(preview.totalRemainingWeight * 100) / 100 + " g";
        });

        /**
         * Format a file size in B, KB or MB.
         *
         * @param {number} bytes - Size.
         * @returns {string} Size text.
         */
        var formatFileSize = function (bytes) {
            if (bytes == null) {
                return "";
            }
            if (bytes < 1024) {
                return bytes + " B";
            }
            if (bytes < 1024 * 1024) {
                return Math.round(bytes / 1024) + " KB";
            }
            return Math.round((bytes / (1024 * 1024)) * 10) / 10 + " MB";
        };

        // Both dialogs keep their selection as an observable ON each row (checked: selected).
        // A data-bind that CALLS a function with an argument inside a table-based foreach
        // loses its binding context once the row template is cloned - see the note on
        // readTagImportRows in SpoolManager-EditSpoolDialog.js.
        self.legacyDatabaseAllSelected = ko.pureComputed(function () {
            var rows = self.legacyDatabaseFiles();
            if (rows.length === 0) {
                return false;
            }
            return rows.every(function (row) {
                return row.selected() === true;
            });
        });

        /** Ticks every file of the old SpoolManager to copy. */
        self.selectAllLegacyFiles = function () {
            self.legacyDatabaseFiles().forEach(function (row) {
                row.selected(true);
            });
        };

        /** Unticks every file of the old SpoolManager. */
        self.deselectAllLegacyFiles = function () {
            self.legacyDatabaseFiles().forEach(function (row) {
                row.selected(false);
            });
        };

        /** Ticks or unticks every file of the old SpoolManager. */
        self.toggleAllLegacyFiles = function () {
            if (self.legacyDatabaseAllSelected()) {
                self.deselectAllLegacyFiles();
            } else {
                self.selectAllLegacyFiles();
            }
            return true;
        };

        self.legacySettingsAllSelected = ko.pureComputed(function () {
            var rows = self.legacySettingsRows();
            if (rows.length === 0) {
                return false;
            }
            return rows.every(function (row) {
                return row.selected() === true;
            });
        });

        /** Ticks every setting of the old SpoolManager to adopt. */
        self.selectAllLegacySettings = function () {
            self.legacySettingsRows().forEach(function (row) {
                row.selected(true);
            });
        };

        /** Unticks every setting of the old SpoolManager. */
        self.deselectAllLegacySettings = function () {
            self.legacySettingsRows().forEach(function (row) {
                row.selected(false);
            });
        };

        /** Ticks or unticks every setting of the old SpoolManager. */
        self.toggleAllLegacySettings = function () {
            if (self.legacySettingsAllSelected()) {
                self.deselectAllLegacySettings();
            } else {
                self.selectAllLegacySettings();
            }
            return true;
        };

        /**
         * "no thanks" from the banner. Anyone who was already running this plugin when it
         * was renamed still has a plugins.SpoolManager block, so there is genuinely
         * something migratable - they just do not want it, and saying so has to stick.
         */
        self.dismissLegacyMigrationAction = function () {
            self.legacyMigrationPending(false);
            self.apiClient.callDismissLegacyMigration(function () {});
        };

        ////////////////////////////////////////////////////////////// database dialog

        /** Opens the database migration dialog with a preview of the old spools. */
        self.migrateFromLegacyAction = function () {
            self.resetDatabaseMessages();
            self.legacyMigrationInProgress(true);
            self.apiClient.callLegacyDatabasePreview(function (responseData) {
                self.legacyMigrationInProgress(false);
                if (responseData == null) {
                    self.showExternalDatabaseErrorMessage(true);
                    self.externalDatabaseErrorMessage(
                        gettext(
                            "Could not read the previous installation. See octoprint.log for details."
                        )
                    );
                    return;
                }
                self.legacyDatabasePreview(responseData["preview"] || null);
                // frozen at open time, not a live computed - the dialog must not re-render
                // underneath the user while they are ticking boxes
                var files = (responseData["files"] || []).map(function (file) {
                    return {
                        name: file.name,
                        kind: file.kind,
                        sizeText: formatFileSize(file.size),
                        selected: ko.observable(file.preselected === true)
                    };
                });
                self.legacyDatabaseFiles(files);
                $("#spmx-dialog_legacy_database").modal("show");
            });
        };

        /** Closes the database migration dialog. */
        self.closeLegacyDatabaseDialog = function () {
            $("#spmx-dialog_legacy_database").modal("hide");
        };

        /** Copies the ticked files of the old SpoolManager. */
        self.applySelectedLegacyFiles = function () {
            var fileNames = self
                .legacyDatabaseFiles()
                .filter(function (row) {
                    return row.selected() === true;
                })
                .map(function (row) {
                    return row.name;
                });

            if (fileNames.length === 0) {
                // nothing ticked is a legitimate "actually, not now", not an error
                self.closeLegacyDatabaseDialog();
                return;
            }

            self.closeLegacyDatabaseDialog();
            self._runLegacyMigration(false, fileNames);
        };

        // Actual copy call, split off so both the initial run and the
        // "overwrite existing database" retry can reuse it.
        /**
         * Migrate the data of the previous SpoolManager install.
         *
         * @param {boolean} overwriteExisting - Replace existing spools.
         * @param {Array<string>} fileNames - Files to migrate.
         */
        self._runLegacyMigration = function (overwriteExisting, fileNames) {
            self.resetDatabaseMessages();
            self.legacyMigrationInProgress(true);

            self.apiClient.callMigrateFromLegacySpoolManager(
                {overwriteExisting: overwriteExisting, fileNames: fileNames},
                function (responseData) {
                    self.legacyMigrationInProgress(false);
                    var result = responseData != null ? responseData["result"] : null;

                    // the new install already owns a database with spools - ask first
                    if (result != null && result["conflict"] == true) {
                        SPOOLMANAGER_DIALOGS.confirmDanger({
                            title: gettext("Replace existing database?"),
                            message: gettext(
                                "This installation already has its own database with " +
                                    "spools in it. Migrating replaces it with the database " +
                                    "from the previous SpoolManager install."
                            ),
                            question: gettext("Replace the existing database?"),
                            cancel: gettext("Cancel"),
                            proceed: gettext("Replace")
                        }).then(function (overwriteConfirmed) {
                            if (overwriteConfirmed != true) {
                                return;
                            }
                            self._runLegacyMigration(true, fileNames);
                        });
                        return;
                    }

                    if (result != null && result["success"] == true) {
                        var resultText = _.sprintf(
                            gettext(
                                "Migration finished: %(count)s file(s) copied. The previous installation was left unchanged."
                            ),
                            {count: result["copiedFiles"]}
                        );
                        if (result["schemeUpgradeNeeded"] == true) {
                            resultText +=
                                " " +
                                gettext(
                                    "The migrated database uses an older scheme - please " +
                                        "run the database scheme upgrade above."
                                );
                        }
                        self.legacyMigrationResultText(resultText);
                        self.legacyDatabaseUndoAvailable(true);
                        self.legacyMigrationPending(false);

                        // a full reload makes sure sidebar/dialogs pick up the migrated database
                        SPOOLMANAGER_DIALOGS.confirm({
                            title: gettext("Migration finished"),
                            message: SPOOLMANAGER_DIALOGS.escapeHtml(resultText),
                            question: gettext(
                                "A page reload is recommended. Reload now?"
                            ),
                            cancel: gettext("Later"),
                            proceed: gettext("Reload now")
                        }).then(function (reloadConfirmed) {
                            if (reloadConfirmed == true) {
                                location.reload();
                            }
                        });
                        return;
                    }

                    var errorMessage =
                        result != null && result["errorMessage"] != null
                            ? result["errorMessage"]
                            : gettext("Migration failed. See octoprint.log for details.");
                    self.showExternalDatabaseErrorMessage(true);
                    self.externalDatabaseErrorMessage(errorMessage);
                }
            );
        };

        ////////////////////////////////////////////////////////////// settings dialog

        /** Opens the settings migration dialog with both plugins side by side. */
        self.showLegacySettingsDialog = function () {
            self.resetDatabaseMessages();
            self.legacyMigrationInProgress(true);
            self.apiClient.callLegacySettingsComparison(function (responseData) {
                self.legacyMigrationInProgress(false);
                if (responseData == null) {
                    self.showExternalDatabaseErrorMessage(true);
                    self.externalDatabaseErrorMessage(
                        gettext(
                            "Could not read the previous settings. See octoprint.log for details."
                        )
                    );
                    return;
                }
                // differing values are preselected: taking over settings that already
                // match should not require unticking a screenful of identical rows
                var rows = (responseData["rows"] || []).map(function (row) {
                    return {
                        key: row.key,
                        legacyValueText: row.legacyValueText,
                        legacyIsDefault: row.legacyIsDefault,
                        currentValueText: row.currentValueText,
                        currentIsDefault: row.currentIsDefault,
                        differs: row.differs,
                        selected: ko.observable(row.differs === true)
                    };
                });
                self.legacySettingsRows(rows);
                $("#spmx-dialog_legacy_settings").modal("show");
            });
        };

        /** Closes the settings migration dialog. */
        self.closeLegacySettingsDialog = function () {
            $("#spmx-dialog_legacy_settings").modal("hide");
        };

        /** Adopts the ticked settings of the old SpoolManager. */
        self.applySelectedLegacySettings = function () {
            var keys = self
                .legacySettingsRows()
                .filter(function (row) {
                    return row.selected() === true;
                })
                .map(function (row) {
                    return row.key;
                });

            if (keys.length === 0) {
                self.closeLegacySettingsDialog();
                return;
            }

            self.closeLegacySettingsDialog();
            self.legacyMigrationInProgress(true);
            self.apiClient.callApplyLegacySettings({keys: keys}, function (responseData) {
                self.legacyMigrationInProgress(false);
                var result = responseData != null ? responseData["result"] : null;

                if (result != null && result["success"] == true) {
                    var resultText = _.sprintf(
                        gettext("%(count)s setting(s) migrated from SpoolManager."),
                        {count: result["appliedCount"]}
                    );
                    self.legacyMigrationResultText(resultText);
                    self.legacySettingsUndoAvailable(true);
                    self.legacyMigrationPending(false);

                    SPOOLMANAGER_DIALOGS.confirm({
                        title: gettext("Settings migrated"),
                        message: SPOOLMANAGER_DIALOGS.escapeHtml(resultText),
                        question: gettext("A page reload is recommended. Reload now?"),
                        cancel: gettext("Later"),
                        proceed: gettext("Reload now")
                    }).then(function (reloadConfirmed) {
                        if (reloadConfirmed == true) {
                            location.reload();
                        }
                    });
                    return;
                }

                var errorMessage =
                    result != null && result["errorMessage"] != null
                        ? result["errorMessage"]
                        : gettext(
                              "Could not migrate the settings. See octoprint.log for details."
                          );
                self.showExternalDatabaseErrorMessage(true);
                self.externalDatabaseErrorMessage(errorMessage);
            });
        };

        ////////////////////////////////////////////////////////////// undo

        /**
         * undoKind is "database" or "settings" - the two migrations are undone separately,
         * each from the tab it was started in
         */
        self.undoLegacyDatabaseAction = function () {
            self._undoLegacyMigration(
                "database",
                gettext("Undo database migration"),
                gettext(
                    "Files replaced by the database migration are put back. Files copied " +
                        "into empty slots stay, and the previous installation is untouched " +
                        "either way."
                )
            );
        };

        /** Undoes the last settings migration. */
        self.undoLegacySettingsAction = function () {
            self._undoLegacyMigration(
                "settings",
                gettext("Undo settings migration"),
                gettext(
                    "Settings the migration overwrote are restored to their previous values. " +
                        "Settings that had no value of their own before are removed again."
                )
            );
        };

        /**
         * Ask, then undo the legacy migration.
         *
         * @param {string} undoKind - "database" or "settings".
         * @param {string} title - Dialog title.
         * @param {string} message - Dialog message.
         */
        self._undoLegacyMigration = function (undoKind, title, message) {
            SPOOLMANAGER_DIALOGS.confirmDanger({
                title: title,
                message: message,
                question: gettext("Undo it now?"),
                cancel: gettext("Cancel"),
                proceed: gettext("Undo")
            }).then(function (confirmed) {
                if (confirmed != true) {
                    return;
                }
                self.resetDatabaseMessages();
                self.legacyMigrationInProgress(true);
                self.apiClient.callUndoLegacyMigration(undoKind, function (responseData) {
                    self.legacyMigrationInProgress(false);
                    var result = responseData != null ? responseData["result"] : null;

                    if (result != null && result["success"] == true) {
                        var resultText = _.sprintf(
                            gettext(
                                "Undo finished: %(files)s file(s) and %(settings)s setting(s) restored."
                            ),
                            {
                                files: result["restoredFiles"],
                                settings: result["restoredSettings"]
                            }
                        );
                        self.legacyMigrationResultText(resultText);
                        if (undoKind === "database") {
                            self.legacyDatabaseUndoAvailable(false);
                        } else {
                            self.legacySettingsUndoAvailable(false);
                        }
                        // with nothing migrated any more there really is something left
                        // to migrate again, so the banner comes back
                        if (
                            !self.legacyDatabaseUndoAvailable() &&
                            !self.legacySettingsUndoAvailable()
                        ) {
                            self.legacyMigrationPending(self.legacyMigrationAvailable());
                        }

                        SPOOLMANAGER_DIALOGS.confirm({
                            title: gettext("Undo finished"),
                            message: SPOOLMANAGER_DIALOGS.escapeHtml(resultText),
                            question: gettext(
                                "A page reload is recommended. Reload now?"
                            ),
                            cancel: gettext("Later"),
                            proceed: gettext("Reload now")
                        }).then(function (reloadConfirmed) {
                            if (reloadConfirmed == true) {
                                location.reload();
                            }
                        });
                        return;
                    }

                    var errorMessage =
                        result != null && result["errorMessage"] != null
                            ? result["errorMessage"]
                            : gettext("Undo failed. See octoprint.log for details.");
                    self.showExternalDatabaseErrorMessage(true);
                    self.externalDatabaseErrorMessage(errorMessage);
                });
            });
        };

        // - MySQL dump export/import (Storage tab, external database only)
        self.isExternalMySQL = ko.pureComputed(function () {
            return (
                self.pluginSettings.useExternal() == true &&
                self.pluginSettings.databaseType() == "mysql"
            );
        });
        self.sqlImportMode = ko.observable("append");
        self.sqlDumpFileName = ko.observable();
        self.sqlImportInProgress = ko.observable(false);
        self.sqlImportResultText = ko.observable();
        self.sqlDumpFile = undefined;

        /** URL to export an SQL dump of the database. */
        self.getDatabaseDumpExportUrl = function () {
            return self.apiClient.getDatabaseDumpExportUrl();
        };

        /**
         * Takes the SQL dump file chosen for import.
         *
         * @param {*} data - Binding data.
         * @param {Event} event - Change event of the file input.
         */
        self.sqlDumpFileChanged = function (data, event) {
            var files = event.target.files;
            if (files == null || files.length == 0) {
                self.sqlDumpFileName(undefined);
                self.sqlDumpFile = undefined;
                return;
            }
            self.sqlDumpFileName(files[0].name);
            self.sqlDumpFile = files[0];
        };

        // - local SQLite .db restore (internal database only)
        self.dbRestoreMode = ko.observable("append");
        self.dbRestoreFileName = ko.observable();
        self.dbRestoreInProgress = ko.observable(false);
        self.dbRestoreResultText = ko.observable();
        self.dbRestoreFile = undefined;

        /**
         * Takes the `.db` file chosen for restore.
         *
         * @param {*} data - Binding data.
         * @param {Event} event - Change event of the file input.
         */
        self.dbRestoreFileChanged = function (data, event) {
            var files = event.target.files;
            if (files == null || files.length == 0) {
                self.dbRestoreFileName(undefined);
                self.dbRestoreFile = undefined;
                return;
            }
            self.dbRestoreFileName(files[0].name);
            self.dbRestoreFile = files[0];
        };

        /** Restores the local database from the chosen file after a safety backup. */
        self.performDBRestoreFromUpload = function () {
            if (self.dbRestoreFile === undefined) return;

            self.confirmReplaceIfNeeded(self.dbRestoreMode()).then(function (confirmed) {
                if (confirmed != true) {
                    return;
                }
                self._runDBRestoreFromUpload();
            });
        };

        /** Restore the local database from the uploaded file, after a backup. */
        self._runDBRestoreFromUpload = function () {
            self.resetDatabaseMessages();
            self.dbRestoreResultText(undefined);
            self.dbRestoreInProgress(true);
            self.showLocalBusyIndicator(true);

            /** Send the uploaded database file to the server. */
            var runDbRestore = function () {
                self.apiClient.callImportDatabaseFile(
                    self.dbRestoreFile,
                    self.dbRestoreMode(),
                    function (success, data) {
                        self.dbRestoreInProgress(false);
                        self.showLocalBusyIndicator(false);

                        if (success == true && data != null && data.success == true) {
                            self.handleDatabaseMetaDataResponse(data);
                            self.showInternalSuccessMessage(false);
                            self.dbRestoreResultText(
                                _.sprintf(
                                    gettext(
                                        "Database file restore successful: %(count)s spool(s) (%(mode)s)."
                                    ),
                                    {
                                        count: data.importedSpoolCount,
                                        mode: self.dbRestoreMode()
                                    }
                                )
                            );
                            self.spoolItemTableHelper.reloadItems();
                            // a replace swaps the whole db file - a reload makes cached viewmodels pick it up
                            if (self.dbRestoreMode() == "replace") {
                                SPOOLMANAGER_DIALOGS.confirm({
                                    title: gettext("Database file restored"),
                                    message: gettext(
                                        "The database file was restored successfully."
                                    ),
                                    question: gettext(
                                        "A page reload is recommended. Reload now?"
                                    ),
                                    cancel: gettext("Later"),
                                    proceed: gettext("Reload now")
                                }).then(function (reloadConfirmed) {
                                    if (reloadConfirmed == true) {
                                        location.reload();
                                    }
                                });
                            }
                        } else {
                            var errorMessage = gettext("Database file restore failed.");
                            if (data != null && data.errorMessage != null) {
                                errorMessage = data.errorMessage;
                            } else if (
                                data != null &&
                                data.responseText != null &&
                                data.responseText != ""
                            ) {
                                errorMessage = data.responseText;
                            }
                            self.showInternalDatabaseErrorMessage(true);
                            self.internalDatabaseErrorMessage(errorMessage);
                        }
                    }
                );
            };

            // create + download the pre-import backup first; only restore after it succeeded
            self.runPreImportBackupThenImport(runDbRestore, function (errorMessage) {
                self.dbRestoreInProgress(false);
                self.showLocalBusyIndicator(false);
                self.showInternalDatabaseErrorMessage(true);
                self.internalDatabaseErrorMessage(
                    _.sprintf(gettext("Restore aborted - %(error)s"), {
                        error: errorMessage
                    })
                );
            });
        };

        /** Imports the chosen SQL dump after a safety backup. */
        self.performSQLImportFromUpload = function () {
            if (self.sqlDumpFile === undefined) return;

            self.confirmReplaceIfNeeded(self.sqlImportMode()).then(function (confirmed) {
                if (confirmed != true) {
                    return;
                }
                self._runSQLImportFromUpload();
            });
        };

        /** Import the uploaded SQL dump into the external database, after a backup. */
        self._runSQLImportFromUpload = function () {
            self.resetDatabaseMessages();
            self.sqlImportResultText(undefined);
            self.sqlImportInProgress(true);
            self.showExternalBusyIndicator(true);

            /** Send the uploaded SQL dump to the server. */
            var runSqlImport = function () {
                self.apiClient.callImportDatabaseDump(
                    self.sqlDumpFile,
                    self.sqlImportMode(),
                    function (responseData) {
                        self.sqlImportInProgress(false);
                        self.showExternalBusyIndicator(false);

                        if (responseData != null && responseData.success == true) {
                            self.handleDatabaseMetaDataResponse(responseData);
                            // show a dedicated import result instead of the generic connection message
                            self.showExternalSuccessMessage(false);
                            self.sqlImportResultText(
                                _.sprintf(
                                    gettext(
                                        "Database dump import successful: %(count)s spools imported (%(mode)s)."
                                    ),
                                    {
                                        count: responseData.importedSpoolCount,
                                        mode: self.sqlImportMode()
                                    }
                                )
                            );
                            self.spoolItemTableHelper.reloadItems();
                        } else {
                            var errorMessage = gettext("Database dump import failed.");
                            if (
                                responseData != null &&
                                responseData.errorMessage != null
                            ) {
                                errorMessage = responseData.errorMessage;
                            } else if (
                                responseData != null &&
                                responseData.responseText != null
                            ) {
                                errorMessage = responseData.responseText;
                            }
                            self.showExternalDatabaseErrorMessage(true);
                            self.externalDatabaseErrorMessage(errorMessage);
                        }
                    }
                );
            };

            // create + download the pre-import backup first; only import after it succeeded
            self.runPreImportBackupThenImport(runSqlImport, function (errorMessage) {
                self.sqlImportInProgress(false);
                self.showExternalBusyIndicator(false);
                self.showExternalDatabaseErrorMessage(true);
                self.externalDatabaseErrorMessage(
                    _.sprintf(gettext("Import aborted - %(error)s"), {
                        error: errorMessage
                    })
                );
            });
        };

        $("#spmx-spoolmanger-settings-tab")
            .find('a[data-toggle="tab"]')
            .on("shown", function (e) {
                var activatedTab = e.target.hash; // activated tab

                if (self.pluginSettings.useExternal() == true) {
                    self.databaseInUse("External");
                } else {
                    self.databaseInUse("Internal");
                }

                if ("#spmx-tab-spool-Storage" == activatedTab) {
                    self.reloadStorageMetaData();
                }
            });

        /** Reloads the database status of the Storage tab. */
        self.reloadStorageMetaData = function () {
            self.resetDatabaseMessages();
            self.databaseLoading(true);
            var revision = databaseRevision;

            self.apiClient.loadDatabaseMetaData(function (responseData) {
                self.databaseLoading(false);
                if (showDatabaseAnswer(responseData, revision, savedDatabaseSettings)) {
                    // nobody asked for a connection test
                    self.showExternalSuccessMessage(false);
                    self.showInternalSuccessMessage(false);
                }
            });
        };

        self.isFilamentManagerPluginAvailable = ko.observable(false);
        self.isMqttPluginAvailable = ko.observable(false);

        // The MQTT settings tab, shared with other plugins (SpoolManager-mqtt.js).
        self.mqtt = SpoolManagerExtendedMqtt.createSettings(ko, {
            settings: function () {
                return self.pluginSettings;
            },
            keys: {
                enabled: "mqttEnabled",
                base: "mqttTopicBase",
                append: "mqttAppendInstance",
                instance: "mqttInstanceName",
                qos: "mqttQos",
                retain: "mqttRetain",
                interval: "mqttInterval",
                discovery: "mqttDiscoveryEnabled",
                prefix: "mqttDiscoveryPrefix"
            },
            topics: function () {
                var tools = Math.max(1, self.selectedSpoolsForSidebar().length);
                var entries = [];
                for (var tool = 0; tool < tools; tool++) {
                    entries.push({
                        suffix: "tool" + tool,
                        note: gettext("spool of tool") + " " + tool
                    });
                }
                entries.push({
                    suffix: "status",
                    note: gettext("online / offline, always retained")
                });
                return entries;
            },
            fetchStatus: function () {
                return new Promise(function (resolve) {
                    self.apiClient.callAdditionalSettings(function (responseData) {
                        self.isFilamentManagerPluginAvailable(
                            responseData.isFilamentManagerPluginAvailable
                        );
                        self.isMqttPluginAvailable(responseData.isMqttPluginAvailable);
                        resolve({
                            status: responseData.mqttStatus,
                            instancePlaceholder: responseData.mqttInstancePlaceholder
                        });
                    });
                });
            },
            product: "SpoolManager",
            defaults: {
                base: "octoprint/plugin/SpoolManagerExtended",
                prefix: "homeassistant"
            },
            interval: {min: 0, max: 3600, step: 1},
            gettext: gettext
        });

        // - U1 RFID (settings tab): detection chain status + "test connection" result
        self.u1RfidStatus = ko.observable({
            supported: false,
            connected: false,
            chain: {},
            chainMessage: "",
            printerInfo: {},
            host: null,
            port: null
        });
        self.u1RfidTesting = ko.observable(false);
        self.u1RfidTestMessage = ko.observable("");
        self.u1RfidTestOk = ko.observable(false);
        self.u1RfidChannels = ko.observableArray([]);

        /**
         * True when a spool's weight came from an RFID tag instead of a scale reading.
         * Drives the hint in the spool table; the marker lives in `labels` so no schema
         * change was needed.
         */
        self.isWeightEstimated = function (spoolItem) {
            if (spoolItem == null || typeof spoolItem.labels !== "function") {
                return false;
            }
            var labels = spoolItem.labels();
            if (!Array.isArray(labels)) {
                return false;
            }
            return labels.indexOf(SPOOLMANAGER_CONSTANTS.LABEL_WEIGHT_ESTIMATED) >= 0;
        };

        /** Loads the Snapmaker U1 RFID detection status. */
        self.loadU1RfidStatus = function () {
            if (self.apiClient == null || self.apiClient.getU1RfidStatus == null) {
                return;
            }
            self.apiClient.getU1RfidStatus(function (response) {
                if (response != null) {
                    self.u1RfidStatus(response);
                }
            });
        };

        /** Runs the Snapmaker U1 detection again and lists the channels. */
        self.testU1RfidConnection = function () {
            if (self.apiClient == null || self.apiClient.testU1RfidConnection == null) {
                return;
            }
            self.u1RfidTesting(true);
            self.u1RfidTestMessage("");
            self.apiClient.testU1RfidConnection(function (response) {
                self.u1RfidTesting(false);
                if (response == null) {
                    self.u1RfidTestOk(false);
                    self.u1RfidTestMessage(gettext("No response from the server."));
                    return;
                }
                self.u1RfidTestOk(response.ok === true);
                self.u1RfidTestMessage(response.message || "");
                if (response.status != null) {
                    self.u1RfidStatus(response.status);
                }
                var channels = (response.channels || []).map(function (channel) {
                    return {
                        channel: ko.observable(channel.channel),
                        uid: ko.observable(channel.uid),
                        cardType: ko.observable(channel.cardType),
                        spoolName: ko.observable(channel.spoolName)
                    };
                });
                self.u1RfidChannels(channels);
            });
        };

        // - Import CSV
        self.csvFileUploadName = ko.observable();
        self.csvImportInProgress = ko.observable(false);

        self.csvImportDialog = new SpoolManagerExtendedImportDialog();
        self.csvImportUploadButton = $("#spmx-settings-spool-importcsv-upload");
        self.csvImportUploadData = undefined;
        self.csvImportUploadButton.fileupload({
            dataType: "json",
            maxNumberOfFiles: 1,
            autoUpload: false,
            headers: OctoPrint.getRequestHeaders(),
            add: function (e, data) {
                if (data.files.length === 0) {
                    // no files? ignore
                    return false;
                }
                self.csvFileUploadName(data.files[0].name);
                self.csvImportUploadData = data;
            },
            done: function () {
                self.csvImportInProgress(false);
                self.csvFileUploadName(undefined);
                self.csvImportUploadData = undefined;
            },
            error: function (response) {
                self.csvImportInProgress(false);
                // e.g. 400 / BAD REQUEST / Invalid request
                console.error(
                    "CSV import upload failed:",
                    response.status,
                    response.statusText,
                    response.responseText
                );
            }
        });
        /** Spool count of the CURRENTLY ACTIVE database (for the replace-confirm dialog). */
        self.activeDatabaseSpoolCount = function () {
            var count =
                self.pluginSettings.useExternal() == true
                    ? self.databaseMetaData.externalSpoolItemCount()
                    : self.databaseMetaData.localSpoolItemCount();
            return count == null || count == "" ? "?" : count;
        };

        /**
         * Confirms a replace import (shows how many spools will be deleted).
         * Resolves with true when the import may proceed - non-replace modes resolve immediately.
         */
        self.confirmReplaceIfNeeded = function (importMode) {
            if (importMode != "replace") {
                return Promise.resolve(true);
            }
            var dbName = self.databaseInUse().toLowerCase();
            return SPOOLMANAGER_DIALOGS.confirmDanger({
                title: gettext("REPLACE import"),
                message: _.sprintf(
                    gettext(
                        "All %(count)s spool(s) in the %(database)s database will be DELETED and replaced " +
                            "with the contents of the uploaded file. A backup is created and downloaded first."
                    ),
                    {
                        count: self.activeDatabaseSpoolCount(),
                        database: SPOOLMANAGER_DIALOGS.escapeHtml(dbName)
                    }
                ),
                question: gettext("Do you really want to replace all spools?"),
                cancel: gettext("Cancel import"),
                proceed: gettext("Replace all spools")
            });
        };

        /** Imports the chosen CSV file after a safety backup. */
        self.performCSVImportFromUpload = function () {
            if (self.csvImportUploadData === undefined) return;

            var importMode = self.pluginSettings.importCSVMode();
            self.confirmReplaceIfNeeded(importMode).then(function (confirmed) {
                if (confirmed != true) {
                    return;
                }
                self._runCSVImportFromUpload();
            });
        };

        /** Import the uploaded CSV file, after a backup. */
        self._runCSVImportFromUpload = function () {
            self.csvImportInProgress(true);

            // create + download the pre-import backup first; only import after it succeeded
            self.runPreImportBackupThenImport(
                function () {
                    self.csvImportDialog.showDialog(function (shouldTableReload) {
                        if (shouldTableReload == true) {
                            self.spoolItemTableHelper.reloadItems();
                        }
                    });
                    self.csvImportUploadData.submit();
                },
                function (errorMessage) {
                    self.csvImportInProgress(false);
                    self.showExternalDatabaseErrorMessage(true);
                    self.externalDatabaseErrorMessage(
                        _.sprintf(gettext("Import aborted - %(error)s"), {
                            error: errorMessage
                        })
                    );
                    self.showInternalDatabaseErrorMessage(
                        self.pluginSettings.useExternal() != true
                    );
                    self.internalDatabaseErrorMessage(
                        _.sprintf(gettext("Import aborted - %(error)s"), {
                            error: errorMessage
                        })
                    );
                }
            );
        };

        /** template stuff */
        self.checkExcludedFromTemplateCopy = function (fieldName) {
            return ko.pureComputed({
                read: function () {
                    var result =
                        self.pluginSettings
                            .excludedFromTemplateCopy()
                            .includes(fieldName) == false;
                    return result;
                },
                write: function (value) {
                    if (value == false) {
                        self.pluginSettings.excludedFromTemplateCopy.push(fieldName);
                    } else {
                        self.pluginSettings.excludedFromTemplateCopy.remove(fieldName);
                    }
                },
                owner: this
            });
        };

        // NOTE: this used to wrap settingsViewModel.saveData - OctoPrint's global save
        // routine, shared by every plugin's settings. Both branches of its condition
        // called the original unchanged, so it never did anything, but it read
        // self.pluginSettings, which is still null while the constructor runs (it is
        // assigned in onBeforeBinding). With the old SpoolManager installed alongside,
        // both plugins wrapped saveData and the wrappers chained: one throwing on that
        // null took the whole chain down, and NEITHER plugin could save its settings.
        // Removed rather than guarded - a no-op has no business hooking a global.

        /** QR-Code stuff */
        self.generateQRCodeTestLink = function () {
            var source =
                self.pluginSettings.qrCodeURLPrefix() +
                "/plugin/" +
                PLUGIN_ID +
                "/selectSpoolByQRCode/qrPreviewId";
            var title = gettext(
                "Tests whether this address opens OctoPrint. No spool is selected."
            );
            return {
                href: source,
                title: title
            };
        };

        ///////////////////////////////////////////////////// END: SETTINGS

        ////////////////////////////////////////////////////////////////////////////////////////// SIDEBAR - REPLACEMENT
        self.printerStateViewModel.spoolsWithWeight = ko.observableArray([]);
        self.printerStateViewModel.extrusionValues = ko.observableArray([]);

        /**
         * Passes the extrusion per tool to OctoPrint's printer state.
         *
         * @param {Array} extrusionValuesArray - Extrusion per tool.
         */
        self.updateExtrusionValues = function (extrusionValuesArray) {
            // update patched PrinterStateViewModel
            self.printerStateViewModel.extrusionValues(extrusionValuesArray);
        };

        /**
         * Shows what the selected job needs against the selected spools.
         *
         * @param {Object} requiredFilament - Result of the remaining check.
         */
        self.updateRequiredFilament = function (requiredFilament) {
            /*
                    # "metaDataPresent": metaDataPresent,
					# "warnUser": fromPluginSettings,
					# "attributesMissing": someAttributesMissing,
					# "notEnough": notEnough,
					# "detailedSpoolResult": [
					# 				"toolIndex": toolIndex,
					# 				"requiredWeight": requiredWeight,
					# 				"requiredLength": filamentLength,
					# 				"diameter": diameter,
					# 				"density": density,
					# 				"notEnough": notEnough,
					# 				"spoolSelected": True
					# ]
 */
            var filamentList = requiredFilament["detailedSpoolResult"];
            var filteredFilamentList = [];
            // filter not required tools
            for (let filamentItem of filamentList) {
                if (filamentItem.requiredLength > 0) {
                    filteredFilamentList.push(filamentItem);
                }
            }
            self.printerStateViewModel.spoolsWithWeight(filteredFilamentList);
        };

        self.printerStateViewModel.formatSpoolsWithWeight =
            /**
             * Format the required filament of a tool for the sidebar.
             *
             * @param {Object} filament - Filament of a tool.
             * @returns {string} Text.
             */
            function formatSpoolsWithWeightInSidebar(filament) {
                if (!filament) return "-";

                // length in the configured display unit
                var result = self.formatLengthForDisplay(filament.requiredLength);
                // try to get the weight
                if (filament.requiredWeight) {
                    result +=
                        " / " + self.formatWeightForDisplay(filament.requiredWeight);
                }
                if (filament.spoolSelected && filament.spoolSelected == true) {
                    if (filament.notEnough) {
                        if (filament.notEnough == true) {
                            result +=
                                ' (<span style="color:red">' +
                                self.formatWeightForDisplay(filament.remainingWeight) +
                                "</span>)";
                        }
                    }
                } else {
                    if (filament.requiredLength > 0) {
                        result += " " + gettext("(no spool selected)");
                    }
                }

                return result;
            };

        /** Replace OctoPrint's filament list in the state panel by the plugin's view. */
        self.replaceFilamentView = function replaceFilamentViewInSidebar() {
            $("#state")
                .find(".accordion-inner")
                .contents()
                .each(function (index, item) {
                    if (item.nodeType === Node.COMMENT_NODE) {
                        if (
                            item.nodeValue === " ko foreach: filament " ||
                            item.nodeValue === " ko foreach: [] "
                        ) {
                            item.nodeValue = " ko foreach: [] ";
                            // labels go into knockout string literals inside an HTML attribute
                            /**
                             * Escape a text for a Knockout string literal inside an HTML
                             * attribute.
                             *
                             * @param {string} text - Text.
                             * @returns {string} Escaped text.
                             */
                            var koText = function (text) {
                                return String(text)
                                    .replace(/\\/g, "\\\\")
                                    .replace(/'/g, "\\'")
                                    .replace(/&/g, "&amp;")
                                    .replace(/</g, "&lt;")
                                    .replace(/>/g, "&gt;")
                                    .replace(/"/g, "&quot;");
                            };
                            var element =
                                "<!-- ko if: spoolsWithWeight().length < 1 -->  <span><strong>" +
                                SPOOLMANAGER_DIALOGS.escapeHtml(
                                    gettext("Required filament unknown")
                                ) +
                                "</strong></span><br/> <!-- /ko -->";
                            element +=
                                "<!-- ko foreach: spoolsWithWeight --> <span data-bind=\"text: '" +
                                koText(gettext("Tool")) +
                                " ' + toolIndex + ': ', attr: {title: '" +
                                koText(gettext("Filament usage for spool")) +
                                ' \' + spoolName}"></span><strong data-bind="html: $root.formatSpoolsWithWeight($data)"></strong><br> <!-- /ko -->';

                            element +=
                                '<div data-bind="visible: settings.settings.plugins.SpoolManagerExtended.extrusionDebuggingEnabled">';
                            element += "<!-- ko foreach: extrusionValues -->";
                            element +=
                                "<div>" +
                                SPOOLMANAGER_DIALOGS.escapeHtml(
                                    gettext("Extruded tool")
                                ) +
                                ' <span data-bind="text: $index"></span>: <strong data-bind="text: $data.toFixed(2)"></strong></div>';
                            element += "<!-- /ko -->";

                            element += "</div>";
                            $(element).insertBefore(item);

                            return false; // exit loop
                        }
                    }
                    return true;
                });
        };

        /////////////////////////////////////////////////////////////////////////////////////////// SIDEBAR - SELECT
        self.allSpoolsForSidebar = ko.observableArray([]);
        // Grand total of every spool in the database (unfiltered) - shown as "(N Spools in Database)".
        self.sidebarDatabaseItemCount = ko.observable(0);
        self.selectedSpoolsForSidebar = ko.observableArray([]);

        self.sidebarSelectSpoolModalToolIndex = ko.observable(null); // index of the current tool we want to select for
        self.sidebarSelectSpoolModalSpoolItem = ko.observable(null); // current spoolitem

        /**
         * Removes the spool from a tool.
         *
         * @param {number} toolIndex - Tool.
         */
        self.deselectSpoolForSidebar = function (toolIndex) {
            self.selectSpoolForSidebar(toolIndex, null);
        };

        // Lazy loading of the spool selector's data (Attribution @mdziekon, PR #8):
        // when enabled, the (up to 3333 items) selector dataset is fetched on first
        // dialog open instead of on OctoPrint page load.
        self.hasInitializedSpoolsSelector = false;

        // Drives the spinner inside <spmx-select-spool-table> while the selector query is
        // in flight (Attribution @mdziekon, PR #42). Always reset in the response callback,
        // including on API failure, so the spinner can never hang.
        self.isLoadingSpoolsSelectorData = ko.observable(false);

        /**
         * Check whether the lazy spool selector is enabled.
         *
         * @returns {boolean} True if enabled.
         */
        self._isLazySelectorEnabled = function () {
            return (
                self.pluginSettings != null &&
                self.pluginSettings.performanceLazyLoadSpoolSelectorData &&
                self.pluginSettings.performanceLazyLoadSpoolSelectorData() == true
            );
        };

        /**
         * Resizes the sidebar spool slots to match the printer profile's extruder count.
         *
         * @returns {boolean} True if empty slots were added.
         */
        self.updateAvailableSpoolSlots = function () {
            var currentProfileData =
                    self.settingsViewModel.printerProfiles.currentProfileData(),
                numExtruders = currentProfileData
                    ? currentProfileData.extruder.count()
                    : 0,
                currentSelectedSpools = self.selectedSpoolsForSidebar().length,
                diff = numExtruders - currentSelectedSpools,
                i;
            if (diff !== 0) {
                if (diff > 0) {
                    for (i = 0; i < diff; i++) {
                        self.selectedSpoolsForSidebar().push(ko.observable(null));
                    }
                } else if (diff < 0) {
                    for (i = 0; i > diff; i--) {
                        self.selectedSpoolsForSidebar().pop();
                    }
                }
                self.selectedSpoolsForSidebar.valueHasMutated();
            }
            return diff > 0;
        };

        // fill the sidebar spool slots with the given selected-spools data
        /**
         * Show the selected spools in the sidebar.
         *
         * @param {Array<Object>} spoolsData - Spool per tool.
         */
        self._applySelectedSpoolsData = function (spoolsData) {
            var slot, spoolData, spoolItem;
            for (var i = 0; i < self.selectedSpoolsForSidebar().length; i++) {
                slot = self.selectedSpoolsForSidebar()[i];
                spoolData = i < spoolsData.length ? spoolsData[i] : null;
                spoolItem = spoolData
                    ? self.spoolDialog.createSpoolItemForTable(spoolData)
                    : null;
                slot(spoolItem);
            }
        };

        /**
         * fetch the current spool selection via the dedicated endpoint.
         * `doneHandler` is optional and fires once the slots have been filled, for callers
         * that need to read selectedSpoolsForSidebar() afterwards (e.g. the QR-Code path).
         */
        self.loadCurrentSelectedSpoolsData = function (doneHandler) {
            self.apiClient.callLoadSelectedSpools(function (responseData) {
                var spoolsData =
                    responseData != null ? responseData["selectedSpools"] : null;
                if (spoolsData != null) {
                    self._applySelectedSpoolsData(spoolsData);
                }
                if (doneHandler) {
                    doneHandler();
                }
            });
        };

        /** fetch the full spool list for the sidebar select-spool dialog */
        self.loadSpoolSelectorData = function () {
            self.hasInitializedSpoolsSelector = true;
            self.isLoadingSpoolsSelectorData(true);

            var currentFilterName = "all";

            var tableQuery = {
                filterName: currentFilterName,
                from: 0,
                to: 3333,
                sortColumn: "lastUse",
                sortOrder: "desc"
            };

            // api-call
            self.apiClient.callLoadSpoolsByQuery(tableQuery, function (responseData) {
                // Clear the busy flag first: callLoadSpoolsByQuery passes no onFail, so
                // _callApi invokes this handler with an undefined body on network errors.
                // Clearing up-front guarantees the spinner stops even if the body throws.
                self.isLoadingSpoolsSelectorData(false);

                if (responseData == null) {
                    // Request failed; keep the previously loaded list rather than blanking
                    // it, otherwise a transient error would wipe a good list and the empty
                    // state would wrongly claim there are no spools at all.
                    return;
                }

                self.sidebarDatabaseItemCount(responseData["databaseItemCount"]);

                var allSpoolData = responseData["allSpools"]; // rawdtata
                if (allSpoolData != null) {
                    var allSpoolItems = ko.utils.arrayMap(
                        allSpoolData,
                        function (spoolData) {
                            var result =
                                self.spoolDialog.createSpoolItemForTable(spoolData);
                            return result;
                        }
                    ); // transform to SpoolItems with KO.obseravables
                    self.allSpoolsForSidebar(allSpoolItems);
                }
            });
        };

        /**
         * load everything the sidebar widgets need; while the lazy selector setting is
         * active and the selector was never opened, the big selector query is skipped
         */
        self.loadSidebarSpoolWidgetsData = function () {
            self.updateAvailableSpoolSlots();
            self.loadCurrentSelectedSpoolsData();
            if (
                self._isLazySelectorEnabled() == false ||
                self.hasInitializedSpoolsSelector == true
            ) {
                self.loadSpoolSelectorData();
            }
        };

        // ----------------- start: display units (table / sidebar / tooltips)
        // base values are always stored in mm/g, these helpers only convert for display
        var LENGTH_UNIT_FACTORS = {mm: 1, cm: 10, m: 1000};
        var WEIGHT_UNIT_FACTORS = {g: 1, kg: 1000};
        var UNIT_DISPLAY_DECIMALS = {mm: 1, cm: 2, m: 3, g: 1, kg: 3};

        /** Display unit for lengths. */
        self.selectedLengthUnit = function () {
            var unit =
                self.pluginSettings && self.pluginSettings.lengthUnit
                    ? self.pluginSettings.lengthUnit()
                    : "mm";
            return LENGTH_UNIT_FACTORS[unit] ? unit : "mm";
        };
        /** Display unit for weights. */
        self.selectedWeightUnit = function () {
            var unit =
                self.pluginSettings && self.pluginSettings.weightUnit
                    ? self.pluginSettings.weightUnit()
                    : "g";
            return WEIGHT_UNIT_FACTORS[unit] ? unit : "g";
        };

        /** convert a raw value (mm resp. g) to the configured display unit; returns a number */
        self.convertLengthForDisplay = function (rawMillimeter) {
            var unit = self.selectedLengthUnit();
            var value = parseFloat(rawMillimeter);
            if (isNaN(value)) return rawMillimeter;
            return parseFloat(
                (value / LENGTH_UNIT_FACTORS[unit]).toFixed(UNIT_DISPLAY_DECIMALS[unit])
            );
        };
        /**
         * Grams in the display unit.
         *
         * @param {number} rawGram - Grams.
         * @returns {number} Converted value.
         */
        self.convertWeightForDisplay = function (rawGram) {
            var unit = self.selectedWeightUnit();
            var value = parseFloat(rawGram);
            if (isNaN(value)) return rawGram;
            return parseFloat(
                (value / WEIGHT_UNIT_FACTORS[unit]).toFixed(UNIT_DISPLAY_DECIMALS[unit])
            );
        };

        /** full "<value><unit>" strings for direct display */
        self.formatLengthForDisplay = function (rawMillimeter) {
            if (rawMillimeter == null || rawMillimeter === "") return "";
            var value = self.convertLengthForDisplay(rawMillimeter);
            if (value === rawMillimeter && isNaN(parseFloat(rawMillimeter)))
                return "" + rawMillimeter;
            return value + self.selectedLengthUnit();
        };
        /**
         * Weight with its display unit.
         *
         * @param {number} rawGram - Grams.
         * @returns {string} Text.
         */
        self.formatWeightForDisplay = function (rawGram) {
            if (rawGram == null || rawGram === "") return "";
            var value = self.convertWeightForDisplay(rawGram);
            if (value === rawGram && isNaN(parseFloat(rawGram))) return "" + rawGram;
            return value + self.selectedWeightUnit();
        };
        // ----------------- end: display units

        /**
         * Build the remaining filament text of a spool.
         *
         * @param {Object} spoolItem - Spool.
         * @returns {string} Text.
         */
        var _buildRemainingText = function (spoolItem) {
            var remainingInfo = "";
            // if (  spoolItem.remainingWeight() != null && spoolItem.remainingWeight().length != 0
            //     && spoolItem.remainingPercentage() != null && spoolItem.remainingPercentage().length != 0){
            //     remainingInfo = "("+spoolItem.remainingWeight()+"g / "+spoolItem.remainingPercentage()+"%)";
            // }
            if (
                spoolItem.remainingWeight() != null &&
                spoolItem.remainingWeight().length != 0
            ) {
                // remainingInfo = "(R: "+spoolItem.remainingWeight()+"g)";
                remainingInfo = self.formatWeightForDisplay(spoolItem.remainingWeight());
            }
            return remainingInfo;
        };

        /**
         * Remaining weight and length of a spool, such as `(587.5g, 196980mm)`.
         *
         * @param {Object} spoolItem - SpoolItem.
         * @returns {string} Text.
         */
        self.remainingText = function (spoolItem) {
            var remainingWeight = _buildRemainingText(spoolItem);
            var remainingLength = self.formatLengthForDisplay(
                spoolItem.remainingLength()
            );
            var remainingInfo = "(" + remainingWeight + ", " + remainingLength + ")";
            return remainingInfo;
        };

        // attribute-name -> value/unit conversion for tooltips (values are stored in mm/g)
        /**
         * Check whether a tooltip attribute is a length.
         *
         * @param {string} attribute - Attribute name.
         * @returns {boolean} True for lengths.
         */
        var _isLengthAttribute = function (attribute) {
            return (
                typeof attribute === "string" &&
                attribute.toLowerCase().indexOf("length") !== -1
            );
        };
        /**
         * Check whether a tooltip attribute is a weight.
         *
         * @param {string} attribute - Attribute name.
         * @returns {boolean} True for weights.
         */
        var _isWeightAttribute = function (attribute) {
            return (
                typeof attribute === "string" &&
                attribute.toLowerCase().indexOf("weight") !== -1
            );
        };
        // format a single attribute value honoring the configured display units;
        // falls back to the raw value plus the passed-in unit for non-length/weight attributes
        /**
         * Format a tooltip value according to its attribute.
         *
         * @param {*} rawValue - Value.
         * @param {string} attribute - Attribute name.
         * @param {string} fallback - Text for missing values.
         * @returns {string} Text.
         */
        var _formatTooltipAttribute = function (rawValue, attribute, fallbackUnit) {
            if (_isLengthAttribute(attribute)) {
                return self.formatLengthForDisplay(rawValue);
            }
            if (_isWeightAttribute(attribute)) {
                return self.formatWeightForDisplay(rawValue);
            }
            return rawValue + (fallbackUnit || "");
        };

        /** Tooltip with one or two attributes of a spool. */
        self.buildTooltipForSpoolItem = function (
            spoolItem,
            textPrefix,
            attribute,
            unit,
            textPrefix2,
            attribute2,
            unit2
        ) {
            var tooltip = "";

            // first attribute
            if (spoolItem[attribute]() != null) {
                tooltip =
                    textPrefix +
                    _formatTooltipAttribute(spoolItem[attribute](), attribute, unit);
            }

            // optional second attribute
            if (attribute2 && spoolItem[attribute2]() != null) {
                tooltip +=
                    (tooltip ? ", " : "") +
                    textPrefix2 +
                    _formatTooltipAttribute(spoolItem[attribute2](), attribute2, unit2);
            }

            return tooltip;
        };

        // Which spool currently sits in a tool slot (null if the slot is empty)?
        /**
         * Return the spool selected for a tool.
         *
         * @param {number} toolIndex - Tool index.
         * @returns {?Object} Spool, or null.
         */
        self._currentSpoolInTool = function (toolIndex) {
            var slots = self.selectedSpoolsForSidebar();
            if (toolIndex == null || toolIndex < 0 || toolIndex >= slots.length) {
                return null;
            }
            return slots[toolIndex]();
        };

        // Which tool currently holds this spool (-1 if none)? A spool can only ever be
        // assigned to a single tool, so selecting it for another one moves it.
        /**
         * Return the tool a spool is selected for.
         *
         * @param {number} databaseId - Spool id.
         * @returns {number} Tool index, or -1.
         */
        self._findToolHoldingSpool = function (databaseId) {
            if (databaseId == null) {
                return -1;
            }
            var slots = self.selectedSpoolsForSidebar();
            for (var i = 0; i < slots.length; i++) {
                var slotItem = slots[i]();
                if (slotItem !== null && slotItem.databaseId() === databaseId) {
                    return i;
                }
            }
            return -1;
        };

        /**
         * Loads a spool into a tool.
         *
         * @param {number} toolIndex - Tool.
         * @param {Object} spoolItem - SpoolItem.
         */
        self.selectSpoolForSidebar = function (toolIndex, spoolItem) {
            var currentSpoolItem = self._currentSpoolInTool(toolIndex);
            var newDatabaseId = spoolItem != null ? spoolItem.databaseId() : null;
            // The spool may already sit in another tool - assigning it here just moves it.
            var toolAlreadyHoldingSpool = self._findToolHoldingSpool(newDatabaseId);
            var isSameSpool = toolAlreadyHoldingSpool !== -1;

            if (self.printerStateViewModel.isPrinting() == false) {
                self._doSelectSpoolForSidebar(toolIndex, spoolItem, undefined);
                return;
            }

            // From here on a print is running. The backend then insists on an explicit
            // commitCurrentSpoolValues (409 otherwise), so every branch passes one.
            if (isSameSpool == false) {
                // A different spool goes into the tool -> the usage so far has to be booked
                // to either the previous or the new spool. A native confirm() only offers
                // OK/Cancel, which forced "Cancel" to mean "book to the new spool"; the
                // multi-button showConfirmationDialog() makes both choices explicit and lets
                // Cancel do what it says: nothing.
                var changeDescription;
                if (spoolItem == null) {
                    changeDescription =
                        currentSpoolItem != null
                            ? _.sprintf(
                                  gettext(
                                      "'%(spool)s' will be removed from tool %(tool)s"
                                  ),
                                  {spool: currentSpoolItem.displayName(), tool: toolIndex}
                              )
                            : _.sprintf(
                                  gettext("The spool will be removed from tool %(tool)s"),
                                  {tool: toolIndex}
                              );
                } else if (currentSpoolItem == null) {
                    changeDescription = _.sprintf(
                        gettext("'%(spool)s' will be loaded into tool %(tool)s"),
                        {spool: spoolItem.displayName(), tool: toolIndex}
                    );
                } else {
                    changeDescription = _.sprintf(
                        gettext(
                            "Tool %(tool)s will be changed from '%(old)s' to '%(new)s'"
                        ),
                        {
                            tool: toolIndex,
                            old: currentSpoolItem.displayName(),
                            new: spoolItem.displayName()
                        }
                    );
                }
                showConfirmationDialog({
                    title: gettext("Change spool while printing?"),
                    message: _.sprintf(
                        gettext(
                            "%(change)s while a print is running. The filament used so far still has to be booked to a spool."
                        ),
                        {change: changeDescription}
                    ),
                    question: gettext(
                        "The spool will be changed either way - where should the usage of the print so far be booked?"
                    ),
                    cancel: gettext("Don't change spool"),
                    proceed: [gettext("Book to previous"), gettext("Book to new")],
                    proceedClass: "primary",
                    onproceed: function (buttonIndex) {
                        // index 0 = previous spool (the old confirm()'s "OK"), 1 = new spool
                        self._doSelectSpoolForSidebar(
                            toolIndex,
                            spoolItem,
                            buttonIndex === 0
                        );
                    },
                    nofade: true
                });
                return;
            }

            if (toolAlreadyHoldingSpool !== toolIndex) {
                // Same spool, but currently in a different tool -> selecting it here moves it
                // between tools mid-print, which is easy to trigger accidentally (e.g. via a
                // QR scan). Ask for a plain confirmation. No usage question: it is one and the
                // same spool, so the print so far is booked to it regardless.
                showConfirmationDialog({
                    title: gettext("Move spool while printing?"),
                    message: _.sprintf(
                        gettext(
                            "'%(spool)s' is currently loaded in tool %(tool)s. A print is running."
                        ),
                        {spool: spoolItem.displayName(), tool: toolAlreadyHoldingSpool}
                    ),
                    question: _.sprintf(
                        gettext("Move it from tool %(from)s to tool %(to)s?"),
                        {
                            from: toolAlreadyHoldingSpool,
                            to: toolIndex
                        }
                    ),
                    cancel: gettext("Don't move spool"),
                    proceed: _.sprintf(gettext("Move to tool %(tool)s"), {
                        tool: toolIndex
                    }),
                    proceedClass: "primary",
                    onproceed: function () {
                        self._doSelectSpoolForSidebar(toolIndex, spoolItem, true);
                    },
                    nofade: true
                });
                return;
            }

            // Same spool, already in this very tool -> nothing actually changes, just re-assign.
            self._doSelectSpoolForSidebar(toolIndex, spoolItem, true);
        };

        self._doSelectSpoolForSidebar = function (
            toolIndex,
            spoolItem,
            commitCurrentSpoolValues
        ) {
            // api-call
            var databaseId = -1;
            if (spoolItem != null) {
                databaseId = spoolItem.databaseId();
            }
            self.apiClient.callSelectSpool(
                toolIndex,
                databaseId,
                commitCurrentSpoolValues,
                function (responseData) {
                    var spoolItem = null;
                    if (responseData == null) {
                        // request failed (e.g. stale CSRF token after a server restart, network error).
                        // Without this guard the sidebar was cleared as if the spool had been
                        // deselected, showing a selection state the server never agreed to.
                        self.showPopUp(
                            "error",
                            "Spool selection failed",
                            gettext(
                                "The spool selection could not be saved. Please reload the page and try again."
                            ),
                            false
                        );
                        self.loadCurrentSelectedSpoolsData();
                        return;
                    }
                    var spoolData = responseData["selectedSpool"];
                    if (spoolData != null) {
                        spoolItem = self.spoolDialog.createSpoolItemForTable(spoolData);
                    } else {
                        // remove spool from toolIndex
                        self.selectedSpoolsForSidebar()[toolIndex](null);
                        return;
                    }

                    // remove the spool from the current toolIndex
                    var currentDatabaseId = spoolItem.databaseId();
                    for (var i = 0; i < self.selectedSpoolsForSidebar().length; i++) {
                        var tmpSpoolItem = self.selectedSpoolsForSidebar()[i]();
                        if (
                            tmpSpoolItem !== null &&
                            tmpSpoolItem.databaseId() === currentDatabaseId
                        ) {
                            self.selectedSpoolsForSidebar()[i](null);
                            break;
                        }
                    }
                    // assign to new (or same) toolIndex
                    if (toolIndex != -1) {
                        self.selectedSpoolsForSidebar()[toolIndex](spoolItem);
                    }
                }
            );
        };

        /**
         * Opens the edit dialog of a tool's spool.
         *
         * @param {number} toolIndex - Tool.
         * @param {Object} spoolItem - SpoolItem.
         */
        self.editSpoolFromSidebar = function (toolIndex, spoolItem) {
            if (spoolItem == null) {
                SPOOLMANAGER_DIALOGS.notify({
                    title: gettext("No spool selected"),
                    message: gettext(
                        "There is no spool selected for this tool, so there is nothing to edit."
                    ),
                    type: "error"
                });
            }
            self.showSpoolDialogAction(spoolItem);
        };

        /**
         * Loads the spool picked in the selection dialog into its tool.
         *
         * @param {Object} spoolItem - SpoolItem.
         */
        self.sidebarSelectSpoolFromDialog = function (spoolItem) {
            self.selectionSpoolDialog.modal("hide");
            self.selectSpoolForSidebar(
                self.sidebarSelectSpoolModalToolIndex(),
                spoolItem
            );
        };

        /**
         * Opens the spool selection for a tool.
         *
         * @param {number} toolIndex - Tool.
         * @param {Object} spoolItem - Spool loaded now.
         */
        self.sidebarOpenSelectSpoolDialog = function (toolIndex, spoolItem) {
            /* needed for Filter-Search dropdown-menu */
            $(".dropdown-menu.keep-open").click(function (e) {
                e.stopPropagation();
            });

            // lazy selector: fetch the spool list on first dialog open
            if (
                self._isLazySelectorEnabled() &&
                self.hasInitializedSpoolsSelector == false
            ) {
                self.loadSpoolSelectorData();
            }

            self.sidebarSelectSpoolModalSpoolItem(spoolItem);
            self.sidebarSelectSpoolModalToolIndex(toolIndex);

            self.selectionSpoolDialog.modal({
                minHeight: 300,
                show: true
            });
        };

        //////////////////////////////////////////////////////////////////////////////////////////////////// TABLE / TAB

        // Shared hint for the two entry points that are blocked by an outdated database scheme.
        /** Tell the user that the database schema is outdated. */
        self._notifySchemeUpgradeNeeded = function () {
            SPOOLMANAGER_DIALOGS.notify({
                title: gettext("Database scheme is outdated"),
                message: gettext(
                    "Saving would fail. Open Plugin Settings &rarr; Spool Manager Extended &rarr; Storage " +
                        "and press 'Upgrade database scheme' first."
                ),
                type: "error"
            });
        };

        /** Opens the classic edit dialog for a new spool. */
        self.addNewSpool = function () {
            if (self.schemeUpgradeNeeded() == true) {
                // saving would fail anyway, guide the user to the upgrade instead
                self._notifySchemeUpgradeNeeded();
                return;
            }
            self.spoolDialog.showDialog(null, closeDialogHandler);
        };

        /** Guided alternative to the dialog above, reached through the dropdown next to "+ Add Spool". */
        self.addNewSpoolViaWizard = function () {
            if (self.schemeUpgradeNeeded() == true) {
                self._notifySchemeUpgradeNeeded();
                return;
            }
            self.addSpoolWizard.showDialog(closeDialogHandler);
        };

        ///////////////////////////////////////////////////////////////////////////// U1 RFID

        // An unknown tag was detected in one of the U1's channels. NOTHING opens on its
        // own here: the backend pushes this to every connected client, so an
        // auto-opening dialog would appear in all of them - including where someone is
        // in the middle of editing a spool. Same reasoning as the QR notfound popup.
        /**
         * Offer to assign an unknown tag read by the U1 to a spool.
         *
         * @param {Object} data - Tag data.
         */
        self._showU1RfidUnknownTagPopUp = function (data) {
            if (data == null || !data.uid) {
                return;
            }
            var tagDescription = SPOOLMANAGER_U1RFID.describeTag(data.metadata);
            // Typically a spool picked for this tool (sidebar, QR code, OctoScale) whose
            // tag was never assigned - offer exactly that spool first.
            var selectedSpool =
                data.selectedSpool != null && data.selectedSpool.databaseId != null
                    ? data.selectedSpool
                    : null;
            var canAssign = selectedSpool != null && !!data.rfidTagKey;
            var message = _.sprintf(
                gettext(
                    "Channel %(channel)s reported tag <strong>%(uid)s</strong>%(description)s, which is not assigned to any spool yet."
                ),
                {
                    channel: data.channel,
                    uid: data.uid,
                    description: tagDescription ? " (" + tagDescription + ")" : ""
                }
            );
            if (canAssign) {
                message +=
                    " " +
                    _.sprintf(
                        gettext("Tool %(tool)s has <strong>%(spool)s</strong> selected."),
                        {
                            tool: data.channel,
                            spool: SPOOLMANAGER_DIALOGS.escapeHtml(
                                selectedSpool.displayName
                            )
                        }
                    );
                if (
                    selectedSpool.rfidTagKey &&
                    selectedSpool.rfidTagKey !== data.rfidTagKey
                ) {
                    message +=
                        " " +
                        _.sprintf(
                            gettext(
                                "Assigning replaces its current tag key <strong>%(key)s</strong>."
                            ),
                            {
                                key: SPOOLMANAGER_DIALOGS.escapeHtml(
                                    selectedSpool.rfidTagKey
                                )
                            }
                        );
                }
            }

            var rfidContext = {
                uid: data.uid,
                rfidTagKey: data.rfidTagKey,
                channel: data.channel,
                metadata: data.metadata || {}
            };

            var buttons = [];
            if (canAssign) {
                buttons.push({
                    // PNotify sets button labels with .text(), so the name needs no escaping
                    text: _.sprintf(gettext("Assign to '%(spool)s' (tool %(tool)s)"), {
                        spool: selectedSpool.displayName || gettext("Spool"),
                        tool: data.channel
                    }),
                    addClass: "btn-small btn-primary",
                    onClick: function () {
                        if (self.schemeUpgradeNeeded() == true) {
                            self._notifySchemeUpgradeNeeded();
                            return;
                        }
                        self._openSpoolToAssignU1Tag(data.channel, selectedSpool, {
                            channel: data.channel,
                            uid: data.uid,
                            rfidTagKey: data.rfidTagKey,
                            label: _.sprintf(gettext("Channel %(channel)s: %(uid)s"), {
                                channel: data.channel,
                                uid: data.uid
                            })
                        });
                    }
                });
            }
            buttons.push(
                {
                    // both "New Spool" buttons create a spool - before, the second one
                    // read "Open Spool Edit" and looked like it would edit an existing one
                    text: gettext("New Spool (Wizard)"),
                    addClass: "btn-small" + (canAssign ? "" : " btn-primary"),
                    onClick: function () {
                        if (self.schemeUpgradeNeeded() == true) {
                            self._notifySchemeUpgradeNeeded();
                            return;
                        }
                        self.addSpoolWizard.showDialog(closeDialogHandler, rfidContext);
                    }
                },
                {
                    text: gettext("New Spool (Form)"),
                    addClass: "btn-small",
                    onClick: function () {
                        if (self.schemeUpgradeNeeded() == true) {
                            self._notifySchemeUpgradeNeeded();
                            return;
                        }
                        self.spoolDialog.showDialog(
                            null,
                            closeDialogHandler,
                            false,
                            rfidContext
                        );
                    }
                },
                {
                    text: gettext("Cancel"),
                    addClass: "btn-small",
                    onClick: function () {
                        // nothing to do - the UID stays available in the settings
                        // status and in the edit dialog's "Assign" buttons
                    }
                }
            );

            SPOOLMANAGER_DIALOGS.notifyWithActions({
                type: "notice",
                title: gettext("Unknown RFID tag"),
                message: message,
                // one popup per UID: several channels reporting in quick succession must
                // not stack notifications
                identity: "u1rfid-unknown-" + data.uid,
                buttons: buttons
            });
        };

        // Opens the spool selected for `toolIndex` with the unknown tag already assigned in
        // the form - the user only checks it and saves (nothing is stored before Save).
        /**
         * Open the spool dialog to assign a U1 tag.
         *
         * @param {number} toolIndex - Tool index.
         * @param {?Object} selectedSpool - Spool to assign the tag to.
         * @param {Object} data - Tag data.
         */
        self._openSpoolToAssignU1Tag = function (toolIndex, selectedSpool, tagEntry) {
            var sidebarEntry = self.selectedSpoolsForSidebar()[toolIndex];
            var spoolItem = sidebarEntry != null ? sidebarEntry() : null;
            if (
                spoolItem == null ||
                spoolItem.databaseId() !== selectedSpool.databaseId
            ) {
                // sidebar not in step yet - showDialog() loads the spool by id anyway
                spoolItem = self.spoolDialog.createSpoolItemForTable({
                    databaseId: selectedSpool.databaseId,
                    displayName: selectedSpool.displayName
                });
            }
            spoolItem.selectedForTool(toolIndex);
            self.spoolDialog.showDialog(spoolItem, closeDialogHandler, true, null, {
                assignU1Tag: tagEntry
            });
        };

        // A known tag resolved to a spool - report the outcome of the selection.
        /**
         * Show which spool the U1 selected from its tag.
         *
         * @param {Object} data - Selection data.
         */
        self._showU1RfidSelectionPopUp = function (data) {
            if (data == null) {
                return;
            }
            var spoolName = data.spoolName || gettext("Spool");
            // A tag is matched on a key derived from its UID (for a 4-byte UID only its last
            // 4 hex characters), so two spools can end up sharing a key - see
            // common/RfidKeyCollision.py. This path selects a spool without anyone
            // confirming it, so a tie resolved silently by newest-first ordering is worth
            // saying out loud. Absent "match" (older backend) stays silent rather than
            // claiming the match was checked.
            var matchCaveat = "";
            if (data.match != null && data.match.ambiguous === true) {
                matchCaveat =
                    " " +
                    gettext(
                        "More than one spool carries this tag key, so this may not be the" +
                            " right one - check before printing."
                    );
            }
            if (data.status === "selected") {
                self.showPopUp(
                    data.match != null && data.match.ambiguous === true
                        ? "warning"
                        : "success",
                    gettext("Spool selected"),
                    _.sprintf(
                        gettext(
                            "'%(spool)s' was loaded into tool %(tool)s (U1 channel %(channel)s)."
                        ),
                        {spool: spoolName, tool: data.toolIndex, channel: data.channel}
                    ) + matchCaveat,
                    // An ambiguous match is worth reading before it disappears.
                    !(data.match != null && data.match.ambiguous === true)
                );
                return;
            }
            if (data.status === "printing") {
                self.showPopUp(
                    "warning",
                    gettext("Spool not selected"),
                    _.sprintf(
                        gettext(
                            "A print is currently running, so '%(spool)s' was not selected. The running job's usage tracking stays untouched."
                        ),
                        {spool: spoolName}
                    ),
                    false
                );
                return;
            }
            if (data.status === "notfound") {
                self.showPopUp(
                    "error",
                    gettext("Spool not found"),
                    _.sprintf(
                        gettext(
                            "The spool assigned to tag %(uid)s no longer exists in the database."
                        ),
                        {uid: data.uid}
                    ),
                    false
                );
            }
        };

        /** Downloads an inventory report (pdf/csv/xlsx) honoring the current tab filter/sort state. */
        self.generateInventoryReport = function (reportFormat) {
            var tableQuery = self.spoolItemTableHelper.buildTableQuery();
            var instance = self.databaseInUse().toLowerCase();
            var reportUrl = self.apiClient.getInventoryReportUrl(
                tableQuery,
                instance,
                reportFormat || "pdf"
            );
            window.open(reportUrl, "_newTab");
        };

        /**
         * Visibility of the spool table columns.
         *
         * @class
         */
        var TableAttributeVisibility = function () {
            this.databaseId = ko.observable(false);
            this.displayName = ko.observable(true);
            this.material = ko.observable(true);
            this.lastFirstUse = ko.observable(true);
            this.weight = ko.observable(true);
            this.used = ko.observable(true);
            this.note = ko.observable(true);
        };
        self.tableAttributeVisibility = new TableAttributeVisibility();

        /** Restores the table's visible columns from the browser storage. */
        self.initTableVisibilities = function () {
            // load all settings from browser storage
            if (!Modernizr.localstorage) {
                // damn!!!
                return false;
            }

            /**
             * Load the visibility of a table column, default visible.
             *
             * @param {string} attributeName - Column attribute.
             */
            var assignVisibility = function (attributeName) {
                var storageKey = "spoolmanager.table.visible." + attributeName;
                if (localStorage[storageKey] == null) {
                    // localStorage[storageKey] = true; // default value
                    localStorage[storageKey] =
                        self.tableAttributeVisibility[attributeName](); // default value
                } else {
                    self.tableAttributeVisibility[attributeName](
                        "true" == localStorage[storageKey]
                    );
                }
                self.tableAttributeVisibility[attributeName].subscribe(
                    function (newValue) {
                        localStorage[storageKey] = newValue;
                    }
                );
            };

            assignVisibility("databaseId");
            assignVisibility("displayName");
            assignVisibility("material");
            assignVisibility("lastFirstUse");
            assignVisibility("weight");
            assignVisibility("used");
            assignVisibility("note");
        };

        ///////////////////////////////////////////////////////////////////////////////////////////////// TABLE BEHAVIOR
        /* needed for Filter-Search dropdown-menu */
        $(".dropdown-menu.keep-open").click(function (e) {
            e.stopPropagation();
        });

        self.spoolItemTableHelper = new SpoolManagerExtendedTableItemHelper(
            function (
                tableQuery,
                observableTableModel,
                observableTotalItemCount,
                observableDatabaseItemCount
            ) {
                // api-call
                self.apiClient.callLoadSpoolsByQuery(tableQuery, function (responseData) {
                    if (
                        responseData["databaseConnectionProblem"] != null &&
                        responseData["databaseConnectionProblem"] == true
                    ) {
                        self.pluginNotWorking(true);
                    } else {
                        self.pluginNotWorking(false);
                    }
                    var wasSchemeUpgradeNeeded = self.schemeUpgradeNeeded();
                    self.schemeUpgradeNeeded(responseData["schemeUpgradeNeeded"] == true);
                    if (
                        wasSchemeUpgradeNeeded == true &&
                        self.schemeUpgradeNeeded() == false
                    ) {
                        // the database is usable again (scheme upgraded, possibly by another instance) -
                        // the sidebar spools/selection were loaded while it was broken, so refresh them too
                        self.loadSidebarSpoolWidgetsData();
                    }

                    var totalItemCount = responseData["totalItemCount"];
                    var allSpoolItems = responseData["allSpools"];
                    var allCatalogs = responseData["catalogs"];

                    // assign catalogs to tablehelper
                    self.spoolItemTableHelper.updateCatalogs(allCatalogs);
                    // assign all catalogs to editview
                    self.spoolDialog.updateCatalogs(allCatalogs);
                    self.addSpoolWizard.updateCatalogs(allCatalogs);

                    var templateSpoolsData = responseData["templateSpools"];
                    self.spoolDialog.updateTemplateSpools(templateSpoolsData);
                    // the wizard reuses the SpoolItems the dialog just built from the same data
                    self.addSpoolWizard.updateTemplateSpools(
                        self.spoolDialog.templateSpools()
                    );

                    var dataRows = ko.utils.arrayMap(allSpoolItems, function (spoolData) {
                        var result = self.spoolDialog.createSpoolItemForTable(spoolData);
                        return result;
                    });

                    observableTotalItemCount(totalItemCount);
                    observableDatabaseItemCount(responseData["databaseItemCount"]);
                    observableTableModel(dataRows);
                });
            },
            10,
            "displayName",
            "all",
            "spoolmanager.spooltable."
        );

        /**
         * The whole table row opens the edit dialog, so a click on a link inside a note would
         * never reach the browser's default navigation. Stop it from bubbling up to the row
         * binding for anchors only - every other spot in the note cell keeps opening the dialog.
         * Returning true matters: Knockout suppresses the default action when a click handler
         * returns false, which would swallow the navigation we are trying to allow here.
         */
        self.handleNoteClick = function (event) {
            // closest(), not target.tagName: the click usually lands on nested markup
            // (<a><strong>text</strong></a>), where the target is the inner element
            if (event.target.closest("a[href]") == null) {
                return true;
            }
            event.stopPropagation();
            return true;
        };

        /**
         * Opens the edit dialog of a spool.
         *
         * @param {Object} selectedSpoolItem - SpoolItem.
         */
        self.showSpoolDialogAction = function (selectedSpoolItem) {
            // identify for which toolindex is the current selectedSpoolItem is selected
            var currentDatabaseId = selectedSpoolItem.databaseId();
            var isLoadedInTool = false;
            if (currentDatabaseId) {
                for (var i = 0; i < self.selectedSpoolsForSidebar().length; i++) {
                    var spoolItem = self.selectedSpoolsForSidebar()[i]();
                    if (
                        spoolItem !== null &&
                        spoolItem.databaseId() === currentDatabaseId
                    ) {
                        selectedSpoolItem.selectedForTool(i);
                        isLoadedInTool = true;
                        break;
                    }
                }
            }
            self.spoolDialog.showDialog(
                selectedSpoolItem,
                closeDialogHandler,
                isLoadedInTool
            );
        };

        // `toolIndexOverride` added for the dropdown "Select for printing" button, adapted from
        // mdziekon/OctoPrint-SpoolManager PR #29 (GH-24). Optional/backwards-compatible: existing
        // positional callers (save/delete paths) omit it and keep the selectedForTool() behaviour.
        var closeDialogHandler = function (
            shouldTableReload,
            specialAction,
            currentSpoolItem,
            toolIndexOverride
        ) {
            if (specialAction === "selectSpoolForPrinting") {
                // the dropdown button passes the chosen tool explicitly; the save-path falls back to the spool's tool
                var toolIndex = toolIndexOverride;
                if (toolIndex === undefined || toolIndex === null || toolIndex === "") {
                    toolIndex = currentSpoolItem.selectedForTool();
                }
                if (toolIndex === undefined || toolIndex === null || toolIndex === "") {
                    // clear current selection
                    toolIndex = -1;
                }
                self.selectSpoolForSidebar(toolIndex, currentSpoolItem);
            }

            if (shouldTableReload == true) {
                self.spoolItemTableHelper.reloadItems();
                // TODO auto reload of sidebar spools without losing selection
                self.loadSidebarSpoolWidgetsData();
            }
        };

        ///////////////////////////////////////////////////////////////////////////////////////// OCTOPRINT PRINT-BUTTON
        const origStartPrintFunction = self.printerStateViewModel.print;
        /** Replacement of the print button action: check the spools before printing. */
        const newStartPrintFunction = function confirmSpoolSelectionBeforeStartPrint() {
            // api-call
            self.apiClient.allowedToPrint(function (responseData) {
                var result = responseData.result;

                // The three checks below used to be blocking confirm() calls in sequence.
                // They are now promise steps: every step resolves with true when the print may
                // continue, and the chain only reaches startPrintConfirmed() when all of them did.
                // Cancelling ANY step aborts the print start - same semantics as the old `return`.
                var warning = "";
                var warning2 = "";
                if (responseData.metaDataMissing) {
                    if (responseData.jobFileNotSliced) {
                        // an unsliced project file carries no filament figures and never
                        // will, so pointing at the sliced sibling beats "wait for it"
                        var slicedHint = responseData.slicedJobFilePath
                            ? _.sprintf(gettext("Select '%(file)s' instead."), {
                                  file: $("<div>")
                                      .text(responseData.slicedJobFilePath)
                                      .html()
                              })
                            : gettext(
                                  "Slice the file first, then select the sliced version."
                              );
                        warning =
                            gettext(
                                "<strong>ATTENTION:</strong> Needed filament could not be calculated " +
                                    "- this file is not sliced (it is a project file, not a print job)."
                            ) +
                            " " +
                            slicedHint +
                            "<br><br>";
                    } else {
                        warning = gettext(
                            "<strong>ATTENTION:</strong> Needed filament could not be calculated " +
                                "(missing metadata - wait for the uploaded file to be processed).<br><br>"
                        );
                    }
                    warning2 = " " + gettext("(maybe)");
                }
                if (responseData.attributesMissing) {
                    warning = gettext(
                        "<strong>ATTENTION:</strong> Needed filament could not be calculated " +
                            "(missing spool-fields - edit your spool).<br><br>"
                    );
                }

                // `withToolPrefix` defaults to true so the existing "<tool>: '<spool>'" callers
                // stay untouched; the unused-tool hint names the tool in its own sentence and
                // would otherwise repeat it.
                /**
                 * Build the label of a spool in a warning.
                 *
                 * @param {Object} item - Warning item.
                 * @param {boolean} [withToolPrefix] - Prefix the tool index.
                 * @returns {string} Label.
                 */
                var buildSpoolLabel = function (item, withToolPrefix) {
                    var prefix = withToolPrefix === false ? "" : item.toolIndex + ": ";
                    var label = prefix + "'" + item.material + " - " + item.spoolName;

                    var remaining = [];
                    if (typeof item.remainingWeight === "number") {
                        remaining.push(self.formatWeightForDisplay(item.remainingWeight));
                    }
                    // only present when the spool has a total length
                    if (typeof item.remainingLength === "number") {
                        remaining.push(self.formatLengthForDisplay(item.remainingLength));
                    }
                    if (remaining.length > 0) {
                        label = label + " (" + remaining.join(" / ") + ")";
                    }
                    label = label + "'";
                    return SPOOLMANAGER_DIALOGS.escapeHtml(label);
                };

                /**
                 * Ask whether to print although tools have no spool.
                 *
                 * @returns {Promise<boolean>} True to go on.
                 */
                var askNoSpoolSelected = function () {
                    if (!result.noSpoolSelected.length) {
                        return Promise.resolve(true);
                    }
                    var itemList = [];
                    for (let item of result.noSpoolSelected) {
                        itemList.push(
                            SPOOLMANAGER_DIALOGS.escapeHtml(
                                _.sprintf(gettext("Tool %(tool)s"), {
                                    tool: item.toolIndex
                                })
                            )
                        );
                    }
                    var message;
                    var question;
                    if (itemList.length === 1) {
                        message =
                            warning +
                            _.sprintf(
                                gettext(
                                    "There is no spool selected for %(tool)s despite it being used%(maybe)s by this print."
                                ),
                                {tool: itemList[0], maybe: warning2}
                            );
                        question = gettext(
                            "Do you want to start the print without a selected spool?"
                        );
                    } else {
                        message =
                            warning +
                            _.sprintf(
                                gettext(
                                    "There are no spools selected for the following tools despite them being used%(maybe)s by this print:"
                                ),
                                {maybe: warning2}
                            ) +
                            SPOOLMANAGER_DIALOGS.buildHtmlList(itemList);
                        question = gettext(
                            "Do you want to start the print without selected spools?"
                        );
                    }

                    // A slicer may map a single-colour job to a tool the spool is not selected
                    // for (e.g. Orca slicing to T0 while the spool sits in slot 4 = tool 3).
                    // The warning above is then technically right but reads like a missing
                    // selection instead of a slot mix-up. Only hint in the unambiguous 1:1
                    // case - anything else would be guessing which spool belongs where.
                    // Older backends do not send the field at all.
                    var spoolsOnUnusedTools = result.spoolsOnUnusedTools || [];
                    if (itemList.length === 1 && spoolsOnUnusedTools.length === 1) {
                        var unusedItem = spoolsOnUnusedTools[0];
                        message =
                            message +
                            "<br><br>" +
                            _.sprintf(
                                gettext(
                                    "Note: %(spool)s is selected for tool %(tool)s, which this print does not use. If that spool is loaded in %(usedTool)s, select it there in the sidebar."
                                ),
                                {
                                    spool: buildSpoolLabel(unusedItem, false),
                                    tool: SPOOLMANAGER_DIALOGS.escapeHtml(
                                        unusedItem.toolIndex
                                    ),
                                    usedTool: itemList[0]
                                }
                            );
                    }

                    return SPOOLMANAGER_DIALOGS.confirm({
                        title: gettext("No spool selected"),
                        message: message,
                        question: question,
                        cancel: gettext("Don't start print"),
                        proceed: gettext("Start anyway")
                    });
                };

                /**
                 * Ask whether to print although a spool has too little filament.
                 *
                 * @returns {Promise<boolean>} True to go on.
                 */
                var askFilamentNotEnough = function () {
                    if (!result.filamentNotEnough.length) {
                        return Promise.resolve(true);
                    }
                    var itemList = [];
                    for (let item of result.filamentNotEnough) {
                        itemList.push(buildSpoolLabel(item));
                    }
                    var message;
                    if (itemList.length === 1) {
                        message =
                            warning +
                            _.sprintf(
                                gettext(
                                    "The selected spool for tool %(spool)s does not have enough remaining filament%(maybe)s."
                                ),
                                {spool: itemList[0], maybe: warning2}
                            );
                    } else {
                        message =
                            warning +
                            _.sprintf(
                                gettext(
                                    "The following selected spools do not have enough remaining filament%(maybe)s:"
                                ),
                                {maybe: warning2}
                            ) +
                            SPOOLMANAGER_DIALOGS.buildHtmlList(itemList);
                    }
                    return SPOOLMANAGER_DIALOGS.confirm({
                        title: gettext("Not enough filament"),
                        message: message,
                        question: gettext("Do you want to start the print anyway?"),
                        cancel: gettext("Don't start print"),
                        proceed: gettext("Start anyway")
                    });
                };

                /**
                 * Remind the user to check the selected spools.
                 *
                 * @returns {Promise<boolean>} True to go on.
                 */
                var askReminderSpoolSelection = function () {
                    if (!result.reminderSpoolSelection.length) {
                        return Promise.resolve(true);
                    }
                    var itemList = [];
                    // build message for each tool
                    for (let item of result.reminderSpoolSelection) {
                        var offsets = [];
                        if (responseData.toolOffsetEnabled && item.toolOffset != null)
                            offsets.push(
                                _.sprintf(gettext("Tool offset: %(value)s°"), {
                                    value: item.toolOffset
                                })
                            );
                        if (responseData.bedOffsetEnabled && item.bedOffset != null)
                            offsets.push(
                                _.sprintf(gettext("Bed offset: %(value)s°"), {
                                    value: item.bedOffset
                                })
                            );
                        if (
                            responseData.enclosureOffsetEnabled &&
                            item.enclosureOffset != null
                        )
                            offsets.push(
                                _.sprintf(gettext("Enclosure offset: %(value)s°"), {
                                    value: item.enclosureOffset
                                })
                            );

                        var toolMessage = buildSpoolLabel(item);
                        if (offsets.length > 0) {
                            toolMessage += SPOOLMANAGER_DIALOGS.buildHtmlList(
                                offsets.map(function (offset) {
                                    return SPOOLMANAGER_DIALOGS.escapeHtml(offset);
                                })
                            );
                        }
                        itemList.push(toolMessage);
                    }
                    return SPOOLMANAGER_DIALOGS.confirm({
                        title: gettext("Confirm spool selection"),
                        message:
                            gettext("The print will use the following spools:") +
                            SPOOLMANAGER_DIALOGS.buildHtmlList(itemList),
                        question: gettext(
                            "Do you want to start the print with these spools?"
                        ),
                        cancel: gettext("Don't start print"),
                        proceed: gettext("Start print")
                    });
                };

                askNoSpoolSelected()
                    .then(function (mayContinue) {
                        return mayContinue == true ? askFilamentNotEnough() : false;
                    })
                    .then(function (mayContinue) {
                        return mayContinue == true ? askReminderSpoolSelection() : false;
                    })
                    .then(function (mayContinue) {
                        if (mayContinue != true) {
                            // user cancelled one of the steps - do NOT start the print
                            return;
                        }
                        // we are ready to go. Inform the backend and after that START PRINT
                        self.apiClient.startPrintConfirmed(function () {
                            origStartPrintFunction();
                        });
                    });
            });
        };
        // overwrite loadFile
        self.filesViewModel.loadFile = function confirmSpoolSelectionOnLoadAndPrint(
            data,
            printAfterLoad
        ) {
            // orig. SourceCode
            if (
                !self.filesViewModel.loginState.hasPermission(
                    self.filesViewModel.access.permissions.FILES_SELECT
                )
            )
                return;

            if (!data) {
                return;
            }

            if (
                printAfterLoad &&
                self.filesViewModel.listHelper.isSelected(data) &&
                self.filesViewModel.enablePrint(data)
            ) {
                // file was already selected, just start the print job with the newStartPrint function
                // SPOOLMANAGER-CHANGE changed OctoPrint.job.start();
                newStartPrintFunction();
            } else {
                // select file, start print job (if requested and within dimensions)
                var withinPrintDimensions = self.filesViewModel.evaluatePrintDimensions(
                    data,
                    true
                );
                var print = printAfterLoad && withinPrintDimensions;

                if (
                    print &&
                    self.filesViewModel.settingsViewModel.feature_printStartConfirmation()
                ) {
                    showConfirmationDialog({
                        message: gettext(
                            gettext(
                                "This will start a new print job. Please check that the print bed is clear."
                            )
                        ),
                        question: gettext("Do you want to start the print job now?"),
                        cancel: gettext("No"),
                        proceed: gettext("Yes"),
                        onproceed: function () {
                            OctoPrint.files
                                .select(data.origin, data.path, false)
                                .done(function () {
                                    if (print) {
                                        newStartPrintFunction();
                                    }
                                });
                        },
                        nofade: true
                    });
                } else {
                    OctoPrint.files
                        .select(data.origin, data.path, false)
                        .done(function () {
                            if (print) {
                                newStartPrintFunction();
                            }
                        });
                }
            }
        };

        self.printerStateViewModel.print = newStartPrintFunction;

        /**
         * ////////////////////////////////////////////////////////////////////////////////////// PUBLIC VIEWMODEL - APIs
         * e.g. for CostEstaminator-Plugin
         */
        self.api_getSelectedSpoolInformations = function () {
            var result = [];
            var spoolItem;
            for (var i = 0; i < self.selectedSpoolsForSidebar().length; i++) {
                var spoolData = null;
                spoolItem = self.selectedSpoolsForSidebar()[i]();
                if (spoolItem !== null) {
                    spoolData = {
                        toolIndex: i,
                        databaseId: spoolItem.databaseId(),
                        spoolName: spoolItem.displayName(),
                        vendor: spoolItem.vendor(),
                        material: spoolItem.material(),
                        diameter: spoolItem.diameter(),
                        density: spoolItem.density(),
                        colorName: spoolItem.colorName(),
                        color: spoolItem.color(),
                        cost: spoolItem.cost(),
                        weight: spoolItem.totalWeight()
                    };
                }
                result.push(spoolData);
            }
            return result;
        };

        //////////////////////////////////////////////////////////////////////////////////////////////// OCTOPRINT HOOKS
        /** Replace the filament view once OctoPrint has started. */
        self.onStartup = function onStartupCallback() {
            // Replace Filementview in sidebar to show weight instead of volume
            self.replaceFilamentView();
        };

        /** Registers the selection component, takes the plugin settings and sets up the table. */
        self.onBeforeBinding = function () {
            // Register Knockout Components
            new SpoolManagerExtendedSpoolSelectionTableComp().registerSpoolSelectionTableComp();

            // assign current pluginSettings
            self.pluginSettings = self.settingsViewModel.settings.plugins[PLUGIN_ID];

            // a connection test only counts for the settings it was made with
            ko.computed(function () {
                return ko.toJSON(self.buildDatabaseSettings());
            }).subscribe(forgetDatabaseResult);

            // Lazy table loading (issue mdziekon#5): defer the first table fetch until the
            // SpoolManager tab is shown. Must be set before loadSettingsFromBrowserStore(),
            // because restoring the page size already triggers a table load.
            if (
                self.pluginSettings.performanceLazyLoadSpoolTable &&
                self.pluginSettings.performanceLazyLoadSpoolTable() == true
            ) {
                self.spoolItemTableHelper.isLoadingEnabled = false;
            }

            // load browser stored settings (includes TabelVisibility and pageSize, ...)
            loadSettingsFromBrowserStore();

            // resetSettings-Stuff
            new SpoolManagerExtendedResetSettingsUtilV3(
                self.pluginSettings
            ).assignResetSettingsFeature(PLUGIN_ID, function () {
                // the reset writes straight into pluginSettings, so push the new values back into
                // the pickers (they render themselves from their observable)
                self.qrCodeFillColor(self.pluginSettings.qrCodeFillColor());
                self.qrCodeBackgroundColor(self.pluginSettings.qrCodeBackgroundColor());
            });

            // Load sidebar data (selected spools always; full selector list only when not lazy)
            self.loadSidebarSpoolWidgetsData();
            // Edit Spool Dialog Binding
            self.spoolDialog.initBinding(
                self.apiClient,
                self.pluginSettings,
                self.printerProfilesViewModel,
                self.printerStateViewModel
            );
            self.addSpoolWizard.initBinding(self.apiClient, self.pluginSettings);
            // Import Dialog
            self.csvImportDialog.init(self.apiClient);
            // Database connection problem dialog
            self.databaseConnectionProblemDialog.init(self.apiClient);
            // Select Spool Dialog (no special binding)
            self.selectionSpoolDialog = $("#spmx-dialog_spool_selection");

            // Settings - Color-Picker
            // (on self, not this: the reset-settings callback above reaches for them by that name)
            self.componentFactory = new SpoolManagerExtendedComponentFactory();
            var fillColorViewModel = self.componentFactory.createColorPicker(
                "spmx-qrcode-fill-color-picker",
                self.pluginSettings.qrCodeFillColor()
            );
            self.qrCodeFillColor = fillColorViewModel.selectedColor;
            self.qrCodeFillColor.subscribe(function (newColorValue) {
                self.pluginSettings.qrCodeFillColor(newColorValue);
            });

            var backgroundColorViewModel = self.componentFactory.createColorPicker(
                "spmx-qrcode-background-color-picker",
                self.pluginSettings.qrCodeBackgroundColor()
            );
            self.qrCodeBackgroundColor = backgroundColorViewModel.selectedColor;
            self.qrCodeBackgroundColor.subscribe(function (newColorValue) {
                self.pluginSettings.qrCodeBackgroundColor(newColorValue);
            });

            // Needed after the tool-count is changed. The selection can arrive before the
            // printer profile, when there is no slot to show it in, so new slots ask again.
            self.settingsViewModel.printerProfiles.currentProfileData.subscribe(
                function () {
                    if (self.updateAvailableSpoolSlots()) {
                        self.loadCurrentSelectedSpoolsData();
                    }
                }
            );
        };

        /** Finishes the dialogs' binding and sets the database download link. */
        self.onAfterBinding = function () {
            self.spoolDialog.afterBinding();
            self.addSpoolWizard.afterBinding();
            self.downloadDatabaseUrl(self.apiClient.getDownloadDatabaseUrl());

            // testing            self.spoolDialog.showDialog(null, closeDialogHandler);
        };

        /** Refreshes the MQTT, SpoolmanDB, TigerTag, storage and U1 status of the settings. */
        self.onSettingsShown = function () {
            savedDatabaseSettings = ko.toJSON(self.buildDatabaseSettings());
            // Also asks for the plugin availability flags.
            self.mqtt.refresh();
            self.refreshSpoolmanDbStatus();
            self.refreshTigerTagIdsStatus();
            // The Storage tab loads its metadata when it is switched to. Reopened on that
            // tab - e.g. after saving another database selection - it would keep showing
            // the database in use from before the save.
            if ($("#spmx-tab-spool-Storage").hasClass("active")) {
                self.reloadStorageMetaData();
            }
            // re-evaluates the detection chain server-side, so the tab always shows the
            // current state (e.g. after the printer connection changed)
            self.loadU1RfidStatus();
            // The key fields cannot show their own values (admin-restricted), so the status
            // beside them is the only feedback that a stored key exists and validates.
            self.loadOctoScaleTagKeyStatus();
            // Cached verdict only - no device call, so opening the settings never stalls
            // on an unreachable OctoScale. The "Re-check" button is the explicit way to
            // ask the device again.
            self.refreshOctoScaleFirmwareStatus(false);
            // Never prefill the inputs from a previous visit - an empty field means "leave
            // whatever is stored alone", and a leftover value would silently resave it.
            self.octoScaleTagKeyBambuSalt("");
        };

        /** Writes only the vendor tag keys the user typed in; empty fields keep the stored keys. */
        self.onSettingsBeforeSave = function () {
            if (!self.pluginSettings || !self.pluginSettings.octoScaleTagKeys) {
                return;
            }

            // Only fields the user actually typed into are written. An empty field keeps the
            // stored key, because the input never shows what is saved - clearing it here
            // would wipe a working key just by opening the dialog and pressing Save.
            var stored = ko.utils.unwrapObservable(self.pluginSettings.octoScaleTagKeys);
            var keys = {};
            if (stored) {
                Object.keys(stored).forEach(function (name) {
                    keys[name] = ko.utils.unwrapObservable(stored[name]);
                });
            }

            var entered = {
                bambuSalt: self.octoScaleTagKeyBambuSalt()
            };
            Object.keys(entered).forEach(function (name) {
                var value = (entered[name] || "").trim();
                if (value === "") {
                    return;
                }
                if (value.toLowerCase() === OCTOSCALE_TAG_KEY_CLEAR_WORD) {
                    // Without this a stored key could never be removed through the UI: an
                    // empty field has to mean "leave it alone", so deleting needs a word of
                    // its own rather than a blank the user cannot distinguish from a blank.
                    delete keys[name];
                    return;
                }
                keys[name] = value;
            });

            if (ko.isObservable(self.pluginSettings.octoScaleTagKeys)) {
                self.pluginSettings.octoScaleTagKeys(keys);
            } else {
                self.pluginSettings.octoScaleTagKeys = keys;
            }
        };

        /** receive data from server */
        self.onDataUpdaterPluginMessage = function (plugin, data) {
            if (plugin != PLUGIN_ID) {
                return;
            }

            // NOTE: the backend sends "initialData"; the old "initalData" comparison (typo)
            // made this handler dead code. With lazy table loading this push is the startup
            // source for pluginNotWorking, so the typo had to be fixed.
            if ("initialData" == data.action) {
                self.pluginNotWorking(data.pluginNotWorking);
                if (data.legacyMigrationAvailable != null) {
                    self.legacyMigrationAvailable(data.legacyMigrationAvailable);
                }
                if (data.legacyMigrationPending != null) {
                    self.legacyMigrationPending(data.legacyMigrationPending);
                }
                if (data.legacyDatabaseUndoAvailable != null) {
                    self.legacyDatabaseUndoAvailable(data.legacyDatabaseUndoAvailable);
                }
                if (data.legacySettingsUndoAvailable != null) {
                    self.legacySettingsUndoAvailable(data.legacySettingsUndoAvailable);
                }
                if (data.legacySettingsAvailable != null) {
                    self.legacySettingsAvailable(data.legacySettingsAvailable);
                }
                self.isFilamentManagerPluginAvailable(
                    data.isFilamentManagerPluginAvailable
                );
                if (data.selectedSpools != null) {
                    self._applySelectedSpoolsData(data.selectedSpools);
                }

                return;
            }
            if ("showPopUp" == data.action) {
                self.showPopUp(data.type, data.title, data.message, data.autoclose);
                return;
            }
            if ("u1RfidUnknownTag" == data.action) {
                self._showU1RfidUnknownTagPopUp(data);
                return;
            }
            if ("u1RfidSpoolSelected" == data.action) {
                self._showU1RfidSelectionPopUp(data);
                return;
            }
            if ("printerFileAnalysisStarted" == data.action) {
                self.showPrinterFileAnalysisStarted(data.path, data.size);
                return;
            }
            if ("printerFileAnalysisFinished" == data.action) {
                self.hidePrinterFileAnalysisToast();
                return;
            }
            if ("reloadTable" == data.action) {
                self.spoolItemTableHelper.reloadItems();
                return;
            }
            if ("reloadTable and sidebarSpools" == data.action) {
                self.spoolItemTableHelper.reloadItems();
                self.loadSidebarSpoolWidgetsData();
                return;
            }
            if ("csvImportStatus" == data.action) {
                self.csvImportDialog.updateText(data);
                return;
            }
            if ("errorPopUp" == data.action) {
                self.showPopUp(
                    "error",
                    "ERROR:" + data.title,
                    data.message,
                    data.autoclose
                );
                return;
            }
            if ("requiredFilamentChanged" == data.action) {
                self.updateRequiredFilament(data);
                return;
            }
            if ("extrusionValuesChanged" == data.action) {
                self.updateExtrusionValues(data.extrusionValues);
                return;
            }

            if ("showConnectionProblem" == data.action) {
                // TODO enable problem dialog again
                //                new PNotify({
                //                    title: 'ERROR:' + data.title,
                //                    text: data.message,
                //                    type: "error",
                //                    hide: false
                //                    });

                //                self.databaseConnectionProblemDialog.showDialog(data, function(){
                //                    // nothing special here, everything is done in the dialog
                //                });

                return;
            }
        };

        /**
         * Loads the table on the first visit when lazy loading is on.
         *
         * @param {string} next - Tab shown next.
         */
        self.onTabChange = function (next) {
            if ("#tab_plugin_SpoolManagerExtended" == next) {
                // with lazy table loading this is the first (deferred) load,
                // afterwards it behaves like the previous reloadItems() call
                self.spoolItemTableHelper.enableLoadingAndReload();
            }
            //alert("Next:"+next +" Current:"+current);
            if ("#tab_plugin_PrintJobHistory" == next) {
                //self.reloadTableData();
            }
        };

        // Feedback for the QR-code selection outcome, reported by /selectSpoolByQRCode
        // via the "spmQrStatus" fragment parameter.
        // See https://github.com/mdziekon/OctoPrint-SpoolManager/issues/41 (@mdziekon)
        /**
         * Show the result of a spool selection by QR code.
         *
         * @param {string} status - Selection status.
         * @param {?Object} spoolData - Selected spool.
         */
        self._showQRCodeSelectionPopUp = function (status, spoolData) {
            var spoolName =
                spoolData != null && spoolData["displayName"]
                    ? spoolData["displayName"]
                    : gettext("Spool");
            if (status == "printing") {
                // autoclose off: the user needs to understand nothing was selected
                self.showPopUp(
                    "warning",
                    gettext("Spool not selected"),
                    _.sprintf(
                        gettext(
                            "A print is currently running, so '%(spool)s' was not selected. Stop the print and scan again."
                        ),
                        {spool: spoolName}
                    ),
                    false
                );
            } else if (status == "notfound") {
                self.showPopUp(
                    "error",
                    gettext("Spool not found"),
                    gettext(
                        "The scanned spool no longer exists in the database. It may have been deleted."
                    ),
                    false
                );
            } else {
                self.showPopUp(
                    "success",
                    gettext("Spool selected"),
                    _.sprintf(gettext("'%(spool)s' is now selected for printing."), {
                        spool: spoolName
                    }),
                    true
                );
            }
        };

        // Guards against re-entering the QR handling below: clearing the hash and calling
        // .tab('show') both trigger onAfterTabChange again, which would otherwise start a
        // second run (and open a second dialog) while the first one is still in flight.
        self._qrCodeSelectionInProgress = false;

        /**
         * Handles a QR code call: selects the spool named in the URL and reports the outcome.
         *
         */
        self.onAfterTabChange = function () {
            var tabHashCode = window.location.hash;
            // Test link of the QR code settings: no spool involved, only report that the
            // address works. Drop the parameter so a reload does not report it again.
            if (getUrlParameter("spmQrStatus") == "test") {
                if (window.history && window.history.replaceState) {
                    window.history.replaceState(
                        null,
                        "",
                        window.location.pathname + tabHashCode
                    );
                }
                self.showPopUp(
                    "success",
                    gettext("QR code link works"),
                    gettext(
                        "The address opens this OctoPrint. The selected spool was not changed."
                    ),
                    true
                );
                return;
            }
            // QR-Code-Call: We can only contain -spoolId on the very first page.
            // The hash carries only the spool id (#tab_plugin_SpoolManagerExtended-spoolId<id>);
            // the optional outcome rides in a real query string (?spmQrStatus=<status>),
            // NOT inside the fragment - a "?" in the hash breaks OctoPrint's startup and
            // leaves the UI stuck on "Loading OctoPrint's UI".
            var qrCodeMatch = /^#tab_plugin_SpoolManagerExtended-spoolId(\d+)/.exec(
                tabHashCode
            );
            if (qrCodeMatch != null && self._qrCodeSelectionInProgress == false) {
                self._qrCodeSelectionInProgress = true;
                var selectedSpoolId = parseInt(qrCodeMatch[1]);
                // older QR codes/bookmarks carry no status -> assume the selection worked
                var qrStatus = getUrlParameter("spmQrStatus") || "selected";
                console.info(
                    "Loading spool: " + selectedSpoolId + " (status: " + qrStatus + ")"
                );

                // The spool has already been selected server-side by /selectSpoolByQRCode,
                // which redirected us here. So only fetch it for display instead of
                // selecting it a second time.
                self.apiClient.callLoadSpoolById(
                    selectedSpoolId,
                    function (responseData) {
                        //Select the SpoolManager tab
                        $('a[href="#tab_plugin_SpoolManagerExtended"]').tab("show");
                        // Drop both the status query param and the spoolId hash only now that the
                        // tab is settled, otherwise a reload re-runs the whole thing and pops the
                        // same message up again.
                        if (window.history && window.history.replaceState) {
                            window.history.replaceState(
                                null,
                                "",
                                window.location.pathname +
                                    "#tab_plugin_SpoolManagerExtended"
                            );
                        }
                        self._qrCodeSelectionInProgress = false;
                        var spoolData =
                            responseData != null ? responseData["spool"] : null;
                        self._showQRCodeSelectionPopUp(qrStatus, spoolData);
                        if (spoolData == null) {
                            // spool is gone (deleted in the meantime) -> nothing to show
                            return;
                        }
                        var spoolItem =
                            self.spoolDialog.createSpoolItemForTable(spoolData);
                        // Only true when the server actually performed the selection - the dialog
                        // uses this to disable "Select for printing" as redundant.
                        spoolItem.selectedFromQRCode(qrStatus == "selected");
                        // Reflect the server-side selection in the sidebar instead of assuming
                        // it ended up in tool 0. The dialog is only opened afterwards, because
                        // showSpoolDialogAction() reads selectedSpoolsForSidebar() to determine
                        // isLoadedInTool - opening it earlier would race against this request.
                        // The dialog opens unconditionally now, even mid-print: the popup above
                        // explains the refusal, and the footer buttons guard themselves.
                        self.loadCurrentSelectedSpoolsData(function () {
                            self.showSpoolDialogAction(spoolItem);
                        });
                    }
                );
            }
        };

        /**
         * Width of the remaining bar and whether the spool runs low.
         *
         * @param {Object} spoolItem - SpoolItem.
         * @returns {{width: number, isLow: boolean}} Bar state.
         */
        self.calculateRemainingPercentage = function (spoolItem) {
            if (!spoolItem.remainingLength() || !spoolItem.totalLength()) {
                return {
                    width: 0,
                    isLow: true
                };
            }
            var percentage =
                (Number(spoolItem.remainingLength()) / Number(spoolItem.totalLength())) *
                100;
            percentage = Math.min(Math.max(percentage, 0), 100);
            return {
                width: percentage,
                isLow: percentage < 20
            };
        };
    }

    /* view model class, parameters for constructor, container to bind to
     * Please see http://docs.octoprint.org/en/master/plugins/viewmodels.html#registering-custom-viewmodels for more details
     * and a full list of the available options.
     */
    OCTOPRINT_VIEWMODELS.push({
        construct: SpoolManagerExtendedViewModel,
        // ViewModels your plugin depends on, e.g. loginStateViewModel, settingsViewModel, ...
        dependencies: [
            "loginStateViewModel",
            "settingsViewModel",
            "printerStateViewModel",
            "filesViewModel",
            "printerProfilesViewModel"
        ],
        // Elements to bind to, e.g. #settings_plugin_SpoolManagerExtended, #tab_plugin_SpoolManagerExtended, ...
        elements: [
            document.getElementById("spmx-settings_spoolmanager"),
            document.getElementById("spmx-tab_spoolOverview"),
            document.getElementById("spmx-modal-dialogs-spoolManager"),
            document.getElementById("spmx-sidebar_spool_select")
        ]
    });
});
