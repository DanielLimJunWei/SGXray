"""Light or dark (3 Dec 2026): dark is the default; the switch in the top bar picks light, remembered in this browser.
In light mode the charts print light (4 Dec 2026); the login lightboxes and the home page stay dark."""

import re
from pathlib import Path

from test_trades import app, db_path, downloads  # noqa: F401  (fixtures)

CSS = Path(__file__).resolve().parent.parent / "static" / "css"


def test_dark_is_the_default_and_the_switch_is_on_every_page_but_home(app):
    c = app.test_client()
    page = c.get("/learn").get_data(as_text=True)
    assert "data-theme-switch" in page and 'data-theme="light"' not in page          # nothing light by default
    home = c.get("/").get_data(as_text=True)
    assert "data-theme-switch" not in home and "<html lang=\"en\" data-theme-fixed>" in home


def test_a_saved_light_choice_is_applied_before_anything_draws(app):
    page = app.test_client().get("/learn").get_data(as_text=True)
    head = page.split("<link", 1)[0]                                    # before the first stylesheet
    script = re.search(r'<script nonce="([^"]+)">(.*?)</script>', head, re.S)
    assert script and "sgxray-theme" in script.group(2) and script.group(1)     # allowed by the page's nonce
    assert "data-theme-fixed" in script.group(2)                       # the home page is never switched


def test_the_light_palette_covers_every_colour_name_the_dark_one_changes():
    tokens = (CSS / "tokens.css").read_text(encoding="utf-8")
    light = re.search(r':root\[data-theme="light"\] \{(.*?)\n\}', tokens, re.S).group(1)
    for name in ("--color-night", "--color-text", "--color-surface", "--panel-bg", "--field-bg", "--bar-bg",
                 "--menu-bg", "--color-up", "--color-down", "--color-glow-soft", "--color-lamp"):
        assert name + ":" in light, name
    for name in ("--ch-line", "--ch-money", "--ch-plain", "--ch-halo", "--ch-divs"):     # charts print light
        assert name + ":" in light, name
    films = re.search(r':root\[data-theme="light"\] :is\(([^)]*)\)', tokens).group(1)
    assert ".lightbox" in films and ".chart-card" not in films        # only the login lightbox stays dark


def test_the_stylesheet_no_longer_hard_codes_the_colours_light_mode_changes():
    css = (CSS / "site.css").read_text(encoding="utf-8")
    for old in ("background: rgba(18, 28, 51, 0.92)", "background: rgba(5, 8, 16, 0.72)",
                "box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45)", ".btn-primary { color: var(--color-night)"):
        assert old not in css, old


def test_the_privacy_notice_says_the_choice_stays_in_the_browser(app):
    assert "light or dark mode" in app.test_client().get("/privacy").get_data(as_text=True)
