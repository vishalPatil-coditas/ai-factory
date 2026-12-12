"""Open the running app in a real browser, click through it like a person, and screenshot each page.

`python -m factory.browser_check <url> <out dir> [--max-pages N]`: prints one JSON line,
`{"ok": bool, "pages": [{"path", "url", "status", "console_errors", "page_errors", "blank", "screenshot"}],
"error": str}`. A separate process, so a missing Playwright or a browser crash never touches the run.

It opens `<url>`, then clicks the app's own links (same origin, visible, not `#` or `mailto:`), one page each, up to
`--max-pages` pages in all. A page fails when it answers HTTP 400 or more, throws an uncaught error, or renders
nothing (an empty body, as a React app does when it crashes). Console errors are listed but do not fail it.
"""

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urljoin, urlsplit

WAIT_MS = 15_000
SETTLE_MS = 800
MAX_ERRORS = 5


def _path(url: str) -> str:
    parts = urlsplit(url)
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def _same_origin(base: str, href: str) -> str | None:
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
        return None
    full = urljoin(base, href)
    a, b = urlsplit(base), urlsplit(full)
    if (a.scheme, a.netloc) != (b.scheme, b.netloc):
        return None
    return full.split("#")[0]


def _visit(page, out: Path, index: int, action) -> dict:
    console: list[str] = []
    errors: list[str] = []
    page.on("console", lambda m: console.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    status = None
    try:
        response = action()
        status = response.status if response is not None else 200  # a client-side route change has no response
        page.wait_for_load_state("networkidle", timeout=WAIT_MS)
    except Exception as exc:  # a timeout on networkidle (long polling) still leaves a page to look at
        errors.append(f"{type(exc).__name__}: {str(exc).splitlines()[0][:200]}")
    page.wait_for_timeout(SETTLE_MS)
    try:
        blank = not page.evaluate("() => (document.body && document.body.innerText || '').trim().length > 0")
    except Exception:
        blank = True
    shot = f"page-{index}.png"
    try:
        page.screenshot(path=str(out / shot), full_page=True)
    except Exception:
        shot = ""
    return {"path": _path(page.url), "url": page.url, "status": status, "console_errors": console[:MAX_ERRORS],
            "page_errors": errors[:MAX_ERRORS], "blank": blank, "screenshot": shot}


def _failed(result: dict) -> bool:
    status = result.get("status")
    return bool(result["page_errors"]) or result["blank"] or (isinstance(status, int) and status >= 400)


def check(url: str, out: Path, max_pages: int) -> dict:
    from playwright.sync_api import sync_playwright

    out.mkdir(parents=True, exist_ok=True)
    pages: list[dict] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            page = context.new_page()
            pages.append(_visit(page, out, 1, lambda: page.goto(url, timeout=WAIT_MS)))
            seen = {pages[0]["url"].split("#")[0]}
            hrefs = []
            for link in page.locator("a[href]").all():
                try:
                    if link.is_visible():
                        hrefs.append(link.get_attribute("href") or "")
                except Exception:
                    continue
            for href in hrefs:
                if len(pages) >= max_pages:
                    break
                target = _same_origin(url, href)
                if target is None or target in seen:
                    continue
                seen.add(target)
                page = context.new_page()
                page.goto(url, timeout=WAIT_MS)  # start from the home page and click, as a person would
                link = page.locator(f'a[href="{href}"]').first

                def click(link=link, page=page, target=target):
                    try:
                        link.click(timeout=WAIT_MS)
                        return None
                    except Exception:
                        return page.goto(target, timeout=WAIT_MS)  # covered or off screen: open it directly
                pages.append(_visit(page, out, len(pages) + 1, click))
        finally:
            browser.close()
    return {"ok": not any(_failed(r) for r in pages), "pages": pages, "error": ""}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="factory.browser_check")
    parser.add_argument("url")
    parser.add_argument("out", type=Path)
    parser.add_argument("--max-pages", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        result = check(args.url, args.out, max(1, args.max_pages))
    except ImportError:
        result = {"ok": None, "pages": [], "error": "Playwright is not installed: uv sync, then "
                                                    "uv run playwright install chromium"}
    except Exception as exc:  # no browser downloaded, a crash: not the app's fault
        result = {"ok": None, "pages": [], "error": f"{type(exc).__name__}: {str(exc).splitlines()[0][:300]}"}
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
