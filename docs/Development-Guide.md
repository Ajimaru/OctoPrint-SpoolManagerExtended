# Development Guide

How Spool Manager Extended is built and how to work on it. Function-level documentation
generated from the docstrings and JSDoc comments is on the [Code Reference][code-reference]
page.

## Setup

```bash
git clone https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended.git
cd OctoPrint-SpoolManagerExtended
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt   # OctoPrint, the plugin (editable), pytest, pre-commit
pre-commit install                    # lint and format hooks, the same ones CI runs

pytest -q octoprint_SpoolManagerExtended/test
node --test tests/js/*.test.js   # JavaScript unit tests
pre-commit run --all-files
```

The tests in `test_PostgreSQLServer.py` need a PostgreSQL server and are skipped without
one. The *PostgreSQL* workflow runs them for every pull request. To run them yourself:

```bash
docker run --rm -d -p 5432:5432 -e POSTGRES_PASSWORD=postgres postgres:18-alpine
export SPOOLMANAGER_TEST_POSTGRES=postgresql://postgres:postgres@localhost:5432/postgres
pytest -q octoprint_SpoolManagerExtended/test/test_PostgreSQLServer.py
```

`pre-commit run --all-files` reports `don't commit to branch` as **Failed** while `main`,
`master`, `dev` or `testing` is checked out: the `no-commit-to-branch` hook blocks direct
commits to those branches on purpose. Work on a feature branch, or skip that hook for a
one-off check: `SKIP=no-commit-to-branch pre-commit run --all-files`.

Python lines are limited to 90 characters, comments, docstrings and strings included
(`ruff.toml`, `.flake8` and `.editorconfig` agree). The `ruff-check` hook and CI reject
longer lines, and `ruff format` does not wrap comments or strings, so break those by hand:
long strings by implicit concatenation, long dict values in parentheses. `# noqa: E501` is
only for what cannot be broken, such as URLs, long regexes or hex test data.

Every module, public class, function and method needs a docstring, and every named
JavaScript function, class and method a JSDoc block: they are what the
[Code Reference][code-reference] shows. The `check-code-docs` hook and CI reject code
without them; anonymous callbacks passed as object properties (`success:`, `read:`, ...)
are exempt. Check the whole plugin with `python .github/scripts/check_code_docs.py`.

After changing `version` in `pyproject.toml`, install the plugin again (`pip install -e .`):
an editable install keeps the version it was installed with, and the settings dialog shows
that one.

The plugin needs OctoPrint 2.x: `__plugin_check__` refuses to load on 1.x. OctoPrint is
deliberately not a package requirement, so pip never upgrades a 1.x install. Runtime
dependencies: `peewee`, `pillow`, `qrcode`, `reportlab` and `openpyxl` (inventory report),
`psycopg2-binary` and `pymysql` with `cryptography` (external databases and vendor tag key
derivation). CI runs the tests on every supported Python version (3.10–3.15) and builds and
loads the plugin.

## Project layout

