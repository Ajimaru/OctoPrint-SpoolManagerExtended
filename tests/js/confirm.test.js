// Tests for the questions of the plugin; run with `node --test tests/js/*.test.js`.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const FILE = path.join(
    __dirname,
    "../../octoprint_SpoolManagerExtended/static/js/common/dialogs.js"
);

/**
 * Ask a question and answer it.
 *
 * @param {string} method - `confirm`, `confirmDanger` or `choose`.
 * @param {function(Object)} answer - Gets what OctoPrint's dialog was called with.
 * @param {Object} [options] - Options of the question.
 * @returns {Promise<Object>} The `result` and what the `dialog` was called with.
 */
async function ask(method, answer, options) {
    const dialogs = [];
    const context = vm.createContext({
        $: {extend: Object.assign},
        gettext: (text) => text,
        showConfirmationDialog: (dialog) => dialogs.push(dialog)
    });
    vm.runInContext(fs.readFileSync(FILE, "utf8"), context, {filename: FILE});
    const question = context.SPOOLMANAGER_DIALOGS[method](options || {title: "Title"});
    assert.equal(dialogs.length, 1);
    answer(dialogs[0]);
    return {result: await question, dialog: dialogs[0]};
}

for (const method of ["confirm", "confirmDanger"]) {
    test(`${method}: only the button of the question means yes`, async () => {
        const yes = await ask(method, (dialog) => dialog.onproceed());
        assert.equal(yes.result, true);

        // Cancel, the x, the Escape key and a click beside the dialog all just close it.
        const no = await ask(method, (dialog) => dialog.onclose());
        assert.equal(no.result, false);
    });

    test(`${method}: closing the dialog after a yes does not take it back`, async () => {
        const {result} = await ask(method, (dialog) => {
            dialog.onproceed();
            dialog.onclose();
        });
        assert.equal(result, true);
    });
}

test("the button is only red for what cannot be undone", async () => {
    const close = (dialog) => dialog.onclose();
    assert.equal((await ask("confirm", close)).dialog.proceedClass, "primary");
    assert.equal((await ask("confirmDanger", close)).dialog.proceedClass, "danger");
});

test("the options of the caller are not changed", async () => {
    const options = {title: "Title"};
    await ask("confirmDanger", (dialog) => dialog.onclose(), options);
    assert.deepEqual(options, {title: "Title"});
});

test("the buttons have a text without one from the caller", async () => {
    const close = (dialog) => dialog.onclose();
    const {dialog} = await ask("confirm", close);
    assert.deepEqual([dialog.cancel, dialog.proceed], ["Cancel", "Proceed"]);

    const own = await ask("confirm", close, {cancel: "Keep spool", proceed: "Delete"});
    assert.deepEqual([own.dialog.cancel, own.dialog.proceed], ["Keep spool", "Delete"]);
});

test("choose: tells which button was pressed", async () => {
    for (const index of [0, 2]) {
        const {result} = await ask("choose", (dialog) => dialog.onproceed(index));
        assert.equal(result, index);
    }
    assert.equal((await ask("choose", (dialog) => dialog.onclose())).result, null);
});

test("names in a question are text, not HTML", () => {
    const context = vm.createContext({});
    vm.runInContext(fs.readFileSync(FILE, "utf8"), context, {filename: FILE});
    const dialogs = context.SPOOLMANAGER_DIALOGS;

    assert.equal(
        dialogs.escapeHtml(`<img src="x" alt='&'>`),
        "&lt;img src=&quot;x&quot; alt=&#39;&amp;&#39;&gt;"
    );
    assert.equal(dialogs.escapeHtml(null), "");
    assert.equal(dialogs.escapeHtml(0), "0");
    // No tag is left, whatever is nested in another one.
    assert.equal(dialogs.stripHtmlTags("<<a>script>"), "script>");
    assert.equal(dialogs.stripHtmlTags("<b>PLA</b>"), "PLA");
});
