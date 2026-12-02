"""Reads a trade out of a broker's confirmation email (an .eml file), for "Upload a trade email" on the Trades page.

Nothing is saved here. The reader only fills in the trade form, and you check it and press Save yourself, so a
misread email can never change your numbers on its own. The email is read in memory and never stored.

Until real broker samples arrive (Tiger, moomoo, Webull), this is a general reader: it looks for the labels most
confirmations use ("Quantity", "Price", "Commission", ...) and an SGX code or name it knows. Each broker gets its
own reader once its samples are in; the general one stays as the fallback.

    read(raw_bytes, instruments, today) -> Reading
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from email import message_from_bytes, policy
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser

MAX_TEXT = 200_000                    # characters of email text looked at: plenty for any confirmation

# The sender's domain says which broker it's from. Only used to name the broker: it is NOT proof the email is
# genuine (anyone can type a From line). Forwarding (later) will check that properly.
BROKERS = {
    "Tiger Brokers": ("tigerbrokers.com.sg", "tigerbrokers.com", "itiger.com", "tigerfintech.com"),
    "moomoo": ("moomoo.com", "futuhk.com", "futunn.com", "futu5.com", "futuhold.com"),
    "Webull": ("webull.com", "webull.com.sg", "webullapp.com"),
}


@dataclass
class Reading:
    broker: str | None = None
    values: dict = field(default_factory=dict)      # form text: ticker, side, date, quantity, price, fees, note
    found: list = field(default_factory=list)       # (field name, what was read, where from) for the "read" list
    missing: list = field(default_factory=list)     # field names nothing was found for
    notes: list = field(default_factory=list)       # extra things to check, in plain words
    problem: str | None = None                      # why nothing could be read at all
    set_aside: str | None = None                    # a trade SGXray doesn't track (not SGX)


# ---------- Email to plain text ----------

class _Text(HTMLParser):
    """HTML to text: each table cell and block on its own line, scripts and styles dropped. Never rendered."""
    BLOCK = {"p", "div", "br", "tr", "td", "th", "li", "h1", "h2", "h3", "h4", "table", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def _html_text(html):
    p = _Text()
    p.feed(html[:MAX_TEXT * 2])
    return "".join(p.out)


def _tidy(text):
    """One cell or phrase per line, spaces squeezed, empty lines dropped."""
    lines = (" ".join(line.replace("\xa0", " ").split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)[:MAX_TEXT]


def _body(msg):
    """The email's text: the plain-text part if it has one with words in it, else the HTML part as text.
    Also says whether it carries a PDF (some brokers put the trade in an attached contract note)."""
    plain = html = None
    has_pdf = False
    for part in msg.walk():
        if part.is_multipart():
            continue
        kind = part.get_content_type()
        if part.get_content_disposition() == "attachment" or kind == "application/pdf":
            has_pdf = has_pdf or kind == "application/pdf" or (part.get_filename() or "").lower().endswith(".pdf")
            continue
        try:
            content = part.get_content()
        except (LookupError, ValueError, AssertionError):
            continue                                   # an unknown character set or a broken part: skip it
        if not isinstance(content, str):
            continue
        if kind == "text/plain" and plain is None and content.strip():
            plain = content
        elif kind == "text/html" and html is None:
            html = content
    text = plain if plain and len(plain.strip()) > 40 else (_html_text(html) if html else plain or "")
    return _tidy(text), has_pdf


# ---------- Finding each field ----------

NUM = r"([0-9][0-9,]*(?:\.[0-9]+)?)"
SEP = r"\s*[:：]?\s*(?:\n\s*)?"                  # "Label: value", "Label value" or a table's next cell
MONEY = r"(?:S\$|SGD|\$)?\s*"


def _label(names):
    return r"(?im)^\s*(?:" + "|".join(names) + r")\b[^\n0-9]{0,20}?" + SEP


QTY = _label([r"filled\s+qty", r"filled\s+quantity", r"executed\s+(?:qty|quantity)", r"done\s+(?:qty|quantity)",
              r"quantity", r"qty", r"no\.?\s+of\s+shares", r"shares", r"units"])
PRICE = _label([r"avg\.?\s+(?:fill\s+)?price", r"average\s+(?:fill\s+|filled\s+)?price", r"filled\s+price",
                r"fill\s+price", r"executed\s+price", r"done\s+price", r"trade\s+price", r"price"])
TOTAL_FEES = _label([r"total\s+(?:fees|charges|fees\s+and\s+charges|commission\s+and\s+fees)", r"fees\s+total"])
FEE_PARTS = [("commission", r"commission"), ("brokerage", r"brokerage"), ("platform fee", r"platform\s+fee"),
             ("clearing fee", r"clearing\s+fee"), ("trading fee", r"trading\s+fee"), ("SGX fees", r"sgx\s+fees?"),
             ("access fee", r"access\s+fee"), ("settlement fee", r"settlement\s+fee"), ("GST", r"gst")]
DATE_LABEL = _label([r"trade\s+date", r"transaction\s+date", r"execution\s+(?:date|time)", r"filled\s+(?:date|time)",
                     r"fill\s+time", r"order\s+(?:date|time)", r"contract\s+date", r"date"])
SIDE_LABEL = _label([r"side", r"direction", r"action", r"order\s+side", r"buy\s*/\s*sell", r"b\s*/\s*s",
                     r"transaction\s+type", r"order\s+type"])
CODE_LABEL = _label([r"symbol", r"stock\s+code", r"security\s+code", r"code", r"ticker", r"counter"])
NAME_LABEL = _label([r"stock\s+name", r"security\s+name", r"security", r"stock", r"name", r"product", r"instrument"])
MARKET_LABEL = _label([r"market", r"exchange"])

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _number(text):
    return float(text.replace(",", ""))


def _first(pattern, text, value=NUM):
    m = re.search(pattern + value, text)
    return m.group(1) if m else None


def _all(pattern, text, value=NUM):
    return [m.group(1) for m in re.finditer(pattern + value, text)]


def _parse_date(s):
    """A date as brokers write it: 2025-03-03, 2025/03/03, 03/03/2025 (day first, as in Singapore),
    3 Mar 2025, Mar 3, 2025. None if it isn't one."""
    s = s.strip()
    for rx, order in ((r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", "ymd"), (r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", "dmy")):
        m = re.match(rx, s)
        if m:
            a, b, c = (int(g) for g in m.groups())
            y, mo, d = (a, b, c) if order == "ymd" else (c, b, a)
            try:
                return date(y, mo, d)
            except ValueError:
                return None
    m = re.match(r"(\d{1,2})[\s-]+([A-Za-z]{3})[A-Za-z]*[\s,-]+(\d{4})", s)
    if m and m.group(2).lower() in MONTHS:
        try:
            return date(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)))
        except ValueError:
            return None
    m = re.match(r"([A-Za-z]{3})[A-Za-z]*\.?\s+(\d{1,2}),?\s+(\d{4})", s)
    if m and m.group(1).lower() in MONTHS:
        try:
            return date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)))
        except ValueError:
            return None
    return None


