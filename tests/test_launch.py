"""Launch settings: the health check Render watches, and the switch that limits Market today to publishers who
have agreed (SGXRAY_NEWS_SOURCES, w422)."""

from datetime import datetime, timedelta, timezone

import db
import news
import updater
from test_trades import app, db_path, downloads  # noqa: F401  (fixtures)

SGT = timezone(timedelta(hours=8))


def test_the_health_check_says_ok_and_nothing_else(app):
    r = app.test_client().get("/healthz")
    assert r.status_code == 200 and r.get_data(as_text=True) == "ok"


def test_the_health_check_is_never_rate_limited(app):
    c = app.test_client()
    assert all(c.get("/healthz").status_code == 200 for _ in range(130))     # more than a minute's page views


def _two_stories(db_path):
    conn = db.get_connection(db_path)
    now = datetime.now(SGT).strftime("%Y-%m-%dT%H:%M")
    news.save(conn, [{"title": "DBS profit rises", "url": "https://www.channelnewsasia.com/1", "source": "CNA",
                      "published": now},
                     {"title": "OCBC raises its dividend", "url": "https://www.theedgesingapore.com/2",
                      "source": "The Edge Singapore", "published": now}])
    conn.close()


def test_only_allowed_publishers_are_shown(app, db_path, monkeypatch):
    _two_stories(db_path)
    monkeypatch.setenv("SGXRAY_NEWS_SOURCES", "cna")
    page = app.test_client().get("/news").get_data(as_text=True)
    assert "DBS profit rises" in page and "OCBC raises its dividend" not in page


def test_with_no_publisher_allowed_market_today_is_off(app, db_path, monkeypatch):
    _two_stories(db_path)
    monkeypatch.setenv("SGXRAY_NEWS_SOURCES", "none")
    c = app.test_client()
    page = c.get("/news").get_data(as_text=True)
    assert "switched off for now" in page and "DBS profit rises" not in page
    assert 'href="/news"' not in c.get("/").get_data(as_text=True)              # no News link in the top bar
    conn = db.get_connection(db_path)
    assert updater.news_once(conn) == "not due"                                   # nothing is fetched either
    assert news.recent_tickers(conn) == []
    conn.close()


def test_feeds_from_publishers_not_allowed_are_never_fetched(monkeypatch):
    monkeypatch.setenv("SGXRAY_NEWS_SOURCES", "The Straits Times")
    asked = []
    orig = news.save, news.retag, news.fill_summaries
    news.save, news.retag, news.fill_summaries = (lambda c, i: 0), (lambda c: None), (lambda c, f: 0)
    try:
        news.update(None, lambda url: asked.append(url))
    finally:
        news.save, news.retag, news.fill_summaries = orig
    assert asked == ["https://www.straitstimes.com/news/business/rss.xml"]


def test_unset_means_every_publisher_on_your_own_computer(monkeypatch):
    monkeypatch.delenv("SGXRAY_NEWS_SOURCES", raising=False)
    assert news.allowed_sources() == [s for s, _, _ in news.FEEDS]
