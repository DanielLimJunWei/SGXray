"""The price provider setting (src/pricesource.py) and the provider check (src/check_prices.py). Every answer here is
made up in the shape each provider's documentation gives; nothing reaches the internet."""

import urllib.error
from datetime import date, datetime

import pytest

import check_prices
import db
import lookup
import market
import pricesource
from test_trades import db_path  # noqa: F401  (fixture)

KEY = "test-key-never-shown"


@pytest.fixture
def provider(monkeypatch):
    def use(name):
        monkeypatch.setenv("SGXRAY_PRICE_SOURCE", name)
        monkeypatch.setenv("SGXRAY_PRICE_API_KEY", KEY)
    return use


# ---------- Choosing a provider ----------

def test_yahoo_is_the_default_and_an_unknown_name_is_refused(monkeypatch):
    monkeypatch.delenv("SGXRAY_PRICE_SOURCE", raising=False)
    assert pricesource.chosen() == "yahoo" and pricesource.adjusted()
    monkeypatch.setenv("SGXRAY_PRICE_SOURCE", "yahooo")
    with pytest.raises(ValueError):
        pricesource.chosen()


def test_the_live_site_wont_start_on_yahoo_or_without_a_key(monkeypatch):
    monkeypatch.delenv("SGXRAY_PRICE_SOURCE", raising=False)
    monkeypatch.delenv("SGXRAY_ALLOW_YAHOO", raising=False)
    assert "can't use Yahoo" in pricesource.startup_problem(live=True)
    assert pricesource.startup_problem(live=False) is None                  # your own computer: fine
    monkeypatch.setenv("SGXRAY_ALLOW_YAHOO", "1")
    assert pricesource.startup_problem(live=True) is None                   # a private test run, said out loud
    monkeypatch.setenv("SGXRAY_PRICE_SOURCE", "twelvedata")
    monkeypatch.delenv("SGXRAY_PRICE_API_KEY", raising=False)
    assert "SGXRAY_PRICE_API_KEY" in pricesource.startup_problem(live=True)


def test_the_app_refuses_to_start_with_a_bad_setting(monkeypatch, db_path):
    from app import create_app
    monkeypatch.setenv("SGXRAY_SECRET_KEY", "test-only-secret")
    monkeypatch.setenv("SGXRAY_PRICE_SOURCE", "nonsense")
    with pytest.raises(RuntimeError):
        create_app(db_path)


# ---------- Twelve Data ----------

def test_twelve_data_closes_are_unadjusted_sgx_prices(provider):
    provider("twelvedata")
    asked = []

    def fetch(path, params):
        asked.append((path, params))
        return {"meta": {"symbol": "D05", "mic_code": "XSES"}, "status": "ok",
                "values": [{"datetime": "2025-03-04", "close": "35.30"}, {"datetime": "2025-03-03", "close": "35.20"},
                           {"datetime": "2025-03-05", "close": "NaN"}]}
    rows = pricesource.twelve_closes("D05.SI", date(2025, 3, 1), date(2025, 3, 5), fetch)
    assert rows == [("2025-03-03", 35.2), ("2025-03-04", 35.3)]             # oldest first; a bad number skipped
    path, params = asked[0]
    assert path == "/time_series" and params["symbol"] == "D05" and params["mic_code"] == "XSES"
    assert params["adjust"] == "none" and params["apikey"] == KEY


def test_twelve_data_dividends_and_a_bonus_issue(provider):
    provider("twelvedata")
    answers = {"/dividends": {"dividends": [{"ex_date": "2025-05-12", "amount": 0.6}, {"ex_date": "2025-08-11", "amount": 0}]},
               "/splits": {"splits": [{"date": "2024-04-22", "from_factor": 11, "to_factor": 10}]}}
    fetch = lambda path, params: answers[path]
    assert pricesource.twelve_dividends("D05.SI", fetch) == [("2025-05-12", 0.6)]
    assert pricesource.twelve_actions("D05.SI", fetch) == [("2024-04-22", 1.1)]   # 1-for-10 bonus = 1.1


