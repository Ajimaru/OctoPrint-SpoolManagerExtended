// Tests for which database an error of the server is shown next to; run with
// `node --test tests/js/*.test.js`.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const FILE = path.join(
    __dirname,
    "../../octoprint_SpoolManagerExtended/static/js/SpoolManager.js"
);

// OctoPrint puts the file into one bundle, so it exports nothing. The view model is only
// made once the page is ready, which never happens here.
const context = vm.createContext({
    window: {},
    $: () => {},
    gettext: (text) => "de: " + text
});
vm.runInContext(fs.readFileSync(FILE, "utf8"), context, {filename: FILE});

/** The errors shown next to the local and the external database. */
function shown(localErrorMessage, externalErrorMessage, isOutdated) {
    const errors = context.spoolManagerExtendedDatabaseErrors(
        {localErrorMessage, externalErrorMessage},
        isOutdated
    );
    return [errors.local, errors.external];
}

test("an error stands next to the database it belongs to, translated", () => {
    assert.deepEqual(shown("broken", ""), ["de: broken", ""]);
    assert.deepEqual(shown("", "refused"), ["", "de: refused"]);
    assert.deepEqual(shown("broken", "refused"), ["de: broken", "de: refused"]);
});

test("without an error nothing is shown", () => {
    assert.deepEqual(shown("", ""), ["", ""]);
    assert.deepEqual(shown(undefined, null), ["", ""]);
});

test("the error of an external database the dialog left is not shown", () => {
    assert.deepEqual(shown("broken", "refused", true), ["de: broken", ""]);
    assert.deepEqual(shown("", "refused", true), ["", ""]);
});
