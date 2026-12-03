# Security Policy

## Supported versions

Security fixes are provided for the latest released version. Please make sure
you are running the most recent release before reporting an issue.

## Security model

How SpoolManagerExtended handles spool data, devices and credentials:

- **Access.** All spool, tag and OctoScale endpoints require a logged-in
  OctoPrint user; the plugin defines no permissions of its own. Changing
  settings, testing connections, refreshing reference data and the database
  tools (import, export, backup, restore, copy, delete, scheme upgrade, legacy
  migration) need OctoPrint's *Settings* permission.
- **Credentials.** The external database password and the manufacturer keys
  for protected vendor tags are admin-only settings: OctoPrint does not send
  them to other users, and the settings dialog only shows whether they are set.
- **Database.** Spools live in a local SQLite database by default; MySQL and
  PostgreSQL (experimental) use the connection data from the settings.
- **Devices.** OctoScale and the Snapmaker U1 RFID readers are reached over
  HTTP on the local network, at the addresses from the settings and the
  printer connection.
- **Reference data.** The SpoolmanDB community filament list and the TigerTag
  ID tables are downloaded over HTTPS from fixed GitHub-hosted URLs and cached.
- **MQTT.** Read-only: the selected spools are published through the
  OctoPrint-MQTT plugin, and nothing received over MQTT can change a spool.

## Reporting a vulnerability

**Please do not open a public GitHub issue for security vulnerabilities.**

Report it privately through GitHub's
[private vulnerability reporting](https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/security/advisories/new)
or by email to **ajimaru_gdr [at] pm [dot] me**. Include:

- A description of the vulnerability and its potential impact.
- Steps to reproduce or a proof-of-concept (if safe to share).
- Any suggested mitigations you are aware of.

You will receive an acknowledgement of your report, followed by a status update
once it has been reviewed. If the issue is confirmed, a patch and coordinated
disclosure will follow as quickly as possible.

## Scope

Issues in scope for this project:

- Authentication or authorization bypasses in the plugin's API endpoints.
- Disclosure of the database password or the tag keys to non-admin users.
- Server-side requests to hosts other than the configured devices and
  reference-data sources.
- Arbitrary file read/write via plugin settings, imports or API.
- SQL or script injection through spool data, tags or imports.

Out of scope:

- Vulnerabilities in OctoPrint itself — please report those to the
  [OctoPrint project](https://github.com/OctoPrint/OctoPrint/security).
- Vulnerabilities in the OctoScale firmware — please report those to the
  [OctoScale project](https://github.com/Ajimaru/OctoScale).
- Vulnerabilities in vendored or ported third-party code (see
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)) — please also report those
  upstream.
- Issues that require physical access to the OctoPrint host or to a tag reader.
