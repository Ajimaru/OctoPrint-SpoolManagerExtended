"""Tests for the filament of a print that ends while the database cannot be reached.

It was lost: the selected spools could not be read, so the plugin found no spool to book
it on, and the odometer was reset all the same.
"""

import contextlib
import errno
import logging
import math
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import peewee

from octoprint_SpoolManagerExtended import SpoolmanagerPlugin
from octoprint_SpoolManagerExtended.api import Transformer
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.DatabaseManager import MODELS, DatabaseManager
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel
from octoprint_SpoolManagerExtended.PendingUsage import PendingUsage

SPOOL_EVENT = "plugin_spoolmanagerextended_spool_weight_updated_after_print"
JOB_EVENT = "plugin_spoolmanagerextended_print_job_usage_booked"
NOT_BOOKED_YET = "Filament not booked yet"

LOGGER = logging.getLogger("test.pendingUsage")

# The package has the classes under the names of their modules.
databaseModule = sys.modules[DatabaseManager.__module__]
pendingUsageModule = sys.modules[PendingUsage.__module__]


def _weightOf(length):
    # of the spools below: 1.75 mm and 1.24 g/cm3
    return length * math.pi * 0.875**2 / 1000 * 1.24


class _Settings:
    def __init__(self, selectedSpools):
        self.values = {
            SettingsKeys.SETTINGS_KEY_SELECTED_SPOOLS_DATABASE_IDS: selectedSpools,
            SettingsKeys.SETTINGS_KEY_CURRENCY_SYMBOL: "€",
        }

    def get(self, keys):
        return self.values[keys[0]]


class _Odometer:
    def __init__(self):
        self.lengths = []

    def getExtrusionAmount(self):
        return self.lengths

    def reset_extruded_length(self):
        self.lengths = [0.0] * len(self.lengths)

    start_count = reset_extruded_length


def _pluginWith(databaseManager, dataFolder, selectedSpools):
    # The real plugin, without the parts of OctoPrint that the end of a print does not
    # need. It prints a file that OctoPrint streams, `messages` are what the browser gets.
    plugin = SpoolmanagerPlugin.__new__(SpoolmanagerPlugin)
    plugin._logger = LOGGER
    plugin._identifier = "SpoolManagerExtended"
    plugin._settings = _Settings(selectedSpools)
    plugin._databaseManager = databaseManager
    plugin._event_bus = mock.Mock()
    plugin._mqttManager = mock.Mock()
    plugin.messages = []
    plugin._plugin_manager = SimpleNamespace(
        send_plugin_message=lambda identifier, data: plugin.messages.append(data)
    )
    plugin._u1RfidManager = mock.Mock()
    plugin._u1RfidManager._getConnectorParams.return_value = None
    plugin._printerUploadAnalysis = None
    plugin._getCurrentJobFileLocation = lambda: ("local", "job.gcode")
    plugin._readingFilamentMetaData = lambda: None
    plugin._slicedLengthsPerTool = lambda origin, path: []
    plugin.metaDataFilamentLengths = []
    plugin.myFilamentOdometer = _Odometer()
    plugin._lastPrintJobUsage = None
    plugin._countedPrint = None
    plugin._on_printJobStarted()
    plugin._usageCountedSince = plugin._printJobStartedTimestamp
    plugin._pendingUsage = PendingUsage(
        LOGGER, dataFolder, databaseManager, plugin._bookPendingUsage
    )
    return plugin


