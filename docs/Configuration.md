# Configuration

All settings live in **Settings → Spool Manager Extended**, in eleven tabs. The header shows the installed
version. Changing settings needs OctoPrint's settings permission.

## General

![General tab of the plugin settings](../assets/img/settings-general.png)

| Setting | Default | Effect |
| --- | --- | --- |
| Currency symbol | `€` | shown with the spool cost |
| Filament length unit | mm | unit of the length fields in the edit dialog |
| Weight unit | g | unit of the weight fields in the edit dialog |
| Open the spool editor in Simple view by default | on | Simple view hides temperatures, flow rate, QR/serial/batch, dates, purchase and cost; the toggle in the editor overrides it per browser |
| Reminder for verifying the selected spool | on | asks at print start whether the selected spools are the ones loaded |
| Warn, if no spool is selected | on | warns at print start when a tool the job uses has no spool |
| Warn, if filament is not enough for print job | on | warns when a spool has less filament than the job needs; needs diameter, density and total weight on the spool |
| Lazy load spool selector data | off | loads the spool list on the first *Select spool* dialog instead of on page load |
| Lazy load spool table | off | loads the table on the first visit of the Spools tab or when a spool dialog opens |
| Safety buffer | 0 mm | added to the job's need in the remaining check, such as the PTFE tube length |
| Show the TD field in the spool dialog | off | TD (transmission distance) for HueForge and OrcaSlicer color planning; the value is stored either way |

