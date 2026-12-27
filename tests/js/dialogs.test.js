// Tests for the notifications of the plugin; run with `node --test tests/js/*.test.js`.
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
const NAME = "<img src=x onerror=alert(1)>";

/** The options `method` hands to PNotify, which shows HTML unless told to escape it. */
function shown(method, options) {
    const notices = [];
    const context = vm.createContext({
        $: () => ({length: 0}),
        PNotify: function (pnotifyOptions) {
            notices.push(pnotifyOptions);
        }
    });
    vm.runInContext(fs.readFileSync(FILE, "utf8"), context, {filename: FILE});
    context.SPOOLMANAGER_DIALOGS[method](options);
    assert.equal(notices.length, 1);
    return notices[0];
}

for (const method of ["notify", "notifyWithActions"]) {
    test(`${method}: a spool name is text, not HTML`, () => {
        const options = shown(method, {title: NAME, message: `'${NAME}' was loaded`});

        assert.equal(options.title_escape, true);
        assert.equal(options.text_escape, true);
        assert.equal(options.text, `'${NAME}' was loaded`);
    });

    test(`${method}: a message may be HTML if it says so, its title never`, () => {
        const options = shown(method, {
            title: NAME,
            message: "<b>Text</b>",
            messageIsHtml: true
        });

        assert.equal(options.title_escape, true);
        assert.equal(options.text_escape, false);
    });
}
