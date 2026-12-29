# Turning caught exceptions into messages that are safe to hand to the browser.
#
# The plugin used to build its API responses as "<what failed>: " + str(exception). That
# reads fine in a log, but str() of a database or filesystem error carries the parts of
# the server the caller has no business seeing:
#
#   - peewee / MySQL OperationalError -> host, port, user, database name, driver internals
#   - OSError                         -> absolute paths of the plugin and legacy data
#       folders
#   - sqlite3.DatabaseError           -> path of the uploaded temp file
#
# Every SpoolManager blueprint route is reachable by any logged-in OctoPrint user, while
# only two of them check Permissions.SETTINGS - so this is a real boundary between a
# normal user and the admin, not just noise. CodeQL reports it as py/stack-trace-exposure.
#
# The rule everywhere below: the detail goes to the log (the caller of these helpers is
# expected to have called logger.exception() already), the return value goes to the user.
#
# Pure module - no flask, no OctoPrint - so it can be unit-tested on a bare interpreter,
# same as OctoScaleUrl.py.

"""Turn caught exceptions into messages that are safe to show in the browser."""

from .StringUtils import N_

# Connection problems, in the order they are checked. Each entry is (marker substrings,
# message) - the first entry whose markers all appear in the lower-cased exception text
# wins. The browser translates the messages, so each is marked with N_().
#
# The markers are matched against str(exception) because the plugin talks to MySQL through
# peewee, which wraps the driver's own exception types; catching by class would mean
# importing and branching on whichever driver happens to be installed.
_CONNECTION_PATTERNS = (
    (("access denied",), N_("Access denied. Check the user name and password.")),
    (
        ("unknown database",),
        N_("The database does not exist on the server. Check the database name."),
    ),
    (
        ("can't connect", "unknown server host"),
        N_("The database server could not be reached. Check the host name and port."),
    ),
    (
        ("can't connect",),
        N_("The database server could not be reached. Check the host name and port."),
    ),
    (
        ("unknown server host",),
        N_("The database server could not be reached. Check the host name and port."),
    ),
    (("timed out",), N_("The database server did not answer in time.")),
    # Postgres
    (("timeout expired",), N_("The database server did not answer in time.")),
    (("connection refused",), N_("The database server refused the connection.")),
    (
        ("password authentication failed",),
        N_("Access denied. Check the user name and password."),
    ),
    (
        # with the quote: a failed query names columns such as "databaseId"
        ('database "', "does not exist"),
        N_("The database does not exist on the server. Check the database name."),
    ),
    (
        ("could not translate host name",),
        N_("The database server could not be reached. Check the host name and port."),
    ),
    (
        ("no route to host",),
        N_("The database server could not be reached. Check the host name and port."),
    ),
    # not a PostgreSQL server, such as the port of a MySQL one
    (
        ("invalid response to ssl negotiation",),
        N_("The database server could not be reached. Check the host name and port."),
    ),
    # before "ssl": the text ends with "SSL off" or "no encryption"
    (
        ("no pg_hba.conf entry",),
        N_(
            "The database server does not accept this computer. Allow its address in the "
            "server's pg_hba.conf."
        ),
    ),
    # see DatabaseManager._requireRightToCreateTables()
    (
        ("no right to create tables",),
        N_(
            "The user may not create tables in this database. Make the user its owner, "
            "or grant CREATE on the schema."
        ),
    ),
    (
        ("ssl",),
        N_(
            "The secure connection to the database server failed. Check the SSL settings."
        ),
    ),
)

_GENERIC_CONNECTION_MESSAGE = N_(
    "Could not connect to the database. Check the connection settings."
)


def classifyConnectionError(exception):
    """Maps a database connection exception onto one of a fixed set of sentences.

    Used by the diagnostic endpoints (testDatabaseConnection), where a generic "it failed"
    would make the feature useless: the point of pressing "Test connection" is to learn
    WHY. The user typed the host, port and user name themselves, so they need the failure
    class - not those values read back to them together with the driver's internals.
    """
    text = str(exception).lower()
    for markers, message in _CONNECTION_PATTERNS:
        if all(marker in text for marker in markers):
            return message
    return _GENERIC_CONNECTION_MESSAGE


def userFacingError(action, hint=None):
    """The default: name the operation that failed, point at the log for the detail.

    `action` is a short noun phrase describing what was attempted, e.g. "create the
    database backup". `hint` adds one sentence the user can act on, when there is one.
    """
    message = "Could not " + action + ". See the OctoPrint log for details."
    if hint:
        message = message + " " + hint
    return message


# The Storage tab's radio buttons, by database kind - the steps below name them as shown.
_DATABASE_RADIO_LABELS = {
    "internal": "Use local SQLite3 database",
    "external": "Use external database",
}


IMPORT_RUNNING = "Another import is still running."


def outdatedSchemeError(
    action, databaseKind, databaseVersion, pluginVersion, isDatabaseInUse
):
    """For an operation that failed on a database whose scheme is older than the plugin's.

    `databaseKind` is "internal" or "external". The steps depend on `isDatabaseInUse`: the
    'Upgrade database scheme' button, like the automatic upgrade at startup, only works on
    the database in use, so a database that is not in use has to be selected and saved
    first.
    """
    message = (
        "Could not "
        + action
        + ": the "
        + databaseKind
        + " database is on scheme version "
        + str(databaseVersion)
        + ", older than version "
        + str(pluginVersion)
        + " this plugin needs."
    )
    if isDatabaseInUse:
        return (
            message
            + " Press 'Upgrade database scheme' in the Storage tab, then try again."
        )
    return (
        message
        + " Only the database in use can be upgraded: select '"
        + _DATABASE_RADIO_LABELS[databaseKind]
        + "' in the Storage tab and save, then press 'Upgrade database scheme' there"
        + " and try again."
    )


def classifyFetchError(exception):
    """Reduces a download failure to its class, for the cache status fields.

    str(requests.RequestException) carries the whole urllib3 chain: the source URL, the
    resolved address, the port and the underlying OS error. The status dicts that hold
    this are returned by the SpoolmanDB and TigerTag endpoints, and the settings dialog
    only ever displays `status`, `vendor_count` and the counts - so there is nothing to
    lose by reporting the class instead, and the full exception is logged either way.

    Returns None for None, so a caller can pass an absent error straight through.
    """
    if exception is None:
        return None
    text = str(exception).lower()
    if "timed out" in text or "timeout" in text:
        return "timeout"
    if "ssl" in text or "certificate" in text:
        return "tls"
    if (
        "name or service not known" in text
        or "nodename nor servname" in text
        or "failed to resolve" in text
        or "name resolution" in text
    ):
        return "dns"
    if "connection refused" in text or "connection error" in text:
        return "connection"
    # HTTPError renders as "404 Client Error: ... for url: ..." - keep only the status
    # code
    for status in ("400", "401", "403", "404", "429", "500", "502", "503", "504"):
        if status + " " in text:
            return "http-" + status
    if "exceeds the configured size limit" in text:
        return "too-large"
    if "json" in text or "decode" in text or "codec" in text:
        return "parse"
    return "error"
