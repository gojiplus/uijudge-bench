"""Playwright page lifecycle: launch chromium, serve a local file, yield a Page.

Vendored and trimmed from ``layoutlens/browser.py`` (MIT). Self-contained: the
``ViewportConfig`` dataclass and logger are inlined so this module has no
UIJudgeBench-internal imports beyond the standard library and Playwright.
"""

from __future__ import annotations

import asyncio
import http.server
import logging
import socket
import socketserver
import threading
from contextlib import ExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from playwright.async_api import Page, async_playwright

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

logger = logging.getLogger("uijudge.vendor.browser")


@dataclass(slots=True)
class ViewportConfig:
    """Emulated viewport parameters passed to a Playwright browser context."""

    name: str
    width: int
    height: int
    device_scale_factor: float = 1.0
    is_mobile: bool = False
    has_touch: bool = False
    user_agent: str | None = None


# Canonical viewport definitions (single source of truth for capture + audit).
VIEWPORTS: dict[str, ViewportConfig] = {
    "desktop": ViewportConfig("desktop", 1920, 1080, 1.0, False, False),
    "laptop": ViewportConfig("laptop", 1366, 768, 1.0, False, False),
    "tablet": ViewportConfig("tablet", 768, 1024, 2.0, True, True),
    "mobile": ViewportConfig("mobile", 375, 667, 2.0, True, True),
    "mobile_landscape": ViewportConfig("mobile_landscape", 667, 375, 2.0, True, True),
    "mobile_portrait": ViewportConfig("mobile_portrait", 375, 667, 2.0, True, True),
}

DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; UIJudgeBench/0.0)"


def resolve_viewport(viewport: str) -> ViewportConfig:
    """Resolve a viewport name to its :class:`ViewportConfig`.

    Args:
        viewport: A viewport name (e.g. ``"desktop"``, ``"mobile_portrait"``).

    Returns:
        The matching :class:`ViewportConfig`.

    Raises:
        ValueError: If the viewport name is not recognized.
    """
    name = str(viewport)
    if name not in VIEWPORTS:
        raise ValueError(f"Unknown viewport: {name}. Available: {list(VIEWPORTS.keys())}")
    return VIEWPORTS[name]


def _is_url(source: str) -> bool:
    """Return True if ``source`` is an addressable URL (http/https/file)."""
    return urlparse(source).scheme in ("http", "https", "file")


def _find_free_port() -> int:
    """Find and return an available TCP port on localhost."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        s.listen(1)
        return s.getsockname()[1]


def _make_server(html_file_path: Path) -> socketserver.TCPServer:
    """Create (but do not start) an HTTP server that serves ``html_file_path``.

    ``/`` routes to the target HTML file; any other path (CSS, JS, images) is
    served statically from the file's parent directory.
    """
    port = _find_free_port()

    class LocalFileHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(html_file_path.parent), **kwargs)

        def do_GET(self):
            if urlparse(self.path).path in ("/", ""):
                self.send_response(200)
                self.send_header("Content-type", "text/html")
                self.end_headers()
                with open(html_file_path, "rb") as f:
                    self.wfile.write(f.read())
            else:
                super().do_GET()

        def log_message(self, format, *args):  # noqa: A002 - stdlib signature
            return

    return socketserver.TCPServer(("", port), LocalFileHandler)


@contextmanager
def serve_file(html_file_path: Path) -> Iterator[str]:
    """Serve a local HTML file over HTTP from a background thread.

    ``/`` returns the file, with or without a query string; other paths are
    served from the file's directory, so relative assets load.

    Args:
        html_file_path: The page to serve.

    Yields:
        The base URL, ``http://localhost:<port>/``.
    """
    httpd = _make_server(html_file_path)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://localhost:{httpd.server_address[1]}/"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=1)


@asynccontextmanager
async def open_page(
    source: str | Path,
    viewport: str = "desktop",
    timeout: int = 30000,
) -> AsyncIterator[Page]:
    """Open a loaded Playwright page for a URL or local HTML file.

    Serves the file over a temporary local HTTP server when ``source`` is a local
    path, launches a headless chromium browser with the requested viewport, navigates
    to the page, and yields the loaded :class:`~playwright.async_api.Page`. All browser
    and server resources are torn down when the context exits.

    Args:
        source: A URL (``http``/``https``/``file``) or a path to a local HTML file.
        viewport: Viewport name. An unknown name raises ``ValueError`` during resolution.
        timeout: Default navigation/action timeout in milliseconds.

    Yields:
        The loaded page, ready for screenshots or script injection.

    Raises:
        FileNotFoundError: If ``source`` is a local path that does not exist.
    """
    viewport_config = resolve_viewport(viewport)

    source_str = str(source)
    with ExitStack() as stack:
        if _is_url(source_str):
            target_url = source_str
        else:
            html_file_path = Path(source).resolve()
            if not html_file_path.exists():
                raise FileNotFoundError(f"HTML file not found: {html_file_path}")
            target_url = stack.enter_context(serve_file(html_file_path))
            await asyncio.sleep(0.3)
            logger.debug("Serving %s at %s", html_file_path, target_url)

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(
                viewport={"width": viewport_config.width, "height": viewport_config.height},
                device_scale_factor=viewport_config.device_scale_factor,
                is_mobile=viewport_config.is_mobile,
                has_touch=viewport_config.has_touch,
                user_agent=viewport_config.user_agent or DEFAULT_USER_AGENT,
            )
            page = await context.new_page()
            page.set_default_timeout(timeout)
            await page.goto(target_url, wait_until="networkidle")
            try:
                yield page
            finally:
                await context.close()
                await browser.close()