| Path | Responsibility |
| --- | --- |
| `octoprint_SpoolManagerExtended/__init__.py` | Plugin class: settings, events, print start check, usage booking per connector, legacy migration, hooks. |
| `api/SpoolManagerAPI.py` | Blueprint routes: spools, selection, OctoScale proxy, tags, QR codes, import and export, database, migration. |
| `api/Transformer.py` | Spool models to JSON. |
| `DatabaseManager.py`, `models/` | peewee database (SQLite, PostgreSQL, MySQL), scheme upgrades, backups; tables `spo_<model>`. |
| `newodometer.py` | Extrusion per tool from the G-code sent to serial printers. |
| `PrinterUploadAnalysis.py` | Filament figures of files uploaded to or stored on the printer. |
| `PendingUsage.py` | Filament that could not be booked on its spool yet, tried again every minute. |
| `ToolRuns.py` | Which tool a G-code file extrudes with, to split Klipper's count. |
| `InterruptedPrint.py` | What is booked of a print whose connection was lost, until the end of that print. |
| `U1RfidManager.py` | Snapmaker U1 RFID channels through Moonraker. |
| `MqttManager.py`, `mqttcore.py` | Publishing through OctoPrint-MQTT and Home Assistant discovery (shared MQTT core). |
| `common/` | Settings keys, CSV import and export, names of downloaded files, inventory report, OctoScale URL/firmware/weight parsing, NFC tag formats and parsers (OpenSpool, OpenPrintTag, TigerTag, vendor tags), SpoolmanDB and TigerTag id services. |
| `templates/` | Tab, sidebar, settings, MQTT tab, edit dialog, wizard and the other dialogs. |
| `static/js/SpoolManager.js` | Main view model: table, sidebar, selection, settings, print start check, plugin messages. |
| `static/js/SpoolManager-*.js` | API client, edit dialog, Add Spool Wizard, OctoScale weighing and tag writer, spool item, selection component, table settings kept in the browser, import dialog, shared MQTT tab and shared Export / Import tab (`SpoolManager-transfer.js`). |
| `static/js/common/` | Shared constants, dialogs, color picker and utilities. |
| `static/js/TableItemHelper.js`, `ComponentFactory.js`, `ResetSettingsUtilV3.js` | Table paging/filtering, small components, the settings reset button. |
| `static/js/settings_help.js`                                                    | The "?" icons with help texts in the settings (`help()` macro in the template). |
| `octoprint_SpoolManagerExtended/test/`, `tests/js/` | pytest and `node --test` suites. |
| `docs/original-readmes/` | Archive of the upstream READMEs (not synced to the wiki). |
| `3rdPartySoftware/` | Third-party sources, see `THIRD_PARTY_NOTICES.md`. |
| `translations/`     | Babel catalogs (see `translations/README.txt`).    |

## Architecture

```mermaid
flowchart LR
    subgraph octoprint["OctoPrint"]
        sent["G-code sent hook"]
        recv["G-code received hook"]
        pre["File preprocessor"]
        events["Events<br/>print, file, connection"]
    end
    subgraph devices["Devices"]
        scale["OctoScale<br/>weight + NFC"]
        moon["Moonraker<br/>print_stats, U1 RFID"]
    end
    sent --> odo["NewFilamentOdometer"]
    pre --> analysis["PrinterUploadAnalysis"]
    events --> plugin["Plugin<br/>selected spools, usage booking"]
    recv --> plugin
    odo --> plugin
    analysis --> plugin
    moon --> plugin
    plugin --> db[("DatabaseManager<br/>SQLite / PostgreSQL / MySQL")]
    plugin -->|"custom events"| bus["OctoPrint event bus<br/>(Print Job History Extended)"]
    plugin --> mqtt["MqttManager<br/>→ OctoPrint-MQTT"]
    plugin -->|"plugin messages"| ui["Browser<br/>tab, sidebar, dialogs"]
    ui -->|"REST"| api["Blueprint API"]
    api --> db
    api -->|"HTTP proxy"| scale
```

- **Usage per connector:** serial prints are counted by the odometer from the sent G-code;
  Klipper's `print_stats.filament_used` is split onto the tools (`moonraker`,
  `moonrakerEstimated`, see below); prints from printer storage fall back to the sliced
  figures (`slicedMetaData`). A printer-storage print that fails or is canceled books the
  sliced usage up to where it stopped: a serial SD print by its last file position
  (`sdPositionEstimated`), any other by the progress in the end event (`progressEstimated`).
  The `source` field of `spool_weight_updated_after_print` and `print_job_usage_booked`
  carries these names.
- **Split of Klipper's count:** Klipper keeps one count for the whole job. When a job on
  several tools starts, `_startReadingToolRuns()` reads its file in the background into
  `ToolRuns`: what is extruded between two tool changes, in the order of the file. Up to the
  count at the job's end that gives the length of each tool (`moonraker`), so no file
  position is needed, which Klipper resets as soon as a job is canceled. The sliced shares
  (`moonrakerEstimated`) are used if the file could not be read. A finished job that counted
  less than its file holds had objects skipped: it is split by the shares of the file, also
  as `moonrakerEstimated`.
