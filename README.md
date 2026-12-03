<!-- markdownlint-disable MD033 MD041 -->
<p align="center">
  <img
    src="assets/img/spoolmanagerextended.svg"
    alt="SpoolManagerExtended logo"
    width="64"
    height="64"
  />
</p>
<h1 align="center">OctoPrint-SpoolManagerExtended</h1>
<!-- markdownlint-enable MD033 MD041 -->

[![License][badge-license]](LICENSE.txt)
[![Python][badge-python]](https://python.org)
[![OctoPrint][badge-octoprint]](https://octoprint.org)
[![OctoScale][badge-octoscale]](https://github.com/Ajimaru/OctoScale)
[![Latest Release][badge-release]](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/releases/latest)
[![Pre-release][badge-prerelease]](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/releases)
[![Downloads][badge-downloads]](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/releases)
[![Made with Love][badge-love]](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended)

[badge-license]: https://img.shields.io/github/license/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=gnu&logoColor=white
[badge-python]: https://img.shields.io/badge/python-3.9--3.15-blue.svg?style=flat-square&logo=python&logoColor=white
[badge-octoprint]: https://img.shields.io/badge/OctoPrint-2.0.0%2B-blue.svg?style=flat-square&logo=octoprint&logoColor=white
[badge-octoscale]: https://img.shields.io/badge/OctoScale-v0.0.6%2B-blue.svg?style=flat-square&logo=espressif&logoColor=white
[badge-release]: https://img.shields.io/github/v/release/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=github&logoColor=white
[badge-prerelease]: https://img.shields.io/github/v/release/Ajimaru/OctoPrint-SpoolManagerExtended?include_prereleases&label=prerelease&style=flat-square&logo=github&logoColor=white
[badge-downloads]: https://img.shields.io/github/downloads/Ajimaru/OctoPrint-SpoolManagerExtended/total.svg?style=flat-square&logo=github&logoColor=white
[badge-love]: https://img.shields.io/badge/made_with-%E2%9D%A4%EF%B8%8F-ff69b4?style=flat-square

An OctoPrint plugin that manages spool information (filament type, color, remaining weight, RFID/QR tagging, and more) and stores it in a database (SQLite by default; MySQL/PostgreSQL supported experimentally).

## Disclaimer

> [!CAUTION]
> **About the codebase.** This is a personal project, in an early development stage,
> and I make no guarantees about its functionality or safety.
> It has not been fully tested and should not be used in production environments.
> **Use at your own risk.**

> [!NOTE]
> **About this project.** I built this for my own printer setup with AI,
> and if it helps others, even better.
> I have tested it to the best of my knowledge and
> ability, and every change is backed by an automated test suite, CI, and
> security scans (Bandit, CodeQL). Disclosed here per the OctoPrint plugin guidelines.
> Issues and PRs are welcome.

## Origin

This plugin is a fork descending from:

- [OllisGit/OctoPrint-SpoolManager](https://github.com/OllisGit/OctoPrint-SpoolManager) — original project
- [WildRikku/OctoPrint-SpoolManager](https://github.com/WildRikku/OctoPrint-SpoolManager) — fork this repository is based on

With contributions merged in from:

- [dojohnso/OctoPrint-SpoolManager](https://github.com/dojohnso/OctoPrint-SpoolManager)
- [mdziekon/OctoPrint-SpoolManager](https://github.com/mdziekon/OctoPrint-SpoolManager)

Original READMEs from these projects are archived in [docs/original-readmes/](docs/original-readmes/).

## Features

- Spool tracking with vendor/material/color catalogs, sourced from [SpoolmanDB](https://github.com/Donkie/SpoolmanDB)
- Automatic filament consumption tracking per print, with fallbacks for connectors that don't report it directly
- RFID and QR tagging: scan a spool to select it, or write vendor tags for supported readers
- [OctoScale](https://github.com/Ajimaru/OctoScale) support: weigh spools and read/write NFC tags on a connected scale
- MQTT / Home Assistant discovery for exposing spool data to your smart home (see [MQTT](#mqtt))
- Moonraker/Klipper and Bambu connector support (Snapmaker U1, A1 mini, and similar)
- Inventory reports exportable as PDF or XLSX
- Migration tools for moving spools and settings over from the original SpoolManager plugin

> [!TIP]
> **Get the full experience with [OctoScale](https://github.com/Ajimaru/OctoScale).**
> This plugin's weighing, NFC read/write, and scale-triggered spool workflows are
> built around it — without a companion scale, those features stay unused.

## MQTT

Read-only: the selected spool of every tool goes to the broker of the
[OctoPrint-MQTT](https://plugins.octoprint.org/plugins/mqtt/) plugin, and nothing received over
MQTT changes a spool. The settings tab *MQTT* looks and works the same in
SpoolManagerExtended, TempETA and MaintenanceManagerProPlus; MQTT is **off** by default.

- **Base topic** (default `octoprint/plugin/SpoolManagerExtended`), **Append the instance
  name** (default on) and **Instance name**: the name is taken from *Settings › Appearance ›
  Title* on the first start, the host name without one. It must be unique on the broker.
  *Active topics* shows the result; the status line at the top shows whether OctoPrint-MQTT
  is installed, whether the broker takes the messages and how many entities Home Assistant got.
- **QoS** (0–2), **Retain state messages** (default on) and **Minimum interval** (default 0 s,
  every change at once): with many weight readings, from a scale for example, only the latest
  value per tool goes out, at most once per interval.
- **Announce as a Home Assistant device** and the **discovery prefix** (default
  `homeassistant`): each OctoPrint instance becomes the device *SpoolManager (instance)* with
  spool, material, color and remaining weight per tool.

`<t>` is `<base topic>/<instance>`, the instance name in lower case with `_` for spaces and
other characters, or the base topic alone without the instance name:

| Topic | Retained | Content |
| --- | --- | --- |
| `<t>/tool<n>` | as set | the spool of tool *n* |
| `<t>/status` | always | `online` while OctoPrint runs, `offline` after it stopped |

```json
{"spoolName": "Galaxy black", "material": "PLA", "colorName": "Black", "remainingWeight": 812.3,
 "databaseId": 7, "toolIndex": 0, "instance": "k9"}
```

The entities of a tool are available while OctoPrint runs and the tool has a spool selected.
They are announced again when Home Assistant or the broker restarts, and the entities of
tools the printer no longer has are removed. After a crash or a power cut they stay available
until OctoPrint is back. Home Assistant must use the same broker as OctoPrint-MQTT, directly
or through a bridge.

## Requirements

- **OctoPrint 2.0.0 or newer.** The OctoPrint 1.x branch is **not supported**: the plugin
  will not load on a 1.x core.
- **Python 3.9 to 3.15**, the versions OctoPrint 2.x runs on.

## Installation

> [!WARNING]
> Create a backup of your OctoPrint instance before installing this
> plugin, and read the [migrating from SpoolManager](#migrating-from-spoolmanager) section
> below if you are already using that plugin.

In OctoPrint, open **Settings → Plugin Manager → Get More…**, paste this URL
under **… from URL**, click **Install** and restart OctoPrint:

```text
https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/releases/latest/download/OctoPrint-SpoolManagerExtended-latest.zip
```

The link always installs the newest stable release; updates then arrive through
OctoPrint's Software Update. Pre-releases and older versions are on the
[releases page](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/releases).

## Migrating from SpoolManager

Because this plugin has its own identifier, OctoPrint treats it as a separate plugin: it
starts with an empty database and default settings, and an existing SpoolManager install
is left completely untouched. Nothing is migrated automatically — you decide what to take
over, and when.

Both migrations are found in the plugin settings, each behind a dialog that shows what
would happen before anything is written:

- **Spools** — *Storage* → *Migrate database from SpoolManager*. Previews the spools in
  the old database, then lets you pick which files to copy.
- **Settings** — *General* → *Migrate settings*. Compares every setting side by side and
  preselects the ones that differ, so you tick off exactly what to adopt.

Files are **copied**, never moved, so the old installation stays intact and usable as a
fallback. Each migration can be reversed with its own *Undo* button.

Two things worth knowing:

- Afterwards, **disable the old SpoolManager plugin** — with both active they work on the
  same data.
- The migrated database uses an older scheme, so *Storage* will ask for a scheme upgrade.
  That is expected, and a separate step with its own backup.

## Code of Conduct

This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).

## License

AGPLv3 — see [LICENSE.txt](LICENSE.txt).

Some vendor tag parsers are ported or derived from third-party projects under their own licenses — see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
