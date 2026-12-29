# MQTT

Read-only: with the [OctoPrint-MQTT](https://plugins.octoprint.org/plugins/mqtt/) plugin
installed and **Publish via MQTT** on (see [Configuration](Configuration.md#mqtt)), the selected
spool of every tool goes to the broker of OctoPrint-MQTT. Nothing received over MQTT changes
a spool. The settings tab looks and works the same in Spool Manager Extended, Temperature ETA and
Maintenance Manager Pro Plus.

With many weight readings, from a scale for example, only the latest value per tool goes out,
at most once per *Minimum interval*; the default 0 s sends every change at once.

## Topics

`<t>` is `<base topic>/<instance>`, the instance name in lower case with `_` for spaces and
other characters, or the base topic alone without the instance name. The instance name is
taken from *Settings › Appearance › Title* on the first start, the host name without one; it
must be unique on the broker.

| Topic | Retained | Content |
| --- | --- | --- |
| `<t>/tool<n>` | as set | the spool of tool *n* |
| `<t>/status` | always | `online` while OctoPrint runs, `offline` after it stopped |

*Active topics* in the settings tab shows the result; the status line at the top shows
whether OctoPrint-MQTT is installed, whether the broker takes the messages and how many
entities Home Assistant got.

## Payload

```json
{"spoolName": "Galaxy black", "material": "PLA", "colorName": "Black", "remainingWeight": 812.3,
 "databaseId": 7, "toolIndex": 0, "instance": "k9"}
```

## Home Assistant

With **Announce as a Home Assistant device** on, each OctoPrint instance becomes the device
*SpoolManager (instance)* with spool, material, color and remaining weight per tool.

The entities of a tool are available while OctoPrint runs and the tool has a spool selected.
They keep their last state while the plugin's database cannot be reached. They are announced
again when Home Assistant or the broker restarts, and the entities of tools the printer no
longer has are removed. After a crash or a power cut they stay available until OctoPrint is
back. Home Assistant must use the same broker as OctoPrint-MQTT, directly or through a bridge.
