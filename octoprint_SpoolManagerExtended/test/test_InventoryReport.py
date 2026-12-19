"""The inventory report of the spools tab: shared rows and the CSV, XLSX and PDF output."""

import inspect
import io
import logging
import socket
from unittest import mock

import flask
import peewee
import pytest

from octoprint_SpoolManagerExtended.api.SpoolManagerAPI import SpoolManagerAPI
from octoprint_SpoolManagerExtended.common import InventoryReport
from octoprint_SpoolManagerExtended.DatabaseManager import MODELS, DatabaseManager
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel


def spool(
    material="PLA", colorName="Red", vendor="Acme", used=250.0, total=1000.0, note=None
):
    model = SpoolModel()
    model.material = material
    model.colorName = colorName
    model.vendor = vendor
    model.usedWeight = used
    model.totalWeight = total
    model.noteText = note
    return model


def require_reportlab():
    """Skip where reportlab is missing or refuses this Python (it needs 3.10+)."""
    try:
        import reportlab  # noqa: F401
    except ImportError as error:
        pytest.skip("reportlab not usable here: %s" % str(error).splitlines()[0])


def database_settings(useExternal, host="db.example", name="spools"):
    settings = DatabaseManager.DatabaseSettings()
    settings.useExternal = useExternal
    settings.host = host
    settings.name = name
    return settings


def test_rows_without_notes():
    headers, rows, hasNotes = InventoryReport.extract_report_rows(
        [spool(), spool(material=None, used=None)]
    )

    assert headers == ["Material", "Color", "Vendor", "Remaining"]
    assert rows == [["PLA", "Red", "Acme", "750 g"], ["", "Red", "Acme", "-"]]
    assert hasNotes is False


def test_notes_column_appears_once_any_spool_has_notes():
    headers, rows, hasNotes = InventoryReport.extract_report_rows(
        [spool(note="dry first"), spool(note="  ")]
    )

    assert headers[-1] == "Notes"
    assert [row[-1] for row in rows] == ["dry first", "  "]
    assert hasNotes is True


def test_no_spools():
    assert InventoryReport.extract_report_rows(None) == (
        InventoryReport.BASE_COLUMNS,
        [],
        False,
    )


def test_context_for_the_internal_database():
    assert (
        InventoryReport.build_database_context_info(database_settings(False), "Workshop")
        == "Workshop / spoolmanager.db"
    )
    assert (
        InventoryReport.build_database_context_info(None, "  ")
        == "OctoPrint / spoolmanager.db"
    )


def test_context_for_an_external_database():
    assert (
        InventoryReport.build_database_context_info(database_settings(True), "ignored")
        == "db.example / spools"
    )


def test_loopback_host_is_replaced_by_the_lan_address():
    probe = mock.Mock()
    probe.getsockname.return_value = ("192.168.1.50", 40000)

    with mock.patch.object(socket, "socket", return_value=probe):
        info = InventoryReport.build_database_context_info(
            database_settings(True, host="localhost"), None
        )

    assert info == "192.168.1.50 / spools"
    probe.close.assert_called_once_with()


def test_loopback_host_stays_when_there_is_no_network():
    with mock.patch.object(socket, "socket", side_effect=OSError("no route")):
        assert InventoryReport._resolveHost("127.0.0.1") == "127.0.0.1"


def test_csv_report():
    csv_text = InventoryReport.build_inventory_report_csv(
        [spool(note="dry first")], "Workshop / spoolmanager.db"
    )

    assert csv_text.splitlines() == [
        '"# SpoolManager Inventory Report - Workshop / spoolmanager.db"',
        "",
        '"Material","Color","Vendor","Remaining","Notes"',
        '"PLA","Red","Acme","750 g","dry first"',
    ]


