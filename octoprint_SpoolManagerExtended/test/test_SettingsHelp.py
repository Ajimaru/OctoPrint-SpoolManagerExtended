"""Tests for the "?" help icons in the settings dialog."""

from pathlib import Path

import octoprint_SpoolManagerExtended as plugin_module

PACKAGE_DIR = Path(plugin_module.__file__).parent
TEMPLATE = PACKAGE_DIR / "templates" / "SpoolManager_settings.jinja2"
PREFIX = "spoolmanager_help"


def test_help_assets_are_registered_and_shipped():
    plugin = plugin_module.SpoolmanagerPlugin.__new__(plugin_module.SpoolmanagerPlugin)
    assets = plugin.get_assets()

    assert "js/settings_help.js" in assets["js"]
    assert "css/settings_help.css" in assets["css"]
    script = (PACKAGE_DIR / "static/js/settings_help.js").read_text(encoding="utf-8")
    styles = (PACKAGE_DIR / "static/css/settings_help.css").read_text(encoding="utf-8")
    assert f'const PREFIX = "{PREFIX}";' in script
    assert f"#{PREFIX}_bubble" in styles


def test_settings_use_the_help_icons_only():
    html = TEMPLATE.read_text(encoding="utf-8")

    assert f'<span class="{PREFIX}"' in html
    assert "{{ help(" in html
    assert "(?)" not in html
    assert 'data-toggle="tooltip"' not in html


def test_settings_sections_have_a_thin_line():
    html = TEMPLATE.read_text(encoding="utf-8")
    styles = (PACKAGE_DIR / "static/css/settings_help.css").read_text(encoding="utf-8")
    section = PREFIX.replace("_help", "_section")

    # Only the header above the settings keeps the thick line.
    assert html.count("<hr") == 1
    assert f'<h5 class="{section}"' in html
    assert f".{section}" in styles
