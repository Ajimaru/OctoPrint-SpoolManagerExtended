/**
 * REST client for the SpoolManagerExtended blueprint routes. Calls hand the answer to
 * `responseHandler`; URL helpers add the API key when the UI uses one.
 *
 * Author: Ajimaru, based on work of OllisGit
 * License: AGPLv3
 */

/**
 * Builds the plugin's URLs and calls its blueprint routes.
 *
 * @constructor
 * @param {string} pluginId - Plugin identifier.
 * @param {string} baseUrl - OctoPrint's base URL.
 */
// eslint-disable-next-line no-unused-vars -- used by the plugin's other JS files
function SpoolManagerExtendedAPIClient(pluginId, baseUrl) {
    this.pluginId = pluginId;
    this.baseUrl = baseUrl;

    var self = this;

    // see https://gomakethings.com/how-to-build-a-query-string-from-an-object-with-vanilla-js/
    /**
     * Build a URL query string from a data object; a string is returned as-is.
     *
     * @param {Object|string} data - Query values.
     * @returns {string} Query string.
     */
    var _buildRequestQuery = function (data) {
        // If the data is already a string, return it as-is
        if (typeof data === "string") return data;

        // Create a query array to hold the key/value pairs
        var query = [];

        // Loop through the data object
        for (var key in data) {
            if (Object.prototype.hasOwnProperty.call(data, key)) {
                // Encode each key and value, concatenate them into a string, and push them to the array
                query.push(encodeURIComponent(key) + "=" + encodeURIComponent(data[key]));
            }
        }
        // Join each item in the array with a `&` and return the resulting string
        return query.join("&");
    };

    /**
     * Append the UI API key to a URL, if there is one.
     *
     * @param {string} urlContext - URL.
     * @returns {string} URL with the API key.
     */
    var _addApiKeyIfNecessary = function (urlContext) {
        if (UI_API_KEY) {
            urlContext = urlContext + "?apikey=" + UI_API_KEY;
        }
        return urlContext;
    };

    // fetch()-based API layer, approach adopted from mdziekon/OctoPrint-SpoolManager
    // PR #2 (GH-1) and PR #7 (GH-4): a shared callApi() helper replaces the
    // per-method $.ajax calls.
    // The implementation deliberately differs: the callback-style contracts of the
    // existing consumers are preserved instead of porting his Result/safeAsync
    // pattern, so no call site had to change.
    /**
     * Return the URL of a plugin route.
     *
     * @param {string} path - Route path.
     * @returns {string} URL.
     */
    var _buildPluginUrl = function (path) {
        return self.baseUrl + "plugin/" + self.pluginId + "/" + path;
    };

    // OctoPrint injects its auth/CSRF headers (X-CSRF-Token) globally into jQuery's
    // $.ajax; raw fetch() bypasses that, so without these headers all POST/PUT/DELETE
    // requests would fail with HTTP 400 on OctoPrint >= 1.8.3. Content-Type is only
    // set for string bodies; FormData must set its own multipart boundary, so it
    // gets no manual Content-Type.
    /**
     * Build fetch() options with OctoPrint's request headers.
     *
     * @param {Object} options - Method, body and headers.
     * @returns {Object} Fetch options.
     */
    var _buildFetchOptions = function (options) {
        var method = options.method || "GET";
        // the method MUST be passed: getRequestHeaders(method, ...) only adds the
        // X-CSRF-Token header for non-GET/HEAD/OPTIONS requests and defaults to "GET"
        var headers = OctoPrint.getRequestHeaders(method);
        if (typeof options.body === "string") {
            headers["Content-Type"] = "application/json; charset=UTF-8";
        }
        return {
            method: method,
            headers: headers,
            body: options.body, // undefined for GET/bodyless requests
            credentials: "same-origin" // match jQuery: send the session cookie
        };
    };

    // fetch()-based replacement for $.ajax that preserves the old callback contracts.
    // onDone(parsedBody, response) fires like jQuery's .always() for any completed
    // request; when onFail(parsedBody, rawText, response) is provided, onDone only
    // fires for response.ok and onFail handles error statuses. Network-level failures
    // still invoke the callback (with undefined body), so busy indicators and error
    // handling in the consumers never silently stall.
    /**
     * Call a plugin route with fetch() and hand the JSON result to the callbacks.
     *
     * @param {string} url - URL.
     * @param {Object} options - Request options.
     * @param {Function} onDone - Called with the response data.
     * @param {Function} onFail - Called on failure.
     */
    var _callApi = function (url, options, onDone, onFail) {
        fetch(url, _buildFetchOptions(options))
            .then(function (response) {
                return response.text().then(function (rawText) {
                    var body;
                    try {
                        body = rawText ? JSON.parse(rawText) : undefined;
                    } catch (error) {
                        body = undefined;
                    }
                    if (!response.ok && onFail) {
                        onFail(body, rawText, response);
                    } else {
                        onDone(body, response);
                    }
                });
            })
            .catch(function (error) {
                console.error("SpoolManager API call failed: " + url, error);
                if (onFail) {
                    onFail(undefined, "", undefined);
                } else {
                    onDone(undefined, undefined);
                }
            });
    };

    var _spoolmanDbRequestCache = {};
    /**
     * Call a SpoolmanDB route once for all callers waiting on the same path.
     *
     * @param {string} path - Route path with query.
     * @param {Function} callback - Called with the response.
     */
    var _callSpoolmanDb = function (path, callback) {
        if (_spoolmanDbRequestCache[path]) {
            _spoolmanDbRequestCache[path].push(callback);
            return;
        }
        _spoolmanDbRequestCache[path] = [callback];
        _callApi(
            _buildPluginUrl(path),
            {method: "GET"},
            function (data) {
                var callbacks = _spoolmanDbRequestCache[path] || [];
                delete _spoolmanDbRequestCache[path];
                callbacks.forEach(function (handler) {
                    handler(data || {enabled: false, status: "error"});
                });
            },
            function (body) {
                var callbacks = _spoolmanDbRequestCache[path] || [];
                delete _spoolmanDbRequestCache[path];
                callbacks.forEach(function (handler) {
                    handler(body || {enabled: false, status: "error"});
                });
            }
        );
    };

    /**
     * URL to export all spools.
     *
     * @param {string} exportType - Export format.
     * @param {string} databaseInUse - Database to export from.
     * @returns {string} URL.
     */
    this.getExportUrl = function (exportType, databaseInUse) {
        return _addApiKeyIfNecessary(
            "./plugin/" +
                this.pluginId +
                "/exportSpools/" +
                exportType +
                "?instance=" +
                databaseInUse
        );
    };

    /**
     * URL of the inventory report for the table's filter.
     *
     * @param {Object} tableQuery - Filter of the table.
     * @param {string} databaseInUse - Database to report on.
     * @param {string} reportFormat - `pdf`, `xlsx` or `csv`.
     * @returns {string} URL.
     */
    this.getInventoryReportUrl = function (tableQuery, databaseInUse, reportFormat) {
        var params = ["instance=" + encodeURIComponent(databaseInUse)];
        params.push("format=" + encodeURIComponent(reportFormat || "pdf"));
        if (tableQuery) {
            var passThrough = ["sortColumn", "sortOrder", "filterName", "textFilter"];
            passThrough.forEach(function (key) {
                if (tableQuery[key] != null) {
                    params.push(key + "=" + encodeURIComponent(tableQuery[key]));
                }
            });
            // Array filters (materialFilter/vendorFilter/colorFilter) are joined by comma,
            // matching how the backend reads them via flask.request.values.
            // Always send all three: the backend accesses them together and would
            // KeyError if only some are present (see _applyTableQueryFilters).
            ["materialFilter", "vendorFilter", "colorFilter"].forEach(function (key) {
                var value = tableQuery[key];
                if (value == null) {
                    value = "all";
                } else if (Array.isArray(value)) {
                    value = value.join(",");
                }
                params.push(key + "=" + encodeURIComponent(value));
            });
        }
        return _addApiKeyIfNecessary(
            "./plugin/" + this.pluginId + "/exportInventoryReport?" + params.join("&")
        );
    };

    /** URL of a sample CSV file with every column. */
    this.getSampleCSVUrl = function () {
        return _addApiKeyIfNecessary("./plugin/" + this.pluginId + "/sampleCSV");
    };

    /** URL to export an SQL dump of the database. */
    this.getDatabaseDumpExportUrl = function () {
        return _addApiKeyIfNecessary("./plugin/" + this.pluginId + "/exportDatabaseDump");
    };

    /**
     * URL to download a database backup.
     *
     * @param {string} backupFileName - Backup file name.
     * @returns {string} URL.
     */
    this.getDatabaseBackupDownloadUrl = function (backupFileName) {
        return _addApiKeyIfNecessary(
            "./plugin/" +
                this.pluginId +
                "/downloadDatabaseBackup?fileName=" +
                encodeURIComponent(backupFileName)
        );
    };

    /** Creates a backup of the database in use. */
    this.callCreateDatabaseBackup = function (responseHandler) {
        _callApi(
            _buildPluginUrl("createDatabaseBackup"),
            {method: "PUT"},
            function (data) {
                responseHandler(data);
            }
        );
    };

    /**
     * Creates a safety backup of the active database before an import (.db/.sql + best-effort .csv),
     * stored in the plugin data folder. Response: { mandatoryBackupFile, optionalBackupFiles: [...] }.
     * Download each via getDatabaseBackupDownloadUrl(name).
     */
    this.callCreateImportBackup = function (responseHandler) {
        _callApi(
            _buildPluginUrl("createImportBackup"),
            {method: "PUT"},
            function (data) {
                responseHandler(true, data);
            },
            function (body, rawText) {
                // consumers read .responseText (formerly jqXHR) for the error message
                responseHandler(false, body || {responseText: rawText});
            }
        );
    };

    //////////////////////////////////////////////////////////////////////////////// IMPORT MYSQL DATABASE DUMP
    /**
     * Imports an SQL dump.
     *
     * @param {File} file - Dump file.
     * @param {string} importMode - `append` or `replace`.
     * @param {function(Object)} responseHandler - Gets the answer.
     */
    this.callImportDatabaseDump = function (file, importMode, responseHandler) {
        var formData = new FormData();
        formData.append("file", file);
        formData.append("importMode", importMode);

        _callApi(
            _buildPluginUrl("importDatabaseDump"),
            {method: "POST", body: formData},
            function (data) {
                responseHandler(data);
            }
        );
    };

    //////////////////////////////////////////////////////////////////////////////// RESTORE LOCAL .db FILE
    /**
     * Restores the local database from a `.db` file.
     *
     * @param {File} file - Database file.
     * @param {string} importMode - `append` or `replace`.
     * @param {function(Object)} responseHandler - Gets the answer.
     */
    this.callImportDatabaseFile = function (file, importMode, responseHandler) {
        var formData = new FormData();
        formData.append("file", file);
        formData.append("importMode", importMode);

        _callApi(
            _buildPluginUrl("importDatabaseFile"),
            {method: "POST", body: formData},
            function (data) {
                responseHandler(true, data);
            },
            function (body, rawText) {
                // consumers read .errorMessage (JSON) or .responseText (formerly jqXHR)
                responseHandler(false, body || {responseText: rawText});
            }
        );
    };

    //////////////////////////////////////////////////////////////////////////////// LOAD AdditionalSettingsValues
    /** Loads settings values the settings dialog needs from the server. */
    this.callAdditionalSettings = function (responseHandler) {
        var urlToCall =
            this.baseUrl +
            "api/plugin/" +
            this.pluginId +
            "?action=additionalSettingsValues";
        _callApi(urlToCall, {method: "GET"}, function (data) {
            responseHandler(data);
        });
    };
    //////////////////////////////////////////////////////////////////////////////// LOAD DatabaseMetaData
    /** Loads spool counts and scheme versions of the databases. */
    this.loadDatabaseMetaData = function (responseHandler) {
        _callApi(
            _buildPluginUrl("loadDatabaseMetaData"),
            {method: "GET"},
            function (data) {
                responseHandler(data);
            }
        );
    };
    //////////////////////////////////////////////////////////////////////////////// TEST DatabaseConnection
    /**
     * Tests the connection to an external database.
     *
     * @param {Object} databaseSettings - Connection settings.
     * @param {function(Object)} responseHandler - Gets the answer.
     */
    this.testDatabaseConnection = function (databaseSettings, responseHandler) {
        var jsonPayload = ko.toJSON(databaseSettings);

        _callApi(
            _buildPluginUrl("testDatabaseConnection"),
            {method: "PUT", body: jsonPayload},
            function (data) {
                responseHandler(data);
            }
        );
    };

    //////////////////////////////////////////////////////////////////////////////////// UPGRADE Database Scheme
    /** Upgrades the scheme of the database in use. */
    this.callUpgradeDatabaseScheme = function (payload, responseHandler) {
        _callApi(
            _buildPluginUrl("upgradeDatabaseScheme"),
            {method: "PUT", body: JSON.stringify(payload || {})},
            function (data) {
                responseHandler(data);
            }
        );
    };

    //////////////////////////////////////////////////////////// MIGRATE from legacy SpoolManager install
    /** Copies the chosen files of the original SpoolManager. */
    this.callMigrateFromLegacySpoolManager = function (payload, responseHandler) {
        _callApi(
            _buildPluginUrl("migrateFromLegacySpoolManager"),
            {method: "PUT", body: JSON.stringify(payload || {})},
            function (data) {
                responseHandler(data);
            }
        );
    };

    //////////////////////////////////////////////////////// LEGACY migration: database preview
    /** Loads a preview of the spools in the original SpoolManager database. */
    this.callLegacyDatabasePreview = function (responseHandler) {
        _callApi(
            _buildPluginUrl("legacyDatabasePreview"),
            {method: "GET"},
            function (data) {
                responseHandler(data);
            }
        );
    };

    //////////////////////////////////////////////////////// LEGACY migration: settings comparison
    /** Loads the settings of both plugins side by side. */
    this.callLegacySettingsComparison = function (responseHandler) {
        _callApi(
            _buildPluginUrl("legacySettingsComparison"),
            {method: "GET"},
            function (data) {
                responseHandler(data);
            }
        );
    };

    //////////////////////////////////////////////////////// LEGACY migration: apply selected settings
    /** Adopts the chosen settings of the original SpoolManager. */
    this.callApplyLegacySettings = function (payload, responseHandler) {
        _callApi(
            _buildPluginUrl("applyLegacySettings"),
            {method: "PUT", body: JSON.stringify(payload || {})},
            function (data) {
                responseHandler(data);
            }
        );
    };

    //////////////////////////////////////////////////////// LEGACY migration: dismiss the hint
    /** Hides the migration offer. */
    this.callDismissLegacyMigration = function (responseHandler) {
        _callApi(
            _buildPluginUrl("dismissLegacyMigration"),
            {method: "PUT", body: JSON.stringify({})},
            function (data) {
                responseHandler(data);
            }
        );
    };

    /**
     * ////////////////////////////////////////////////////// LEGACY migration: undo
     * undoKind is "database" or "settings" - each migration is reversible on its own
     */
    this.callUndoLegacyMigration = function (undoKind, responseHandler) {
        _callApi(
            _buildPluginUrl("undoLegacyMigration/" + undoKind),
            {method: "PUT", body: JSON.stringify({})},
            function (data) {
                responseHandler(data);
            }
        );
    };

    //////////////////////////////////////////////////////////////////////////////// CONFIRM DatabaseConnectionPoblem
    /** Confirms the database problem message. */
    this.confirmDatabaseProblemMessage = function (responseHandler) {
        _callApi(
            _buildPluginUrl("confirmDatabaseProblemMessage"),
            {method: "PUT"},
            function (data) {
                responseHandler(data);
            }
        );
    };

    //////////////////////////////////////////////////////////////////////////////// LOAD FILTERED/SORTED PrintJob-Items
    /**
     * Loads one page of spools with the catalogs.
     *
     * @param {Object} tableQuery - Paging, sorting and filters of the table.
     * @param {function(Object)} responseHandler - Gets the answer.
     */
    this.callLoadSpoolsByQuery = function (tableQuery, responseHandler) {
        var query = _buildRequestQuery(tableQuery);
        _callApi(
            _buildPluginUrl("loadSpoolsByQuery?" + query),
            {method: "GET"},
            function (data) {
                responseHandler(data);
            }
        );
    };

    ///////////////////////////////////////////////////////////////////////////////////////////// LOAD SELECTED Spools
    /** Loads the spools selected for the tools. */
    this.callLoadSelectedSpools = function (responseHandler) {
        _callApi(_buildPluginUrl("loadSelectedSpools"), {method: "GET"}, function (data) {
            responseHandler(data);
        });
    };

    /**
     * /////////////////////////////////////////////////////////////////////////////////////////////// LOAD Spool by Id
     * The response is passed on as well: a 404 (spool deleted) and a failed request both
     * arrive with an undefined body, and only the status tells them apart.
     */
    this.callLoadSpoolById = function (databaseId, responseHandler) {
        _callApi(
            _buildPluginUrl("spool/" + databaseId),
            {method: "GET"},
            function (data, response) {
                responseHandler(data, response);
            }
        );
    };

    ///////////////////////////////////////////////////////////////////////////////////////////////// LOAD NEXT Spool-Id
    /** Loads the database id the next new spool will get. */
    this.callLoadNextSpoolId = function (responseHandler) {
        _callApi(_buildPluginUrl("nextSpoolId"), {method: "GET"}, function (data) {
            responseHandler(data);
        });
    };

    //////////////////////////////////////////////////////////////////////////////////////////////////// SAVE Spool-Item
    /**
     * Saves a spool.
     *
     * @param {Object} spoolItem - SpoolItem.
     * @param {function(Object)} responseHandler - Gets the answer.
     */
    this.callSaveSpool = function (spoolItem, responseHandler) {
        var jsonPayload = ko.toJSON(spoolItem);

        _callApi(
            _buildPluginUrl("saveSpool"),
            {method: "PUT", body: jsonPayload},
            function (data) {
                // data.spool carries the version saveSpool() just bumped server-side - the
                // caller adopts it so a second save right after this one is not compared
                // against the stale version the form was still holding
                responseHandler(true, null, null, data ? data.spool : null);
            },
            function (body, rawText, response) {
                // server rejected the save (e.g. HTTP 400 with validation errors) - surface it instead of swallowing it
                var validationErrors = null;
                if (body && body.validationErrors) {
                    validationErrors = body.validationErrors;
                }
                // HTTP 409 = someone else changed (or deleted) the spool while it was open in
                // the dialog. Passed on separately so the caller can offer a real choice
                // instead of just reporting a failure.
                var conflict = null;
                if (response && response.status === 409 && body) {
                    conflict = {
                        type: body.conflict, // "version" or "deleted"
                        message: body.error,
                        currentSpool: body.spool // undefined for "deleted"
                    };
                }
                // any other failure the server explained (e.g. HTTP 503 on a database
                // error) - so the dialog can say what went wrong instead of guessing
                var serverError = body && body.error ? body.error : null;
                responseHandler(false, validationErrors, conflict, null, serverError);
            }
        );
    };

    /**
     * //////////////////////////////////////////////////////////////////////////////////////////////// CREATE Spool-Item
     * Unlike callSaveSpool this answers with the new database id, which the wizard needs to
     * write an NFC tag right after creating the spool.
     */
    this.callCreateSpool = function (spoolItem, responseHandler) {
        var jsonPayload = ko.toJSON(spoolItem);

        _callApi(
            _buildPluginUrl("spool"),
            {method: "POST", body: jsonPayload},
            function (data) {
                responseHandler(true, data);
            },
            function (body, rawText, response) {
                var validationErrors = null;
                if (body && body.validationErrors) {
                    validationErrors = body.validationErrors;
                } else {
                    // No JSON body: usually OctoPrint itself rejecting the request before the
                    // plugin sees it. The most common case is an expired session, whose CSRF
                    // token check fails with a plain HTTP 400 - without naming it here the UI
                    // could only report "could not be created" and the user has no way to guess
                    // that reloading the page fixes it.
                    var status = response ? response.status : 0;
                    if (status === 400 || status === 403) {
                        validationErrors = [
                            _.sprintf(
                                gettext(
                                    "The request was rejected by OctoPrint (HTTP %(status)s). This usually means the browser session expired - please reload the page and try again."
                                ),
                                {status: status}
                            )
                        ];
                    } else if (status !== 0) {
                        validationErrors = [
                            _.sprintf(
                                gettext("The server answered with HTTP %(status)s"),
                                {
                                    status: status
                                }
                            ) + (rawText ? ": " + ("" + rawText).substring(0, 200) : "")
                        ];
                    } else {
                        validationErrors = [gettext("No connection to OctoPrint.")];
                    }
                }
                responseHandler(false, body, validationErrors);
            }
        );
    };

    /////////////////////////////////////////////////////////////////////////////////////////////////////////// OCTOSCALE
    // All OctoScale calls are proxied through the plugin backend: the device speaks plain HTTP
    // without CORS headers, so the browser cannot reach it directly from an HTTPS OctoPrint.
    // Every handler gets (data) where data.success tells whether the device answered.

    /**
     * Checks an OctoScale address and its firmware.
     *
     * @param {string} octoScaleUrl - Address as entered.
     * @param {function(Object)} responseHandler - Gets the answer.
     */
    this.testOctoScaleConnection = function (octoScaleUrl, responseHandler) {
        var jsonPayload = JSON.stringify({octoScaleUrl: octoScaleUrl});

        _callApi(
            _buildPluginUrl("octoscale/testConnection"),
            {method: "PUT", body: jsonPayload},
            function (data) {
                responseHandler(
                    data || {
                        success: false,
                        error: gettext("No answer from the plugin backend.")
                    }
                );
            },
            function (body, rawText) {
                responseHandler(
                    body || {
                        success: false,
                        error: rawText || gettext("The connection test failed.")
                    }
                );
            }
        );
    };

    /**
     * Reports the cached firmware verdict without touching the device. recheck=true forces
     * a fresh probe, which is what the "Re-check" button in the settings uses after a
     * device was powered on or reflashed.
     */
    this.getOctoScaleFirmwareStatus = function (recheck, responseHandler) {
        var url = _buildPluginUrl("octoscale/firmwareStatus");
        if (recheck === true) {
            url += "?recheck=true";
        }

        _callApi(
            url,
            {method: "GET"},
            function (data) {
                responseHandler(
                    data || {
                        success: false,
                        error: gettext("No answer from the plugin backend.")
                    }
                );
            },
            function (body, rawText) {
                responseHandler(
                    body || {
                        success: false,
                        error:
                            rawText ||
                            gettext("Could not read the OctoScale firmware status.")
                    }
                );
            }
        );
    };

    /** Reads the current weight from the OctoScale. */
    this.getOctoScaleWeight = function (responseHandler) {
        _callApi(
            _buildPluginUrl("octoscale/weight"),
            {method: "GET"},
            function (data) {
                responseHandler(
                    data || {
                        success: false,
                        error: gettext("No answer from the plugin backend.")
                    }
                );
            },
            function (body, rawText) {
                responseHandler(
                    body || {
                        success: false,
                        error: rawText || gettext("Could not read the weight.")
                    }
                );
            }
        );
    };

    /** Zeroes the OctoScale. */
    this.tareOctoScale = function (responseHandler) {
        _callApi(
            _buildPluginUrl("octoscale/tare"),
            {method: "POST"},
            function (data) {
                responseHandler(
                    data || {
                        success: false,
                        error: gettext("No answer from the plugin backend.")
                    }
                );
            },
            function (body, rawText) {
                responseHandler(
                    body || {
                        success: false,
                        error: rawText || gettext("Could not tare the scale.")
                    }
                );
            }
        );
    };

    /** Asks whether the tag on the reader carries a known spool key. */
    this.getOctoScaleTagKeyStatus = function (responseHandler) {
        // Returns only a status per key ("missing"/"invalid"/"ok"), never the key itself -
        // the values are admin-restricted and the dialog has no reason to hold them.
        _callApi(
            _buildPluginUrl("octoscale/tagKeyStatus"),
            {method: "GET"},
            function (data) {
                responseHandler(
                    data || {
                        success: false,
                        error: gettext("No answer from the plugin backend.")
                    }
                );
            },
            function (body, rawText) {
                responseHandler(
                    body || {
                        success: false,
                        error: rawText || gettext("Could not read the vendor key status.")
                    }
                );
            }
        );
    };

    /** Asks whether the NFC reader is ready and a tag is present. */
    this.getOctoScaleNfcStatus = function (responseHandler) {
        _callApi(
            _buildPluginUrl("octoscale/nfc"),
            {method: "GET"},
            function (data) {
                responseHandler(
                    data || {
                        success: false,
                        error: gettext("No answer from the plugin backend.")
                    }
                );
            },
            function (body, rawText) {
                responseHandler(
                    body || {
                        success: false,
                        error: rawText || gettext("Could not read the NFC status.")
                    }
                );
            }
        );
    };

    /**
     * No tagFormat parameter anymore: the firmware picks the format from the tag actually
     * on the reader and reports which one it used via getOctoScaleWriteStatus below. This
     * call only starts the write (device answers 202) - it does not wait for the result.
     * `force` overrides the firmware's refusal to overwrite a tag it recognized as a
     * foreign vendor tag (it answers 409 otherwise). Only ever set after the user
     * explicitly confirmed - see foreignTagConfirmed in SpoolManager-OctoScale.js.
     */
    this.writeOctoScaleTag = function (databaseId, responseHandler, force) {
        var payload = {databaseId: databaseId};
        if (force === true) {
            payload.force = true;
        }

        _callApi(
            _buildPluginUrl("octoscale/writeTag"),
            {method: "POST", body: JSON.stringify(payload)},
            function (data) {
                responseHandler(
                    data || {
                        success: false,
                        error: gettext("No answer from the plugin backend.")
                    }
                );
            },
            function (body, rawText) {
                responseHandler(
                    body || {
                        success: false,
                        error: rawText || gettext("Could not write the tag.")
                    }
                );
            }
        );
    };

    /**
     * Reads a vendor tag (Bambu, Anycubic, Elegoo, ...) currently on the reader and returns
     * the spool fields it describes:
     * {success, parsed, parserId, parserLabel, fields, uid, rfidTagKey,
     * matchedSpoolId, matchedSpoolDisplayName, matchedBy ("tagId" | "uid" | null),
     * uidMatchedSpoolId, uidMatchedSpoolDisplayName, match, diagnostics}
     * An OctoScale extended tag is matched by the spool id written on it first, its UID
     * second; uidMatchedSpoolId is set only when the two point at different spools.
     * Nothing is stored - the answer is a suggestion the user confirms in a dialog.
     * Synchronous from the caller's point of view but slow (the device may need a couple of
     * seconds), so only ever call this on an explicit user action, never from a poll.
     */
    this.readOctoScaleTag = function (responseHandler) {
        _callApi(
            _buildPluginUrl("octoscale/readTag"),
            {method: "POST", body: JSON.stringify({})},
            function (data) {
                responseHandler(
                    data || {
                        success: false,
                        error: gettext("No answer from the plugin backend.")
                    }
                );
            },
            function (body, rawText) {
                responseHandler(
                    body || {
                        success: false,
                        error: rawText || gettext("Could not read the tag.")
                    }
                );
            }
        );
    };

    /**
     * Polls the result of a write started via writeOctoScaleTag. Returns
     * {success, pending, done, ok, error, format, bytesWritten, droppedFields, warning}. Stop
     * polling once done=true - the device self-clears its status after being read once.
     */
    this.getOctoScaleWriteStatus = function (responseHandler) {
        _callApi(
            _buildPluginUrl("octoscale/writeStatus"),
            {method: "GET"},
            function (data) {
                responseHandler(
                    data || {
                        success: false,
                        error: gettext("No answer from the plugin backend.")
                    }
                );
            },
            function (body, rawText) {
                responseHandler(
                    body || {
                        success: false,
                        error: rawText || gettext("Could not read the write status.")
                    }
                );
            }
        );
    };

    /**
     * Teaches a spool the rfidTagKey derived from a tag's UID - used to auto-resolve
     * OpenPrintTag tags after a write, since that format stores no database id on the tag
     * itself (see TagFormats.TAG_FORMAT_NFCV_OPENPRINTTAG). Never overwrites an existing,
     * different key or a key already claimed by another spool unless force=true; check
     * responseData.taught/.reason ("noUid"/"unchanged"/"existingKeyDiffers"/"collision"/
     * "taught") rather than only responseData.success, which is true even when nothing was
     * written (an expected outcome, not a request failure).
     */
    this.teachOctoScaleRfidTagKey = function (databaseId, uid, force, responseHandler) {
        var payload = {databaseId: databaseId, uid: uid, force: force === true};

        _callApi(
            _buildPluginUrl("octoscale/teachRfidTagKey"),
            {method: "POST", body: JSON.stringify(payload)},
            function (data) {
                responseHandler(
                    data || {
                        success: false,
                        error: gettext("No answer from the plugin backend.")
                    }
                );
            },
            function (body, rawText) {
                responseHandler(
                    body || {
                        success: false,
                        error: rawText || gettext("Could not teach in the tag UID.")
                    }
                );
            }
        );
    };

    ////////////////////////////////////////////////////////////////////////////////////////////////// DELETE Spool-Item
    /**
     * Deletes a spool.
     *
     * @param {number} databaseId - Spool id.
     * @param {function(Object)} responseHandler - Gets the answer.
     */
    this.callDeleteSpool = function (databaseId, responseHandler) {
        _callApi(
            _buildPluginUrl("deleteSpool/" + databaseId),
            {method: "DELETE"},
            function () {
                responseHandler();
            }
        );
    };

    ////////////////////////////////////////////////////////////////////////////////////////////////// SELECT Spool-Item
    /** Loads a spool into a tool, or removes it. */
    this.callSelectSpool = function (
        toolIndex,
        databaseId,
        commitCurrentSpoolValues,
        responseHandler
    ) {
        if (databaseId == null) {
            databaseId = -1;
        }
        var payload = {
            databaseId: databaseId,
            toolIndex: toolIndex
        };
        if (commitCurrentSpoolValues !== undefined) {
            payload.commitCurrentSpoolValues = commitCurrentSpoolValues;
        }
        _callApi(
            _buildPluginUrl("selectSpool"),
            {method: "PUT", body: JSON.stringify(payload)},
            function (data) {
                responseHandler(data);
            }
        );
    };

    /////////////////////////////////////////////////////////////////////////////////////////////////// ALLOWED TO PRINT
    /** Runs the print start checks for the selected job. */
    this.allowedToPrint = function (responseHandler) {
        _callApi(_buildPluginUrl("allowedToPrint"), {method: "GET"}, function (data) {
            responseHandler(data);
        });
    };

    /////////////////////////////////////////////////////////////////////////////////////////////////// START PRINT CONFIRMED
    /** Tells the server the print start was confirmed. */
    this.startPrintConfirmed = function (responseHandler) {
        _callApi(
            _buildPluginUrl("startPrintConfirmed"),
            {method: "GET"},
            function (data) {
                responseHandler(data);
            }
        );
    };

    //////////////////////////////////////////////////////////////////////////////////////////////////// DELETE Database
    /**
     * Deletes a database.
     *
     * @param {string} databaseType - `local` or `external`.
     * @param {Object} databaseSettings - Connection settings.
     * @param {function(Object)} responseHandler - Gets the answer.
     */
    this.callDeleteDatabase = function (databaseType, databaseSettings, responseHandler) {
        var jsonPayload = ko.toJSON(databaseSettings);
        _callApi(
            _buildPluginUrl("deleteDatabase/" + databaseType),
            {method: "POST", body: jsonPayload},
            function (data) {
                responseHandler(data);
            }
        );
    };

    //////////////////////////////////////////////////////////////////////////////////////////////////// Copy Database
    /** Copies the local database into the external one. */
    this.callCopyDatabase = function (databaseSettings, responseHandler) {
        var jsonPayload = ko.toJSON(databaseSettings);
        _callApi(
            _buildPluginUrl("copyDatabase"),
            {method: "POST", body: jsonPayload},
            function (data) {
                responseHandler(data);
            }
        );
    };

    ////////////////////////////////////////////////////////////////////////////////////////////////// DOWNLOAD Database
    /** URL to download the local database file. */
    this.getDownloadDatabaseUrl = function () {
        return _addApiKeyIfNecessary("./plugin/" + this.pluginId + "/downloadDatabase");
    };

    /** Loads the SpoolmanDB vendors. */
    this.getSpoolmanDbVendors = function (responseHandler) {
        _callSpoolmanDb("spoolmanDbVendors", responseHandler);
    };

    ////////////////////////////////////////////////////////////////////////////////// U1 RFID

    /** Detection-chain status of the Snapmaker U1 RFID reader (settings display). */
    this.getU1RfidStatus = function (responseHandler) {
        _callApi(
            _buildPluginUrl("u1Rfid/status"),
            {method: "GET"},
            function (data) {
                responseHandler(data || {supported: false});
            },
            function (body) {
                responseHandler(body || {supported: false});
            }
        );
    };

    /** "Test connection" button - re-runs the chain and lists all channels. */
    this.testU1RfidConnection = function (responseHandler) {
        _callApi(
            _buildPluginUrl("u1Rfid/test"),
            {method: "POST"},
            function (data) {
                responseHandler(data || {ok: false, message: gettext("No response")});
            },
            function (body) {
                responseHandler(body || {ok: false, message: "Request failed"});
            }
        );
    };

    /** Last unknown tag UIDs per channel, for the "adopt UID" button in the edit dialog. */
    this.getU1RfidUnknownTags = function (responseHandler) {
        _callApi(
            _buildPluginUrl("u1Rfid/unknownTags"),
            {method: "GET"},
            function (data) {
                responseHandler(data || {});
            },
            function () {
                responseHandler({});
            }
        );
    };

    /** Loads the SpoolmanDB materials of a vendor. */
    this.getSpoolmanDbMaterials = function (vendor, responseHandler) {
        _callSpoolmanDb(
            "spoolmanDbMaterials?" + _buildRequestQuery({vendor: vendor}),
            responseHandler
        );
    };

    /** Loads the SpoolmanDB products of a vendor and material. */
    this.getSpoolmanDbProducts = function (vendor, material, responseHandler) {
        _callSpoolmanDb(
            "spoolmanDbProducts?" +
                _buildRequestQuery({vendor: vendor, material: material}),
            responseHandler
        );
    };

    /** Downloads the SpoolmanDB data again. */
    this.refreshSpoolmanDb = function (responseHandler) {
        _callApi(
            _buildPluginUrl("spoolmanDbRefresh"),
            {method: "POST"},
            function (data) {
                _spoolmanDbRequestCache = {};
                responseHandler(data || {enabled: false, status: "error"});
            },
            function (body) {
                responseHandler(body || {enabled: false, status: "error"});
            }
        );
    };

    /** Loads the state of the cached TigerTag id tables. */
    this.getTigerTagIdsStatus = function (responseHandler) {
        _callApi(
            _buildPluginUrl("tigerTagIdsStatus"),
            {method: "GET"},
            function (data) {
                responseHandler(data || {status: {status: "error"}});
            },
            function (body) {
                responseHandler(body || {status: {status: "error"}});
            }
        );
    };

    /** Downloads the TigerTag id tables again. */
    this.refreshTigerTagIds = function (responseHandler) {
        _callApi(
            _buildPluginUrl("tigerTagIdsRefresh"),
            {method: "POST"},
            function (data) {
                responseHandler(data || {status: {status: "error"}});
            },
            function (body) {
                responseHandler(body || {status: {status: "error"}});
            }
        );
    };

    /** Loads how a spool maps onto TigerTag ids. */
    this.getTigerTagResolution = function (databaseId, responseHandler) {
        _callApi(
            _buildPluginUrl("spool/" + databaseId + "/tigerTagResolution"),
            {method: "GET"},
            function (data) {
                responseHandler(data || {success: false, wouldSucceed: null});
            },
            function (body) {
                responseHandler(body || {success: false, wouldSucceed: null});
            }
        );
    };
}
