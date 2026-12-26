"""QR code image, printable label view and the colour swatch CSS behind it."""

import inspect
import logging
import os

import flask
import peewee
import pytest
from werkzeug.exceptions import NotFound

from octoprint_SpoolManagerExtended.api.SpoolManagerAPI import SpoolManagerAPI
from octoprint_SpoolManagerExtended.common.SettingsKeys import SettingsKeys
from octoprint_SpoolManagerExtended.DatabaseManager import MODELS, DatabaseManager
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel

PACKAGE_FOLDER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeSettings:
    def __init__(self, **values):
        self.values = {
            SettingsKeys.SETTINGS_KEY_QR_CODE_FILL_COLOR: "darkgreen",
            SettingsKeys.SETTINGS_KEY_QR_CODE_BACKGROUND_COLOR: "#ffffff",
            SettingsKeys.SETTINGS_KEY_QR_CODE_USE_URL_PREFIX: False,
            SettingsKeys.SETTINGS_KEY_QR_CODE_URL_PREFIX: "https://printer.local",
            SettingsKeys.SETTINGS_KEY_QR_CODE_LABEL_WIDTH_MM: "62",
            SettingsKeys.SETTINGS_KEY_QR_CODE_LABEL_HEIGHT_MM: "29",
        }
        self.values.update(values)

    def get(self, path, *args, **kwargs):
        return self.values.get(path[0])

    def get_boolean(self, path, *args, **kwargs):
        return bool(self.values.get(path[0]))


class FakePlugin:
    selectSpoolByQRCode = inspect.unwrap(SpoolManagerAPI.selectSpoolByQRCode)
    _buildQRCodeRedirect = SpoolManagerAPI._buildQRCodeRedirect
    generateSpoolQRCode = inspect.unwrap(SpoolManagerAPI.generateSpoolQRCode)
    generateSpoolQRCodeHTMLView = inspect.unwrap(
        SpoolManagerAPI.generateSpoolQRCodeHTMLView
    )
    _buildSpoolColorCss = SpoolManagerAPI._buildSpoolColorCss

    def __init__(self, databaseManager, settings):
        self._databaseManager = databaseManager
        self._settings = settings
        self._logger = logging.getLogger("test.qrcode")
        self._basefolder = PACKAGE_FOLDER
        self.selections = []

    def selectSpoolForTool(self, toolIndex, databaseId, source=None):
        self.selections.append((toolIndex, databaseId, source))
        return {"status": "selected"}


@pytest.fixture
def database_manager():
    database = peewee.SqliteDatabase(":memory:")
    database.bind(MODELS)
    database.create_tables(MODELS)
    manager = DatabaseManager(logging.getLogger("test.qrcode.db"), False)
    manager._database = database
    manager._isConnected = True
    yield manager
    database.close()


@pytest.fixture
def app():
    flask_app = flask.Flask(__name__)
    flask_app.add_url_rule("/", endpoint="index", view_func=lambda: "")
    for rule, endpoint in (
        ("/selectSpoolByQRCode/<databaseId>", "selectSpoolByQRCode"),
        ("/generateQRCode/<databaseId>", "generateSpoolQRCode"),
    ):
        flask_app.add_url_rule(
            "/plugin/SpoolManagerExtended" + rule,
            endpoint="plugin.SpoolManagerExtended." + endpoint,
            view_func=lambda databaseId: "",
        )
    return flask_app


def store_spool(manager, **values):
    spool = SpoolModel()
    spool.displayName = "PLA <Red>"
    for key, value in values.items():
        setattr(spool, key, value)
    spool.save()
    return spool.databaseId


def image_bytes(response):
    response.direct_passthrough = False
    return response.get_data()


# --- colour swatch ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "color, css",
    [
        (None, ""),
        ("  #ff0000 ", "#ff0000"),
        ("red", ""),
        ("#ff0000;javascript:alert(1)", ""),
        (
            "#ff0000;#0000ff",
            "linear-gradient(135deg, #ff0000 0.0%, #ff0000 50.0%, #0000ff 50.0%, #0000ff "
            "100.0%)",
        ),
    ],
)
def test_color_css(color, css):
    assert FakePlugin._buildSpoolColorCss(None, color) == css


def test_special_color_css():
    rainbow = FakePlugin._buildSpoolColorCss(None, "Rainbow")
    transparent = FakePlugin._buildSpoolColorCss(None, "transparent")
    tinted = FakePlugin._buildSpoolColorCss(None, "transparent:#00ff00;#abc")

    assert rainbow.startswith("linear-gradient(135deg, #ff2d2d 0%")
    assert transparent.startswith("repeating-conic-gradient(")
    assert tinted.startswith(
        "linear-gradient(135deg, #00ff008c 0.0%, #00ff008c 50.0%, #abc 50.0%"
    )
    assert tinted.endswith(transparent)


# --- label view ------------------------------------------------------------------------


