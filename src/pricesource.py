"""Where SGXray's prices come from (w418): one setting picks the provider, so moving to a licensed one is a change
of settings, not of code.

    SGXRAY_PRICE_SOURCE     yahoo (the default, for your own computer), twelvedata or marketstack
    SGXRAY_PRICE_API_KEY    the provider's API key: a secret, so only in .env or Render's settings, never in code

Yahoo's terms don't allow showing its data on a public site, so the live site must use a licensed provider.
SGXray refuses to start on the live site (SGXRAY_HTTPS=1) with Yahoo, or with a provider but no key.

Every reader returns the same plain lists, so the rest of SGXray doesn't know or care which provider answered:
    closes(ticker, start, end)  [('YYYY-MM-DD', close)]   the price really traded that day
    dividends(ticker)           [('YYYY-MM-DD' ex-date, amount per share)]
    actions(ticker)             [('YYYY-MM-DD' ex-date, factor)]   splits and bonus issues (1-for-10 bonus = 1.1)
    info(ticker)                {name, type, sector} for "Can't find your stock?", or {} if it isn't on SGX

Yahoo adjusts old prices for later splits, so market.py undoes that (`adjusted()`); Twelve Data is asked for
unadjusted prices (adjust=none), and Marketstack's `close` is its raw close (`adj_close` is the adjusted one).

Safety: only SGX-shaped codes are ever sent (lookup.normalise), only to the provider's fixed address over HTTPS;
answers are size-capped and time-limited; the key is sent only to that provider and never written to a log or an
error message (errors name the provider and what went wrong, not the address asked).

Checked against each provider's published documentation on 3 Dec 2026, not yet against a live key: before paying,
run `python src/check_prices.py` with a trial key, which compares the provider's numbers with SGXray's own.
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request

NAMES = {"yahoo": "Yahoo Finance", "twelvedata": "Twelve Data", "marketstack": "Marketstack"}
MAX_BYTES = 5 * 1024 * 1024
TIMEOUT = 20
MAX_PAGES = 20                              # Marketstack pages of 1,000 days: far more than any history needs


class SourceError(Exception):
    """A provider couldn't answer. The message never contains the API key or the address asked."""


def chosen():
    """The provider in use: 'yahoo', 'twelvedata' or 'marketstack'. An unknown name is an error, never a guess:
    falling back to Yahoo by mistake would show unlicensed prices on the live site."""
    name = os.environ.get("SGXRAY_PRICE_SOURCE", "yahoo").strip().lower() or "yahoo"
    if name not in NAMES:
        raise ValueError(f"SGXRAY_PRICE_SOURCE must be one of {', '.join(NAMES)}, not {name!r}")
    return name


def name():
    """The provider's name as shown on the site (footer, terms, privacy)."""
    return NAMES[chosen()]


def adjusted():
    """True if the provider's past prices are adjusted for later splits, so market.py must undo it (only Yahoo)."""
    return chosen() == "yahoo"


def startup_problem(live):
    """Why the app mustn't start with these settings, or None."""
    try:
        source = chosen()
    except ValueError as e:
        return str(e)
    if live and source == "yahoo" and os.environ.get("SGXRAY_ALLOW_YAHOO") != "1":
        return ("The live site can't use Yahoo Finance (its terms forbid public use): set SGXRAY_PRICE_SOURCE to a "
                "licensed provider, or SGXRAY_ALLOW_YAHOO=1 for a private test run only")
    if source != "yahoo" and not _key():
        return f"SGXRAY_PRICE_API_KEY must be set to use {NAMES[source]}"
    return None


def _key():
    return os.environ.get("SGXRAY_PRICE_API_KEY", "").strip()


def _code(ticker):
    """'D05.SI' -> 'D05': the SGX code itself, as the providers write it."""
    return ticker.removesuffix(".SI")


