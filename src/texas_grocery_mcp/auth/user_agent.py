"""A user agent that matches the browser actually running.

H-E-B's bot filter (Imperva) blocks requests whose User-Agent disagrees with the rest of
the browser's fingerprint: a hardcoded "Chrome/120" from a Chromium 161 build gets error 15.
Headless Chromium's own user agent says "HeadlessChrome", which is blocked too. So build a
normal desktop Chrome user agent from the real browser version, use it for every browser
context, and save it so the httpx API client sends the same string the session was
created with.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from texas_grocery_mcp.utils.config import get_settings

_FILENAME = "user_agent.txt"
FALLBACK_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/161.0.0.0 Safari/537.36"
)


def user_agent_for_version(version: str) -> str:
    """Reduced desktop Chrome UA for a browser version like '161.0.8219.4'."""
    major = (version or "").split(".")[0]
    if not major.isdigit():
        return FALLBACK_USER_AGENT
    return (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{major}.0.0.0 Safari/537.36"
    )


def _path() -> Path:
    return Path(get_settings().auth_state_path).expanduser().parent / _FILENAME


def matching_user_agent(browser: Any) -> str:
    """User agent for a Playwright browser, saved for the API client to reuse."""
    ua = user_agent_for_version(getattr(browser, "version", ""))
    try:
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(ua)
    except OSError:
        pass
    return ua


def saved_user_agent() -> str:
    """The user agent of the last browser session, or a recent default."""
    try:
        ua = _path().read_text().strip()
        if ua:
            return ua
    except OSError:
        pass
    return FALLBACK_USER_AGENT
