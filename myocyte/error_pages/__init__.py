"""Self-contained browser errors. No Django settings, context processors or database."""

from functools import cache
from html import escape
from pathlib import Path
from string import Template

ROOT = Path(__file__).parent
# Only fixed public copy belongs here. Never interpolate request or exception data.
PAGES = {
    "400": (
        "We couldn’t process that request",
        "Check the link or return to the form and review your entries. If you were "
        "editing a ToxTemp, copy any unsaved changes before refreshing.",
        "notes",
    ),
    "401": (
        "Please sign in",
        "Sign in to ToxTempAssistant to continue. If you received a shared link, use"
        " the account it was sent to.",
        "lock",
    ),
    "403": (
        "You don’t have access",
        "Check that you’re using the right account. If you expected access, ask the "
        "person who shared the link or your workspace administrator.",
        "lock",
    ),
    "csrf": (
        "We couldn’t verify your request",
        "Your session may have changed. Go back and copy any unsaved work before "
        "refreshing the form. Sign in again if needed.",
        "notes",
    ),
    "404": (
        "Page not found",
        "The link may be incomplete, or the page may have moved. Check the address "
        "or look for the ToxTemp in your overview.",
        "scope",
    ),
    "500": (
        "Something went wrong on our side",
        "Please try again in a few minutes. If you were saving changes, check your "
        "ToxTemp before submitting them again.",
        "flask",
    ),
    "502": (
        "We couldn’t reach the app",
        "The connection to ToxTempAssistant was interrupted. Keep your editing tab "
        "open and check your work before trying again.",
        "flask",
    ),
    "503": (
        "We’ll be right back",
        "ToxTempAssistant is temporarily unavailable. Keep any editing tabs open and"
        " try again in a few minutes.",
        "clock",
    ),
    "504": (
        "That took longer than expected",
        "The server didn’t respond in time. Your request may still finish. Check "
        "your ToxTemp before repeating the action.",
        "clock",
    ),
}


@cache
def page(key: str) -> str:
    """Return the same complete document for a Django response or static export."""
    title, message, icon = PAGES[key]
    code = "403" if key == "csrf" else key
    signin = key in {"401", "403", "csrf"}
    outage = code.startswith("5")
    return Template((ROOT / "page.html").read_text(encoding="utf-8")).substitute(
        help_url="https://status.bigcat-bioinformatics.org/target/toxtempassistant.html"
        if outage
        else "/about/",
        help_label="Check service status" if outage else "About the project",
        css=(ROOT / "bootstrap.min.css").read_text(encoding="utf-8"),
        title=escape(title),
        message=escape(message),
        code=code,
        illustration=(ROOT / f"{icon}.svg").read_text(encoding="utf-8"),
        destination="/login/" if signin else "/",
        action="Sign in"
        if signin
        else "My ToxTemps"
        if key == "404"
        else "Go to homepage",
    )