class _DatabaseTestCase(unittest.TestCase):
    def setUp(self):
        for model in MODELS:
            self.addCleanup(model.bind, model._meta.database)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.messages = []
        self.manager = self._startManager(self.folder)
        self.databaseId = self.manager.saveSpool(
            SpoolModel(
                displayName="Red PLA",
                vendor="Prusa",
                material="PLA",
                colorName="Red",
                diameter=1.75,
                density=1.24,
                totalWeight=1000.0,
                usedWeight=100.0,
                usedLength=33000,
                cost=20.0,
            )
        )

    def _startManager(self, folder):
        manager = DatabaseManager(LOGGER, False)
        manager.initDatabase(self._settingsFor(folder), self._message)
        return manager

    def _message(self, type, title, message, autoclose=False):
        self.messages.append(title)

    @staticmethod
    def _settingsFor(folder):
        settings = DatabaseManager.DatabaseSettings()
        settings.baseFolder = folder
        settings.fileLocation = DatabaseManager.buildDefaultDatabaseFileLocation(folder)
        return settings

    @contextlib.contextmanager
    def _outage(self):
        failure = peewee.OperationalError("unable to open database file")
        with mock.patch.object(peewee.SqliteDatabase, "_connect", side_effect=failure):
            yield

    def _pluginThatPrints(self, *selectedSpools):
        plugin = _pluginWith(self.manager, self.folder, list(selectedSpools))
        plugin._sendMessageToClient = self._message
        return plugin

    def _print(self, plugin, *lengths, printStatus="success"):
        plugin.myFilamentOdometer.lengths = list(lengths)
        plugin.commitOdometerData(printStatus=printStatus, printDuration=600.0)

    def _spool(self):
        return self.manager.loadSpool(self.databaseId)

    @staticmethod
    def _events(plugin, eventName):
        return [
            call.kwargs["payload"]
            for call in plugin._event_bus.fire.call_args_list
            if call.args[0] == eventName
        ]


