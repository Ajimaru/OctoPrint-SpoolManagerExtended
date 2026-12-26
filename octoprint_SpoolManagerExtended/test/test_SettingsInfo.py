"""Tests for the "Info" tab in the settings dialog."""

import re
from pathlib import Path

import octoprint_SpoolManagerExtended as plugin_module

PACKAGE_DIR = Path(plugin_module.__file__).parent
TEMPLATE = PACKAGE_DIR / "templates" / "SpoolManager_settings.jinja2"
PANE = "spmx-tab-spool-Info"
WIKI = "https://github.com/Ajimaru/OctoPrint-SpoolManagerExtended/wiki"


def read_pane():
    html = TEMPLATE.read_text(encoding="utf-8")
    return html[html.index(f'id="{PANE}"') :]


def test_info_is_the_last_settings_tab():
    html = TEMPLATE.read_text(encoding="utf-8")
    # Only the tab bar: commented-out markup further down links to tabs as well.
    start = html.index('<ul class="nav nav-tabs"')
    tab_bar = re.sub(r"{#.*?#}", "", html[start : html.index("</ul>", start)])
    tabs = re.findall(r'<a href="#([^"]+)"\s+data-toggle="tab">(.*?)</a>', tab_bar)

    assert tabs[-1] == (PANE, '{{ _("Info") }}')
    for pane, _label in tabs:
        assert html.count(f'id="{pane}"') == 1


def test_info_links_to_the_wiki():
    pane = read_pane()

    assert f'href="{WIKI}/Configuration"' in pane
    assert f'href="{WIKI}/User-Guide"' in pane


def test_info_names_the_original_maintainers():
    pane = read_pane()

    for name in ("WildRikku", "OllisGit", "dojohnso", "mdziekon"):
        assert name in pane
