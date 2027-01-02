# User Guide

Spool Manager Extended manages your filament spools (vendor, material, color, remaining weight,
RFID and QR tags and more), selects them per tool and books the filament every print uses.
The data is stored in a database: SQLite by default, PostgreSQL or MySQL / MariaDB experimentally.

The interface follows OctoPrint's language setting; English and German are included.

> [!CAUTION]
> This is a personal project in an early development stage. It has not been fully tested;
> use it at your own risk.

## Requirements

- **OctoPrint 2.0.0 or newer.** The plugin does not load on a 1.x core.
- **Python 3.10 to 3.15.** OctoPrint 2.x also runs on 3.9, but the PDF export of the
  inventory report (reportlab) needs 3.10 or newer.
- Optional: an [OctoScale](https://github.com/Ajimaru/OctoScale) (firmware 0.0.6 or newer) for
  weighing and NFC tags, and [OctoPrint-MQTT](https://plugins.octoprint.org/plugins/mqtt/)
  for [MQTT](MQTT.md).

Supported connections: serial printers, Klipper through the Moonraker connector and Bambu
printers through the Bambu connector (such as Snapmaker U1 and A1 mini).

> [!TIP]
> Weighing, NFC read and write and the scale-driven workflows are built around
> [OctoScale](https://github.com/Ajimaru/OctoScale); without a scale those features stay
> unused.

## Sidebar

![Sidebar with the spools of two tools](../assets/img/sidebar.png)

The **Spools** panel shows one line per tool of the printer profile: the selected spool with
its color, material, name and vendor, the remaining weight and length, and a bar for what is
left. The buttons edit the spool, remove it from the tool (✖) and open the spool selection
(…).

![Select Spool dialog](../assets/img/select-spool.png)

The selection lists the spools with what is left and when they were last and first used. A
text filter, sorting and filters by material, vendor and color narrow the list; empty and
inactive spools are hidden by default. Clicking a spool loads it into the tool.

## Spool table

![Spool table on the Spools tab](../assets/img/spool-table.png)

The **Spools** tab lists all spools: name and vendor, color and material, last and first
use, remaining and used weight (with the share used) and the note.

- **Sort by** name, ID, last or first use, remaining or material.
- **Show** hides empty or inactive spools, or shows only templates or no templates; the
  material, vendor and color dropdowns filter by catalog; **Filter…** searches by text.
- The table icon on the right picks the columns.
- **Inventory Report** creates a report of all spools as PDF, XLSX or CSV.
- **Add Spool Wizard** guides through a new spool; its dropdown also offers the classic
  edit dialog.
- Clicking a row opens the [edit dialog](#editing-a-spool).

## Adding a spool

![Add Spool Wizard, first step](../assets/img/wizard-start.png)

The wizard asks first how much you want to fill in: **Essentials only** (name, color,
material, filament properties and weight) or **All details** (adds temperatures, purchase
information, cost and more). The steps that follow are identity, color, filament, weight,
temperatures, purchase and further details, and a review. With an OctoScale and vendor tag
reading on, a first step reads the manufacturer tag of the spool and fills in what it
carries; a last step writes the new spool onto an NFC tag.

![Weight step of the wizard with a live OctoScale reading](../assets/img/wizard-weight.png)

In the weight step the total weight is the full spool as it comes off the scale (empty spool
plus filament). With an OctoScale, **Read weight** shows the live reading, **Tare** zeroes
the scale and **Use this value** takes the reading.

## Editing a spool

![Edit dialog in the simple view, with a live OctoScale reading](../assets/img/edit-spool.png)

The edit dialog opens in the **Simple view** (switchable in
[Configuration](Configuration.md#general)): name, color (with rainbow and transparent
options), vendor, material and variant, density, diameter, finish, the filament amount and
the note. **Variant** suggests common names such as Silk or Matte and takes any other text.
**Preview Label** prints a QR label.

The **Full view** adds temperatures and offsets, flow rate compensation, drying, the QR
code and database ID, use and purchase dates, cost, serial and batch number, labels, and the
weight calculation:

![Edit dialog in the full view](../assets/img/edit-spool-full.png)

- **Labels** take any text; Enter adds the label, labels of other spools are suggested, and the
  x removes one again.
- **Auto calculation for** picks which value follows from the others (for example the
  combined weight of spool and filament); that field cannot be edited.
- **OctoScale**: **Read weight** shows the live reading; use it as the **total weight**
  (spool plus filament) or as the **remaining weight**. The line below shows the result,
  such as `1043.6 g - 220 g empty = 823.6 g left`.
- **Manage NFC tag** writes the spool onto a tag on the scale, in the format set in
  [Configuration](Configuration.md#octoscale).
- **Inactive** hides the spool from the selection; **Mark as template** makes it a template
  for new spools (which fields are copied is set in [Configuration](Configuration.md#template)).
- **Copy** creates a new spool from this one, without the key of its RFID tag. **Select for
  printing…** loads it into a tool, **Delete** removes it (not while it is loaded).

## Printing

![Confirmation of the spools before a print starts](../assets/img/print-start-check.png)

When a print is started in OctoPrint, the plugin checks the job against the selected
spools (each check can be turned off in [Configuration](Configuration.md#general)):

- **Confirm spool selection** lists the spools the job will use.
- A tool the job uses without a spool gives a warning.
- A spool with less filament than the job needs (plus the safety buffer) gives a warning.
  This needs diameter, density and total weight on the spool and the sliced file's
  filament figures; an unsliced project file is pointed out.

Cancelling any of the dialogs keeps the print from starting.

### How usage is booked

```mermaid
flowchart TD
    start["Print started<br/>(spool check passed)"] --> conn{"Connection"}
    conn -->|"serial"| odo["Odometer<br/>counts extrusion per tool from the G-code"]
    conn -->|"Klipper (Moonraker)"| klipper["Klipper's print_stats<br/>filament used, split onto the tools by the file"]
    conn -->|"Bambu / printer storage"| storage{"How the print ended"}
    storage -->|"done"| sliced["Sliced figures<br/>from the file's metadata"]
    storage -->|"failed or canceled"| early["Sliced figures up to where it stopped:<br/>SD file position, else reported progress"]
    klipper -.->|"connection lost"| early
    odo --> finish["Print done, failed or canceled"]
    klipper --> finish
    sliced --> finish
    early --> finish
    finish --> book["Used length and weight<br/>booked on each tool's spool"]
    book -.->|"database not reachable"| later["Kept, and tried again<br/>every minute"]
    later -.-> book
    book --> update["Spool: used and remaining amount,<br/>first and last use"]
    update --> ui["Sidebar and table updated"]
    update --> mqtt["MQTT / Home Assistant<br/>(if enabled)"]
    update --> pjh["Event for Print Job History Extended"]
```

The serial odometer counts what OctoPrint sends to the printer, so it is exact for that
spool: a line the printer asks for again counts once, and a print canceled before it
extrudes books nothing. Klipper keeps one count per job. For a job on several tools the
plugin reads from the G-code file which tool extrudes when, so each spool gets what its
tool has printed, also if the job is canceled. Only if the file cannot be read, or if
objects were skipped, are the tools' shares an estimate. Prints that run from the own
storage of any other printer use the sliced figures. When such a print fails or is
canceled, only the part printed so far is booked, an estimate: a serial printer's SD print
up to the last reported file position, any other (a Bambu printer, for example) the sliced
figures times the progress the printer reported.

If the connection to a printer that runs the print by itself is lost, OctoPrint reports
the print as failed, and the plugin books what was printed up to then, for a Klipper
printer as an estimate as well. A Bambu or Klipper printer may go on all the same: once
OctoPrint is connected again, the end of the print books the rest, also if OctoPrint was
restarted in the meantime. If the print ends before OctoPrint is connected again, the rest
may be missing. It always is for a serial printer that goes on with a print from its SD
card, as OctoPrint does not notice that. Correct the spool by hand then.

The first and last use of a spool change only when filament is booked on it: not for a tool
the print does not use, nor for a print canceled before it extrudes. The first use is the
start of the print. For a spool loaded in the middle of a print over the serial connection,
it is the moment the print resumes or, without a pause, the change.

If the database cannot be reached when a print ends, the used filament is not lost: the
plugin keeps it, also across a restart of OctoPrint, and books it on the spool within a
minute after the database is back. Print Job History Extended gets its report at the end of
the print all the same, as long as the plugin could read the spool before.

## RFID, NFC and QR codes

- **QR codes**: each spool has a QR code (full edit view, *Preview Label*). Scanning it with
  a phone opens OctoPrint and loads the spool into tool 0 (another tool with `?tool=<n>`).
- **OctoScale NFC**: writes the spool onto an NFC tag in the Extended, OpenSpool, TigerTag or
  OpenPrintTag format; with *Read vendor RFID tags* on, it reads manufacturer tags (Bambu,
  Anycubic, Creality, …) and offers to create a spool from them. Manufacturer tags are never
  overwritten unless allowed in [Configuration](Configuration.md#octoscale).
- **Snapmaker U1**: with the paxx12 Extended Firmware, the RFID tag in channel N selects the
  spool for tool N, see [Configuration](Configuration.md#snapmaker-u1-rfid).

Writing a tag, in any format, also stores the tag's UID on the spool as its *RFID tag key*.
A reader that reports nothing but the UID, such as the Snapmaker U1, then finds the spool too.

![Result of writing a tag that another spool had before](../assets/img/write-tag.png)

- **Tag reused for another spool**: the key moves along with it, and the result names the
  spool it was taken from.
- **Spool that already has a key**, such as an original Snapmaker spool: it keeps that key,
  because a spool has only one. *Assign anyway* replaces it with the new tag's.
- **Key entered by hand or read from a tag on another spool**: nothing changes until you choose
  *Assign anyway*, which takes the key from that spool.

Extended and OpenSpool tags written with an earlier version are not known by their UID until
they are written again.

```mermaid
sequenceDiagram
    participant B as Browser
    participant P as Spool Manager Extended
    participant S as OctoScale
    B->>P: Read weight (polls every second)
    P->>S: GET /weight
    S-->>P: grams and zero state
    P-->>B: reading
    B->>P: Manage NFC tag: write spool
    P->>S: POST /nfcwritespool
    loop until done
        B->>P: write status
        P->>S: GET /nfcwritestatus
    end
    P-->>B: written and verified
```

The browser never talks to the scale directly: the device serves plain HTTP without CORS
headers, so all requests go through the plugin.

## Migrating from SpoolManager

Because this plugin has its own identifier, OctoPrint treats it as a separate plugin: it
starts with an empty database and default settings, and an existing SpoolManager install is
left untouched. Nothing is migrated automatically; you decide what to take over, and when.

Both migrations are in the plugin settings, each behind a dialog that shows what would
happen before anything is written:

- **Spools**: *Storage* → *Migrate database from SpoolManager*. Previews the spools in the
  old database, then lets you pick which files to copy.
- **Settings**: *General* → *Migrate settings*. Compares every setting side by side and
  preselects the ones that differ, also an external database the old plugin used.

Files are **copied**, never moved, so the old installation stays usable as a fallback. Each
migration can be reversed with its own *Undo* button.

- Afterwards, **disable the old SpoolManager plugin**: with both active they work on the
  same data.
- The migrated database uses an older scheme, so *Storage* asks for a scheme upgrade. That is
  expected, and a separate step with its own backup. With PostgreSQL you do it
  [by hand](Configuration.md#upgrade-a-postgresql-database).

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| No usage booked after a print | no spool was selected for the tool, or the connection reports no usage and the file has no sliced figures |
| "Filament not booked yet" after a print | the database could not be reached; the filament is booked once it can be, see [How usage is booked](#how-usage-is-booked) |
| "Needed filament could not be calculated" | the file is not processed yet, not sliced, or the spool lacks diameter, density or total weight |
| A serial print books far too much or too little | OctoPrint's setting *G90/G91 overrides relative extruder mode* (Settings > Features) does not match the printer's firmware; Marlin 2 and Smoothieware need it on. Upload files on the SD card again after changing it |
| A connection problem is still shown although the database server is back | a server that did not answer is asked again after 30 seconds at the latest; a successful *Test Connection* in the Storage tab ends the wait |
| OctoScale shows no reading | wrong address, scale offline, or firmware older than 0.0.6; use *Test connection* in the RFID tab |
| Writing a tag is refused | the tag looks like a manufacturer tag; allow overwriting in the RFID tab only if you mean it |
| Temperature offsets have no effect | they are turned on in the [Temperature tab](Configuration.md#temperature) and only work for files printed from OctoPrint's uploads over a serial connection, not with the Bambu and Moonraker connectors |
| Home Assistant shows nothing | OctoPrint-MQTT missing, MQTT off, or Home Assistant uses another broker |
