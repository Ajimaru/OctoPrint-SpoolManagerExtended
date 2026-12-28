// Tests for what the browser remembers of the spool table; run with
// `node --test tests/js/*.test.js`.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const FILE = path.join(
    __dirname,
    "../../octoprint_SpoolManagerExtended/static/js/SpoolManager-BrowserSettings.js"
);
const PAGE_SIZE = "spoolmanager.table.selectedPageSize";
const NOTE = "spoolmanager.table.visible.note";

/** The browser settings on top of `storage`, which holds text only, like localStorage. */
function browserSettings(storage) {
    // OctoPrint puts the file into one bundle, so it exports nothing.
    const context = vm.createContext({});
    vm.runInContext(fs.readFileSync(FILE, "utf8"), context, {filename: FILE});
    return new context.SpoolManagerExtendedBrowserSettings(storage);
}

/** A minimal Knockout observable. */
function observable(value) {
    const listeners = [];
    const result = function (next) {
        if (arguments.length) {
            value = next;
            listeners.forEach((listener) => listener(next));
        }
        return value;
    };
    result.subscribe = (listener) => listeners.push(listener);
    return result;
}

test("the page size comes back as the number or word it was", () => {
    assert.equal(browserSettings({[PAGE_SIZE]: "50"}).pageSize(), 50);
    assert.equal(browserSettings({[PAGE_SIZE]: "all"}).pageSize(), "all");
});

test("without a usable page size the default counts", () => {
    for (const storage of [{}, {[PAGE_SIZE]: "many"}, {[PAGE_SIZE]: "0"}, null]) {
        assert.equal(browserSettings(storage).pageSize(), 25);
    }
});

test("a new page size is stored", () => {
    const storage = {};
    browserSettings(storage).storePageSize("all");
    assert.deepEqual(storage, {[PAGE_SIZE]: "all"});
    browserSettings(null).storePageSize(10);
});

test("hidden columns stay hidden, new ones keep their default", () => {
    const storage = {[NOTE]: "false"};
    const visibility = {note: observable(true), used: observable(true)};

    browserSettings(storage).bindColumnVisibility(visibility);

    assert.equal(visibility.note(), false);
    assert.equal(visibility.used(), true);
});

test("showing or hiding a column is stored", () => {
    const storage = {};
    const visibility = {note: observable(true)};

    browserSettings(storage).bindColumnVisibility(visibility);
    visibility.note(false);

    assert.equal(String(storage[NOTE]), "false");
});

test("without a storage the columns still switch", () => {
    const visibility = {note: observable(true)};

    browserSettings(null).bindColumnVisibility(visibility);
    visibility.note(false);

    assert.equal(visibility.note(), false);
});
