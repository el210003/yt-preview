"""Tests for issue #7: the Summarize control must be visible in the modal.

Issue #7 ("the function to summarize the video is not shown on the UI") was
**not** a missing feature: the button was on the page all the time and it
worked. It was a **placement** bug: the button was the *last* element of the
preview modal - behind the thumbnail, the description, the link and the
action row. With a long description the modal grew past its own visible
box, the button's bottom ended up below the height of the window and
``document.elementFromPoint()`` at its centre returned ``null``: there was
nothing to click. The user had to scroll *inside* the modal to find the
control, and nothing said that there was more below.

The fix puts the control in the always visible part of the modal (the action
row at the top) and gives the modal an explicit ``max-height`` plus an
``overflow`` that makes it scroll inside itself, so it can never outgrow the
viewport. Since issue #7 the preview is a full-screen detail view with a
sticky header: the description and summary are no longer capped into small
inner scroll boxes; the dialog itself scrolls and both are shown in full.

These tests are **source level checks**: they assert where the control sits
in the markup and what the stylesheet says about the modal. They do NOT
prove that the button is visible on a screen - that is verified by the
browser observations in the description of the PR.
"""

import os
import re
import threading
import unittest
import urllib.request
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer

STATIC_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static"
)

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}


# --------------------------------------------------------------- tiny DOM

class _Node:
    """One element of the parsed document."""

    def __init__(self, tag, attrs, seq):
        self.tag = tag
        self.attrs = attrs
        self.seq = seq  # the position of the start tag in the document
        self.children = []
        self.parent = None

    @property
    def id(self):
        return self.attrs.get("id")

    @property
    def classes(self):
        return (self.attrs.get("class") or "").split()


class _DomParser(HTMLParser):
    """Parses the markup into a small tree.

    It only knows what these tests need: which element has which id, where
    it sits in the document and who its parent is.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("#document", {}, 0)
        self._current = self.root
        self._seq = 0

    def _open(self, tag, attrs):
        self._seq += 1
        node = _Node(tag, dict(attrs), self._seq)
        node.parent = self._current
        self._current.children.append(node)
        return node

    def handle_starttag(self, tag, attrs):
        node = self._open(tag, attrs)
        if tag not in VOID_TAGS:
            self._current = node

    def handle_startendtag(self, tag, attrs):
        self._open(tag, attrs)

    def handle_endtag(self, tag):
        node = self._current
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self._current = node.parent


def parse_html(text):
    parser = _DomParser()
    parser.feed(text)
    parser.close()
    return parser.root


def find_by_id(root, node_id):
    """The element with this id, or None."""
    if root.id == node_id:
        return root
    for child in root.children:
        found = find_by_id(child, node_id)
        if found is not None:
            return found
    return None


def ancestors(node):
    """The ancestors of a node, closest first."""
    out = []
    parent = node.parent
    while parent is not None:
        out.append(parent)
        parent = parent.parent
    return out


def is_hidden(node):
    """True when the node itself or one of its ancestors hides it."""
    if "hidden" in node.classes or "hidden" in node.attrs:
        return True
    return any(
        "hidden" in anc.classes or "hidden" in anc.attrs
        for anc in ancestors(node)
    )


# --------------------------------------------------------------- tiny CSS

def css_rules(text):
    """The declarations of every rule, keyed by its selector.

    A later rule for the same selector wins - the same rule the browser
    applies.
    """
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    rules = {}
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", text):
        decls = {}
        for decl in match.group(2).split(";"):
            if ":" not in decl:
                continue
            name, value = decl.split(":", 1)
            decls[name.strip().lower()] = value.strip()
        for selector in match.group(1).split(","):
            rules.setdefault(selector.strip(), {}).update(decls)
    return rules


SCROLLABLE = {"auto", "scroll"}


# --------------------------------------------------------------- the tests

class TestSummaryControlPlacement(unittest.TestCase):
    """The control must sit in the always visible part of the modal."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(STATIC_DIR, "index.html"), encoding="utf-8") as fh:
            cls.html = fh.read()
        cls.dom = parse_html(cls.html)

    def test_the_summary_button_is_in_the_action_row(self):
        # The control belongs to the row with "Open on YouTube" and
        # "Copy link": that row is at the top of the modal, so the button
        # is there the moment the modal opens.
        button = find_by_id(self.dom, "pv-summary-btn")
        self.assertIsNotNone(button, "the summary button must be in the markup")
        parent = button.parent
        self.assertIsNotNone(parent)
        self.assertIn(
            "pv-actions", parent.classes,
            "the summary button must be a child of the action row",
        )

    def test_the_summary_button_comes_before_the_description(self):
        # The description is the tall part of the modal: the control has
        # to come before it, otherwise a long description pushes it out
        # of the visible box (the cause of issue #7).
        button = find_by_id(self.dom, "pv-summary-btn")
        snippet = find_by_id(self.dom, "pv-snippet")
        self.assertIsNotNone(button)
        self.assertIsNotNone(snippet)
        self.assertLess(
            button.seq, snippet.seq,
            "the summary button must come before the description snippet",
        )

    def test_the_summary_button_comes_before_the_summary_result(self):
        # The result is the tall part of the summary: the control has to
        # come before it, otherwise a long summary pushes it away.
        button = find_by_id(self.dom, "pv-summary-btn")
        box = find_by_id(self.dom, "pv-summary-box")
        self.assertIsNotNone(button)
        self.assertIsNotNone(box)
        self.assertLess(
            button.seq, box.seq,
            "the summary button must come before the summary result",
        )

    def test_the_summary_button_is_never_hidden(self):
        # The control must not depend on a condition: no key configured,
        # no transcript, whatever - it is always there and always
        # clickable, and it tells the user what is wrong.
        button = find_by_id(self.dom, "pv-summary-btn")
        self.assertIsNotNone(button)
        self.assertFalse(
            is_hidden(button),
            "the summary button must not be hidden by itself or by a parent",
        )

    def test_the_summary_result_is_hidden_until_there_is_one(self):
        # The result box may start empty - the button must not.
        box = find_by_id(self.dom, "pv-summary-box")
        self.assertIsNotNone(box)
        self.assertTrue(is_hidden(box), "the result box starts hidden")


