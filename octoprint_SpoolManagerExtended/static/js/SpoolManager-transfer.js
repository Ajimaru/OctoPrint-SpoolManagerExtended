/**
 * Shared Export / Import tab: downloads, the backup before an import and its result.
 * Keep this file identical in SpoolManagerExtended, PrintJobHistoryExtended and
 * MaintenanceManagerProPlus; only NAMESPACE differs. Runs under Node for the tests.
 *
 * Author: Ajimaru
 * License: AGPLv3
 */
(function (root) {
    "use strict";

    var NAMESPACE = "SpoolManagerExtendedTransfer";

    /**
     * The file name in a Content-Disposition header.
     *
     * @param {?string} header - Value of the header.
     * @returns {string} The name, empty without one.
     */
    function fileNameOf(header) {
        var encoded = /filename\*=UTF-8''([^;]+)/i.exec(header || "");
        if (encoded) {
            return decodeURIComponent(encoded[1]);
        }
        var plain = /filename="([^"]+)"|filename=([^;]+)/i.exec(header || "");
        return plain ? (plain[1] || plain[2]).trim() : "";
    }

    /**
     * Turns a refused request into an error for the tab.
     *
     * @param {number} status - HTTP status.
     * @param {string} text - Body: a message, JSON with `error` or `errors`, or a page.
     * @param {function(string): string} t - Translates a text.
     * @returns {Error} With the messages of the rows in `errors`, if there are any.
     */
    function failure(status, text, t) {
        var body = null;
        try {
            body = JSON.parse(text);
        } catch (_ignored) {
            // not JSON
        }
        var message = String(text || "").trim();
        var errors = [];
        if (body !== null && typeof body === "object") {
            errors = (body.errors || []).slice();
            message = body.error || body.errorMessage || errors.shift() || "";
        }
        if (message === "" || message.charAt(0) === "<") {
            message =
                {
                    403: t("You are not allowed to do this."),
                    413: t("The file is too large.")
                }[status] ||
                t("The server answered with HTTP status %(status)s.").replace(
                    "%(status)s",
                    status
                );
        }
        var error = new Error(t(message));
        error.errors = errors;
        return error;
    }

    /** Hands a file over to the browser's downloads. */
    function saveBlob(blob, fileName) {
        var link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = fileName;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(link.href);
    }

    /** Gives the browser time between two downloads, it may drop the second otherwise. */
    function shortPause() {
        return new Promise(function (resolve) {
            setTimeout(resolve, 300);
        });
    }

    /**
     * fetch() that puts a missing answer into words.
     *
     * @param {string} url - URL.
     * @param {Object} init - Options of fetch().
     * @param {Object} options - `gettext`; `fetch` for tests.
     * @returns {Promise<Response>} The answer.
     */
    function ask(url, init, options) {
        var get = options.fetch || root.fetch.bind(root);
        return get(url, init).catch(function () {
            throw new Error(options.gettext("The server did not answer."));
        });
    }

    /**
     * Downloads a file under the name the server gives it.
     *
     * @param {string} url - URL of the file.
     * @param {Object} options - `gettext`; `fetch` and `save` for tests.
     * @returns {Promise} Rejected if there is no file or an empty one.
     */
    function download(url, options) {
        var t = options.gettext;
        return ask(url, undefined, options).then(function (response) {
            if (!response.ok) {
                return response.text().then(function (text) {
                    throw failure(response.status, text, t);
                });
            }
            var fileName = fileNameOf(response.headers.get("Content-Disposition"));
            return response.blob().then(function (blob) {
                if (!blob || blob.size === 0) {
                    throw new Error(t("The downloaded file is empty."));
                }
                (options.save || saveBlob)(blob, fileName);
            });
        });
    }

    /**
     * Calls a route that answers with JSON.
     *
     * @param {string} url - URL of the route.
     * @param {Object} init - Options of fetch().
     * @param {Object} options - `gettext`; `fetch` for tests.
     * @returns {Promise<Object>} The answer; rejected with a message for the tab.
     */
    function request(url, init, options) {
        return ask(url, init, options).then(function (response) {
            return response.text().then(function (text) {
                if (!response.ok) {
                    throw failure(response.status, text, options.gettext);
                }
                return JSON.parse(text);
            });
        });
    }

    /**
     * Sends a file to an import route.
     *
     * @param {string} url - URL of the route.
     * @param {File} file - The file, sent as `file`.
     * @param {Object} fields - Further form fields.
     * @param {Object} options - `gettext`, `headers`; `fetch` for tests.
     * @returns {Promise<Object>} The answer; rejected with a message for the tab.
     */
    function upload(url, file, fields, options) {
        var form = new FormData();
        form.append("file", file);
        Object.keys(fields).forEach(function (name) {
            form.append(name, fields[name]);
        });
        return request(
            url,
            {method: "POST", body: form, headers: options.headers},
            options
        );
    }

    /**
     * The view model of the tab.
     *
     * `options.imports` holds the imports by name (`csv`, `database`, `dump`). Each has
     * `send(file, mode)`, a promise for the text to show, and may have `confirm(file)`, a
     * promise that tells whether to replace the data, and `mode`, the one to start with.
     *
     * @param {Object} ko - Knockout.
     * @param {Object} options - `gettext`; `database()`: `local`, `mysql`, `postgres` or
     *     empty while unknown; `printing()`; `backup()`: a promise for the backup files as
     *     `{url, optional}`, without a URL for one that stays on the server; `imports`;
     *     `fetch`, `save` and `pause` for tests.
     * @returns {Object} View model.
     */
    function create(ko, options) {
        var t = options.gettext;
        var self = {};
        var sections = [];

        self.running = ko.observable("");
        self.exportError = ko.observable("");

        self.databaseText = ko.pureComputed(function () {
            return (
                {
                    local: t("Local (SQLite)"),
                    mysql: t("External (MySQL / MariaDB)"),
                    postgres: t("External (PostgreSQL)")
                }[options.database()] || ""
            );
        });
        self.hasDatabaseFile = ko.pureComputed(function () {
            return options.database() === "local";
        });
        self.hasDump = ko.pureComputed(function () {
            return options.database() === "mysql";
        });
        // No backup, no import: there is no dump of a PostgreSQL database.
        self.canImport = ko.pureComputed(function () {
            return self.hasDatabaseFile() || self.hasDump();
        });
        self.isPostgres = ko.pureComputed(function () {
            return options.database() === "postgres";
        });

        /** Clears what the last actions reported. */
        function clearResults() {
            self.exportError("");
            sections.forEach(function (section) {
                section.resultText("");
                section.errors([]);
            });
        }

        /** Clears the results and the chosen files. */
        self.reset = function () {
            if (self.running() !== "") {
                return;
            }
            clearResults();
            sections.forEach(function (section) {
                section.forget();
            });
        };

        /**
         * Downloads an export.
         *
         * @param {string} url - URL of the file.
         * @returns {Promise} Settled when done; an error is shown in the tab.
         */
        self.download = function (url) {
            if (self.running() !== "") {
                return Promise.resolve();
            }
            clearResults();
            self.running("export");
            return download(url, options)
                .catch(function (error) {
                    self.exportError(error.message);
                })
                .then(function () {
                    self.running("");
                });
        };

        /** Makes the backup and downloads it; rejected if a needed file is missing. */
        function secure() {
            return Promise.resolve(options.backup()).then(function (files) {
                if (!files || files.length === 0) {
                    throw new Error(t("No backup was created."));
                }
                return files.reduce(function (previous, file, index) {
                    return previous.then(function () {
                        if (!file.url) {
                            return undefined;
                        }
                        var pause =
                            index > 0 ? (options.pause || shortPause)() : undefined;
                        return Promise.resolve(pause)
                            .then(function () {
                                return download(file.url, options);
                            })
                            .catch(function (error) {
                                if (!file.optional) {
                                    throw error;
                                }
                            });
                    });
                }, Promise.resolve());
            });
        }

        Object.keys(options.imports).forEach(function (name) {
            var source = options.imports[name];
            var file = null;
            var section = {
                mode: ko.observable(source.mode || "append"),
                fileName: ko.observable(""),
                resultText: ko.observable(""),
                errors: ko.observable([])
            };

            /** Drops the chosen file. */
            section.forget = function () {
                file = null;
                section.fileName("");
            };

            /**
             * Takes the chosen file.
             *
             * @param {*} data - Binding data.
             * @param {Event} event - Change event of the file input.
             */
            section.chooseFile = function (data, event) {
                var chosen = event.target.files[0];
                if (!chosen) {
                    return;
                }
                clearResults();
                file = chosen;
                section.fileName(chosen.name);
                // Choosing a corrected file of the same name is a change again.
                event.target.value = "";
            };

            section.isRunning = ko.pureComputed(function () {
                return self.running() === name;
            });
            section.canRun = ko.pureComputed(function () {
                return (
                    section.fileName() !== "" &&
                    self.running() === "" &&
                    !options.printing()
                );
            });

            /** Asks before a replace, secures the data and imports the file. */
            section.run = function () {
                if (!section.canRun()) {
                    return Promise.resolve();
                }
                clearResults();
                var mode = section.mode();
                self.running(name);
                return Promise.resolve(
                    mode === "replace" && source.confirm ? source.confirm(file) : true
                )
                    .then(function (confirmed) {
                        if (confirmed !== true) {
                            return undefined;
                        }
                        return secure()
                            .catch(function (error) {
                                throw new Error(
                                    t("Import aborted: %(error)s").replace(
                                        "%(error)s",
                                        function () {
                                            return error.message;
                                        }
                                    )
                                );
                            })
                            .then(function () {
                                return source.send(file, mode);
                            })
                            .then(function (text) {
                                section.resultText(text || "");
                                section.forget();
                            });
                    })
                    .catch(function (error) {
                        section.errors([error.message].concat(error.errors || []));
                    })
                    .then(function () {
                        self.running("");
                    });
            };

            sections.push(section);
            self[name] = section;
        });

        return self;
    }

    var api = {
        fileNameOf: fileNameOf,
        failure: failure,
        download: download,
        request: request,
        upload: upload,
        create: create
    };

    if (typeof module !== "undefined" && module.exports) {
        module.exports = api;
    }
    if (root) {
        root[NAMESPACE] = api;
    }
})(typeof window !== "undefined" ? window : null);