- **Streamed prints are not estimated:** the sliced figures and their shares stand in only
  where the odometer cannot count. A print whose lines are tagged `source:file` is streamed
  (`_isStreamedPrint`): what the odometer did not count was not extruded, whether the print
  was canceled while it was heating or a tool was not used again after a pause.
- **Start of the count:** OctoPrint sends a file's first lines while `PrintStarted` still
  waits in the event queue. The odometer therefore starts with the command OctoPrint tags as
  the start of a print (`_countFromFirstLine()`), or a relative mode (`M83`), a tool (`T1`) or
  a purge line at the top of the file would be lost. If the print before is not booked yet,
  its count stays. Without that command, as on other connectors, the event starts the count.
- **Prints started at the printer:** the Moonraker connector reports the end of such a print,
  but not its start. `_notePrinterState()` begins the print once a printer on Moonraker that
  was idle is `PRINTING` (`_beginPrintJob()`, as `PrintStarted` does), or no more than what
  Klipper counted beyond the print before would be booked. Other printers are left out:
  OctoPrint also reports a serial one as `PRINTING` while it sends a file to its SD card.
  The connector also keeps the progress of the print before until the file goes on after its
  start macro. Until a lower one is reported it counts as unknown (`_isProgressOutdated`), or
  a print whose connection is lost while the printer heats up would be booked in full.
- **Lines sent again:** when a serial printer asks for a line again, OctoPrint calls the G-code
  sent hook for it once more. Such a line is told by its `tags` only: they are `None`, while
  every other line has at least an empty set. It is skipped, as it was counted the first time.
- **First and last use:** `_addUsageToSpool()` sets both, and only for more than 0 mm. The
  first use is the time since when the booked filament has been counted
  (`_usageCountedSince`). `_notePrinterState()` sets it when a print begins, when OctoPrint
  connects to one that is paused, and when one goes on after a pause that booked what the
  odometer had counted. The events do not tell: the Moonraker connector sends no
  `PrintStarted` for a print that was started at the printer, the Bambu connector also sends
  it for a resumed one. A change of a spool without a pause sets it as well. If it is
  unknown, the time of the booking is taken.
- **`G90`/`G91` and the extruder:** whether they switch it as well is OctoPrint's own setting
  (`feature.g90InfluencesExtruder`), read from the global settings and again after every
  change of the settings (`_applyG90Setting()`).
- **Pauses:** the Bambu connector sends no `PrintPaused`, reports a resumed print as
  `PrintStarted` again and no end at all for a print canceled during a pause. The printer's
  state (`PrinterStateChanged`) tells all three: another start of the same file keeps the
  job unless the printer was idle in between, and `PAUSED` straight to `OPERATIONAL` books
  it as canceled, with the progress it had when it was paused.
- **An end before the print:** until the printer prints, the Bambu connector may report the
  end of the print before as the end of the new one. A print that started on an idle printer
  and ends before `PRINTING` was reported books counted filament only, neither its sliced
  length nor a share of it (`_endedBeforePrinting()`, for up to ten minutes after the start).
