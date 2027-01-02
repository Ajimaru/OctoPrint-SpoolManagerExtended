// Tests for teaching a spool the key of the tag just written for it; run with
// `node --test tests/js/*.test.js`.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const JS = path.join(__dirname, "../../octoprint_SpoolManagerExtended/static/js");
const TAG_UID = "04A1B2C3D4E5F6";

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

/** The OctoScale file, which exports nothing: OctoPrint puts it into one bundle. */
function octoScale() {
    const context = vm.createContext({
        console,
        window: {},
        gettext: (text) => text,
        _: {
            sprintf: (text, values) =>
                text.replace(/%\((\w+)\)s/g, (match, name) => values[name])
        },
        ko: {
            observable,
            observableArray: (value) => observable(value || []),
            pureComputed: (read) => read,
            computed: (read) => read
        }
    });
    for (const name of [
        "common/constants.js",
        "common/utils.js",
        "SpoolManager-OctoScale.js"
    ]) {
        const file = path.join(JS, name);
        vm.runInContext(fs.readFileSync(file, "utf8"), context, {filename: file});
    }
    return context;
}

/** The form of the edit dialog, as far as a teach-in touches it. */
function form(version) {
    return {version: observable(version), rfidTagKey: observable(null)};
}

const TAUGHT = {success: true, taught: true, rfidTagKey: TAG_UID, version: 4};

test("the open dialog takes over the key and the version the teach-in saved", () => {
    const spool = form(3);
    assert.equal(octoScale().octoScaleAdoptTaughtKey(spool, TAUGHT), true);
    assert.equal(spool.rfidTagKey(), TAG_UID);
    assert.equal(spool.version(), 4);
});

test("a spool saved for the first time counts as version 1, as on the server", () => {
    const spool = form(null);
    const result = {...TAUGHT, version: 2};
    assert.equal(octoScale().octoScaleAdoptTaughtKey(spool, result), true);
    assert.equal(spool.version(), 2);
});

test("a change made in between still ends in the conflict dialog", () => {
    // the scale booked a weight (version 4) before the teach-in (version 5)
    const spool = form(3);
    const result = {...TAUGHT, version: 5};
    assert.equal(octoScale().octoScaleAdoptTaughtKey(spool, result), false);
    assert.equal(spool.rfidTagKey(), null);
    assert.equal(spool.version(), 3);
});

test("nothing is taken over when nothing was taught", () => {
    const spool = form(3);
    const result = {success: true, taught: false, reason: "unchanged"};
    assert.equal(octoScale().octoScaleAdoptTaughtKey(spool, result), false);
    assert.equal(octoScale().octoScaleAdoptTaughtKey(spool, null), false);
    assert.equal(spool.version(), 3);
});

/** A tag writer for spool 7 whose teach-in requests are collected, not sent. */
function writer() {
    const requests = [];
    const context = octoScale();
    const result = new context.SpoolManagerOctoScaleTagWriter(
        {
            teachOctoScaleRfidTagKey: (databaseId, uid, force, answer) =>
                requests.push({databaseId, uid, force, answer})
        },
        {}
    );
    result.targetDatabaseId(7);
    result.isActive(true);
    return {writer: result, requests};
}

test("the dialog learns about a taught key even after its tag panel was closed", () => {
    const {writer: tagWriter, requests} = writer();
    const told = [];
    tagWriter.onKeyTaught = (databaseId, result) => told.push([databaseId, result]);

    tagWriter.teachRfidTagKeyIfNeeded({format: "ntagTigerTag", uid: TAG_UID});
    tagWriter.isActive(false);
    tagWriter.targetDatabaseId(null);
    requests[0].answer(TAUGHT);

    assert.deepEqual(told, [[7, TAUGHT]]);
});

test("a key that was not taught is not announced", () => {
    const {writer: tagWriter, requests} = writer();
    tagWriter.onKeyTaught = () => assert.fail("nothing was taught");
    tagWriter.teachRfidTagKeyIfNeeded({format: "ntagTigerTag", uid: TAG_UID});
    requests[0].answer({success: true, taught: false, reason: "unchanged"});
});

test("every format teaches the key once the tag is written", () => {
    for (const format of [
        "octoscaleExtended",
        "ntagExtended",
        "nfcvExtended",
        "openSpool",
        "nfcvOpenSpool",
        "tigerTag",
        "nfcvOpenPrintTag"
    ]) {
        const {writer: tagWriter, requests} = writer();
        tagWriter.teachRfidTagKeyIfNeeded({format, uid: TAG_UID});
        assert.equal(requests.length, 1, format);
        assert.equal(requests[0].databaseId, 7);
        assert.equal(requests[0].uid, TAG_UID);
        assert.equal(requests[0].force, false);
    }
});

test("without a UID there is nothing to teach", () => {
    const {writer: tagWriter, requests} = writer();
    tagWriter.teachRfidTagKeyIfNeeded({format: "ntagExtended"});
    assert.equal(requests.length, 0);
});

test("assigning anyway means the written tag, not the one on the reader by then", () => {
    const {writer: tagWriter, requests} = writer();
    tagWriter.teachRfidTagKeyIfNeeded({format: "ntagExtended", uid: TAG_UID});
    requests[0].answer({success: true, taught: false, reason: "existingKeyDiffers"});

    for (const uidOnReader of ["04FFFFFFFFFFFF", null]) {
        tagWriter.tagUid(uidOnReader);
        tagWriter.forceTeachRfidTagKey();
        const request = requests.pop();
        assert.equal(request.uid, TAG_UID);
        assert.equal(request.force, true);
    }
});

test("the result names the spools that lost the key", () => {
    const {writer: tagWriter, requests} = writer();
    assert.equal(tagWriter.teachInReleasedText(), "");

    tagWriter.teachRfidTagKeyIfNeeded({format: "ntagExtended", uid: TAG_UID});
    requests[0].answer({
        ...TAUGHT,
        releasedFrom: [
            {databaseId: 3, displayName: "Empty"},
            {databaseId: 4, displayName: null}
        ]
    });
    assert.equal(
        tagWriter.teachInReleasedText(),
        "Tag key taken from Empty (id 3), id 4."
    );

    tagWriter.teachInResult({...TAUGHT, releasedFrom: []});
    assert.equal(tagWriter.teachInReleasedText(), "");
});
