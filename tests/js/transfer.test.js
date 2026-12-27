// Tests for the shared Export / Import module; run with `node --test tests/js/*.test.js`.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const transfer = require(
    path.join(
        __dirname,
        "../../octoprint_SpoolManagerExtended/static/js/SpoolManager-transfer.js"
    )
);

const t = (text) => text;

// A minimal Knockout: observables and computeds without dependency tracking.
const ko = {
    observable(value) {
        return function (next) {
            if (arguments.length) {
                value = next;
                return undefined;
            }
            return value;
        };
    },
    pureComputed: (read) => () => read()
};

/** An answer of fetch(). */
function answer(status, body, headers = {}) {
    const lower = Object.fromEntries(
        Object.entries(headers).map(([name, value]) => [name.toLowerCase(), value])
    );
    return {
        ok: status >= 200 && status < 300,
        status,
        headers: {get: (name) => lower[name.toLowerCase()] || null},
        text: () => Promise.resolve(body),
        json: () => Promise.resolve(JSON.parse(body)),
        blob: () => Promise.resolve({size: body.length})
    };
}

/** The view model with everything around it recorded in `log`. */
function create(overrides = {}) {
    const log = [];
    const env = {
        log,
        saved: [],
        database: "local",
        fetch: (url) => {
            log.push("get " + url);
            return Promise.resolve(
                answer(200, "data", {
                    "Content-Disposition": `attachment; filename=${url}.bin`
                })
            );
        }
    };
    Object.assign(env, overrides);
    env.view = transfer.create(ko, {
        gettext: t,
        database: () => env.database,
        printing: () => env.printing === true,
        backup: () => {
            log.push("backup");
            return env.backup
                ? env.backup()
                : Promise.resolve([{url: "a"}, {url: "b", optional: true}]);
        },
        imports: {
            csv: {
                confirm: () => {
                    log.push("confirm");
                    return Promise.resolve(env.confirmed !== false);
                },
                send: (file, mode) => {
                    log.push(`send ${file.name} ${mode}`);
                    return env.send ? env.send() : Promise.resolve("3 added");
                }
            },
            dump: {mode: "replace", send: () => Promise.resolve("done")}
        },
        fetch: (...args) => env.fetch(...args),
        save: (blob, name) => env.saved.push(name),
        pause: () => Promise.resolve()
    });
    return env;
}

/** Chooses a file in an import. */
function choose(section, name) {
    const target = {files: name ? [{name}] : [], value: "C:\\fakepath\\" + name};
    section.chooseFile(null, {target});
    return target;
}

test("the name of a download is taken from the server", () => {
    assert.equal(transfer.fileNameOf("attachment; filename=a-1.csv"), "a-1.csv");
    assert.equal(transfer.fileNameOf('attachment; filename="a b.csv"; x=1'), "a b.csv");
    assert.equal(
        transfer.fileNameOf("attachment; filename=x.db; filename*=UTF-8''K%C3%BC.db"),
        "Kü.db"
    );
    assert.equal(transfer.fileNameOf(null), "");
});

test("an import makes a backup, downloads it and only then sends the file", async () => {
    const {view, log, saved} = create();
    choose(view.csv, "spools.csv");

    await view.csv.run();

    assert.deepEqual(log, ["backup", "get a", "get b", "send spools.csv append"]);
    assert.deepEqual(saved, ["a.bin", "b.bin"]);
    assert.equal(view.csv.resultText(), "3 added");
    assert.equal(view.csv.fileName(), "");
    assert.equal(view.running(), "");
});

test("without the backup nothing is imported", async () => {
    for (const failing of [
        {backup: () => Promise.reject(new Error("no space"))},
        {backup: () => Promise.resolve([])},
        {fetch: () => Promise.resolve(answer(404, "Backup file not found."))},
        {fetch: () => Promise.resolve(answer(200, ""))}
    ]) {
        const {view, log} = create(failing);
        choose(view.csv, "spools.csv");

        await view.csv.run();

        assert.ok(!log.some((entry) => entry.startsWith("send")));
        assert.match(view.csv.errors()[0], /^Import aborted: /);
        assert.equal(view.csv.resultText(), "");
        assert.equal(view.running(), "");
        assert.equal(view.csv.fileName(), "spools.csv");
    }
});

test("an optional backup that cannot be downloaded does not stop the import", async () => {
    const {view, log} = create({
        fetch: (url) =>
            Promise.resolve(url === "a" ? answer(200, "data") : answer(500, "no"))
    });
    choose(view.csv, "spools.csv");

    await view.csv.run();

    assert.ok(log.includes("send spools.csv append"));
    assert.deepEqual(view.csv.errors(), []);
});

test("a backup the user may not download stays on the server", async () => {
    const {view, log} = create({backup: () => Promise.resolve([{url: ""}])});
    choose(view.csv, "tasks.csv");

    await view.csv.run();

    assert.deepEqual(log, ["backup", "send tasks.csv append"]);
});

test("an import that only replaces starts with that mode", () => {
    const {view} = create();

    assert.equal(view.csv.mode(), "append");
    assert.equal(view.dump.mode(), "replace");
});

test("replacing has to be confirmed, adding not", async () => {
    const refused = create({confirmed: false});
    choose(refused.view.csv, "spools.csv");
    refused.view.csv.mode("replace");
    await refused.view.csv.run();
    assert.deepEqual(refused.log, ["confirm"]);

    const confirmed = create();
    choose(confirmed.view.csv, "spools.csv");
    confirmed.view.csv.mode("replace");
    await confirmed.view.csv.run();
    assert.deepEqual(confirmed.log.slice(0, 2), ["confirm", "backup"]);
    assert.equal(confirmed.log.at(-1), "send spools.csv replace");
});