def _get(base, path, params, fetch=None):
    """One JSON answer from a provider. `fetch` lets tests answer instead of the internet."""
    url = base + path + "?" + urllib.parse.urlencode(params)
    if fetch is not None:
        return fetch(path, params)
    req = urllib.request.Request(url, headers={"User-Agent": "SGXray/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:   # nosec: fixed https host; only codes in the query
            raw = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise SourceError(f"the provider answered {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SourceError(f"couldn't reach the provider ({type(e).__name__})") from None
    if len(raw) > MAX_BYTES:
        raise SourceError("the provider's answer was too large")
    try:
        return json.loads(raw)
    except ValueError:
        raise SourceError("the provider's answer wasn't JSON") from None


def _day(text):
    return str(text)[:10]


def _number(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None     # not NaN or infinite


# ---------- Twelve Data (api.twelvedata.com) ----------
# SGX is mic_code XSES. Docs: /time_series (adjust=none: the price really traded), /dividends, /splits, /stocks, /etfs.

TWELVE = "https://api.twelvedata.com"


def _twelve(path, params, fetch=None):
    data = _get(TWELVE, path, {**params, "apikey": _key()}, fetch)
    if isinstance(data, dict) and data.get("status") == "error":
        raise SourceError(f"Twelve Data: {str(data.get('message', 'error'))[:200]}")
    return data


def twelve_closes(ticker, start, end, fetch=None):
    data = _twelve("/time_series", {"symbol": _code(ticker), "mic_code": "XSES", "interval": "1day",
                                    "start_date": start.isoformat(), "end_date": end.isoformat(),
                                    "adjust": "none", "outputsize": 5000, "order": "asc"}, fetch)
    rows = []
    for v in data.get("values") or []:
        close = _number(v.get("close"))
        if close and close > 0:
            rows.append((_day(v.get("datetime")), round(close, 4)))
    return sorted(rows)


def twelve_dividends(ticker, fetch=None):
    data = _twelve("/dividends", {"symbol": _code(ticker), "mic_code": "XSES", "range": "full", "adjust": "false"},
                   fetch)
    return sorted((_day(d["ex_date"]), round(a, 6)) for d in data.get("dividends") or []
                  if (a := _number(d.get("amount"))) and a > 0 and d.get("ex_date"))


def twelve_actions(ticker, fetch=None):
    data = _twelve("/splits", {"symbol": _code(ticker), "mic_code": "XSES", "range": "full"}, fetch)
    out = []
    for s in data.get("splits") or []:
        f, t = _number(s.get("from_factor")), _number(s.get("to_factor"))
        if f and t and f != t and s.get("date"):
            out.append((_day(s["date"]), round(f / t, 6)))         # 4-for-1 -> 4; a 1-for-10 bonus -> 1.1
    return sorted(out)


def twelve_info(ticker, fetch=None):
    for path, kind in (("/stocks", None), ("/etfs", "etf")):
        data = _twelve(path, {"symbol": _code(ticker), "mic_code": "XSES"}, fetch)
        for row in data.get("data") or []:
            if row.get("mic_code") == "XSES" and row.get("symbol") == _code(ticker):
                kind_here = kind or ("reit" if "REIT" in str(row.get("type", "")).upper() else "stock")
                return {"name": str(row.get("name") or "").strip(), "type": kind_here, "sector": None}
    return {}


# ---------- Marketstack (api.marketstack.com, v2) ----------
# SGX symbols are written as the code plus a suffix, ".XSES" by default (SGXRAY_MARKETSTACK_SUFFIX changes it, in case
# a live check shows another form). Docs: /v2/eod, /v2/dividends, /v2/splits, /v2/tickers/{symbol}.

MARKETSTACK = "https://api.marketstack.com"


def _ms_symbol(ticker):
    return _code(ticker) + os.environ.get("SGXRAY_MARKETSTACK_SUFFIX", ".XSES")


def _marketstack(path, params, fetch=None):
    data = _get(MARKETSTACK, path, {**params, "access_key": _key()}, fetch)
    if isinstance(data, dict) and data.get("error"):
        err = data["error"]
        raise SourceError(f"Marketstack: {str(err.get('info') or err.get('message') or err.get('type'))[:200]}")
    return data


def _ms_rows(data):
    """The list of rows, whichever wrapper the answer uses ({data: [...]} or {data: {eod: [...]}})."""
    rows = data.get("data") if isinstance(data, dict) else None
    if isinstance(rows, dict):
        rows = rows.get("eod") or rows.get("dividends") or rows.get("splits") or []
    return rows or []


def _ms_all(path, params, fetch=None):
    """Every page of a Marketstack list (1,000 rows a page)."""
    out, offset = [], 0
    for _ in range(MAX_PAGES):
        data = _marketstack(path, {**params, "limit": 1000, "offset": offset}, fetch)
        rows = _ms_rows(data)
        out += rows
        total = (data.get("pagination") or {}).get("total") if isinstance(data, dict) else None
        offset += len(rows)
        if not rows or total is None or offset >= total:
            break
    return out


def marketstack_closes(ticker, start, end, fetch=None):
    rows = _ms_all("/v2/eod", {"symbols": _ms_symbol(ticker), "date_from": start.isoformat(),
                               "date_to": end.isoformat(), "sort": "ASC"}, fetch)
    return sorted({(_day(r["date"]), round(c, 4)) for r in rows
                   if r.get("date") and (c := _number(r.get("close"))) and c > 0})


def marketstack_dividends(ticker, fetch=None):
    rows = _ms_all("/v2/dividends", {"symbols": _ms_symbol(ticker)}, fetch)
    return sorted((_day(r["date"]), round(a, 6)) for r in rows
                  if r.get("date") and (a := _number(r.get("dividend"))) and a > 0)


def marketstack_actions(ticker, fetch=None):
    rows = _ms_all("/v2/splits", {"symbols": _ms_symbol(ticker)}, fetch)
    return sorted((_day(r["date"]), round(f, 6)) for r in rows
                  if r.get("date") and (f := _number(r.get("split_factor"))) and f > 0 and f != 1)


def marketstack_info(ticker, fetch=None):
    try:
        data = _marketstack(f"/v2/tickers/{urllib.parse.quote(_ms_symbol(ticker))}", {}, fetch)
    except SourceError:
        return {}
    row = data.get("data") if isinstance(data.get("data"), dict) else data
    name = str(row.get("name") or "").strip()
    if not name:
        return {}
    upper = name.upper()       # Marketstack doesn't say the kind: the name usually does ("... REIT", "... ETF")
    kind = "etf" if "ETF" in upper else "reit" if ("REIT" in upper or "REAL ESTATE INVESTMENT TRUST" in upper) else "stock"
    return {"name": name, "type": kind, "sector": None}


# ---------- The chosen provider ----------

READERS = {
    "twelvedata": (twelve_closes, twelve_dividends, twelve_actions, twelve_info),
    "marketstack": (marketstack_closes, marketstack_dividends, marketstack_actions, marketstack_info),
}


def closes(ticker, start, end):
    return READERS[chosen()][0](ticker, start, end)


def dividends(ticker):
    return READERS[chosen()][1](ticker)


def actions(ticker):
    return READERS[chosen()][2](ticker)


def info(ticker):
    return READERS[chosen()][3](ticker)


def announced(ticker, today):
    """Ex-dividend dates already announced and still to come, from the provider's dividend list."""
    return sorted(d for d, _ in dividends(ticker) if d > today)
