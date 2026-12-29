<!-- markdownlint-disable MD033 MD041 -->
<p align="center">
  <img src="assets/img/spoolmanagerextended.svg" alt="OctoPrint‑SpoolManagerExtended icon" width="96" />
</p>
<h1 align="center">OctoPrint‑SpoolManagerExtended</h1>
<!-- markdownlint-enable MD033 MD041 -->

[![License](https://img.shields.io/github/license/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=gnu&logoColor=white)](LICENSE.txt)
[![Python](https://img.shields.io/badge/python-3.10--3.15-blue?style=flat-square&logo=python&logoColor=white)](https://www.python.org)
[![OctoPrint](https://img.shields.io/badge/OctoPrint-2.0.0%2B-blue?style=flat-square&logo=octoprint&logoColor=white)](https://octoprint.org)
[![OctoScale](https://img.shields.io/badge/OctoScale-0.0.6%2B-blue?style=flat-square&logo=espressif&logoColor=white)](https://github.com/Ajimaru/OctoScale/releases)
[![Release](https://img.shields.io/github/v/release/Ajimaru/OctoPrint-SpoolManagerExtended?sort=semver&style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/releases/latest)
[![Pre-release](https://img.shields.io/github/v/release/Ajimaru/OctoPrint-SpoolManagerExtended?include_prereleases&sort=semver&label=pre-release&style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/releases)
[![Downloads](https://img.shields.io/github/downloads/Ajimaru/OctoPrint-SpoolManagerExtended/total?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/releases)
[![Made with Love](https://img.shields.io/badge/made_with-%E2%9D%A4%EF%B8%8F-ff69b4?style=flat-square)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended)

**Manages your filament spools and books what every print uses, per tool and per connector.**\
**Weigh spools and write NFC tags with OctoScale, scan QR codes and read vendor RFID tags.**

<!-- markdownlint-disable MD033 -->
<p align="center">
  <img src="assets/img/spool-table.png" width="588" alt="Spool table with colors, materials, remaining and used weight">
  <br>
  <em>Spool table – every spool with color, material, remaining and used filament</em>
</p>

<br>

<p align="center">
  <img src="assets/img/edit-spool.png" width="640" alt="Edit dialog of a spool with a live OctoScale weight reading">
  <br>
  <em>Edit dialog – spool fields with a live OctoScale reading and NFC tag writing</em>
</p>

<!-- markdownlint-enable MD033 -->

## Highlights

- 🧵 **Spool inventory** – vendor, material, colors, weights, temperatures, cost and notes
- 📉 **Automatic usage** – per tool for serial, Klipper (Moonraker) and Bambu printers
- ⚖️ **OctoScale** – weigh spools live and write OpenSpool, OpenPrintTag or TigerTag NFC tags
- 🏷️ **RFID and QR** – read vendor tags, Snapmaker U1 channels, scan a QR code to select a spool
- 🛑 **Print start check** – confirms spools and warns when filament runs short
- 📚 **SpoolmanDB catalogs** – vendors, materials and temperature suggestions
- 🏠 **MQTT and Home Assistant** – selected spool per tool with autodiscovery

## About this fork

Forked from [WildRikku/OctoPrint-SpoolManager](https://github.com/WildRikku/OctoPrint-SpoolManager), based on the original\
[OctoPrint-SpoolManager](https://github.com/OllisGit/OctoPrint-SpoolManager) by **OllisGit**, with contributions from **dojohnso** and **mdziekon**.

> [!NOTE]
> I maintain this fork for my own printer setup with the help of
> AI, and if it helps others, even better. I have tested my changes to the best of my
> knowledge and ability; every change runs through an automated test suite, CI and security scanning
> (CodeQL, secret scanning). Disclosed here per the OctoPrint plugin guidelines. Issues
> and discussions are welcome.

## Installation

> [!CAUTION]
> This is a personal project, in an early development stage,
> and I make no guarantees about its functionality or safety.
> It has not been fully tested and should not be used in production environments.
> **Use at your own risk.**

> [!WARNING]
> Back up OctoPrint before installing. Coming from SpoolManager? Read the
> [migration notes](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/wiki/User-Guide#migrating-from-spoolmanager) first.

In OctoPrint, open **Settings → Plugin Manager → Get More…**, paste this URL
under **… from URL**, click **Install** and restart OctoPrint:

```text
https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/archive/refs/heads/main.zip
```

The link installs the newest release from the `main` branch, for now a beta. Updates
arrive through OctoPrint's Software Update; to be offered further betas, select its
**Pre-release** channel there. All versions are on the
[releases page](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/releases).

## Documentation

Configuration, usage and development notes live in the **[wiki](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/wiki)**:

- [Configuration](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/wiki/Configuration) – all settings tabs, OctoScale and RFID
- [User Guide](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/wiki/User-Guide) – sidebar, table, wizard, edit dialog, printing and migration
- [MQTT](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/wiki/MQTT) – topics, payload and Home Assistant discovery
- [Development Guide](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/wiki/Development-Guide) – architecture, hooks, REST API and code reference

## Code of Conduct

This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).

## License

AGPL-3.0 – see [LICENSE.txt](LICENSE.txt). Some vendor tag parsers are ported or derived from
third-party projects under their own licenses – see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Support

- 🐛 [Issues](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/issues) – bug reports and feature requests
- 💬 [Discussions](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/discussions) – questions, ideas and show-and-tell

## 100% Badge Coverage

Every status and quality badge of this project, grouped by topic.

<!-- markdownlint-disable MD033 -->
<details>
<summary>Show all badges</summary>

### 🏗️ Build & Test

[![CI](https://img.shields.io/github/actions/workflow/status/Ajimaru/OctoPrint-SpoolManagerExtended/ci.yml?branch=main&style=flat-square&label=CI&logo=githubactions&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/actions/workflows/ci.yml?query=branch%3Amain)
[![CodeQL](https://img.shields.io/github/actions/workflow/status/Ajimaru/OctoPrint-SpoolManagerExtended/codeql.yml?branch=main&style=flat-square&label=CodeQL&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/actions/workflows/codeql.yml?query=branch%3Amain)
[![Release](https://img.shields.io/github/actions/workflow/status/Ajimaru/OctoPrint-SpoolManagerExtended/release.yaml?style=flat-square&label=release&logo=githubactions&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/actions/workflows/release.yaml)
[![Wiki sync](https://img.shields.io/github/actions/workflow/status/Ajimaru/OctoPrint-SpoolManagerExtended/wiki-sync.yml?branch=main&style=flat-square&label=wiki&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/actions/workflows/wiki-sync.yml?query=branch%3Amain)

### 🧪 Code Quality

[![Code style: Ruff](https://img.shields.io/badge/code%20style-ruff-261230?style=flat-square&logo=ruff&logoColor=D7FF64)](https://github.com/astral-sh/ruff)
[![Imports: isort](https://img.shields.io/badge/%20imports-isort-%231674b1?style=flat-square&labelColor=ef8336&logo=python&logoColor=white)](https://pycqa.github.io/isort/)
[![Code style: prettier](https://img.shields.io/badge/code_style-prettier-ff69b4?style=flat-square&logo=prettier&logoColor=white)](https://github.com/prettier/prettier)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?style=flat-square&logo=pre-commit&logoColor=white)](https://pre-commit.com/)
[![Codacy](https://img.shields.io/codacy/grade/8a387024fa01435788fbcd25c15fa49f/main?style=flat-square&logo=codacy&logoColor=white)](https://app.codacy.com/gh/Ajimaru/OctoPrint-SpoolManagerExtended/dashboard?branch=main)
[![Coverage](https://img.shields.io/codecov/c/github/Ajimaru/OctoPrint-SpoolManagerExtended/main?style=flat-square&logo=codecov&logoColor=white)](https://app.codecov.io/gh/Ajimaru/OctoPrint-SpoolManagerExtended/tree/main)

### 🔄 Release

[![Versioning: PEP 440](https://img.shields.io/badge/versioning-PEP%20440-blue?style=flat-square&logo=python&logoColor=white)](https://peps.python.org/pep-0440/)
[![Release date](https://img.shields.io/github/release-date/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/releases)
[![Maintenance](https://img.shields.io/maintenance/yes/2026?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/graphs/commit-activity)

### 📊 Activity

[![Open issues](https://img.shields.io/github/issues/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/issues?q=is%3Aissue%20state%3Aopen)
[![Closed issues](https://img.shields.io/github/issues-closed-raw/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/issues?q=is%3Aissue%20state%3Aclosed)
[![Open PRs](https://img.shields.io/github/issues-pr/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/pulls?q=is%3Apr%20is%3Aopen)
[![Closed PRs](https://img.shields.io/github/issues-pr-closed/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/pulls?q=is%3Apr%20is%3Aclosed)
[![Last commit](https://img.shields.io/github/last-commit/Ajimaru/OctoPrint-SpoolManagerExtended/main?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/commits/main)
[![Commit activity](https://img.shields.io/github/commit-activity/y/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/graphs/commit-activity)
[![Contributors](https://img.shields.io/github/contributors/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=github&logoColor=white)](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/graphs/contributors)

### 🧾 Metadata

![Code size](https://img.shields.io/github/languages/code-size/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=github&logoColor=white)
[![Security policy](https://img.shields.io/badge/security-policy-blue?style=flat-square&logo=github&logoColor=white)](SECURITY.md)
![Languages](https://img.shields.io/github/languages/count/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=github&logoColor=white)
![Top language](https://img.shields.io/github/languages/top/Ajimaru/OctoPrint-SpoolManagerExtended?style=flat-square&logo=github&logoColor=white)

</details>
<!-- markdownlint-enable MD033 -->

---

![Stars](https://img.shields.io/github/stars/Ajimaru/OctoPrint-SpoolManagerExtended?style=social&logo=github)
![Forks](https://img.shields.io/github/forks/Ajimaru/OctoPrint-SpoolManagerExtended?style=social&logo=github)
![Watchers](https://img.shields.io/github/watchers/Ajimaru/OctoPrint-SpoolManagerExtended?style=social&logo=github)

**Like this plugin?** ⭐ Star the repo and share it with the OctoPrint community!