class TestPrintDuringAnOutage(_DatabaseTestCase):
    def test_theFilamentIsBookedOnceTheDatabaseIsBack(self):
        plugin = self._pluginThatPrints(None, self.databaseId)
        before = self._spool()

        with self._outage():
            self._print(plugin, 0.0, 2000.0)
        endOfPrint = datetime.now()
        plugin._pendingUsage.bookAll()

        spool = self._spool()
        self.assertEqual(spool.usedLength, 35000)
        self.assertAlmostEqual(spool.usedWeight, 100 + _weightOf(2000))
        self.assertAlmostEqual(spool.remainingWeight, 900 - _weightOf(2000))
        # a dialog that was opened before notices the change
        self.assertEqual((before.version, spool.version), (None, 2))
        self.assertLessEqual(spool.lastUse, endOfPrint)
        self.assertGreater(spool.lastUse, endOfPrint - timedelta(minutes=1))
        startOfPrint = datetime.fromtimestamp(plugin._printJobStartedTimestamp)
        self.assertEqual(spool.firstUse, startOfPrint)

    def test_anEarlierVersionDidNotKeepTheStartOfThePrint(self):
        plugin = self._pluginThatPrints(self.databaseId)
        with self._outage():
            self._print(plugin, 2000.0)
        for usage in plugin._pendingUsage._usages:
            del usage["usedSince"]

        plugin._pendingUsage.bookAll()

        spool = self._spool()
        self.assertEqual(spool.usedLength, 35000)
        self.assertEqual(spool.firstUse, spool.lastUse)

    def test_itIsBookedOnlyOnce(self):
        plugin = self._pluginThatPrints(self.databaseId)

        with self._outage():
            self._print(plugin, 2000.0)
        for _ in range(3):
            plugin._pendingUsage.bookAll()

        self.assertEqual(self._spool().usedLength, 35000)

    def test_itIsNotBookedAgainWhenTellingAboutItFails(self):
        plugin = self._pluginThatPrints(self.databaseId)
        plugin._mqttManager.publishAllStates.side_effect = RuntimeError("no broker")

        with self._outage():
            self._print(plugin, 2000.0)
        for _ in range(2):
            plugin._pendingUsage.bookAll()

        self.assertEqual(self._spool().usedLength, 35000)

    def test_everyPartOfThePrintIsBooked(self):
        # a pause books as well
        plugin = self._pluginThatPrints(self.databaseId)

        with self._outage():
            self._print(plugin, 2000.0, printStatus="paused")
            self._print(plugin, 1000.0)
        plugin._pendingUsage.bookAll()

        self.assertEqual(self._spool().usedLength, 36000)

    def test_theBrowserMayHaveShownTheSpoolBefore(self):
        # it gets the numbers of the loaded spool as texts
        plugin = self._pluginThatPrints(self.databaseId)
        Transformer.transformAllSpoolModelsToDict(plugin.loadSelectedSpools())

        with self._outage():
            self._print(plugin, 2000.0)
        plugin._pendingUsage.bookAll()

        self.assertEqual(self._spool().usedLength, 35000)

    def test_theEventsCountEveryPrintSoFar(self):
        plugin = self._pluginThatPrints(self.databaseId)

        self._print(plugin, 3000.0)
        with self._outage():
            self._print(plugin, 2000.0)
            self._print(plugin, 1000.0)

        events = self._events(plugin, SPOOL_EVENT)
        for event, length in zip(events, (3000, 5000, 6000), strict=True):
            self.assertAlmostEqual(event["remainingWeight"], 900 - _weightOf(length))

    def test_theDatabaseMayComeBackInTheMiddleOfTheBooking(self):
        # too late to read the spool, but in time to save it
        plugin = self._pluginThatPrints(self.databaseId)

        with self._outage():
            self._print(plugin, 2000.0, printStatus="paused")
        plugin.loadSelectedSpools = lambda: [None]
        self._print(plugin, 1000.0)
        plugin._pendingUsage.bookAll()

        self.assertEqual(self._spool().usedLength, 36000)

    def test_whatOthersChangedInTheMeantimeStays(self):
        plugin = self._pluginThatPrints(self.databaseId)
        with self._outage():
            self._print(plugin, 2000.0)
        spool = self._spool()
        spool.usedLength += 500
        spool.usedWeight += _weightOf(500)
        spool.lastUse = datetime.now() + timedelta(minutes=5)
        self.manager.saveSpool(spool)

        plugin._pendingUsage.bookAll()

        booked = self._spool()
        self.assertEqual(booked.usedLength, 35500)
        self.assertAlmostEqual(booked.usedWeight, 100 + _weightOf(2500))
        self.assertEqual(booked.lastUse, spool.lastUse)

    def test_thePrintIsReportedAtItsEnd(self):
        # Print Job History Extended does not take a report that comes later.
        plugin = self._pluginThatPrints(self.databaseId)

        with self._outage():
            self._print(plugin, 2000.0, printStatus="paused")
            self._print(plugin, 1000.0)

        (report,) = self._events(plugin, JOB_EVENT)
        (tool,) = report["tools"]
        self.assertEqual(tool["databaseId"], self.databaseId)
        self.assertEqual(tool["spoolName"], "Red PLA")
        self.assertEqual(tool["usedLength"], 3000.0)
        self.assertAlmostEqual(tool["usedWeight"], _weightOf(3000))
        self.assertAlmostEqual(tool["usedCost"], _weightOf(3000) * 0.02)
        remaining = [
            event["remainingWeight"] for event in self._events(plugin, SPOOL_EVENT)
        ]
        self.assertEqual(len(remaining), 2)
        self.assertAlmostEqual(remaining[0], 900 - _weightOf(2000))
        self.assertAlmostEqual(remaining[1], 900 - _weightOf(3000))

    def test_theLaterBookingIsNoNewUsage(self):
        # Another print may be running by then, and the tool may have another spool.
        plugin = self._pluginThatPrints(self.databaseId)
        with self._outage():
            self._print(plugin, 2000.0)
        plugin._event_bus.reset_mock()
        plugin._mqttManager.reset_mock()
        plugin.messages.clear()

        plugin._pendingUsage.bookAll()

        plugin._event_bus.fire.assert_not_called()
        plugin._mqttManager.handleEvent.assert_not_called()
        # but everyone who shows the spools has to read them again
        plugin._mqttManager.publishAllStates.assert_called_once_with()
        self.assertEqual(
            [message["action"] for message in plugin.messages],
            ["reloadTable and sidebarSpools"],
        )

    def test_theUserIsToldOnce(self):
        plugin = self._pluginThatPrints(self.databaseId, self.databaseId)

        with self._outage():
            self._print(plugin, 2000.0, 1000.0)
            self.assertEqual(self.messages.count(NOT_BOOKED_YET), 1)
            self.messages.clear()
            plugin._pendingUsage.bookAll()

        self.assertEqual(self.messages, [])
        # reading the table again would only fail
        self.assertEqual(plugin.messages, [])

    def test_aPrintWithoutFilamentIsNotKept(self):
        # such as a pause before the first line
        plugin = self._pluginThatPrints(self.databaseId)
        version = self._spool().version

        with self._outage():
            self._print(plugin, 0.0)
        plugin._pendingUsage.bookAll()

        self.assertNotIn(NOT_BOOKED_YET, self.messages)
        self.assertEqual(self._spool().version, version)

    def test_aToolWithoutASpoolHasNothingToKeep(self):
        plugin = self._pluginThatPrints(None)

        with self._outage():
            self._print(plugin, 2000.0)

        self.assertNotIn(NOT_BOOKED_YET, self.messages)
        self.assertEqual(self._events(plugin, JOB_EVENT)[0]["tools"], [None])

    def test_aSpoolThatWasNeverReadIsBookedToo(self):
        # OctoPrint was started during the outage
        with self._outage():
            self.manager = self._startManager(self.folder)
            plugin = self._pluginThatPrints(self.databaseId)
            self._print(plugin, 2000.0)
        # nothing is known about it but its id
        self.assertEqual(self._events(plugin, SPOOL_EVENT), [])
        self.assertEqual(self._events(plugin, JOB_EVENT)[0]["tools"], [None])

        plugin._pendingUsage.bookAll()

        spool = self._spool()
        self.assertEqual(spool.usedLength, 35000)
        self.assertAlmostEqual(spool.usedWeight, 100 + _weightOf(2000))