- **Connection lost during a print:** OctoPrint sends `PrintFailed` with the reason
  `error` and, unlike in every other event, the progress as a fraction. By then the job is
  gone: a file on the printer cannot be read any more, and the plate it was printed from is
  not known. The sliced lengths read last count instead (`_lastSlicedLengths`). If the
  printer goes on, the print is reported like a new one after the connection is back, and
  its end tells the usage of all of it. `InterruptedPrint` therefore keeps what was booked
  at the loss (`interruptedPrint.json` in the plugin's data folder), and the end books only
  the rest. Until then, the check for enough filament asks for the rest only as well. Each
  part has a `print_job_usage_booked` of its own, with its own start.
- **End of such a print:** it is taken for over once the printer has a file of another name,
  a lower progress is reported (`on_print_progress()`) or Klipper tells of a start after the
  first loss (`_noteMoonrakerPrintStart()`, at the return and at the end). An absolute path
  is no other file: it is internal to the printer, and the Bambu connector has it until it
  has listed the printer's files. A Bambu printer does not tell when its print started. If
  it prints the same file again, and OctoPrint is not connected before that has got as far
  as the print that was lost, the new print is taken for the old one, and too little is
  booked.
- **Losses that are not reported:** nothing is kept for a serial printer. OctoPrint does not
  notice that one goes on with a print from its SD card, so any later print is a new one. A
  connection lost during a pause is not reported either: the end of the print then books all
  of it. The Bambu connector tells no progress of a print that is still paused when the
  connection is back. If it is canceled then, the progress from before the loss is booked.
- **Lingering connection:** after a loss, the Bambu connector's old connection may come
  back beside the new one. Everything is reported twice then. A print that ended in the
  meantime is reported as running, and its end, if at all, with the start of the next one.
- **Database gone at the end of a print:** the events go out as always, with the spools as
  they were last read. Only the booking is kept (`pendingUsage.json` in the plugin's data
  folder) and done later, without another event: by then the tool may have another spool.
  It goes to the spool with the same id and creation time, never to that of another
  database: other database settings wait until a booking that is under way is done
  (`DatabaseManager.keepDatabase()`).
- **Files in folders:** the Bambu connector reports a job by its file name only, so a print
  started from a folder loses that folder once it runs, and a file moved into one is still
  named at its old place. The plugin therefore keeps the place a print was started from
  (`_noteStartedFile()`). A print started at the printer is read where it is said to be, as
  its file may be newer than the listing, and looked up by its name in all folders once the
  printer has refused it. While nothing prints, a file missing from the listing is not
  downloaded.
- **OctoScale through the backend:** the device serves plain HTTP without CORS headers, so the
  browser polls `/octoscale/*` and the plugin calls `/version`, `/weight`, `/tare`,
  `/nfcprobe`, `/nfcwritespool` and `/nfcwritestatus` on the device. The firmware version is
  checked against `MINIMUM_FIRMWARE` in `common/OctoScaleFirmware.py`.
- **Custom events** (`plugin_spoolmanagerextended_*`): `spool_selected`, `spool_deselected`,
  `spool_added`, `spool_deleted`, `spool_weight_measured`, `spool_weight_updated_after_print`
  and `print_job_usage_booked`; Print Job History Extended takes the usage from the last one.

## Hooks

| Hook | Used for |
| --- | --- |
| `octoprint.comm.protocol.gcode.sent` | extrusion odometer, tool changes |
| `octoprint.comm.protocol.gcode.received` | SD print progress (`SD printing byte`) for prints from the printer's card |
| `octoprint.filemanager.preprocessor` | filament figures of uploaded files |
| `octoprint.events.register_custom_events` | the events listed above |
| `octoprint.plugin.softwareupdate.check_config` | update check against the GitHub releases |

## REST API

All routes are under `/plugin/SpoolManagerExtended`; database, import, export and settings
routes need OctoPrint's settings permission.

| Area | Routes |
| --- | --- |
| Spools | `GET /loadSpoolsByQuery`, `GET /loadSelectedSpools`, `GET /nextSpoolId`, `PUT /saveSpool`, `DELETE /deleteSpool/<id>`, `GET /spool/<id>`, `GET /spool/byCode/<code>`, `PUT /spool/<id>/measuredWeight` |
| Selection and printing | `PUT /selectSpool` (`databaseId`, `toolIndex`), `GET /allowedToPrint`, `GET /startPrintConfirmed` |
| QR codes | `GET /selectSpoolByQRCode/<id>` (optional `tool`), `GET /generateQRCode/<id>`, `GET /generateQRCodeView/<id>` |
| OctoScale | `/octoscale/testConnection`, `/firmwareStatus`, `/weight`, `/tare`, `/nfc`, `/readTag`, `/writeTag`, `/writeStatus`, `/tagKeyStatus`, `/teachRfidTagKey` |
| Tags | `GET /spool/<id>/openPrintTagPayload`, `GET /spool/<id>/tigerTagResolution`, `/tigerTagIdsStatus`, `/tigerTagIdsRefresh` |
| Snapmaker U1 | `/u1Rfid/status`, `/u1Rfid/test`, `/u1Rfid/unknownTags` |
| SpoolmanDB | `/spoolmanDbVendors`, `/spoolmanDbMaterials`, `/spoolmanDbProducts`, `/spoolmanDbRefresh` |
| Import and export | `/sampleCSV`, `POST /importCSV` (`file`, `importCSVMode`), `/exportSpools/<type>`, `/exportInventoryReport` |
| Database | `/downloadDatabase`, `/createDatabaseBackup`, `/downloadDatabaseBackup`, `/createImportBackup`, `/exportDatabaseDump`, `/importDatabaseDump`, `/importDatabaseFile`, `/deleteDatabase/<type>`, `/copyDatabase`, `/loadDatabaseMetaData`, `/databaseInfo`, `/upgradeDatabaseScheme`, `/testDatabaseConnection` |
| Legacy migration | `/migrateFromLegacySpoolManager`, `/legacyDatabasePreview`, `/legacySettingsComparison`, `/applyLegacySettings`, `/dismissLegacyMigration`, `/undoLegacyMigration/<kind>` |

OctoPrint's simple API (`GET /api/plugin/SpoolManagerExtended?action=...`, settings
permission) answers `getDefaultSettings` for the reset button and `additionalSettingsValues`
for the settings dialog.

