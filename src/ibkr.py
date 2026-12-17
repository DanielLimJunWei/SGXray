"""Reads the trades out of an Interactive Brokers (IBKR) CSV file (w415): an Activity Statement or a Flex Query.

IBKR offers two downloads with trades in them, both as CSV:

- **Activity Statement** (Performance & Reports > Statements > Activity, format CSV). Every row starts with its
  section's name, then "Header" or "Data":

      Trades,Header,DataDiscriminator,Asset Category,Currency,Symbol,Date/Time,Quantity,T. Price,...,Comm/Fee,...,Code
      Trades,Data,Order,Stocks,SGD,D05,"2025-03-07, 10:15:02",100,35.2,...,-6.24,...,O

- **Flex Query** (Performance & Reports > Flex Queries, a Trades section, format CSV). One header row of field
  names, then one row per trade: Symbol, CurrencyPrimary, AssetClass, ListingExchange, TradeDate, Quantity,
  TradePrice, IBCommission, Buy/Sell, Open/CloseIndicator and so on, in any order the person picked.

Columns are found by name, never by position, so a template with its columns in another order still reads.
Sells have a negative quantity and fees are negative (money out): SGXray keeps the size of each.

Nothing here has met a real IBKR file yet: the layouts are from IBKR's documentation and open-source readers. The
reader is marked "early" until a real statement with an SGX trade confirms it, like moomoo's.
"""

import csv
import io
import re
from datetime import date

from statements import Found, Statement

NOTE = "From an IBKR statement"

# Column names, compared with everything but letters removed and in lower case: "T. Price" -> "tprice".
COLS = {
    "symbol": ("symbol",),
    "currency": ("currencyprimary", "currency"),
    "asset": ("assetclass", "assetcategory"),
    "exchange": ("listingexchange", "exchange", "listingexch"),
    "date": ("tradedate", "datetime", "date"),
    "quantity": ("quantity",),
    "price": ("tradeprice", "tprice", "price"),
    "fees": ("ibcommission", "commfee", "commission"),
    "taxes": ("taxes",),
    "side": ("buysell",),
    "openclose": ("opencloseindicator",),
    "code": ("code", "notescodes"),
    "detail": ("levelofdetail", "datadiscriminator"),
    "order": ("iborderid", "orderid", "ibexecid"),
    "description": ("description",),
}
STOCKS = {"stk", "stocks", "stock"}
SGX = {"SGX", "SES", "SGXST"}


def _key(name):
    return re.sub(r"[^a-z]", "", (name or "").lower())


def _rows(text):
    try:
        return list(csv.reader(io.StringIO(text.lstrip(chr(0xFEFF)))))
    except csv.Error:
        return []


def looks_like(text):
    """Is this an IBKR CSV? Its own name, or an Activity Statement's "Trades,Header" row, or a Flex header row."""
    head = (text or "")[:20000]
    if re.search(r"^\"?Trades\"?,\"?Header\"?,", head, re.M):
        return True
    for row in _rows(head)[:50]:
        keys = {_key(c) for c in row}
        if {"symbol", "quantity"} <= keys and keys & {"tradeprice", "tprice"} and keys & {"tradedate", "datetime"}:
            return True
    return "Interactive Brokers" in head and "," in head


def _tables(rows):
    """Each table of trades as (column names, data rows). An Activity Statement keeps only its Trades section; a
    Flex Query is any header row with the trade columns, followed by rows of the same width."""
    if any(len(r) > 2 and r[0] == "Trades" and r[1] == "Header" for r in rows):
        out, cols = [], None
        for r in rows:
            if len(r) < 3 or r[0] != "Trades":
                continue
            if r[1] == "Header":
                cols = r[2:]
                out.append((cols, []))
            elif r[1] == "Data" and cols is not None:
                out[-1][1].append(r[2:])
        return out
    out = []
    for i, r in enumerate(rows):
        keys = {_key(c) for c in r}
        if "symbol" in keys and "quantity" in keys and keys & {"tradeprice", "price", "tprice"}:
            data = []
            for d in rows[i + 1:]:
                if len(d) != len(r) or {_key(c) for c in d} >= {"symbol", "quantity"}:
                    if data:
                        break
                    continue
                data.append(d)
            out.append((r, data))
    return out


def _get(row, index, field):
    i = index.get(field)
    return row[i].strip() if i is not None and i < len(row) else ""


def _number(text):
    t = (text or "").replace(",", "").strip()
    if not t or t in {"--", "-"}:
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _date(text):
    """IBKR's dates: 20250307, 2025-03-07, 2025/03/07, "2025-03-07, 10:15:02" or "20250307;101502". None if it
    can't be read for sure (day/month/year with both under 13 could be either way round)."""
    t = (text or "").strip()
    m = re.match(r"(\d{4})-?/?(\d{2})-?/?(\d{2})", t)
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", t)
        if not m:
            return None
        a, b, y = (int(x) for x in m.groups())
        if a > 12 >= b:
            d, mo = a, b
        elif b > 12 >= a:
            mo, d = a, b
        else:
            return None
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def _time(text):
    m = re.search(r"[ ,;T](\d{2}):?(\d{2})(?::?\d{2})?\s*$", (text or "").strip())
    return f"{m.group(1)}:{m.group(2)}" if m else ""


