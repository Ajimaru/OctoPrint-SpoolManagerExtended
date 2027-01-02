// Tests for the spool in the edit dialog's form: what a copy keeps, and what a tag
// written from the open dialog changes; run with `node --test tests/js/*.test.js`.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const JS = path.join(__dirname, "../../octoprint_SpoolManagerExtended/static/js");

/** A minimal observable: reads, writes, and accepts subscribers it never calls. */
function observable(value) {
    const result = function (next) {
        if (arguments.length) {
            value = next;
        }
        return value;
    };
    result.subscribe = () => {};
    return result;
}

/** The dialog's view model with a spool in its form, but without any page behind it. */
function dialog(fields) {
    const context = vm.createContext({
        console,
        window: {},
        gettext: (text) => text,
        ko: {
            bindingHandlers: {},
            observable,
            observableArray: (value) => observable(value || []),
            pureComputed: (read) => read,
            computed: (read) => read,
            unwrap: (value) => (typeof value === "function" ? value() : value),
            mapping: {
                toJS: (item) =>
                    Object.fromEntries(Object.keys(item).map((key) => [key, item[key]()]))
            }
        }
    });
    for (const name of [
        "common/constants.js",
        "common/utils.js",
        "SpoolManager-OctoScale.js",
        "SpoolManager-EditSpoolDialog.js"
    ]) {
        const file = path.join(JS, name);
        vm.runInContext(fs.readFileSync(file, "utf8"), context, {filename: file});
    }
    const result = new context.SpoolManagerExtendedEditSpoolDialog();
    result.spoolItemForEditing = Object.fromEntries(
        Object.entries(fields).map(([key, value]) => [key, observable(value)])
    );
    return result;
}

test("a copied spool does not keep the tag key of the original", () => {
    const copy = dialog({
        databaseId: 7,
        displayName: "Original",
        rfidTagKey: "04A1B2C3D4E5F6",
        isTemplate: false,
        isInActive: false,
        isSpoolVisible: true,
        color: "#ffffff"
    });
    // what these do needs the page
    copy._refreshNextSpoolId = () => {};
    copy._reColorFilamentIcon = () => {};
    copy._updateActiveSpoolItem = (values) => {
        for (const [key, value] of Object.entries(values)) {
            copy.spoolItemForEditing[key](value);
        }
    };

    copy.copySpoolItem();

    assert.equal(copy.spoolItemForEditing.displayName(), "Original");
    assert.equal(copy.spoolItemForEditing.databaseId(), null);
    assert.equal(copy.spoolItemForEditing.rfidTagKey(), null);
});

test("a key taught while the dialog is open is no unsaved change", () => {
    const open = dialog({
        databaseId: 7,
        version: 3,
        displayName: "Spool",
        rfidTagKey: null
    });
    open._resetFormSnapshot();
    open.spoolItemForEditing.displayName("Edited");

    open._adoptTaughtKey(7, {taught: true, rfidTagKey: "04A1B2C3D4E5F6", version: 4});

    assert.equal(open.spoolItemForEditing.version(), 4);
    assert.equal(open.spoolItemForEditing.rfidTagKey(), "04A1B2C3D4E5F6");
    // the user's own edit is still one
    assert.equal(open._getUnsavedChanges().length, 1);
    assert.match(open._getUnsavedChanges()[0], /Spool -> Edited/);
});

test("a key taught to another spool leaves the form alone", () => {
    const open = dialog({databaseId: 8, version: 3, rfidTagKey: null});
    open._adoptTaughtKey(7, {taught: true, rfidTagKey: "04A1B2C3D4E5F6", version: 4});
    assert.equal(open.spoolItemForEditing.version(), 3);
    assert.equal(open.spoolItemForEditing.rfidTagKey(), null);
});