### Plugin messages

The server pushes to the browsers with `send_plugin_message`; `action` names the message:
`initialData`, `reloadTable`, `extrusionValuesChanged`, `csvImportStatus`,
`printerFileAnalysisStarted`, `printerFileAnalysisFinished` and `showPopUp`.

## Translations

English and German are included; the interface follows OctoPrint's language setting.

- Templates mark text with `{{ _("…") }}`, the JavaScript with `gettext()`. Sentences with
  values use placeholders, `_.sprintf(gettext("… %(name)s …"), {name: …})`, never concatenated
  pieces. In templates a literal `%` is written `%%`.
- `gettext` only exists once OctoPrint has started: call it inside functions or getters, never
  while a script loads.
- The MQTT module receives gettext as `t()`; `babel.cfg` extracts it as a keyword and sets an
  empty `jsx =` because of the `/>/` regex in `common/dialogs.js`.
- Stays English: messages the server sends (popups, validation errors, tag format labels), CSV
  column names, the inventory report and the MQTT and Home Assistant names. Exception: why a
  database connection failed. `common/ErrorMessages.py` marks these sentences with `N_()`, and
  the browser translates them with `spoolManagerExtendedServerText()`.
- Strings OctoPrint itself translates (Save, Cancel, …) take OctoPrint's German wording. All
  catalogs are merged at runtime, so a different translation would also change OctoPrint's own
  interface.
- The catalogs are `translations/messages.pot` and
  `translations/<locale>/LC_MESSAGES/messages.po` with its compiled `.mo`. Both files are copied
  to `octoprint_SpoolManagerExtended/translations/`: templates read the `.mo`, the JavaScript
  strings come from the `.po`. `translations/README.txt` has the pybabel commands.
- The Translations job of the CI workflow fails when `messages.pot` or a catalog no longer
  matches the sources.

## Releases

The version lives only in `pyproject.toml`. Pushing a tag `vX.Y.Z` that matches it
runs `release.yaml`, which builds wheel, sdist and the plugin zip and creates a draft
release; publish it by hand. Tags with `a`, `b`, `rc` or `dev` become pre-releases.

## Documentation and wiki sync

`docs/` is the source of this wiki: every `docs/*.md` file is a wiki page and the filename is
the page name. The `wiki-sync` workflow copies them to the wiki on every push to the release
or the development branch that touches the docs, the screenshots or the code, and regenerates
the [Code Reference][code-reference] from the docstrings and JSDoc comments,
leaving out the `test/` and `tests/` folders. Edits made directly in the wiki are
overwritten by the next sync; change the file under `docs/` instead, and link another page as
`Page.md`: the sync turns that into a wiki link. `Home`, `_Sidebar` and `_Footer` live only
in the wiki; `docs/original-readmes/` is an archive and not synced. Preview the generated
pages locally with:

```bash
python .github/scripts/build_wiki.py /tmp/wiki-preview
```

[code-reference]: https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/wiki/Code-Reference