def _side(text, subject):
    labelled = _first(SIDE_LABEL, text, r"([A-Za-z ]{2,20})")
    for words, where in ((labelled or "", "the buy or sell line"), (subject, "the subject line"),
                         (text[:3000], "the email's wording")):
        w = words.lower()
        buy = re.search(r"\b(buy|bought|purchased?)\b", w)
        sell = re.search(r"\b(sell|sold|sale)\b", w)
        if buy and not sell:
            return "BUY", where
        if sell and not buy:
            return "SELL", where
    return None, None


def _code_forms(ticker):
    code = ticker.removesuffix(".SI")
    return code, [code, f"{code}.SI", f"{code}.SG", f"SGX:{code}", f"{code}:SGX"]


def _plain_name(name):
    """'DBS Group Holdings Ltd' -> 'dbs group holdings': what an email is likely to call it."""
    name = re.sub(r"\b(ltd|limited|plc|inc|corp(oration)?|holdings?\s+ltd|trust|reit|etf)\b\.?", " ", name.lower())
    return " ".join(re.sub(r"[^a-z0-9& ]", " ", name).split())


def _ticker(text, instruments):
    """The SGX stock: a code on the Symbol/Code line, else a code written as D05.SI / SGX:D05 / (D05),
    else the stock's name. Returns (ticker, where, unknown_code)."""
    codes = {}
    for i in instruments:
        code, forms = _code_forms(i["ticker"])
        for f in forms:
            codes[f.upper()] = i["ticker"]
    labelled = _first(CODE_LABEL, text, r"([A-Za-z0-9.:]{2,12})")
    if labelled:
        tk = codes.get(labelled.upper()) or codes.get(labelled.upper().split(".")[0])
        if tk:
            return tk, "the stock code line", None
    for m in re.finditer(r"(?:SGX:)?\b([A-Z0-9]{2,5})(?:\.SI|\.SG|:SGX)\b|SGX:([A-Z0-9]{2,5})\b|\(([A-Z0-9]{2,5})\)", text):
        code = next(g for g in m.groups() if g)
        if code.upper() in codes:
            return codes[code.upper()], "the stock's code in the email", None
    low = text.lower()
    best = None
    for i in instruments:
        n = _plain_name(i["name"])
        if len(n) >= 4 and re.search(r"\b" + re.escape(n) + r"\b", low) and (best is None or len(n) > best[1]):
            best = (i["ticker"], len(n))
    if best:
        return best[0], "the stock's name in the email", None
    unknown = labelled if labelled and re.fullmatch(r"[A-Za-z0-9]{2,6}(\.SI)?", labelled) else None
    return None, None, unknown


def _foreign(text):
    """Signs the trade isn't on SGX: a US/HK market line, or prices in USD/HKD."""
    market = _first(MARKET_LABEL, text, r"([A-Za-z ]{2,20})")
    if market and re.search(r"\b(us|usa|nasdaq|nyse|amex|hk|hkex|hong kong|china|a.?shares?)\b", market.lower()):
        return f"the {market.strip()} market"
    if re.search(r"\b(USD|US\$|HKD|HK\$)\b", text) and not re.search(r"\b(SGD|S\$)\b", text):
        return "a US or Hong Kong market"
    return None


