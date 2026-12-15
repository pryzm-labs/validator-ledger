"""The dashboard's light or dark mode, saved once for the dashboard rather than per validator."""
from contextvars import ContextVar
import json

from .dashboard_profile import InputError, save_json
from .evidence import child

THEMES = ("system", "light", "dark")
FILE = "appearance.json"
# The saved mode while a page is drawn, so the Settings control can show it without knowing the dashboard folder.
chosen_theme = ContextVar("chosen_theme", default="system")


def read_theme(home):
    """The saved mode; System when nothing usable is saved, so a damaged file never stops a page."""
    try:
        theme = json.loads(child(home, FILE).read_text(encoding="utf-8")).get("theme")
    except (OSError, ValueError, AttributeError, RecursionError, MemoryError):
        return "system"
    return theme if theme in THEMES else "system"


def save_theme(home, theme):
    if theme not in THEMES:
        raise InputError("Choose System, Light or Dark.")
    save_json(child(home, FILE), {"version": 1, "theme": theme})


def theme_attribute(theme):
    """The <html> attribute for a page. System adds none, so the browser follows the Mac's setting."""
    return f' data-theme="{theme}"' if theme in ("light", "dark") else ""
