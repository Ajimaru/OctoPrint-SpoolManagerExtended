// Tests for which answer about the selected spools may be shown; run with
// `node --test tests/js/*.test.js`.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const FILE = path.join(
    __dirname,
    "../../octoprint_SpoolManagerExtended/static/js/common/utils.js"
);

/** A guard for the requests of one kind. */
function guard() {
    const context = vm.createContext({window: {}});
    vm.runInContext(fs.readFileSync(FILE, "utf8"), context, {filename: FILE});
    return context.SPOOLMANAGER_UTILS.createRequestGuard();
}

test("the answer to the only request counts", () => {
    const isCurrent = guard().begin();
    assert.equal(isCurrent(), true);
    assert.equal(isCurrent(), true);
});

test("a second request does not outdate the first", () => {
    const requests = guard();
    const isFirstCurrent = requests.begin();
    const isSecondCurrent = requests.begin();
    assert.deepEqual([isFirstCurrent(), isSecondCurrent()], [true, true]);
});

test("what was asked before a change does not count any more", () => {
    const requests = guard();
    const isCurrent = requests.begin();
    requests.invalidate();
    assert.equal(isCurrent(), false);
    assert.equal(requests.begin()(), true);
});