class TestFailedSave(_DatabaseTestCase):
    def test_aSpoolSavedBySomeoneElseAtTheSameMoment(self):
        plugin = self._pluginThatPrints(self.databaseId)
        readBefore = self._spool()
        other = self._spool()
        other.noteText = "dry it"
        self.manager.saveSpool(other)
        plugin.loadSelectedSpools = lambda: [readBefore]

        self._print(plugin, 2000.0)
        plugin._pendingUsage.bookAll()

        spool = self._spool()
        self.assertEqual(spool.usedLength, 35000)
        self.assertEqual(spool.noteText, "dry it")
        # there is nothing the user would have to do about it
        self.assertEqual(self.messages, [NOT_BOOKED_YET])

    def test_aDatabaseThatFailsWhileSaving(self):
        plugin = self._pluginThatPrints(self.databaseId)
        failure = peewee.OperationalError("disk I/O error")

        with mock.patch.object(SpoolModel, "save", side_effect=failure):
            self._print(plugin, 2000.0)
        self.assertEqual(self.messages.count(NOT_BOOKED_YET), 1)
        plugin._pendingUsage.bookAll()

        self.assertEqual(self._spool().usedLength, 35000)


class TestOtherDatabases(_DatabaseTestCase):
    def _use(self, folder):
        self.manager.assignNewDatabaseSettings(self._settingsFor(folder))

    def _folder(self, name):
        folder = os.path.join(self.folder, name)
        os.mkdir(folder)
        return folder

    def _pluginAfterAnOutage(self, isSpoolKnown=True):
        plugin = self._pluginThatPrints(self.databaseId)
        if not isSpoolKnown:
            self.manager._lastKnownSpools.clear()  # like after a restart
        with self._outage():
            self._print(plugin, 2000.0)
        return plugin

    def test_aDeletedSpoolIsNotWaitedFor(self):
        plugin = self._pluginAfterAnOutage()
        self.manager.deleteSpool(self.databaseId)

        with self.assertLogs(LOGGER, "WARNING") as logged:
            plugin._pendingUsage.bookAll()

        self.assertIn("2000.0mm", logged.output[0])
        with self.assertNoLogs(LOGGER, "WARNING"):
            plugin._pendingUsage.bookAll()

    def test_aNewSpoolWithTheIdOfTheDeletedOneIsLeftAlone(self):
        plugin = self._pluginAfterAnOutage()
        self.manager.deleteSpool(self.databaseId)
        blue = SpoolModel(displayName="Blue", usedLength=1)
        self.assertEqual(self.manager.saveSpool(blue), self.databaseId)

        for _ in range(2):
            plugin._pendingUsage.bookAll()

        self.assertEqual(self._spool().usedLength, 1)
        self.assertEqual(plugin._pendingUsage._usages, [])

    def test_theSpoolOfAnotherDatabaseIsLeftAlone(self):
        other = self._folder("other")
        self._use(other)
        self.manager.createMissingTables(self._settingsFor(other))
        self.manager.saveSpool(SpoolModel(displayName="Blue", usedLength=1))
        for usedLength, isSpoolKnown in ((35000, True), (37000, False)):
            with self.subTest(isSpoolKnown=isSpoolKnown):
                self._use(self.folder)
                plugin = self._pluginAfterAnOutage(isSpoolKnown)

                self._use(other)
                plugin._pendingUsage.bookAll()
                blue = self._spool()
                self._use(self.folder)
                plugin._pendingUsage.bookAll()

                self.assertEqual((blue.displayName, blue.usedLength), ("Blue", 1))
                self.assertEqual(self._spool().usedLength, usedLength)

    def test_anotherDatabaseIsNotUsedInTheMiddleOfTheBooking(self):
        # The save went to the new one, over its spool with the same id and version.
        other = self._folder("other")
        self._use(other)
        self.manager.createMissingTables(self._settingsFor(other))
        self.manager.saveSpool(SpoolModel(displayName="Blue", usedLength=1))
        self._use(self.folder)
        plugin = self._pluginAfterAnOutage()
        change = threading.Thread(target=self._use, args=(other,))
        addUsageToSpool = plugin._addUsageToSpool

        def changeTheSettingsAndAddUsage(*usage):
            change.start()
            change.join(0.2)  # has to wait for the end of the booking
            return addUsageToSpool(*usage)

        plugin._addUsageToSpool = changeTheSettingsAndAddUsage
        plugin._pendingUsage.bookAll()
        change.join(10)
        blue = self._spool()
        self._use(self.folder)

        self.assertEqual((blue.displayName, blue.usedLength), ("Blue", 1))
        self.assertEqual(self._spool().usedLength, 35000)

    def test_theSettingsDoNotWaitForEverForABooking(self):
        # a server that does not answer may be the reason for the change
        other = self._settingsFor(self._folder("other"))
        change = threading.Thread(
            target=self.manager.assignNewDatabaseSettings, args=(other,), daemon=True
        )

        with (
            mock.patch.object(databaseModule, "LONGEST_BOOKING", 0.05),
            self.manager.keepDatabase(),
        ):
            change.start()
            change.join(5)
            self.assertTrue(self.manager.isActiveDatabase(other))

    def test_theDatabaseMayHaveMoved(self):
        # e.g. the reason of the outage: the server has got another address
        plugin = self._pluginAfterAnOutage()
        moved = self._folder("moved")
        shutil.copy(self._settingsFor(self.folder).fileLocation, moved)

        self._use(moved)
        plugin._pendingUsage.bookAll()

        self.assertEqual(self._spool().usedLength, 35000)

    def test_theOldLocalDatabaseIsNoSubstituteForTheServer(self):
        # Its spools were copied to the server once, so they look the same.
        plugin = self._pluginAfterAnOutage()
        ofTheServer = dict(plugin._pendingUsage._usages[0])
        ofTheServer["database"] = ["postgres", "db", "5432", "spools"]
        plugin._pendingUsage._usages[:] = [ofTheServer]

        plugin._pendingUsage.bookAll()

        self.assertEqual(self._spool().usedLength, 33000)
        self.assertEqual(plugin._pendingUsage._usages, [ofTheServer])

    def test_anOutdatedSchemeIsNotReportedEveryMinute(self):
        plugin = self._pluginAfterAnOutage()
        with contextlib.closing(
            sqlite3.connect(self._settingsFor(self.folder).fileLocation)
        ) as database:
            database.execute("ALTER TABLE spo_spoolmodel DROP COLUMN td")
            database.execute("UPDATE spo_pluginmetadatamodel SET value = 11")
            database.commit()
        self.messages.clear()

        for _ in range(3):
            plugin._pendingUsage.bookAll()

        self.assertLessEqual(len(self.messages), 1)
        self.assertEqual(len(plugin._pendingUsage._usages), 1)