def test_label_view_of_a_spool(database_manager, app):
    databaseId = store_spool(
        database_manager, color="#ff0000", colorName="Red <script>", finish="Matte'\""
    )
    plugin = FakePlugin(database_manager, FakeSettings())

    with app.test_request_context():
        html = plugin.generateSpoolQRCodeHTMLView(str(databaseId)).get_data(as_text=True)

    assert "Database Id: %d" % databaseId in html
    assert "Spoolname: PLA &lt;Red&gt;" in html
    assert "background:#ff0000" in html
    assert "class='spm-color-swatch'" in html
    assert ".spm-color-swatch{-webkit-print-color-adjust:exact;" in html
    assert "print-color-adjust:exact;}" in html
    assert "Red script" in html and "<script>" not in html
    assert "Spoolfinish: Matte</h3>" in html
    assert "/plugin/SpoolManagerExtended/generateQRCode/%d" % databaseId in html
    assert "@page{size:62mm 29mm;" in html
    assert "max-height:25mm" in html


@pytest.mark.parametrize("width, height", [("abc", None), ("0", "-3")])
def test_label_view_falls_back_to_the_default_label_size(
    database_manager, app, width, height
):
    plugin = FakePlugin(
        database_manager,
        FakeSettings(
            **{
                SettingsKeys.SETTINGS_KEY_QR_CODE_LABEL_WIDTH_MM: width,
                SettingsKeys.SETTINGS_KEY_QR_CODE_LABEL_HEIGHT_MM: height,
            }
        ),
    )

    with app.test_request_context():
        html = plugin.generateSpoolQRCodeHTMLView("999").get_data(as_text=True)

    assert "Spool with database Id not found" in html
    assert "@page{size:89mm 36mm;" in html


def test_label_view_without_color(database_manager, app):
    databaseId = store_spool(database_manager, color="not-a-color")
    plugin = FakePlugin(database_manager, FakeSettings())

    with app.test_request_context():
        html = plugin.generateSpoolQRCodeHTMLView(str(databaseId)).get_data(as_text=True)

    assert "Spoolcolor" not in html and "Spoolfinish" not in html


# --- QR code image ---------------------------------------------------------------------


def test_preview_qr_code_with_colors_from_the_request(database_manager, app):
    plugin = FakePlugin(database_manager, FakeSettings())

    with app.test_request_context(
        query_string={"fillColor": "#000000", "backgroundColor": "#ffff00"}
    ):
        response = plugin.generateSpoolQRCode("qrPreviewId")

    assert response.mimetype == "image/jpeg"
    assert image_bytes(response)[:3] == b"\xff\xd8\xff"


def test_qr_code_with_a_url_prefix_from_the_request(database_manager, app):
    databaseId = store_spool(database_manager)
    plugin = FakePlugin(database_manager, FakeSettings())

    with app.test_request_context(
        query_string={"useURLPrefix": "1", "urlPrefix": "https://octo.example"}
    ):
        response = plugin.generateSpoolQRCode(str(databaseId))

    assert image_bytes(response)[:3] == b"\xff\xd8\xff"


def test_qr_code_with_the_configured_url_prefix(database_manager, app):
    databaseId = store_spool(database_manager)
    plugin = FakePlugin(
        database_manager,
        FakeSettings(**{SettingsKeys.SETTINGS_KEY_QR_CODE_USE_URL_PREFIX: True}),
    )

    with app.test_request_context():
        response = plugin.generateSpoolQRCode(str(databaseId))

    assert response.mimetype == "image/jpeg"


def test_qr_code_for_an_unknown_spool(database_manager, app):
    plugin = FakePlugin(database_manager, FakeSettings())

    with app.test_request_context(), pytest.raises(NotFound):
        plugin.generateSpoolQRCode("4711")


# --- scanned link ----------------------------------------------------------------------


@pytest.mark.parametrize("stored_spools", [0, 1])
def test_test_link_selects_no_spool(database_manager, app, stored_spools):
    for _ in range(stored_spools):
        store_spool(database_manager)
    plugin = FakePlugin(database_manager, FakeSettings())

    with app.test_request_context():
        response = plugin.selectSpoolByQRCode("qrPreviewId")

    assert plugin.selections == []
    assert response.status_code == 302
    assert response.location == (
        "http://localhost/?spmQrStatus=test#tab_plugin_SpoolManagerExtended"
    )


@pytest.mark.parametrize("query, toolIndex", [({}, 0), ({"tool": "2"}, 2)])
def test_scanned_link_selects_its_spool(database_manager, app, query, toolIndex):
    plugin = FakePlugin(database_manager, FakeSettings())

    with app.test_request_context(query_string=query):
        response = plugin.selectSpoolByQRCode("43")

    assert plugin.selections == [(toolIndex, 43, "QR code")]
    assert response.location == (
        "http://localhost/?spmQrStatus=selected#tab_plugin_SpoolManagerExtended-spoolId43"
    )
