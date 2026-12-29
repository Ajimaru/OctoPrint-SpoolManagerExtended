"""Filament that could not be booked on its spool yet."""  # noqa: N999

import contextlib
import json
import os
import threading

from octoprint.util import RepeatedTimer

from octoprint_SpoolManagerExtended.DatabaseManager import LONGEST_BOOKING


class PendingUsage:
    """
    Keeps the filament of a print that could not be booked on its spool, usually because
    the database could not be reached, and tries it again until it is booked. It is kept
    in a file, so a restart of OctoPrint does not lose it.

    ``bookUsage`` gets one usage at a time, as it was passed to ``add``, and returns
    whether that one is done with.
    """

    STORE_FILE_NAME = "pendingUsage.json"
    # seconds between two attempts
    RETRY_INTERVAL = 60.0

    def __init__(self, logger, dataFolder, databaseManager, bookUsage):
        self._logger = logger
        self._storePath = os.path.join(dataFolder, self.STORE_FILE_NAME)
        self._databaseManager = databaseManager
        self._bookUsage = bookUsage
        self._lock = threading.Lock()
        self._usages = self._load()
        # Whether the file is behind, because it could not be written
        self._isUnsaved = False
        self._timer = None

    def start(self):
        """Book what an earlier run of OctoPrint left, and look for more every minute."""
        self._timer = RepeatedTimer(self.RETRY_INTERVAL, self.bookAll, run_first=True)
        self._timer.start()

    def shutdown(self):
        """Stop trying, after a booking that is under way."""
        if self._timer is not None:
            self._timer.cancel()
            # What is booked by now but still in the file would be booked again.
            self._timer.join(LONGEST_BOOKING)
        with self._lock:
            self._saveAgain()

    def add(self, usage):
        """Keep a usage, a dict that fits into JSON, until it is booked."""
        with self._lock:
            self._usages.append(usage)
            self._save()

    def bookAll(self):
        """Try to book everything that is pending."""
        with self._lock:
            self._saveAgain()
            usages = list(self._usages)
        # Asked first, because a failing query tells the user every time.
        if (
            not usages
            or not self._databaseManager.isReachable()
            or self._databaseManager.isSchemeUpgradeNeeded()
        ):
            return
        for usage in usages:
            try:
                isDone = self._bookUsage(usage)
            except Exception:
                self._logger.exception("Could not book the pending usage %s", usage)
                isDone = False
            if isDone:
                with self._lock:
                    self._usages.remove(usage)
                    self._save()

    def _load(self):
        try:
            with open(self._storePath, encoding="utf-8") as storeFile:
                usages = json.load(storeFile)
            if not isinstance(usages, list):
                raise TypeError("not a list")
            return usages
        except FileNotFoundError:
            pass
        except Exception:
            self._logger.exception("Could not read '%s'", self._storePath)
        return []

    def _save(self):
        # caller holds the lock
        temporaryPath = self._storePath + ".tmp"
        try:
            if self._usages:
                with open(temporaryPath, "w", encoding="utf-8") as storeFile:
                    json.dump(self._usages, storeFile, indent=1)
                os.replace(temporaryPath, self._storePath)
            else:
                # unlike writing an empty list, this works on a full disk as well
                for path in (self._storePath, temporaryPath):
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(path)
            self._isUnsaved = False
        except Exception:
            if not self._isUnsaved:  # only once, not every minute
                self._logger.exception("Could not write '%s'", self._storePath)
            self._isUnsaved = True

    def _saveAgain(self):
        # Caller holds the lock. What the file does not have is lost with a restart.
        if self._isUnsaved:
            self._save()
