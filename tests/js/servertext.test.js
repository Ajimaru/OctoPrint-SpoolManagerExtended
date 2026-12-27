// Tests for texts of the server that the browser translates; run with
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
const GERMAN = {
    // the entry with the catalog's metadata
    "": "Project-Id-Version: 1",
    "The database server refused the connection.":
        "Der Datenbankserver hat die Verbindung abgelehnt."
};

// OctoPrint puts the file into one bundle, so it exports nothing. The view model is only
// made once the page is ready, which never happens here.
const context = vm.createContext({
    window: {},
    $: () => {},
    gettext: (text) => (text in GERMAN ? GERMAN[text] : text)
});
vm.runInContext(fs.readFileSync(FILE, "utf8"), context, {filename: FILE});

const shown = (text) => context.spoolManagerExtendedServerText(text);

test("a reason of the server is shown in the language of the browser", () => {
    assert.equal(
        shown("The database server refused the connection."),
        "Der Datenbankserver hat die Verbindung abgelehnt."
    );
});

test("a text without a translation is shown as it is", () => {
    assert.equal(shown("Spool 'PLA' was switched"), "Spool 'PLA' was switched");
});

test("no text stays no text", () => {
    assert.equal(shown(""), "");
    assert.equal(shown(null), "");
    assert.equal(shown(undefined), "");
});