def test_xlsx_report():
    openpyxl = pytest.importorskip("openpyxl")

    buffer = InventoryReport.build_inventory_report_xlsx(
        [spool(), spool(vendor="A vendor with a long name")], "db.example / spools"
    )

    sheet = openpyxl.load_workbook(buffer).active
    assert sheet.title == "Inventory"
    assert [c.value for c in sheet[1]][:2] == [
        "SpoolManager Inventory Report",
        "db.example / spools",
    ]
    assert [c.value for c in sheet[3]] == ["Material", "Color", "Vendor", "Remaining"]
    assert [c.value for c in sheet[4]] == ["PLA", "Red", "Acme", "750 g"]
    assert sheet.column_dimensions["C"].width == len("A vendor with a long name") + 2


@pytest.mark.parametrize("note", [None, "keep dry"])
def test_pdf_report(note):
    require_reportlab()

    buffer = InventoryReport.build_inventory_report_pdf([spool(note=note)], "Workshop")

    assert isinstance(buffer, io.BytesIO)
    content = buffer.getvalue()
    assert content.startswith(b"%PDF")
    assert b"SpoolManager Inventory Report" in content


# --- the export route ------------------------------------------------------------------


class FakeSettings:
    def global_get(self, path, *args, **kwargs):
        assert path == ["appearance", "name"]
        return "Workshop"


class FakeReportPlugin:
    exportInventoryReport = inspect.unwrap(SpoolManagerAPI.exportInventoryReport)

    def __init__(self, databaseManager):
        self._databaseManager = databaseManager
        self._settings = FakeSettings()


TABLE_QUERY = {
    "from": "0",
    "to": "25",
    "sortColumn": "displayName",
    "sortOrder": "asc",
    "filterName": "all",
    "materialFilter": "all",
    "vendorFilter": "all",
    "colorFilter": "all",
}


@pytest.fixture
def report_plugin():
    database = peewee.SqliteDatabase(":memory:")
    database.bind(MODELS)
    database.create_tables(MODELS)
    manager = DatabaseManager(logging.getLogger("test.inventory.db"), False)
    manager._database = database
    manager._isConnected = True
    # the in-memory database must stay open between the calls
    manager.connectoToDatabase = lambda *args, **kwargs: None
    manager.closeDatabase = lambda *args, **kwargs: None
    manager._passMessageToClient = mock.Mock()
    manager._databaseSettings = database_settings(False)
    for name, material in (("Red PLA", "PLA"), ("Black PETG", "PETG")):
        stored = spool(material=material)
        stored.displayName = name
        stored.save()
    yield FakeReportPlugin(manager)
    database.close()


@pytest.mark.parametrize(
    "report_format, mimetype, extension, magic",
    [
        ("csv", "text/csv", ".csv", b'"# SpoolManager Inventory Report - Workshop'),
        (
            "XLSX",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".xlsx",
            b"PK",
        ),
        ("pdf", "application/pdf", ".pdf", b"%PDF"),
    ],
)
def test_report_route(report_plugin, report_format, mimetype, extension, magic):
    if report_format == "pdf":
        require_reportlab()
    with flask.Flask(__name__).test_request_context(
        query_string=dict(TABLE_QUERY, format=report_format)
    ):
        response = report_plugin.exportInventoryReport()

    assert response.mimetype == mimetype
    assert response.headers["Content-Disposition"].endswith(extension)
    assert response.get_data().startswith(magic)


def test_report_route_lists_every_filtered_spool(report_plugin):
    with flask.Flask(__name__).test_request_context(
        query_string=dict(TABLE_QUERY, format="csv", to="1")
    ):
        csv_text = report_plugin.exportInventoryReport().get_data(as_text=True)

    assert csv_text.count("750 g") == 2


def test_report_route_rejects_other_formats(report_plugin):
    with flask.Flask(__name__).test_request_context(
        query_string={"format": "<script>alert(1)</script>"}
    ):
        response = report_plugin.exportInventoryReport()

    assert response.status_code == 400
    assert "<script>" not in response.get_data(as_text=True)
