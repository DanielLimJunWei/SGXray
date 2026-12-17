"""Reads the trades out of a broker's statement (w415): moomoo's monthly or daily statement, and IBKR's CSV files
(src/ibkr.py).

You upload the statement PDF, or paste its text, on the Trades page. SGXray finds the trades, sets aside the ones it
doesn't track (US and Hong Kong shares, short sales), and lists the SGX ones for you to check and add. Nothing is
saved until you press Add, and each trade then goes through the same checks as one typed in. The statement itself is
read in memory and never kept.

Only the "Trades - Securities" part is read. The account summary, balances, cash and positions pages are skipped on
purpose: SGXray never needs them.

moomoo's layout (from a friend's statement, 3 Dec 2026, with its stocks and numbers changed for privacy) is a block per
trade:

    Buy to Open | D05 DBS Group Holdings | SG | Agency | SGD | 2025/03/06 10:15:00 | 35.2000 | 100 | 3,520.00
    Subtotal: 6.24  Number of Transactions: 1  ...  Platform Fees: 0.99  Settlement Fees: 1.09  Consumption Tax: 0.46

"Subtotal" is that trade's fees in total. The sample only had US trades, so the SGX details (the exchange written "SG"
or "SGX", which fees appear) are an assumption until a real statement with an SGX trade confirms them: the reader is
marked "early" until then.
"""

import io
import re
from dataclasses import dataclass, field
from datetime import date

MAX_PAGES = 40                      # a monthly statement is 5 or so; a huge "PDF" is refused
MAX_TEXT = 300_000

DIRECTIONS = {"Buy to Open": "BUY", "Buy": "BUY", "Sell to Close": "SELL", "Sell": "SELL",
              "Sell to Open": None, "Buy to Close": None}           # short sales: SGXray doesn't track them
SGX_EXCHANGES = {"SG", "SGX", "SES"}

NUM = r"[0-9][0-9,]*(?:\.[0-9]+)?"
BLOCK = re.compile(
    r"(?P<dir>Buy to Open|Sell to Close|Sell to Open|Buy to Close|Buy|Sell)\s+"
    r"(?P<sym>[A-Z0-9][A-Z0-9.]{0,9})\s+(?P<name>.{1,120}?)\s+"
    r"(?P<exch>US|SG|SGX|SES|HK|CN|SH|SZ|JP|AU)\s+(?:(?:Agency|Principal)\s+)?"
    r"(?P<cur>USD|SGD|HKD|CNH|CNY|JPY|AUD)\s+"
    r"(?P<date>\d{4}/\d{2}/\d{2})\s+(?P<time>\d{2}:\d{2}(?::\d{2})?)\s+"
    rf"(?P<price>{NUM})\s+(?P<qty>{NUM})\s+(?P<amount>{NUM})\s+"
    rf"Subtotal:\s*(?P<fees>{NUM})(?P<rest>.*?)(?=(?:Buy to Open|Sell to Close|Sell to Open|Buy to Close|Buy|Sell)\s+"
    r"[A-Z0-9][A-Z0-9.]{0,9}\s|[A-Z]{3} Total|Changes in Cash|$)", re.S)
FEE_PART = re.compile(rf"([A-Z][A-Za-z ]{{1,40}}?(?:Fees?|Tax|Levy|Duty|Commission)):\s*({NUM})")
PARTS = re.compile(r"Number of Transactions:\s*(\d+)")


@dataclass
class Found:
    """One trade from the statement, as the trade form wants it, plus what's needed to show and check it."""
    values: dict                    # ticker, side, date, quantity, price, fees, note
    symbol: str
    name: str
    when: str                       # "6 Mar 2025, 10:15"
    notes: list = field(default_factory=list)
    known: bool = True              # the SGX code is in SGXray's list


@dataclass
class Statement:
    broker: str | None = None
    trades: list = field(default_factory=list)        # SGX trades, oldest first
    set_aside: list = field(default_factory=list)     # (what, why) for trades SGXray doesn't track
    problem: str | None = None


REMIND_FROM_DAY = 3                 # statements are usually out by the 3rd of the next month


def reminder(conn, user_id, today):
    """"Your November statement should be out": for someone who has added trades from a statement before, from the
    3rd of each month until they read a statement this month or say "Not this month". None when there's nothing to say.
    {"broker": "moomoo", "month": "November", "key": "2026-12"} otherwise."""
    if today.day < REMIND_FROM_DAY:
        return None
    key = today.strftime("%Y-%m")
    user = conn.execute("SELECT statement_reminder_off FROM users WHERE id = ?", (user_id,)).fetchone()
    if user is None or user["statement_reminder_off"] == key:
        return None
    used = conn.execute("SELECT note FROM trades WHERE user_id = ? AND (note LIKE 'From a moomoo statement%' OR "
                        "note LIKE 'From an IBKR statement%') ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
    if not used:
        return None
    read_now = conn.execute("SELECT 1 FROM security_log WHERE user_id = ? AND event = 'statement_read' AND at >= ? "
                            "LIMIT 1", (user_id, f"{key}-01")).fetchone()
    if read_now:
        return None
    last = date(today.year - (today.month == 1), 12 if today.month == 1 else today.month - 1, 1)
    broker = "IBKR" if used["note"].startswith("From an IBKR") else "moomoo"
    return {"broker": broker, "month": f"{last:%B}", "key": key}


def pdf_text(raw):
    """The text of a PDF, or None if it isn't one SGXray can read. Never raises on a strange file."""
    if not raw or not raw.startswith(b"%PDF"):
        return None
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(raw), strict=False)
        if reader.is_encrypted or len(reader.pages) > MAX_PAGES:
            return None
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:                                  # noqa: BLE001  any broken or hostile PDF is "can't read"
        return None
    return text[:MAX_TEXT]


