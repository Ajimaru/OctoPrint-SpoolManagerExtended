/*
 * Shared MQTT settings tab: topic preview, status line and the field adapter.
 * Keep this file identical in SpoolManagerExtended, TempETA and
 * MaintenanceManagerProPlus; only NAMESPACE differs. Pure functions run under
 * Node for the tests.
 *
 * Author: Ajimaru
 * License: AGPLv3
 */
/* global module */
(function (root) {
    "use strict";

    var NAMESPACE = "SpoolManagerExtendedMqtt";

    var KEYS = [
        "enabled",
        "base",
        "append",
        "instance",
        "qos",
        "retain",
        "interval",
        "discovery",
        "prefix"
    ];

    // Same rules as slugify() in mqttcore.py.
    function slugify(value) {
        var slug = String(value === undefined || value === null ? "" : value)
            .trim()
            .toLowerCase()
            .replace(/[^a-z0-9_]+/g, "_")
            .replace(/^_+|_+$/g, "");
        return slug || "octoprint";
    }

    // Same rules as cleanTopic() in mqttcore.py.
    function cleanTopic(value, fallback) {
        var topic = String(value === undefined || value === null ? "" : value)
            .replace(/[+#\u0000]/g, "")
            .trim()
            .replace(/^\/+|\/+$/g, "")
            .trim();
        return topic || fallback;
    }

    function stateTopic(base, instance, append) {
        return append ? base + "/" + slugify(instance) : base;
    }

    // entries: [{suffix, note}]; suffix "" is the state topic itself.
    function topicList(base, instance, append, entries) {
        var topic = stateTopic(base, instance, append);
        return (entries || []).map(function (entry) {
            return {
                topic: entry.suffix ? topic + "/" + entry.suffix : topic,
                note: entry.note || ""
            };
        });
    }

    // Same as Identity.device() in mqttcore.py.
    function deviceName(product, instance) {
        return (
            product + " (" + (String(instance || "").trim() || slugify(instance)) + ")"
        );
    }

    function ageText(seconds, t) {
        if (typeof seconds !== "number" || !isFinite(seconds)) {
            return "";
        }
        if (seconds < 2) {
            return t("just now");
        }
        if (seconds < 120) {
            return t("%(n)s s ago").replace("%(n)s", Math.round(seconds));
        }
        if (seconds < 7200) {
            return t("%(n)s min ago").replace("%(n)s", Math.round(seconds / 60));
        }
        return t("%(n)s h ago").replace("%(n)s", Math.round(seconds / 3600));
    }

    // Three badges: state "ok", "warn" or "off" plus a label and an optional detail.
    function statusView(status, t) {
        if (!status) {
            return {
                plugin: {state: "off", text: t("checking…")},
                broker: {state: "off", text: t("unknown"), detail: ""},
                ha: {state: "off", text: t("unknown")}
            };
        }
        var plugin = status.pluginInstalled
            ? {state: "ok", text: t("installed")}
            : {state: "warn", text: t("missing")};
        var broker;
        if (!status.pluginInstalled || !status.enabled) {
            broker = {
                state: "off",
                text: status.enabled ? t("unknown") : t("MQTT off"),
                detail: ""
            };
        } else if (status.connected === true) {
            broker = {state: "ok", text: t("connected"), detail: ""};
        } else if (status.connected === false) {
            broker = {state: "warn", text: t("not reachable"), detail: ""};
        } else {
            broker = {state: "off", text: t("unknown"), detail: ""};
        }
        var age = ageText(status.lastPublishAge, t);
        if (age && status.pluginInstalled && status.enabled) {
            broker.detail = t("last publish %(age)s").replace("%(age)s", age);
        }
        var ha;
        if (!status.discovery) {
            ha = {state: "off", text: t("discovery off")};
        } else if (!status.pluginInstalled) {
            ha = {state: "off", text: t("not announced")};
        } else if (status.entities > 0) {
            ha = {
                state: "ok",
                text:
                    status.entities === 1
                        ? t("1 entity")
                        : t("%(n)s entities").replace("%(n)s", status.entities)
            };
        } else {
            ha = {state: "off", text: t("not announced")};
        }
        return {plugin: plugin, broker: broker, ha: ha};
    }

    /*
     * Knockout adapter the shared tab template binds to.
     *
     * options.settings(): the plugin's settings observables (or null before load)
     * options.keys: setting name for each of KEYS
     * options.topics(): [{suffix, note}] of the plugin's topics
     * options.fetchStatus(): a promise of {status, instancePlaceholder}
     * options.available(): false disables the whole tab (optional)
     * options.product: the device name in Home Assistant, before the instance
     * options.defaults: {base, prefix}; options.interval: {min, max, step}
     */
    function createSettings(ko, options) {
        var t =
            options.gettext ||
            function (text) {
                return text;
            };
        var self = {};

        function setting(key) {
            var settings = options.settings();
            var name = options.keys[key];
            return settings && name && settings[name] ? settings[name] : null;
        }

        KEYS.forEach(function (key) {
            self[key] = ko.pureComputed({
                read: function () {
                    var observable = setting(key);
                    return observable ? observable() : undefined;
                },
                write: function (value) {
                    var observable = setting(key);
                    if (observable) {
                        observable(value);
                    }
                }
            });
        });

        self.defaults = options.defaults || {};
        self.intervalMin = (options.interval || {}).min;
        self.intervalMax = (options.interval || {}).max;
        self.intervalStep = (options.interval || {}).step || 1;
        self.qosOptions = [
            {value: 0, label: t("0 – at most once")},
            {value: 1, label: t("1 – at least once")},
            {value: 2, label: t("2 – exactly once")}
        ];

        self.status = ko.observable(null);
        self.instancePlaceholder = ko.observable("");
        self.refreshing = ko.observable(false);

        self.available = ko.pureComputed(function () {
            return options.available ? Boolean(options.available()) : true;
        });
        self.controlsEnabled = ko.pureComputed(function () {
            return self.available() && Boolean(self.enabled());
        });
        self.prefixEnabled = ko.pureComputed(function () {
            return self.controlsEnabled() && Boolean(self.discovery());
        });
        self.retainHint = ko.pureComputed(function () {
            return Boolean(self.enabled()) && Boolean(self.discovery()) && !self.retain();
        });
        self.pluginMissing = ko.pureComputed(function () {
            var status = self.status();
            return Boolean(status) && !status.pluginInstalled;
        });
        self.view = ko.pureComputed(function () {
            return statusView(self.status(), t);
        });
        self.instanceShown = ko.pureComputed(function () {
            return String(self.instance() || self.instancePlaceholder() || "").trim();
        });
        self.topics = ko.pureComputed(function () {
            var base = cleanTopic(self.base(), self.defaults.base || "");
            return topicList(
                base,
                self.instanceShown(),
                Boolean(self.append()),
                options.topics()
            );
        });
        self.deviceName = ko.pureComputed(function () {
            return deviceName(options.product || "", self.instanceShown());
        });

        self.refresh = function () {
            if (!options.fetchStatus) {
                return;
            }
            self.refreshing(true);
            var request = options.fetchStatus();
            var done = function () {
                self.refreshing(false);
            };
            request.then(function (response) {
                self.status((response && response.status) || null);
                self.instancePlaceholder(
                    (response && response.instancePlaceholder) || ""
                );
                done();
            }, done);
        };

        return self;
    }

    var api = {
        KEYS: KEYS,
        slugify: slugify,
        cleanTopic: cleanTopic,
        stateTopic: stateTopic,
        topicList: topicList,
        deviceName: deviceName,
        ageText: ageText,
        statusView: statusView,
        createSettings: createSettings
    };

    if (typeof module !== "undefined" && module.exports) {
        module.exports = api;
    }
    if (root) {
        root[NAMESPACE] = api;
    }
})(typeof window !== "undefined" ? window : null);
