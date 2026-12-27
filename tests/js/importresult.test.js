// Tests for the result of a CSV import; run with `node --test tests/js/*.test.js`.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const FILE = path.join(
    __dirname,
    "../../octoprint_SpoolManagerExtended/static/js/SpoolManager-ImportDialog.js"
);

const observable = () => {
    let value;
    return (...next) => {
        if (next.length) [value] = next;
        return value;
    };
};
const context = vm.createContext({
    ko: {observable},
    gettext: (text) => text,
    _: {
        sprintf: (text, values) =>
            text.replace(/%\((\w+)\)s/g, (match, name) => values[name])
    }
});
vm.runInContext(fs.readFileSync(FILE, "utf8"), context, {filename: FILE});
const dialog = new context.SpoolManagerExtendedImportDialog();

test("the dialog shows the errors one per line, as plain text", () => {
    for (const importStatus of ["running", "finished"]) {
        dialog.errorMessages("");
        dialog.updateText({
            importStatus,
            importMode: "append",
            importedCount: 0,
            errorCollection: ["[2] a", "[3] <b>b</b>"]
        });
        assert.equal(dialog.errorMessages(), "[2] a\n[3] <b>b</b>");
    }
    assert.equal(dialog.successMessages(), "No spools were imported.");
});
