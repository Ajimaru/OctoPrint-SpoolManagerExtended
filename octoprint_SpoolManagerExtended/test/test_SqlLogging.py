"""Tests for the handler that brings peewee's SQL statements into the plugin's log."""

import logging

import pytest

from octoprint_SpoolManagerExtended.DatabaseManager import DatabaseManager
from octoprint_SpoolManagerExtended.WrappedLoggingHandler import WrappedLoggingHandler


@pytest.fixture
def peewee_logger():
    """peewee's logger without handlers; afterwards as it was before."""
    logger = logging.getLogger("peewee")
    before = (logger.handlers[:], logger.parent, logger.level)
    logger.handlers[:] = []
    yield logger
    logger.handlers[:], logger.parent = before[:2]
    logger.setLevel(before[2])


def init_database(manager, folder):
    settings = DatabaseManager.DatabaseSettings()
    settings.useExternal = False
    settings.baseFolder = str(folder)
    manager.initDatabase(settings, lambda *args: None)


def test_a_second_start_of_the_database_adds_no_second_handler(peewee_logger, tmp_path):
    # With two of them every statement is in the log twice.
    manager = DatabaseManager(logging.getLogger("test.sqlLogging"), False)

    init_database(manager, tmp_path)
    init_database(manager, tmp_path)

    own = [h for h in peewee_logger.handlers if isinstance(h, WrappedLoggingHandler)]
    assert len(own) == 1
    assert own[0].wrappedLogger is manager._sqlLogger


def test_the_handlers_of_other_plugins_stay(peewee_logger, tmp_path):
    foreign = logging.NullHandler()
    peewee_logger.addHandler(foreign)

    init_database(DatabaseManager(logging.getLogger("test.sqlLogging"), False), tmp_path)

    assert foreign in peewee_logger.handlers
