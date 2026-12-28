// Tests for the labels of a spool in the dialogs; run with
// `node --test tests/js/*.test.js`.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const COMMON = path.join(
    __dirname,
    "../../octoprint_SpoolManagerExtended/static/js/common"
);
const ESTIMATED = "weight-estimated";

const context = vm.createContext({window: {}});
for (const name of ["constants.js", "utils.js"]) {
    const file = path.join(COMMON, name);
    vm.runInContext(fs.readFileSync(file, "utf8"), context, {filename: file});
}
const utils = context.SPOOLMANAGER_UTILS;

/** The result of a function of the plugin as an array of this file, to compare it. */
const plain = (labels) => Array.from(labels);

test("the marker the tests use is the one of the plugin", () => {
    assert.equal(context.SPOOLMANAGER_CONSTANTS.LABEL_WEIGHT_ESTIMATED, ESTIMATED);
});

test("labels come as a list or as the JSON text of one", () => {
    assert.deepEqual(plain(utils.parseLabels(["dry", "new"])), ["dry", "new"]);
    assert.deepEqual(plain(utils.parseLabels('["dry", "new"]')), ["dry", "new"]);
    assert.deepEqual(plain(utils.parseLabels("dry")), ["dry"]);
});

test("a spool without labels has none, whatever was shown before", () => {
    for (const value of [undefined, null, "", "null", "[]", "5", "{}", 5]) {
        assert.deepEqual(plain(utils.parseLabels(value)), []);
    }
});

test("the list handed in is not shared", () => {
    const labels = ["dry"];
    assert.notEqual(utils.parseLabels(labels), labels);
    utils.addLabel(labels, "new");
    assert.deepEqual(labels, ["dry"]);
});

test("a new label goes to the end, without the blanks around it", () => {
    assert.deepEqual(plain(utils.addLabel(["dry"], "  half full ")), [
        "dry",
        "half full"
    ]);
});

test("nothing, a label twice and the marker are not added", () => {
    for (const text of ["", "   ", null, undefined, "dry", " dry ", ESTIMATED]) {
        assert.deepEqual(plain(utils.addLabel(["dry"], text)), ["dry"]);
    }
});

test("the marker for an estimated weight is hidden and stays", () => {
    const labels = [ESTIMATED, "dry"];
    assert.deepEqual(plain(utils.visibleLabels(labels)), ["dry"]);
    assert.deepEqual(plain(utils.addLabel(labels, "new")), [ESTIMATED, "dry", "new"]);
});
