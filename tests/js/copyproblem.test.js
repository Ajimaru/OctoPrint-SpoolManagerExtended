// Tests for the reason why the local spools cannot be copied into the external
// database; run with `node --test tests/js/*.test.js`.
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
const context = vm.createContext({window: {}, $: () => {}, gettext: (text) => text});
vm.runInContext(fs.readFileSync(FILE, "utf8"), context, {filename: FILE});

/** The reason for two databases with a current scheme and these differences. */
function reason(numbers) {
    return context.spoolManagerExtendedCopyProblem(
        Object.assign(
            {localSpools: 3, localScheme: "14", pluginScheme: 14, externalSpools: 0},
            numbers
        )
    );
}

test("local spools can be copied into an external database without spools", () => {
    assert.equal(reason({}), "");
});

test("a database without the tables of the plugin has no spools", () => {
    assert.equal(reason({externalSpools: "-"}), "");
});

test("spools in the external database are not replaced", () => {
    assert.match(reason({externalSpools: 246}), /external database already holds spools/);
});

test("without local spools there is nothing to copy", () => {
    for (const localSpools of [0, "-", undefined]) {
        assert.match(reason({localSpools}), /no local spools/);
    }
});

test("a local database that cannot be read is not called empty", () => {
    const localError = "Could not connect to the database.";
    const unreadable = {localSpools: "-", localScheme: "-", localError};
    assert.match(reason(unreadable), /could not be read/);
    // Otherwise the external spools would be deleted for a copy that is not possible.
    assert.match(
        reason(Object.assign({externalSpools: 246}, unreadable)),
        /could not be read/
    );
    // A file that does not exist is no error, it has no spools.
    assert.match(reason({localSpools: "-", localError: ""}), /no local spools/);
});

test("a local database with another scheme cannot be copied", () => {
    assert.match(reason({localScheme: "9"}), /older scheme/);
    assert.match(reason({localScheme: "15"}), /newer scheme/);
});

test("what is wrong with the local database comes first", () => {
    // Otherwise the external spools would be deleted for a copy that is not possible.
    assert.match(reason({localSpools: 0, externalSpools: 246}), /no local spools/);
    assert.match(reason({localScheme: "9", externalSpools: 246}), /older scheme/);
});