test("all errors of the file are listed", async () => {
    const error = new Error("No rows were imported.");
    error.errors = ["[2] a", "[3] b"];
    const {view} = create({send: () => Promise.reject(error)});
    choose(view.csv, "spools.csv");

    await view.csv.run();

    assert.deepEqual(view.csv.errors(), ["No rows were imported.", "[2] a", "[3] b"]);
});

test("an import needs a file and a printer that does not print", async () => {
    const env = create();
    assert.equal(env.view.csv.canRun(), false);
    await env.view.csv.run();
    choose(env.view.csv, "spools.csv");
    assert.equal(env.view.csv.canRun(), true);
    env.printing = true;
    assert.equal(env.view.csv.canRun(), false);
    await env.view.csv.run();
    assert.deepEqual(env.log, []);
});

test("one import at a time", async () => {
    let finish;
    const {view, log} = create({
        send: () => new Promise((resolve) => (finish = resolve))
    });
    choose(view.csv, "spools.csv");
    choose(view.dump, "dump.sql");

    const running = view.csv.run();
    while (!finish) {
        await new Promise((resolve) => setImmediate(resolve));
    }
    assert.equal(view.running(), "csv");
    assert.equal(view.dump.canRun(), false);
    await view.dump.run();
    finish("ok");
    await running;

    assert.equal(log.filter((entry) => entry === "backup").length, 1);
    assert.equal(view.running(), "");
});

test("the same file can be chosen again", () => {
    const {view} = create();

    const target = choose(view.csv, "spools.csv");

    // Otherwise the browser reports no change for a corrected file of the same name.
    assert.equal(target.value, "");
    assert.equal(view.csv.fileName(), "spools.csv");
    choose(view.csv, "");
    assert.equal(view.csv.fileName(), "spools.csv");
});

test("what is offered follows the database in use", () => {
    const env = create();
    const offers = () => [
        env.view.hasDatabaseFile(),
        env.view.hasDump(),
        env.view.canImport(),
        env.view.databaseText()
    ];

    assert.deepEqual(offers(), [true, false, true, "Local (SQLite)"]);
    env.database = "mysql";
    assert.deepEqual(offers(), [false, true, true, "External (MySQL / MariaDB)"]);
    env.database = "postgres";
    assert.deepEqual(offers(), [false, false, false, "External (PostgreSQL)"]);
    env.database = "";
    assert.deepEqual(offers(), [false, false, false, ""]);
});

test("a failed export is explained in the tab", async () => {
    const {view, saved} = create({
        fetch: () => Promise.resolve(answer(500, "Could not export the spools."))
    });

    await view.download("x");

    assert.equal(view.exportError(), "Could not export the spools.");
    assert.deepEqual(saved, []);
    assert.equal(view.running(), "");
});

test("an error page is not shown as it is", () => {
    const text = (status, body) => transfer.failure(status, body, t).message;

    assert.equal(text(413, "<html>413</html>"), "The file is too large.");
    assert.equal(text(403, ""), "You are not allowed to do this.");
    assert.match(text(502, "<html>Bad gateway</html>"), /HTTP status 502/);
    assert.equal(text(400, "Invalid import mode"), "Invalid import mode");
    const rows = transfer.failure(400, '{"error": "No", "errors": ["[2] x"]}', t);
    assert.equal(rows.message, "No");
    assert.deepEqual(rows.errors, ["[2] x"]);
    const list = transfer.failure(400, '{"errors": ["No", "[2] x"]}', t);
    assert.equal(list.message, "No");
    assert.deepEqual(list.errors, ["[2] x"]);
});

test("a new visit starts without old results", async () => {
    const {view} = create();
    choose(view.csv, "spools.csv");
    await view.csv.run();
    choose(view.csv, "other.csv");

    view.reset();

    assert.equal(view.csv.resultText(), "");
    assert.equal(view.csv.fileName(), "");
    assert.equal(view.exportError(), "");
});

test("a file is sent as a form with its fields", async () => {
    const calls = [];
    const options = {
        gettext: t,
        headers: {"X-CSRF-Token": "x"},
        fetch: (url, init) => {
            calls.push([url, init]);
            return Promise.resolve(answer(200, '{"imported": 2}'));
        }
    };

    const result = await transfer.upload(
        "import",
        new Blob(["data"]),
        {mode: "append"},
        options
    );

    assert.deepEqual(result, {imported: 2});
    const [url, init] = calls[0];
    assert.equal(url, "import");
    assert.equal(init.method, "POST");
    assert.equal(init.headers["X-CSRF-Token"], "x");
    assert.equal(init.body.get("mode"), "append");
    assert.ok(init.body.get("file"));
});

test("a refused request is an error with the server's reason", async () => {
    const options = {
        gettext: t,
        fetch: () => Promise.resolve(answer(409, "Not while printing."))
    };

    await assert.rejects(transfer.request("x", {method: "PUT"}, options), {
        message: "Not while printing."
    });
});

test("a server that does not answer is an error in words", async () => {
    const options = {
        gettext: t,
        fetch: () => Promise.reject(new TypeError("Failed to fetch"))
    };

    const message = "The server did not answer.";
    await assert.rejects(transfer.request("x", {}, options), {message});
    await assert.rejects(transfer.download("x", options), {message});
});
