"""Cleans the HTML of a rich-text note before it is stored or sent to the browser.

Only the formatting the note editor (Quill) produces is kept: paragraphs, bold, italic,
underline, strike, colours, lists and links to web and mail addresses. Scripts, event
handlers, images, frames and every other tag or attribute are removed.
"""

import re
from functools import lru_cache

ALLOWED_TAGS = ("p", "br", "strong", "em", "u", "s", "a", "ul", "ol", "li", "span")
# Quill marks list items, alignment and indentation with these; its list marker is an
# empty span.
_ATTRIBUTES = {
    "a": ("href", "target", "rel"),
    "span": ("style", "class"),
    "p": ("class",),
    "li": ("class", "data-list"),
    "ol": ("class",),
    "ul": ("class",),
}
_CLASS = re.compile(r"^ql-[a-z0-9-]+$")
_LIST_KINDS = ("bullet", "ordered", "checked", "unchecked")
# Colours as the editor writes them: rgb(), hex or a colour name.
_STYLE_RULE = re.compile(
    r"^\s*(color|background-color)\s*:\s*"
    r"(#[0-9a-fA-F]{3,8}|rgba?\(\s*[0-9.,%\s]+\)|[a-zA-Z]{3,20})\s*$"
)
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_SAFE_SCHEMES = ("http:", "https:", "mailto:")

_sanitizer = None


def normalizeLinkUrl(url):
    """A link without a scheme points to another site, never to the OctoPrint page."""
    url = (url or "").strip()
    if not url or _SCHEME.match(url) or url.startswith("//"):
        return url
    return "https://" + url


def _safeHref(url):
    url = normalizeLinkUrl(url)
    if url.startswith("//"):
        url = "https:" + url
    return url if url.lower().startswith(_SAFE_SCHEMES) else None


def _cleanElement(element):
    # Runs before the attribute allowlist; reduces the allowed attributes to safe values.
    if element.tag == "a":
        href = _safeHref(element.get("href"))
        element.attrib.clear()
        if href is None:
            # A link to anything else becomes plain text.
            element.tag = "span"
        else:
            element.set("href", href)
            element.set("target", "_blank")
            element.set("rel", "noopener noreferrer")
        return element
    classes = " ".join(
        name for name in (element.get("class") or "").split() if _CLASS.match(name)
    )
    style = "; ".join(
        rule.strip()
        for rule in (element.get("style") or "").split(";")
        if _STYLE_RULE.match(rule)
    )
    listKind = element.get("data-list")
    element.attrib.clear()
    if classes:
        element.set("class", classes)
    if style and element.tag == "span":
        element.set("style", style)
    if listKind in _LIST_KINDS and element.tag == "li":
        element.set("data-list", listKind)
    return element


def _isMergeable(first, second):
    # Neighbouring spans and links merge only when they look and point the same.
    return dict(first.attrib) == dict(second.attrib)


def _getSanitizer():
    global _sanitizer
    if _sanitizer is None:
        # A dependency of OctoPrint itself.
        from html_sanitizer import Sanitizer

        _sanitizer = Sanitizer(
            {
                "tags": set(ALLOWED_TAGS),
                "attributes": _ATTRIBUTES,
                "empty": {"br", "span"},
                "separate": {"a", "p", "li", "ul", "ol"},
                "whitespace": {"br"},
                # NFC instead of NFKC, so characters like ² stay as typed.
                "keep_typographic_whitespace": True,
                "sanitize_href": lambda href: href,
                "element_postprocessors": [_cleanElement],
                "is_mergeable": _isMergeable,
            }
        )
    return _sanitizer


def sanitizeNoteHtml(html):
    """The note HTML with only the editor's formatting; None stays None."""
    if html is None:
        return None
    if not isinstance(html, str) or html.strip() == "":
        return ""
    return _sanitize(html)


# Notes are cleaned on every list request too; the same note gives the same result.
@lru_cache(maxsize=2048)
def _sanitize(html):
    # The editor may write spaces as no-break spaces, which keep lines from wrapping.
    html = html.replace("&nbsp;", " ").replace("\xa0", " ")
    try:
        sanitizer = _getSanitizer()
    except ImportError:
        # Without the sanitizer no HTML is trusted; the plain text is shown instead.
        return ""
    return sanitizer.sanitize(html).strip()
