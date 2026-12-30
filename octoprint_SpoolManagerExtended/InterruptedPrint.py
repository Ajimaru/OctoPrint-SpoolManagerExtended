"""The print whose connection was lost, and what is booked of it."""  # noqa: N999

import contextlib
import json
import os
import threading
import time


class InterruptedPrint:
    """
    Keeps what is booked of a print whose connection was lost, as the printer may go on.

    OctoPrint reports such a print as failed, and like a new one when the connection is
    back. Its end then tells the usage of the whole print, so that what was booked at the
    loss has to be taken off. It is kept in a file, because a restart of OctoPrint is a
    way to get the connection back.

    ``path`` is the file of the print, or None if there is no such print. ``startedAt`` is
    when it started, None if that is unknown.
    """

    STORE_FILE_NAME = "interruptedPrint.json"

    def __init__(self, logger, dataFolder):
        self._logger = logger
        self._storePath = os.path.join(dataFolder, self.STORE_FILE_NAME)
        # the progress is reported in threads of its own
        self._lock = threading.Lock()
        self._clear()
        self._load()

    def bookedLength(self, toolIndex):
        """Return how much of a tool's usage was booked when the connection was lost."""
        return self._bookedLengths.get(toolIndex, 0.0)

    def keep(self, path, progress, startedAt, bookedLengths):
        """
        Keep a print whose connection was just lost.

        Args:
            path: The file of the print.
            progress: How far it is, 0.0-1.0, or None if that is unknown.
            startedAt: When it started, or None if that is unknown.
            bookedLengths: What was booked because of the loss, by the index of the tool.
                If the print is kept already, because it is not the first loss, it is
                added to what was booked before.
        """
        with self._lock:
            for toolIndex, length in bookedLengths.items():
                if length > 0.0:
                    self._bookedLengths[toolIndex] = self.bookedLength(toolIndex) + length
            if not self._bookedLengths:
                return
            self.path = self.path or path
            self.startedAt = startedAt
            # as OctoPrint calculates the percentage it reports
            self._percent = max(self._percent, int((progress or 0.0) * 100))
            # of several losses the first: whatever starts later is another print
            self._lostAt = self._lostAt or time.time()
            self._logger.info(
                "The connection was lost at %d%% of '%s'. If the printer goes on, the "
                "end of the print books only what is not booked yet",
                self._percent,
                self.path,
            )
            self._save()

    def noteProgress(self, percent):
        """Forget the print if one is reported that is not as far: that is another one."""
        # 0 is also what a connector has until the printer tells the progress
        if 0 < percent < self._percent:
            self.forget()

    def noteStart(self, startedAt):
        """Forget the print if the one on the printer started after the loss."""
        if startedAt > self._lostAt:
            self.forget()

    def forget(self):
        """Forget the print, because it is over."""
        with self._lock:
            if not self._bookedLengths:
                return
            self._logger.info("The print of '%s' is over", self.path)
            self._clear()
            for path in (self._storePath, self._storePath + ".tmp"):
                with contextlib.suppress(OSError):
                    os.remove(path)

    def _clear(self):
        self.path = None
        self.startedAt = None
        self._lostAt = 0.0
        self._percent = 0
        self._bookedLengths = {}

    def _load(self):
        try:
            with open(self._storePath, encoding="utf-8") as storeFile:
                kept = json.load(storeFile)
            self._bookedLengths = {
                int(toolIndex): float(length)
                for toolIndex, length in kept["bookedLengths"].items()
            }
            self._percent = int(kept["percent"])
            self._lostAt = float(kept["lostAt"])
            self.startedAt = kept["startedAt"] and float(kept["startedAt"])
            self.path = str(kept["path"])
        except FileNotFoundError:
            pass
        except Exception:
            self._logger.exception("Could not read '%s'", self._storePath)
            self._clear()

    def _save(self):
        # caller holds the lock
        kept = {
            "path": self.path,
            "percent": self._percent,
            "startedAt": self.startedAt,
            "lostAt": self._lostAt,
            "bookedLengths": self._bookedLengths,
        }
        temporaryPath = self._storePath + ".tmp"
        try:
            with open(temporaryPath, "w", encoding="utf-8") as storeFile:
                json.dump(kept, storeFile, indent=1)
            os.replace(temporaryPath, self._storePath)
        except Exception:
            self._logger.exception("Could not write '%s'", self._storePath)