The lazy load options reduce the load on slow machines and large databases; reload the page
after changing them. **Migrate SpoolManager settings** appears here while an original
SpoolManager install is found, see [Migrating from SpoolManager](User-Guide.md#migrating-from-spoolmanager).

## Temperature

![Temperature tab of the plugin settings](../assets/img/settings-temperature.png)

| Setting | Default | Effect |
| --- | --- | --- |
| Update Tool Offset with the spool Tool Temperature value | off | sets OctoPrint's tool offset from the selected spool |
| Update Bed Offset with the spool Bed Temperature value | off | sets the bed offset from the selected spool |
| Update Enclosure Offset with the spool Enclosure Temperature value | off | sets the enclosure offset from the selected spool |

The offsets follow the selected spool: they change as soon as another spool is selected, by
hand, QR code or RFID tag, and stay after a print and when the printer reconnects. They
replace offsets set by hand on OctoPrint's temperature tab; if the spool has no value, the
offset is set to 0. Turning a setting off resets its offset. With several tools, bed and
enclosure use the value of the last tool whose spool has one.

OctoPrint adds the offsets to the temperatures of files printed from its uploads, not to
temperatures set by hand or to prints from the printer's SD card. With the Bambu and
Moonraker connectors the offsets are not transferred: prints use the temperatures of the
sliced file.

## QR-Code

![QR code tab of the plugin settings](../assets/img/settings-qr-code.png)

| Setting | Default | Effect |
| --- | --- | --- |
| Show generated QR-Code in Spool-Dialog | on | shows the spool's QR code in the full edit view |
| Fill color, Background color | green on white | colors of the QR code |
| Label size (print) | 89 × 36 mm | page size of *Preview Label* (Dymo 99012 address label) |
| Use URL prefix for QR-Code URL | off | builds the QR code URL from this prefix instead of the address the browser uses, for example when OctoPrint is behind a proxy |

Scanning a spool's QR code with a phone opens OctoPrint and selects that spool.
The link below the URL prefix and the QR code of the preview image only test the address:
OctoPrint opens and reports that the link works, the selected spool stays as it is.

## Template

![Template tab of the plugin settings](../assets/img/settings-template.png)

Which fields are copied when a new spool is created from a template spool: display name,
material, vendor, density, diameter and tolerance, flow rate compensation, temperatures and
offsets, total weight and length, serial and batch number, purchased from, cost and notes.
All are on by default.

## Export / Import

![Export and import tab of the plugin settings](../assets/img/settings-export-import.png)

The tab works on the **database in use**, named at its top. Another one selected in the
Storage tab counts once the settings are saved. The tab is built the same way in Spool
Manager Extended, Print Job History Extended and Maintenance Manager Pro Plus.

| Export | Content |
| --- | --- |
| CSV file | all spools and templates, for a spreadsheet or for the CSV import |
| Database file (.db) | a complete copy of the local database |
| SQL dump (.sql) | a complete copy of the plugin's tables in the external MySQL / MariaDB database |
| Legacy: Filament Manager | the spools of the Filament Manager plugin as a CSV file, while that plugin is installed |

| Import | Takes the spools from |
| --- | --- |
| CSV Import | a CSV file; they always get new numbers |
| Database File Restore (.db) | a copy of the local database, also one of an older version |
| SQL Dump Import (.sql) | an SQL dump of this plugin with the same database scheme version |

- **Append** keeps all spools and adds those of the file. **Replace** deletes all spools and
  templates first, after a question that names their number. In an external database that
  affects every OctoPrint using it. A replaced `.db` file or SQL dump keeps the spool numbers,
  which printed QR codes and written tags refer to; appended spools get new ones.
- Before every import, a backup of the database in use is created and downloaded. If that
  fails, nothing is imported.
- If a file has an error, nothing is imported and the spools are as before. Errors in a CSV
  file are listed with row and column.
- While the printer is printing or paused, imports are refused. With PostgreSQL they are not
  available, because no dump can be made before them. A file may have up to 100 MB.

### CSV format

- One header row, then one row per spool; separator comma, encoding UTF-8 (files saved by
  Excel as "CSV UTF-8" work too). Empty rows are skipped.
- The columns may be in any order, unknown ones are skipped and only `Spool Name` is
  mandatory. The tab lists every column, **Download example CSV** has a value in each.
- Numbers have a decimal point. Dates are written like `2026-01-31` or
  `2026-01-31 14:30:00`; the formats of older exports are still read.
- An empty cell or a `-` stands for no value. `Active` and `Template` take `yes` or `no`.
- Spool numbers and RFID keys are not in a CSV file. Use the database file or the SQL dump to
  move everything.

### File names

| File | Name |
| --- | --- |
| Exports | `SpoolManagerExtended-spools-20261227-1430.csv`, `…-database-….db`, `…-sql-dump-….sql` |
| Example and legacy CSV | `SpoolManagerExtended-spools-example.csv`, `…-filament-manager-spools-….csv` |
| Backup before an import | `SpoolManagerExtended-backup-before-import-….db`, `.sql` or `.csv` |
| Dump before a scheme upgrade | `SpoolManagerExtended-backup-before-upgrade-V14-….sql` |
| Inventory report | `SpoolManagerExtended-inventory-….pdf`, `.xlsx` or `.csv` |

## Storage

![Storage tab of the plugin settings](../assets/img/settings-storage.png)

| Section | What it does |
| --- | --- |
| Local SQLite3 Database | default; shows the database file, and buttons to test, delete and download it |
| External Database | PostgreSQL or MySQL / MariaDB (experimental): type, host, port, database name, user and password; buttons to test it, delete its data, copy the local spools into it and, for the MySQL / MariaDB database in use, download an SQL dump. An empty database is enough, saving or copying creates the tables |
| Database scheme | scheme version and spool count of the local and, when selected, the external database, and the scheme version this plugin needs; offers the scheme upgrade when it is older |

Copying needs a successful **Test Connection** first and an external database without spools
and templates: the copied ones keep their numbers, which printed QR codes and written tags
refer to. The button stays off, and the tab says why, while the external database holds
some, when there is nothing to copy, and when the local database has another scheme version.
To copy anyway, delete the external spools first; that affects every OctoPrint using the
database. To add spools to those already there, use **CSV Import** in the
[Export / Import](#export--import) tab.

With an external database you are responsible for your own backups. A database with an
older scheme asks for an upgrade here; the upgrade makes its own backup first (not with
PostgreSQL, see below). Before a scheme upgrade and before an import the local database file
is copied in its folder, named by scheme version, date and time, like
`spoolmanager-backup-V14-20200812-0924.db`. While an original SpoolManager database is found,
**Migrate database from SpoolManager** appears here.

### PostgreSQL

- PostgreSQL 10 or newer. The user must be allowed to create tables: make it the owner of the
  database, or grant it `CREATE` on the schema. From PostgreSQL 15 on, other users are not
  allowed to by default.
- The tables are created in the first schema of the user's `search_path`, usually `public`.
- The plugin makes no backup of a PostgreSQL database. Therefore imports and the scheme upgrade
  are not available with it. Back it up yourself, for example with `pg_dump`.

### Upgrade a PostgreSQL database

Stop every OctoPrint that uses the database, back it up, and run these statements in it, for
example with `psql`. They bring every scheme version from 4 on to version 14, also that of an
original SpoolManager; there was never an older one with PostgreSQL:

```sql
BEGIN;
ALTER TABLE spo_spoolmodel
  ADD COLUMN IF NOT EXISTS "offsetTemperature" INTEGER,
  ADD COLUMN IF NOT EXISTS "offsetBedTemperature" INTEGER,
  ADD COLUMN IF NOT EXISTS "offsetEnclosureTemperature" INTEGER,
  ADD COLUMN IF NOT EXISTS "batchNumber" VARCHAR(255),
  ADD COLUMN IF NOT EXISTS "finish" VARCHAR(255),
  ADD COLUMN IF NOT EXISTS "rfidTagKey" VARCHAR(255),
  ADD COLUMN IF NOT EXISTS "minTemperature" INTEGER,
  ADD COLUMN IF NOT EXISTS "maxTemperature" INTEGER,
  ADD COLUMN IF NOT EXISTS "minBedTemperature" INTEGER,
  ADD COLUMN IF NOT EXISTS "maxBedTemperature" INTEGER,
  ADD COLUMN IF NOT EXISTS "dryingTemperature" INTEGER,
  ADD COLUMN IF NOT EXISTS "dryingTime" INTEGER,
  ADD COLUMN IF NOT EXISTS "td" REAL,
  ADD COLUMN IF NOT EXISTS "rfidTagKeySource" VARCHAR(255);
UPDATE spo_spoolmodel SET "remainingWeight" = "totalWeight" - "usedWeight"
  WHERE "totalWeight" IS NOT NULL AND "usedWeight" IS NOT NULL;
UPDATE spo_spoolmodel SET "colorName" = (
  SELECT string_agg(upper(left(word, 1)) || substr(word, 2), ' ' ORDER BY nr)
  FROM regexp_split_to_table("colorName", ' ') WITH ORDINALITY AS words (word, nr)
) WHERE "colorName" IS NOT NULL;
UPDATE spo_pluginmetadatamodel SET value = '14' WHERE key = 'databaseSchemeVersion';
COMMIT;
```

## MQTT

![MQTT tab of the plugin settings](../assets/img/settings-mqtt.png)

Publishing needs the [OctoPrint-MQTT](https://plugins.octoprint.org/plugins/mqtt/) plugin,
which holds the broker connection. The tab looks and works the same in Spool Manager Extended,
Temperature ETA and Maintenance Manager Pro Plus; MQTT is **off** by default.

| Setting | Default | Effect |
| --- | --- | --- |
| Publish via MQTT | off | sends the selected spool of every tool |
| Base topic | `octoprint/plugin/SpoolManagerExtended` | first part of every topic |
| Append the instance name | on | adds `/<instance>` to the base topic |
| Instance name | appearance title, else the host name | must be unique on the broker |
| QoS | 0 | 0, 1 or 2 |
| Retain state messages | on | new subscribers get the last values right away |
| Minimum interval | 0 s | 0 sends every change at once; otherwise only the latest value per tool, at most once per interval |
| Announce as a Home Assistant device | off | MQTT discovery |
| Discovery prefix | `homeassistant` | Home Assistant's discovery prefix |

Topics and payloads are on the [MQTT](MQTT.md) page.

## RFID

![RFID tab of the plugin settings](../assets/img/settings-octoscale.png)

### OctoScale

[OctoScale](https://github.com/Ajimaru/OctoScale) is a WiFi scale with an NFC reader
(firmware 0.0.6 or newer). With it the edit dialog and the Add Spool Wizard read the weight
straight from the scale and write the spool onto an NFC tag.

| Setting | Default | Effect |
| --- | --- | --- |
| Use an OctoScale device | off | turns the scale features on |
| Address | empty | IP address of the device, such as `192.0.2.20`; `http://` is added automatically. Prefer the IP address: resolving a `.local` name can add seconds to every request |
| Test connection | | checks the address and the firmware version |
| NFC-V / ISO15693 tag format | Extended | format written to NFC-V tags: Extended, OpenSpool or OpenPrintTag |
| NTAG213/215/216 tag format | Extended | format written to NTAG tags: Extended, OpenSpool or TigerTag |
| Auto-update TigerTag id tables | on | downloads the TigerTag material and brand tables about every 7 days; **Refresh now** fetches them at once |
| Read vendor RFID tags | off | reads manufacturer tags on your spools and offers to create a spool from them; tags are never modified |
| Allow overwriting vendor RFID tags | off | without it, writing over a tag that looks like a manufacturer tag is refused |

The table in the tab lists, per tag type, which fields each format can hold; *What each
format actually writes* and *Which tags can be read* expand the details.

### Snapmaker U1 RFID

A Snapmaker U1 running the paxx12 Extended Firmware reads RFID tags in each of its four
channels; channel N loads the spool into tool N of this instance. Read-only: nothing is
written back to the printer. The detection lists what is needed (MoonrakerConnector,
a Moonraker printer, the firmware's `filament_detect` support); **Read RFID tags from the
Snapmaker U1** is available once all are met, and **Test connection** lists the tags seen in
the four channels.

The U1 finds a spool by the UID of its tag. Writing a tag with OctoScale stores that UID on the
spool, see [RFID, NFC and QR codes](User-Guide.md#rfid-nfc-and-qr-codes); any other tag is
offered for assignment when the U1 reads it for the first time.

## SpoolmanDB

![SpoolmanDB tab of the plugin settings](../assets/img/settings-spoolmandb.png)

| Setting | Default | Effect |
| --- | --- | --- |
| Use SpoolmanDB-Community temperature suggestions | off | downloads product lists and temperature suggestions and caches them; suggestions never replace values you entered |
| Cache interval | 7 days | how long the downloaded data is kept |

The vendor, material and color catalogs of the edit dialog come from
[SpoolmanDB](https://github.com/Donkie/SpoolmanDB). Verify temperatures against the filament
manufacturer's documentation before printing.

## Debugging

![Debugging tab of the plugin settings](../assets/img/settings-debugging.png)

| Setting | Default | Effect |
| --- | --- | --- |
| SQL Logging enabled | off | logs every SQL statement; restart OctoPrint after changing it |
| Extrusion debugging enabled | off | logs the extrusion tracking; can slow down the print |

## Info

Links to this wiki and names the original maintainers of the plugin.