class TestModalFitsTheViewport(unittest.TestCase):
    """The modal must never grow past the viewport."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(STATIC_DIR, "style.css"), encoding="utf-8") as fh:
            cls.rules = css_rules(fh.read())

    def test_the_dialog_has_an_explicit_max_height(self):
        # The browser default for a dialog is "calc(100% - 6px - 2em)":
        # without an explicit max-height the modal can grow until the
        # content ends, and its controls leave the visible box.
        rule = self.rules.get("dialog")
        self.assertIsNotNone(rule, "there must be a rule for the dialog")
        max_height = rule.get("max-height")
        self.assertTrue(
            max_height, "the dialog needs an explicit max-height"
        )
        self.assertNotEqual(max_height, "none")
        self.assertTrue(
            "vh" in max_height or "%" in max_height,
            f"the max-height of the dialog must be bound to the viewport: {max_height}",
        )

    def test_the_dialog_scrolls_inside_itself(self):
        # The modal scrolls inside itself - the page behind it does not
        # scroll, so a control that is out of the modal is simply gone.
        rule = self.rules.get("dialog")
        self.assertIsNotNone(rule)
        overflow = rule.get("overflow") or rule.get("overflow-y") or ""
        self.assertIn(
            overflow, SCROLLABLE,
            f"the dialog must scroll inside itself, overflow is {overflow!r}",
        )

    def test_the_description_is_shown_in_full(self):
        # The detail view is a full-size reader: the description must not
        # be clipped into a small inner scroll box. The dialog scrolls as
        # a whole; the header with the Summarize button stays sticky.
        rule = self.rules.get("#pv-snippet")
        self.assertIsNotNone(rule, "there must be a rule for the snippet")
        max_height = rule.get("max-height")
        self.assertIn(max_height, (None, "none"),
                      f"the snippet must not be height-capped: {max_height!r}")
        overflow = rule.get("overflow-y") or rule.get("overflow") or ""
        self.assertNotIn(
            overflow, SCROLLABLE,
            f"the snippet must not scroll on its own, overflow is {overflow!r}",
        )

    def test_the_summary_is_shown_in_full(self):
        # Same for the summary: it renders in full height in its column and
        # the dialog scrolls, so a long summary is readable without a tiny
        # inner scroll area.
        rule = self.rules.get(".summary-box")
        self.assertIsNotNone(rule, "there must be a rule for the summary box")
        max_height = rule.get("max-height")
        self.assertIn(max_height, (None, "none"),
                      f"the summary must not be height-capped: {max_height!r}")
        overflow = rule.get("overflow-y") or rule.get("overflow") or ""
        self.assertNotIn(
            overflow, SCROLLABLE,
            f"the summary must not scroll on its own, overflow is {overflow!r}",
        )


class TestServedPage(unittest.TestCase):
    """Smoke check on the page the server really serves."""

    def test_the_served_page_contains_the_summary_control(self):
        # Source level check: the button is in the page the server sends.
        # This does NOT prove that it is visible on the screen - a button
        # can be in the markup and still be pushed out of the visible box
        # of the modal (that was issue #7).
        import app

        server = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler())
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]

        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/", timeout=10
        ) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")

        self.assertIn('id="pv-summary-btn"', html)
        self.assertIn("Summarize this video", html)


if __name__ == "__main__":
    unittest.main()
