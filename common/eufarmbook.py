"""Opening EU-FarmBook pages (steps 2 and 5).

Two things make a page look empty although the site has data:
  * the Anubis bot check, which lets the browser through after a moment;
  * "This page is temporarily unavailable" with HTTP 500, which the site answers now and then (on
    2026-12-24 about every sixth request); the same page loads normally a few seconds later.
Until 2026-12-24 step 2 took such a page for the end of the list and stored 40 of 429 projects.
"""
import re
import time

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0.0.0 Safari/537.36")      # Anubis refuses the default HeadlessChrome one
RETRY_PAUSES = (3, 10, 30)          # seconds before the 2nd, 3rd and 4th attempt
_BOT_CHECK = ("Protected by EU-FarmBook BotStopper", "Anubis")
_UNAVAILABLE = "This page is temporarily unavailable"
_H1 = re.compile(r"<h1[^>]*>(?:\s|<[^>]+>)*[^<\s]")


class PageUnavailable(RuntimeError):
    """The page did not load properly after all attempts."""


PAGES_PER_BROWSER = 15      # Chromium keeps 25 to 40 MB of every page it has shown: about 1 GB at most


class BrowserPage:
    """A Playwright page whose browser is restarted every PAGES_PER_BROWSER pages, cookies kept.

    On 2026-12-24 one browser for all of step 2 grew to the server's 2 GB limit after about 250 pages,
    and Linux killed the run. Use it like a page; it closes the browser at the end of a `with` block."""

    def __init__(self, playwright, headless=True, pages=PAGES_PER_BROWSER):
        self._playwright, self._headless, self._pages = playwright, headless, pages
        self._browser = self._page = self._cookies = None
        self._opened = 0

    def goto(self, url, **kwargs):
        if self._page is None or self._opened >= self._pages or not self._browser.is_connected():
            self.close()
            self._browser = self._playwright.chromium.launch(headless=self._headless)
            context = self._browser.new_context(user_agent=USER_AGENT, storage_state=self._cookies)
            self._page, self._opened = context.new_page(), 0
            self._page.on("crash", lambda _: setattr(self, "_opened", self._pages))
        self._opened += 1
        return self._page.goto(url, **kwargs)

    def close(self):
        if self._browser is None:
            return
        try:
            self._cookies = self._page.context.storage_state()      # the bot check is passed only once
            self._browser.close()
        except Exception:
            pass                    # it crashed: the next page gets a new one
        self._browser = self._page = None

    def __getattr__(self, name):    # content(), click(), url, ... of the current page
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._page, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def safe_content(page):
    """page.content(), which raises while the page is still navigating."""
    for _ in range(5):
        try:
            return page.content()
        except Exception:
            time.sleep(0.5)
    return page.content()


def has_heading(html):
    """The page has a filled <h1>: every project, contribution and listing page does."""
    return bool(_H1.search(html))


def open_page(page, url, ready=has_heading, timeout_s=30, pauses=RETRY_PAUSES):
    """Open `url` and return its HTML once ready(html) is true.

    An HTTP error, the "temporarily unavailable" page, a browser timeout or a page that never gets
    ready is tried again after a pause. Raises PageUnavailable when all attempts fail."""
    why = ""
    for attempt in range(len(pauses) + 1):
        if attempt:
            time.sleep(pauses[attempt - 1])
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
            status = response.status if response else 200
            deadline = time.time() + timeout_s
            while True:
                html = safe_content(page)
                bot_check = any(s in html for s in _BOT_CHECK)
                if bot_check:
                    status = 200        # it was the check's own; the real page replaces it by itself
                if _UNAVAILABLE in html or (status >= 400 and not bot_check):
                    why = f"HTTP {status}" + (", page temporarily unavailable" if _UNAVAILABLE in html else "")
                    break
                if not bot_check and ready(html):
                    return html
                if time.time() >= deadline:
                    why = "stopped by the bot check" if bot_check else "expected content did not appear"
                    break
                time.sleep(0.5)
        except Exception as e:
            why = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
    raise PageUnavailable(f"{url}: {why} ({len(pauses) + 1} attempts)")


def last_page(html):
    """Highest page number in the pager links (1 when there is no pager)."""
    return max([int(n) for n in re.findall(r'href="[^"]*[?&](?:amp;)?page=(\d+)', html)], default=1)