def test_twelve_data_errors_name_the_problem_not_the_key(provider):
    provider("twelvedata")
    fetch = lambda path, params: {"status": "error", "code": 401, "message": "Invalid API key"}
    with pytest.raises(pricesource.SourceError) as e:
        pricesource.twelve_closes("D05.SI", date(2025, 3, 1), date(2025, 3, 5), fetch)
    assert "Invalid API key" in str(e.value) and KEY not in str(e.value)


def test_a_network_error_never_shows_the_address_or_key(provider, monkeypatch):
    provider("twelvedata")

    def fail(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
    monkeypatch.setattr(pricesource.urllib.request, "urlopen", fail)
    with pytest.raises(pricesource.SourceError) as e:
        pricesource.twelve_closes("D05.SI", date(2025, 3, 1), date(2025, 3, 5))
    assert str(e.value) == "the provider answered 429" and KEY not in str(e.value)


def test_twelve_data_lookup_finds_stocks_reits_and_etfs(provider):
    provider("twelvedata")
    answers = {"/stocks": {"data": [{"symbol": "C38U", "name": "CapitaLand Integrated Commercial Trust",
                                     "mic_code": "XSES", "type": "REIT"}]},
               "/etfs": {"data": [{"symbol": "ES3", "name": "SPDR Straits Times Index ETF", "mic_code": "XSES"}]}}
    fetch = lambda path, params: answers[path] if params["symbol"] in str(answers[path]) else {"data": []}
    assert pricesource.twelve_info("C38U.SI", fetch)["type"] == "reit"
    assert pricesource.twelve_info("ES3.SI", fetch)["type"] == "etf"
    assert pricesource.twelve_info("ZZZ.SI", fetch) == {}


# ---------- Marketstack ----------

def test_marketstack_reads_every_page_and_either_wrapper(provider):
    provider("marketstack")
    pages = [{"pagination": {"limit": 1000, "offset": 0, "count": 2, "total": 3},
              "data": [{"date": "2025-03-03T00:00:00+0000", "close": 35.2, "adj_close": 32.0},
                       {"date": "2025-03-04T00:00:00+0000", "close": 35.3, "adj_close": 32.1}]},
             {"pagination": {"limit": 1000, "offset": 2, "count": 1, "total": 3},
              "data": {"eod": [{"date": "2025-03-05T00:00:00+0000", "close": 35.4}]}}]
    asked = []

    def fetch(path, params):
        asked.append(params)
        return pages[len(asked) - 1]
    rows = pricesource.marketstack_closes("D05.SI", date(2025, 3, 1), date(2025, 3, 5), fetch)
    assert rows == [("2025-03-03", 35.2), ("2025-03-04", 35.3), ("2025-03-05", 35.4)]   # the raw close, not adj_close
    assert asked[0]["symbols"] == "D05.XSES" and asked[1]["offset"] == 2 and asked[0]["access_key"] == KEY


def test_marketstack_dividends_splits_and_errors(provider, monkeypatch):
    provider("marketstack")
    answers = {"/v2/dividends": {"data": [{"date": "2025-05-12", "dividend": 0.6}]},
               "/v2/splits": {"data": [{"date": "2024-04-22", "split_factor": 1.1}]}}
    fetch = lambda path, params: answers[path]
    assert pricesource.marketstack_dividends("D05.SI", fetch) == [("2025-05-12", 0.6)]
    assert pricesource.marketstack_actions("D05.SI", fetch) == [("2024-04-22", 1.1)]
    bad = lambda path, params: {"success": False, "error": {"code": 101, "type": "invalid_access_key",
                                                            "info": "You have not supplied a valid API Access Key."}}
    with pytest.raises(pricesource.SourceError) as e:
        pricesource.marketstack_dividends("D05.SI", bad)
    assert "valid API Access Key" in str(e.value) and KEY not in str(e.value)
    monkeypatch.setenv("SGXRAY_MARKETSTACK_SUFFIX", ".SI")                  # if a live check shows another form
    assert pricesource._ms_symbol("D05.SI") == "D05.SI"


# ---------- Wired into SGXray ----------

def test_a_licensed_providers_prices_are_saved_as_they_come(provider, monkeypatch, db_path):
    """Yahoo's past prices are adjusted for later splits, so SGXray undoes that; a licensed provider's are already
    the price really traded, so a saved bonus issue must NOT change them."""
    provider("twelvedata")
    conn = db.get_connection(db_path)                                     # D05 has a close saved for 2 Jan 2025
    db.save_actions(conn, "D05.SI", [("2025-01-06", 1.1)])                  # a bonus issue after the new day
    monkeypatch.setattr(pricesource, "closes", lambda t, s, e: [("2025-01-03", 40.0)])
    now = datetime(2025, 1, 3, 18, 0, tzinfo=market.SGT)
    market.update_prices(conn, ["D05.SI"], now=now, download=market.download_closes, pause=0)
    saved = {r["price_date"]: r["close"] for r in db.get_prices(conn, "D05.SI")}
    conn.close()
    assert saved["2025-01-03"] == 40.0                                       # Yahoo's would have become 44.0


def test_the_stock_lookup_asks_the_chosen_provider(provider, monkeypatch):
    provider("twelvedata")
    monkeypatch.setattr(pricesource, "info", lambda t: {"name": "Singapore Airlines", "type": "stock", "sector": None})
    assert lookup.describe(lookup.info("C6L.SI")) == ("Singapore Airlines", "stock", None)
    monkeypatch.setattr(pricesource, "info", lambda t: {})
    assert lookup.describe(lookup.info("ZZZ.SI")) is None

    def down(t):
        raise pricesource.SourceError("couldn't reach the provider")
    monkeypatch.setattr(pricesource, "info", down)
    assert lookup.info("C6L.SI") is None                                   # "couldn't be reached", not "not found"


# ---------- The check before paying ----------

def test_the_check_finds_missing_days_wrong_closes_dividends_and_bonus_issues(db_path):
    conn = db.get_connection(db_path)
    db.save_prices(conn, "C38U.SI", [("2025-03-03", 35.20), ("2025-03-04", 35.30), ("2025-03-05", 35.40)])
    db.save_dividends(conn, "C38U.SI", [("2025-03-04", 0.60)])
    db.save_actions(conn, "C38U.SI", [("2024-04-22", 1.1)])

    class Fake:
        @staticmethod
        def closes(t, s, e):
            return [("2025-03-03", 35.20), ("2025-03-04", 35.304), ("2025-03-05", 36.00)]   # rounding ok; one wrong
        @staticmethod
        def dividends(t):
            return [("2025-03-04", 0.60)]
        @staticmethod
        def actions(t):
            return []                                                         # the bonus issue is missing

    lines, problems = check_prices.check(conn, ["C38U.SI"], 800, 0, today=date(2025, 3, 6), source=Fake)
    conn.close()
    text = "\n".join(lines)
    assert "2 of 3 days match" in text and "2025-03-05: SGXray 35.400, provider 36.000" in text
    assert "dividends: 1 of 1 match" in text
    assert "split or bonus issue missing at the provider: 2024-04-22 x1.1" in text
    assert problems == 2


def test_the_check_never_runs_without_a_key(monkeypatch, tmp_path):
    monkeypatch.delenv("SGXRAY_PRICE_API_KEY", raising=False)
    monkeypatch.setenv("SGXRAY_PRICE_SOURCE", "yahoo")                     # main() changes it: put it back after
    monkeypatch.setattr(check_prices, "ROOT", tmp_path)                       # no .env here
    monkeypatch.setattr(check_prices, "load_env", lambda path=None: None)
    assert check_prices.main(["twelvedata"]) == 2
