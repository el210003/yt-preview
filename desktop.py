#!/usr/bin/env python3
"""Desktop window for YouTube Title Browser.

Starts the local server on a free port in a background thread and shows the
same UI in a native window backed by the system web view (WebView2 on
Windows, WKWebView on macOS, WebKitGTK on Linux) - no Electron, no browser
tab. Links that open a new window (e.g. "Open on YouTube") are handed to the
default browser by pywebview.

Usage:
    python desktop.py [--debug]
"""

from __future__ import annotations

import argparse
import sys
import threading

import app


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="YouTube Title Browser desktop window.")
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable the web view developer tools / debug logging",
    )
    args = parser.parse_args(argv)

    try:
        import webview
    except ImportError:
        print(
            "pywebview is not installed. Run: pip install -r requirements-desktop.txt",
            file=sys.stderr,
        )
        return 1

    server = app.create_server("127.0.0.1", 0)
    port = server.server_address[1]
    threading.Thread(
        target=server.serve_forever, name="http-server", daemon=True
    ).start()

    webview.create_window(
        "YouTube Title Browser",
        f"http://127.0.0.1:{port}",
        width=1280,
        height=860,
        min_size=(720, 520),
        text_select=True,
    )
    try:
        webview.start(debug=args.debug)  # blocks until the window is closed
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