class TestPendingUsage(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.databaseManager = mock.Mock()
        self.databaseManager.isReachable.return_value = True
        self.databaseManager.isSchemeUpgradeNeeded.return_value = False
        self.booked = []

    def _start(self, bookUsage=None):
        return PendingUsage(
            LOGGER, self.folder, self.databaseManager, bookUsage or self._book
        )

    def _book(self, usage):
        self.booked.append(usage)
        return True

    @staticmethod
    def _fullDisk():
        # nothing can be written, but files can still be removed
        failure = OSError(errno.ENOSPC, "No space left on device")
        return mock.patch("builtins.open", side_effect=failure)

    def test_itSurvivesARestart(self):
        self._start().add({"usedLength": 1.5})

        self._start().bookAll()
        self._start().bookAll()

        self.assertEqual(self.booked, [{"usedLength": 1.5}])

    def test_itIsKeptUntilItIsBooked(self):
        self._start().add({"usedLength": 1.5})

        self._start(lambda usage: False).bookAll()
        self._start().bookAll()

        self.assertEqual(self.booked, [{"usedLength": 1.5}])

    def test_anErrorDoesNotHoldUpTheRest(self):
        def book(usage):
            if usage["usedLength"] == 1:
                raise TypeError("text in a number field")
            return self._book(usage)

        pending = self._start(book)
        pending.add({"usedLength": 1})
        pending.add({"usedLength": 2})

        pending.bookAll()
        self._start().bookAll()

        self.assertEqual(self.booked, [{"usedLength": 2}, {"usedLength": 1}])

    def test_itIsWrittenOnceThereIsSpaceAgain(self):
        # while the database still cannot be reached
        self.databaseManager.isReachable.return_value = False
        pending = self._start()
        with self._fullDisk():
            pending.add({"usedLength": 1.5})

        pending.bookAll()

        self.databaseManager.isReachable.return_value = True
        self._start().bookAll()
        self.assertEqual(self.booked, [{"usedLength": 1.5}])

    def test_itIsWrittenAtTheEndOfOctoPrintAtTheLatest(self):
        # someone makes space and restarts OctoPrint
        pending = self._start()
        with self._fullDisk():
            pending.add({"usedLength": 1.5})

        pending.shutdown()

        self._start().bookAll()
        self.assertEqual(self.booked, [{"usedLength": 1.5}])

    def test_onAFullDiskItIsBookedOnlyOnceAsWell(self):
        # it stayed in the file, and was booked again after a restart
        self._start().add({"usedLength": 1.5})
        pending = self._start()
        with self._fullDisk():
            pending.bookAll()

        self._start().bookAll()

        self.assertEqual(self.booked, [{"usedLength": 1.5}])

    def test_aRestartInTheMiddleOfABookingDoesNotRepeatIt(self):
        isStored = threading.Event()

        def book(usage):
            self._book(usage)
            isStored.set()
            time.sleep(0.2)  # still in the file
            return True

        pending = self._start(book)
        pending.add({"usedLength": 1.5})
        pending.start()
        self.assertTrue(isStored.wait(10))

        pending.shutdown()
        self._start().bookAll()

        self.assertEqual(self.booked, [{"usedLength": 1.5}])

    def test_aBookingThatHangsDoesNotHoldUpTheEndOfOctoPrint(self):
        isBooking, isOver = threading.Event(), threading.Event()
        self.addCleanup(isOver.set)
        pending = self._start(lambda usage: isBooking.set() or isOver.wait(10))
        pending.add({"usedLength": 1.5})
        pending.start()
        self.assertTrue(isBooking.wait(10))

        start = time.monotonic()
        with mock.patch.object(pendingUsageModule, "LONGEST_BOOKING", 0.05):
            pending.shutdown()

        self.assertLess(time.monotonic() - start, 5)

    def test_noFileIsLeftBehind(self):
        # neither the file nor what was written of it until the disk was full
        pending = self._start()
        pending.add({"usedLength": 1.5})
        with mock.patch("json.dump", side_effect=OSError(errno.ENOSPC, "No space")):
            pending.add({"usedLength": 2.5})

        pending.bookAll()

        self.assertEqual(len(self.booked), 2)
        self.assertEqual(os.listdir(self.folder), [])

    def test_whatIsBookedIsTakenOutOfTheFileOnceThereIsSpaceAgain(self):
        def book(usage):
            return usage["usedLength"] == 1 and self._book(usage)

        pending = self._start(book)
        pending.add({"usedLength": 1})
        pending.add({"usedLength": 2})
        with self._fullDisk():
            pending.bookAll()
        pending.bookAll()

        self._start().bookAll()

        self.assertEqual(self.booked, [{"usedLength": 1}, {"usedLength": 2}])

    def test_aFullDiskIsNotReportedEveryMinute(self):
        self.databaseManager.isReachable.return_value = False
        pending = self._start()

        for _ in range(2):
            with self._fullDisk(), self.assertLogs(LOGGER, "ERROR") as logged:
                pending.add({"usedLength": 1.5})
                pending.bookAll()
                pending.bookAll()
            self.assertEqual(len(logged.records), 1)
            pending.bookAll()  # there is space again

    def test_theDatabaseIsOnlyAskedWhenThereIsSomethingToBook(self):
        self._start().bookAll()

        self.databaseManager.isReachable.assert_not_called()

    def test_aBrokenFileDoesNotStopThePlugin(self):
        self._start().add({"usedLength": 1.5})
        for content in ("", "[{", '{"usedLength": 1}', "7"):
            with self.subTest(content):
                path = os.path.join(self.folder, PendingUsage.STORE_FILE_NAME)
                with open(path, "w", encoding="utf-8") as storeFile:
                    storeFile.write(content)

                self._start().bookAll()

                self.assertEqual(self.booked, [])

    def test_itIsTriedAtTheStartAndThenAgainAndAgain(self):
        for interval, attempts in ((PendingUsage.RETRY_INTERVAL, 1), (0.01, 3)):
            with self.subTest(interval):
                tried = threading.Semaphore(0)
                pending = self._start(lambda usage, tried=tried: tried.release())
                pending.RETRY_INTERVAL = interval
                pending.add({"usedLength": 1.5})
                self.addCleanup(pending.shutdown)

                pending.start()

                for _ in range(attempts):
                    self.assertTrue(tried.acquire(timeout=10))
                pending.shutdown()
                pending._timer.join(10)
                self.assertFalse(pending._timer.is_alive())


class TestLifecycle(unittest.TestCase):
    def setUp(self):
        self.plugin = SpoolmanagerPlugin.__new__(SpoolmanagerPlugin)
        self.plugin._pendingUsage = mock.Mock()
        self.plugin._u1RfidManager = mock.Mock()
        self.plugin._mqttManager = mock.Mock()

    def test_theStartOfOctoPrintStartsIt(self):
        self.plugin._checkForMissingPluginInfos = mock.Mock()
        self.plugin.loadSelectedSpools = lambda: []
        self.plugin._scheduleOctoScaleFirmwareProbe = mock.Mock()

        self.plugin.on_after_startup()

        self.plugin._pendingUsage.start.assert_called_once_with()

    def test_theEndOfOctoPrintStopsIt(self):
        self.plugin.on_shutdown()

        self.plugin._pendingUsage.shutdown.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
