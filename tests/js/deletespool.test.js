// Tests for what the API client makes of the answer to a deleted spool; run with
// `node --test tests/js/*.test.js`.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const FILE = path.join(
    __dirname,
    "../../octoprint_SpoolManagerExtended/static/js/SpoolManager-APIClient.js"
);

/** Which handler is called when the server answers a deletion like this. */
async function calledAfter(answer) {
    // OctoPrint puts the file into one bundle, so it exports nothing.
    const context = vm.createContext({
        OctoPrint: {getRequestHeaders: () => ({})},
        console: {error: () => {}},
        fetch: async (url, options) => {
            assert.equal(url, "/base/plugin/Plugin/deleteSpool/7");
            assert.equal(options.method, "DELETE");
            return answer();
        }
    });
    vm.runInContext(fs.readFileSync(FILE, "utf8"), context, {filename: FILE});
    const client = new context.SpoolManagerExtendedAPIClient("Plugin", "/base/");
    const called = [];
    client.callDeleteSpool(
        7,
        () => called.push("deleted"),
        () => called.push("failed")
    );
    await new Promise((resolve) => setTimeout(resolve, 10));
    return called;
}

test("the dialog may close once the spool is deleted", async () => {
    const answer = () => ({ok: true, status: 200, text: async () => "{}"});
    assert.deepEqual(await calledAfter(answer), ["deleted"]);
});

test("a spool the server could not delete is no success", async () => {
    const answer = () => ({
        ok: false,
        status: 500,
        text: async () => '{"error": "Could not delete the spool."}'
    });
    assert.deepEqual(await calledAfter(answer), ["failed"]);
});

test("a server that is gone is no success", async () => {
    const answer = () => {
        throw new TypeError("NetworkError");
    };
    assert.deepEqual(await calledAfter(answer), ["failed"]);
});