def csv_text(raw):
    """The text of a CSV file (IBKR's downloads), or None if it isn't text. Never raises on a strange file."""
    if not raw or b"\x00" in raw[:4096]:
        return None
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)[:MAX_TEXT]
        except UnicodeDecodeError:
            continue
    return None


def _number(text):
    return float(text.replace(",", ""))


def _trades_part(text):
    """Only the trades: from the "Trades - Securities" heading to the next part of the statement."""
    m = re.search(r"Trades\s*[-–—]\s*Securities", text)
    if not m:
        return None
    end = re.search(r"Changes in Cash|Ending Positions|Important Notice", text[m.end():])
    return text[m.end(): m.end() + end.start()] if end else text[m.end():]


def read(text, instruments, today=None):
    """The trades in a statement's text. `instruments` are SGXray's stocks (rows with ticker)."""
    today = today or date.today()
    st = Statement()
    text = (text or "")[:MAX_TEXT]
    if not text.strip():
        st.problem = "That statement is empty, or its text couldn't be read."
        return st
    import ibkr                                        # here, not at the top: ibkr uses this module's classes
    if ibkr.looks_like(text):
        return ibkr.read(text, instruments, today)
    if not re.search(r"moomoo", text, re.I):
        st.problem = ("SGXray can read moomoo and IBKR statements so far. Statements from other brokers are coming; "
                      "until then, type the trades in below or upload a trade email.")
        return st
    st.broker = "moomoo"
    part = _trades_part(text)
    if part is None:
        st.problem = ("This statement has no trades section, so there's nothing to add. Choose a statement from a month "
                      "(or day) when you bought or sold something.")
        return st
    flat = " ".join(part.replace("\xa0", " ").split())
    known = {i["ticker"] for i in instruments}
    for m in BLOCK.finditer(flat):
        side = DIRECTIONS[m["dir"]]
        y, mo, d = (int(x) for x in m["date"].split("/"))
        try:
            day = date(y, mo, d)
        except ValueError:
            continue
        what = f'{m["dir"]} {_number(m["qty"]):,.0f} {m["sym"]} ({m["exch"]}, {m["cur"]}) on {day.day} {day:%b %Y}'
        if side is None:
            st.set_aside.append((what, "a short sale, which SGXray doesn't track"))
            continue
        if m["exch"] not in SGX_EXCHANGES or m["cur"] != "SGD":
            st.set_aside.append((what, "not on SGX: SGXray only tracks SGX stocks, REITs and ETFs"))
            continue
        if day > today:
            st.set_aside.append((what, "dated in the future"))
            continue
        code = m["sym"].upper().removesuffix(".SG").removesuffix(".SI")
        ticker = f"{code}.SI"
        fees = _number(m["fees"])
        notes = []
        parts = [(n.strip(), _number(v)) for n, v in FEE_PART.findall(m["rest"])]
        if parts and abs(sum(v for _, v in parts) - fees) > 0.011:
            notes.append(f"The fees listed ({', '.join(n for n, _ in parts)}) don't add up to the subtotal of "
                         f"${fees:.2f}, so check the fees against the statement.")
        fills = PARTS.search(m["rest"])
        if fills and int(fills.group(1)) > 1:
            notes.append(f"Filled in {fills.group(1)} parts: the price is moomoo's average for the order.")
        found = Found(values={"ticker": ticker, "side": side, "date": day.isoformat(),
                              "quantity": f"{_number(m['qty']):.0f}", "price": m["price"].replace(",", ""),
                              "fees": f"{fees:.2f}", "note": "From a moomoo statement"},
                      symbol=code, name=" ".join(m["name"].split())[:80], when=f"{day.day} {day:%b %Y}, {m['time'][:5]}",
                      notes=notes, known=ticker in known)
        if not found.known:
            found.notes.append(f"{code} isn't in SGXray's list yet: add it with \"Can't find your stock in the list?\" "
                               "below, then read the statement again.")
        st.trades.append(found)
    st.trades.sort(key=lambda t: (t.values["date"], t.when))
    if not st.trades and not st.set_aside:
        st.problem = ("SGXray couldn't find any trades in that statement. If it has some, the layout may be new to "
                      "SGXray: please tell us with the feedback form, and type them in meanwhile.")
    return st