# ---------- Reading one email ----------

def read(raw, instruments, today=None):
    """What the trade in this email looks like, for the form. Never raises on a strange file."""
    today = today or date.today()
    r = Reading()
    if not raw or not raw.strip():
        r.problem = "That file is empty."
        return r
    try:
        msg = message_from_bytes(raw, policy=policy.default)
        headers = {k.lower() for k in msg.keys()}
    except Exception:                                    # noqa: BLE001  any broken file is just "not an email"
        headers = set()
    if not headers & {"from", "subject", "date"}:
        r.problem = ("That doesn't look like an email file. Save the email as an .eml file (in Gmail: open it, "
                     "then ⋮ → Download message) and upload that.")
        return r

    sender = parseaddr(str(msg.get("from", "")))[1].lower()
    domain = sender.rsplit("@", 1)[-1] if "@" in sender else ""
    r.broker = next((b for b, ds in BROKERS.items() if any(domain == d or domain.endswith("." + d) for d in ds)), None)
    subject = str(msg.get("subject", ""))
    try:
        text, has_pdf = _body(msg)
    except Exception:                                    # noqa: BLE001
        text, has_pdf = "", False
    text = (subject + "\n" + text) if subject else text

    foreign = _foreign(text)
    ticker, where, unknown = _ticker(text, instruments)
    if foreign and not ticker:
        r.set_aside = (f"This trade looks like it's on {foreign}, not SGX. SGXray only tracks SGX stocks, REITs "
                       "and ETFs, so it's been set aside and nothing was filled in.")
        return r

    v = {"ticker": "", "side": "", "date": "", "quantity": "", "price": "", "fees": ""}
    if ticker:
        v["ticker"] = ticker
        r.found.append(("Stock", ticker.removesuffix(".SI"), where))
    else:
        r.missing.append("stock")
        if unknown:
            r.notes.append(f"The email names the code {unknown.upper()}, which isn't in SGXray's list yet. "
                           "Use \"Can't find your stock in the list?\" below to add it.")

    side, where = _side(text, subject)
    if side:
        v["side"] = side
        r.found.append(("Bought or sold", "Bought" if side == "BUY" else "Sold", where))
    else:
        r.missing.append("bought or sold")

    qtys = _all(QTY, text)
    if qtys:
        q = qtys[0]
        if q.replace(",", "").isdigit():
            v["quantity"] = q.replace(",", "")
            r.found.append(("Shares", f"{int(v['quantity']):,}", "the Quantity line"))
        if len({x.replace(",", "") for x in qtys}) > 1:
            r.notes.append("The email lists more than one quantity (several trades, or an order filled in parts). "
                           "Only the first is filled in: check it against the email, and add any others yourself.")
    if not v["quantity"]:
        r.missing.append("shares")

    price = _first(PRICE, text, MONEY + NUM)
    if price:
        v["price"] = price.replace(",", "")
        r.found.append(("Price per share", f"${v['price']}", "the Price line"))
    else:
        r.missing.append("price")

    total = _first(TOTAL_FEES, text, MONEY + NUM)
    if total:
        v["fees"] = f"{_number(total):.2f}"
        r.found.append(("Fees", f"${_number(total):,.2f}", "the total fees line"))
    else:
        parts = [(n, _first(_label([rx]), text, MONEY + NUM)) for n, rx in FEE_PARTS]
        parts = [(n, x) for n, x in parts if x]
        if parts:
            fees = sum(_number(x) for _, x in parts)
            v["fees"] = f"{fees:.2f}"
            r.found.append(("Fees", f"${fees:,.2f}", "adding up " + ", ".join(n for n, _ in parts)))
        else:
            r.missing.append("fees")

    when = None
    raw_date = _first(DATE_LABEL, text, r"([0-9A-Za-z][0-9A-Za-z ,/.-]{5,20})")
    if raw_date:
        when = _parse_date(raw_date)
        where = "the Date line"
    if not when:
        try:
            sent = parsedate_to_datetime(str(msg.get("date", "")))
            when = sent.date() if isinstance(sent, datetime) else None
            where = "when the email was sent"
        except (TypeError, ValueError):
            when = None
    if when and date(1990, 1, 1) <= when <= today:
        v["date"] = when.isoformat()
        r.found.append(("Date", f"{when.day} {when:%b %Y}", where))
        if where == "when the email was sent":
            r.notes.append("The date is when the email was sent. If the trade was on a different day, change it.")
    else:
        r.missing.append("date")

    if has_pdf:
        r.notes.append("This email has a PDF attached, probably the contract note. SGXray can't read attachments "
                       "yet, so check the numbers against the PDF.")
    if not r.found or (not ticker and not v["quantity"] and not v["price"]):
        r.problem = ("SGXray couldn't find a trade in that email. It reads trade confirmations (\"order filled\", "
                     "contract notes), not statements or newsletters. You can still type the trade in below.")
        return r

    v["note"] = f"From a {r.broker} email" if r.broker else "From a broker email"
    r.values = v
    return r
