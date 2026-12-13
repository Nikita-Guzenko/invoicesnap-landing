#!/usr/bin/env python3
"""NIK-863: verify generated support contact metadata against real HTTP page text.

Run python3 build.py, then python3 tests/test_support_schema.py.
"""
import http.server
import json
import re
import threading
import urllib.request
from functools import partial
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHAT = "https://app.invoicesnap.work/support/chat"


class SupportPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.text = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        if tag == "a":
            self.links.append(dict(attrs).get("href"))

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden -= 1

    def handle_data(self, text):
        if not self.hidden:
            self.text.append(text)


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def main():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=ROOT / "dist"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        response = urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/support/")
        assert response.status == 200
        source = response.read().decode()
        page = SupportPage()
        page.feed(source)
        visible = " ".join(page.text)
        assert CHAT in page.links, "Browser chat is not a visible link"
        assert "Open browser support chat" in visible
        assert "automated assistant" in visible
        assert "731labs" in visible
        assert "support@invoicesnap.work" in visible
        assert {link for link in page.links if link and link.startswith("mailto:")} == {"mailto:support@invoicesnap.work"}
        nodes = []
        for raw in re.findall(r'<script type="application/ld\+json">(.*?)</script>', source, re.S):
            record = json.loads(raw)
            nodes.extend(record.get("@graph", [record]))
        organization = next(n for n in nodes if n.get("@type") == "Organization")
        contact = next(n for n in nodes if n.get("@type") == "ContactPoint")
        webpage = next(n for n in nodes if n.get("@type") == "WebPage")
        assert organization["@id"] == "https://invoicesnap.work/#organization"
        assert organization["name"] == "731labs"
        assert organization["alternateName"] == "InvoiceSnap"
        assert organization["contactPoint"] == {"@id": contact["@id"]}
        assert webpage["publisher"] == {"@id": organization["@id"]}
        assert contact["url"] == CHAT
        assert contact["contactType"] == "customer support"
        assert contact["email"] == "support@invoicesnap.work" and "telephone" not in contact
        print("PASS support HTTP200, visible browser chat + support@invoicesnap.work, Organization/ContactPoint parity")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
