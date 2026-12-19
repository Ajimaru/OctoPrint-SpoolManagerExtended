# The spool note is rendered as HTML in the spool table, so what reaches the browser must
# carry the editor's formatting only - never a script, an event handler or a javascript:
# link, whether it comes from the edit dialog, a direct API call or a note stored before
# cleaning.
#
# Run with:  python3 -m pytest octoprint_SpoolManagerExtended/test/test_NoteSanitizer.py
# (needs flask/peewee and OctoPrint's html-sanitizer - use the repo .venv)

import logging
import unittest

from octoprint_SpoolManagerExtended.api import Transformer
from octoprint_SpoolManagerExtended.api.SpoolManagerAPI import SpoolManagerAPI
from octoprint_SpoolManagerExtended.common.NoteSanitizer import (
    normalizeLinkUrl,
    sanitizeNoteHtml,
)
from octoprint_SpoolManagerExtended.models.SpoolModel import SpoolModel

# Markup as Quill 2 leaves it in the editor: list markers, alignment, colours, links.
QUILL = (
    "<p>Hello <strong>w</strong> <em>i</em> <u>u</u> <s>s</s></p>"
    '<ol><li data-list="bullet"><span class="ql-ui"></span>one</li>'
    '<li class="ql-indent-1" data-list="ordered"><span class="ql-ui"></span>two</li></ol>'
    '<p class="ql-align-center"><span style="color: rgb(230, 0, 0)">red</span></p>'
    '<p><a href="https://example.com" target="_blank" rel="noopener '
    'noreferrer">guide</a></p>'
)


class _Api(SpoolManagerAPI):
    """The JSON mapping only; SpoolManagerAPI.__init__ is deliberately not called."""

    def __init__(self):
        self._logger = logging.getLogger("test")


BASE = {
    "displayName": "White",
    "vendor": "Snapmaker",
    "material": "PLA",
    "color": "#FFFFFF",
    "colorName": "White",
    "diameter": 1.75,
}


class TestSanitizeNoteHtml(unittest.TestCase):
    def test_the_editor_markup_is_kept(self):
        self.assertEqual(QUILL, sanitizeNoteHtml(QUILL))

    def test_scripts_handlers_and_other_tags_go(self):
        dirty = (
            '<p onclick="x()">text<script>alert(1)</script>'
            '<img src="x" onerror="alert(1)"><svg onload="alert(1)"></svg>'
            '<iframe src="x"></iframe><style>p{}</style></p>'
        )
        self.assertEqual("<p>text</p>", sanitizeNoteHtml(dirty))

    def test_unsafe_links_become_text(self):
        for href in ("javascript:alert(1)", "data:text/html,x", "vbscript:x", ""):
            with self.subTest(href=href):
                self.assertEqual(
                    "<p><span>x</span></p>",
                    sanitizeNoteHtml('<p><a href="%s">x</a></p>' % href),
                )

    def test_links_get_a_scheme_and_open_in_a_new_tab(self):
        self.assertEqual(
            '<a href="https://web.de" target="_blank" rel="noopener noreferrer">x</a>',
            sanitizeNoteHtml('<a href="web.de" onclick="x()">x</a>'),
        )

    def test_only_editor_classes_colours_and_list_kinds_stay(self):
        self.assertEqual(
            '<p class="ql-align-right"><span style="color: red">a</span></p>'
            '<ol><li data-list="bullet">b</li></ol>',
            sanitizeNoteHtml(
                '<p class="ql-align-right evil" style="position: fixed">'
                '<span style="color: red; background: url(javascript:x)" '
                'id="i">a</span></p>'
                '<ol><li data-list="bullet" data-x="1">b</li></ol>'
            ),
        )
        self.assertEqual(
            "<ol><li>b</li></ol>",
            sanitizeNoteHtml('<ol><li data-list="evil">b</li></ol>'),
        )

    def test_attribute_breakouts_are_text(self):
        self.assertEqual('"&gt;', sanitizeNoteHtml('"><img src=x onerror=alert(1)>'))

    def test_no_break_spaces_become_spaces(self):
        self.assertEqual("<p>a b</p>", sanitizeNoteHtml("<p>a&nbsp;b</p>"))

    def test_empty_values(self):
        self.assertIsNone(sanitizeNoteHtml(None))
        self.assertEqual("", sanitizeNoteHtml(""))
        self.assertEqual("", sanitizeNoteHtml(5))

    def test_normalize_link_url(self):
        self.assertEqual("https://web.de", normalizeLinkUrl(" web.de "))
        self.assertEqual("mailto:a@b.c", normalizeLinkUrl("mailto:a@b.c"))
        self.assertEqual("", normalizeLinkUrl(None))


class TestNoteHtmlOnTheWay(unittest.TestCase):
    def test_saving_cleans_the_note(self):
        spoolModel = SpoolModel()
        errors = _Api()._updateSpoolModelFromJSONData(
            spoolModel,
            dict(BASE, noteHtml='<p>ok<img src=x onerror="alert(1)"></p>'),
        )
        self.assertEqual([], errors)
        self.assertEqual("<p>ok</p>", spoolModel.noteHtml)

    def test_a_stored_note_is_cleaned_for_the_browser(self):
        spoolModel = SpoolModel(noteHtml="<p>old<script>alert(1)</script></p>")
        self.assertEqual(
            "<p>old</p>", Transformer.transformSpoolModelToDict(spoolModel)["noteHtml"]
        )

    def test_a_spool_without_note_html_keeps_none(self):
        spoolModel = SpoolModel(noteHtml=None)
        self.assertIsNone(Transformer.transformSpoolModelToDict(spoolModel)["noteHtml"])


if __name__ == "__main__":
    unittest.main()
