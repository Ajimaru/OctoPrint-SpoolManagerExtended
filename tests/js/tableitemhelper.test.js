// Tests for how often the spool table asks the server for its rows; run with
// `node --test tests/js/*.test.js`.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const FILE = path.join(
    __dirname,
    "../../octoprint_SpoolManagerExtended/static/js/TableItemHelper.js"
);

/** A minimal Knockout: observables tell their subscribers, computeds run once at once. */
const ko = {
    observable(value) {
        const listeners = [];
        const result = function (next) {
            if (arguments.length && next !== value) {
                value = next;
                listeners.forEach((listener) => listener(next));
            }
            return value;
        };
        result.subscribe = (listener) => listeners.push(listener);
        return result;
    },
    observableArray: (value) => ko.observable(value || []),
    dependentObservable(read) {
        read();
        return read;
    }
};

/** A table helper starting with `pageSize`, and the page sizes it has asked for. */
function table(pageSize) {
    const requested = [];
    const context = vm.createContext({
        ko,
        Modernizr: {localstorage: false},
        SPOOLMANAGER_UTILS: {buildShowAllForFilterKo: () => ko.observable(true)}
    });
    vm.runInContext(fs.readFileSync(FILE, "utf8"), context, {filename: FILE});
    const helper = new context.SpoolManagerExtendedTableItemHelper(
        (tableQuery) => requested.push(tableQuery.selectedPageSize),
        pageSize,
        "displayName",
        "all",
        "test."
    );
    return {helper, requested};
}

test("creating the table asks for nothing", () => {
    for (const pageSize of [25, "all"]) {
        const {helper, requested} = table(pageSize);
        helper.paginatedItems();
        assert.deepEqual(requested, []);
    }
});

test("the first load asks once, with the page size it was created with", () => {
    for (const pageSize of [25, "all"]) {
        const {helper, requested} = table(pageSize);
        helper.enableLoadingAndReload();
        helper.paginatedItems();
        assert.deepEqual(requested, [pageSize]);
    }
});

test("all rows are one page", () => {
    const {helper} = table("all");
    assert.equal(helper.pageSize(), 0);
    assert.deepEqual(
        Array.from(helper.pages(), (page) => page.text),
        [1]
    );
});

test("another page size asks once more", () => {
    const {helper, requested} = table(25);
    helper.enableLoadingAndReload();
    helper.selectedPageSize(50);
    assert.deepEqual(requested, [25, 50]);
    assert.equal(helper.pageSize(), 50);
});

test("before the first load another page size asks for nothing", () => {
    const {helper, requested} = table(25);
    helper.selectedPageSize(50);
    assert.deepEqual(requested, []);
});