def read(text, instruments, today):
    """The SGX trades in an IBKR CSV. `instruments` are SGXray's stocks (rows with ticker)."""
    st = Statement(broker="IBKR")
    tables = _tables(_rows(text))
    if not tables:
        st.problem = ("This looks like an IBKR file, but SGXray couldn't find its trades. Download the Activity "
                      "Statement as CSV (not PDF), or a Flex Query with a Trades section as CSV, and upload that.")
        return st
    known = {i["ticker"] for i in instruments}
    found = []
    for cols, data in tables:
        index = {}
        for i, c in enumerate(cols):
            k = _key(c)
            for field, names in COLS.items():
                if k in names and field not in index:
                    index[field] = i
        if "date" not in index or "symbol" not in index:
            continue
        # Orders and their separate fills can both be listed: keep the order, and drop its fills so nothing is
        # counted twice. Without an order id column, any ORDER row means the fills are all covered.
        is_order = [_get(r, index, "detail").upper() == "ORDER" for r in data]
        ordered = {_get(r, index, "order") for r, o in zip(data, is_order) if o and _get(r, index, "order")}
        blanket = any(is_order) and "order" not in index
        for r, this_order in zip(data, is_order):
            detail = _get(r, index, "detail").upper()
            if detail in {"SUBTOTAL", "TOTAL", "CLOSEDLOT"}:
                continue
            if not this_order and (blanket or _get(r, index, "order") in ordered):
                continue
            sym = _get(r, index, "symbol")
            qty = _number(_get(r, index, "quantity"))
            price = _number(_get(r, index, "price"))
            if not sym or qty in (None, 0) or price is None:
                continue
            raw_date = _get(r, index, "date")
            day = _date(raw_date)
            side_text = _get(r, index, "side").upper()
            side = "SELL" if side_text.startswith("SELL") or (not side_text and qty < 0) else "BUY"
            cur = _get(r, index, "currency").upper()
            exch = _get(r, index, "exchange").upper()
            asset = _get(r, index, "asset").lower()
            where = ", ".join(x for x in (exch or None, cur or None) if x)
            what = (f'{"Bought" if side == "BUY" else "Sold"} {abs(qty):,.0f} {sym}' + (f" ({where})" if where else "")
                    + (f" on {day.day} {day:%b %Y}" if day else ""))
            openclose = (_get(r, index, "openclose") + ";" + _get(r, index, "code")).upper().replace(" ", "")
            codes = set(re.split(r"[;,]", openclose))
            if "CA" in codes or "(CA.)" in side_text:
                st.set_aside.append((what, "cancelled by IBKR"))
                continue
            if asset and asset not in STOCKS:
                st.set_aside.append((what, "not a stock, REIT or ETF (an option, future, bond or currency trade)"))
                continue
            if (exch and exch not in SGX) or (cur and cur != "SGD") or (not exch and not cur):
                st.set_aside.append((what, "not on SGX: SGXray only tracks SGX stocks, REITs and ETFs"))
                continue
            if (side == "SELL" and "O" in codes) or (side == "BUY" and "C" in codes and "O" not in codes
                                                    and _get(r, index, "openclose")):
                st.set_aside.append((what, "a short sale, which SGXray doesn't track"))
                continue
            if day is None:
                st.set_aside.append((what or sym, f'its date "{raw_date}" could be read two ways: in the Flex Query, '
                                     "set the date format to yyyyMMdd and download it again"))
                continue
            if day > today:
                st.set_aside.append((what, "dated in the future"))
                continue
            fees = abs(_number(_get(r, index, "fees")) or 0) + abs(_number(_get(r, index, "taxes")) or 0)
            code = sym.upper().removesuffix(".SI").removesuffix(".SG")
            found.append({"code": code, "side": side, "day": day, "time": _time(raw_date), "qty": abs(qty),
                          "price": price, "fees": fees, "order": "" if this_order else _get(r, index, "order"),
                          "name": _get(r, index, "description")})
    for t in _join_fills(found):
        ticker = f'{t["code"]}.SI'
        notes = []
        if t["parts"] > 1:
            notes.append(f'Filled in {t["parts"]} parts: the price is the average for the order.')
        f = Found(values={"ticker": ticker, "side": t["side"], "date": t["day"].isoformat(),
                          "quantity": f'{t["qty"]:.0f}', "price": _price(t["price"]),
                          "fees": f'{t["fees"]:.2f}', "note": NOTE},
                  symbol=t["code"], name=" ".join(t["name"].split())[:80],
                  when=f'{t["day"].day} {t["day"]:%b %Y}' + (f', {t["time"]}' if t["time"] else ""),
                  notes=notes, known=ticker in known)
        if t["qty"] != int(t["qty"]):
            f.notes.append("A part share: SGXray counts whole shares, so check the quantity against IBKR.")
        if not f.known:
            f.notes.append(f'{t["code"]} isn\'t in SGXray\'s list yet: add it with "Can\'t find your stock in the '
                           'list?" below, then read the statement again.')
        st.trades.append(f)
    st.trades.sort(key=lambda t: (t.values["date"], t.when))
    if not st.trades and not st.set_aside:
        st.problem = ("SGXray couldn't find any trades in that IBKR file. Check it's a statement or Flex Query for a "
                      "period when you bought or sold something, with a Trades section.")
    return st


def _price(v):
    """A price with at least 2 decimals and up to 4, like a contract note: 35.20, 0.0855."""
    text = f"{v:.4f}".rstrip("0")
    return text + "0" * max(0, 2 - len(text.split(".")[1]))


def _join_fills(found):
    """Fills of one order (same order id) become one trade at the average price, like moomoo's statement does."""
    out, by_order = [], {}
    for t in found:
        if not t["order"]:
            out.append({**t, "parts": 1})
            continue
        k = (t["order"], t["code"], t["side"])
        if k in by_order:
            o = by_order[k]
            o["price"] = (o["price"] * o["qty"] + t["price"] * t["qty"]) / (o["qty"] + t["qty"])
            o["qty"] += t["qty"]
            o["fees"] += t["fees"]
            o["parts"] += 1
        else:
            by_order[k] = {**t, "parts": 1}
            out.append(by_order[k])
    return out
