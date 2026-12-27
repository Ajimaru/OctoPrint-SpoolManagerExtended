"""Names of the files the plugin hands out: plugin, content, date."""

import datetime
import os
import re

PLUGIN_NAME = "SpoolManagerExtended"


def exportFileName(content, extension):
    """Return e.g. ``SpoolManagerExtended-spools-20260131-1430.csv``."""
    now = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    return "{}-{}-{}.{}".format(PLUGIN_NAME, content, now, extension)


def unusedFileName(folder, fileName):
    """Return the name, with "-2", "-3" and so on added if the folder has it already."""
    base, extension = os.path.splitext(fileName)
    number = 1
    while os.path.exists(os.path.join(folder, fileName)):
        number += 1
        fileName = "{}-{}{}".format(base, number, extension)
    return fileName


def backupDownloadName(backupFileName, purpose):
    """Return the name to download a copy of the local database under.

    On disk it is called after the database file, scheme version and date
    (``spoolmanager-backup-V14-20260131-1430.db``).
    """
    match = re.search(r"-backup-(V\w+)-(\d{8}-\d{4}.*)$", backupFileName)
    if purpose not in ("import", "upgrade") or match is None:
        return backupFileName
    schemeVersion, dateAndExtension = match.groups()
    return "-".join(
        [PLUGIN_NAME, "backup-before", purpose]
        + ([schemeVersion] if purpose == "upgrade" else [])
        + [dateAndExtension]
    )


def attachment(fileName):
    """Return the header that makes the browser save an answer under this name."""
    return {"Content-Disposition": "attachment; filename=" + fileName}
