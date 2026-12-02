"""Upload a trade email (src/tradeemail.py and /trades/email). Every email here is made up: invented names, numbers
and layouts in the style brokers use. No real broker email is ever put in the tests."""

import io
from datetime import date

import db
import tradeemail
from test_trades import GOOD, add, app, db_path, downloads, saved, signed_up, token  # noqa: F401  (fixtures)

INSTRUMENTS = [{"ticker": "D05.SI", "name": "DBS Group Holdings Ltd"},
               {"ticker": "C38U.SI", "name": "CapitaLand Integrated Commercial Trust"},
               {"ticker": "ES3.SI", "name": "SPDR Straits Times Index ETF"}]
TODAY = date(2025, 6, 1)

PLAIN = b"""From: Tiger Brokers <noreply@tigerbrokers.com.sg>
To: ann@example.com
Subject: Order Filled: Buy D05.SI
Date: Mon, 3 Mar 2025 10:15:00 +0800
Content-Type: text/plain; charset=utf-8

Dear Ann Tan,
Your order has been filled.
Symbol: D05
Side: Buy
Filled Quantity: 100
Avg Fill Price: S$35.20
Commission: 1.99
Platform Fee: 1.00
Trade Date: 2025-03-03
"""

HTML = b"""From: moomoo <service@moomoo.com>
Subject: Trade confirmation
Date: Tue, 4 Mar 2025 18:00:00 +0800
MIME-Version: 1.0
Content-Type: text/html; charset=utf-8

<html><head><style>td{color:red}</style><script>alert(1)</script></head><body><table>
<tr><td>Stock</td><td>CapitaLand Integrated Commercial Trust</td></tr>
<tr><td>Direction</td><td>Sell</td></tr>
<tr><td>Quantity</td><td>1,000</td></tr>
<tr><td>Price</td><td>SGD 2.05</td></tr>
<tr><td>Total fees</td><td>3.40</td></tr>
<tr><td>Transaction date</td><td>04/03/2025</td></tr>
</table></body></html>
"""

US = b"""From: Webull <no-reply@webull.com>
Subject: Order filled
Date: Tue, 4 Mar 2025 18:00:00 +0800
Content-Type: text/plain

Symbol: AAPL
Market: US
Side: Buy
Quantity: 5
Price: USD 180.00
"""

NEWSLETTER = b"""From: Someone <news@example.com>
Subject: This week in markets
Date: Tue, 4 Mar 2025 18:00:00 +0800
Content-Type: text/plain

Markets were calm this week. Read our outlook for the year ahead and much more inside.
"""


def read(raw):
    return tradeemail.read(raw, INSTRUMENTS, TODAY)


def test_a_plain_text_confirmation_is_read_field_by_field():
    r = read(PLAIN)
    assert r.broker == "Tiger Brokers" and not r.missing and not r.problem
    assert r.values == {"ticker": "D05.SI", "side": "BUY", "date": "2025-03-03", "quantity": "100", "price": "35.20",
                        "fees": "2.99", "note": "From a Tiger Brokers email"}       # 1.99 + 1.00


def test_an_html_table_is_read_by_name_with_a_day_first_date():
    r = read(HTML)
    assert r.broker == "moomoo"
    assert r.values["ticker"] == "C38U.SI" and r.values["side"] == "SELL"
    assert r.values["quantity"] == "1000" and r.values["price"] == "2.05" and r.values["fees"] == "3.40"
    assert r.values["date"] == "2025-03-04"                 # 04/03/2025 is 4 March in Singapore, not 3 April


def test_a_us_trade_is_set_aside():
    r = read(US)
    assert r.set_aside and "SGX" in r.set_aside and not r.values


def test_a_newsletter_or_a_non_email_says_why_nothing_was_read():
    assert read(NEWSLETTER).problem.startswith("SGXray couldn't find a trade")
    assert "doesn't look like an email" in read(b"%PDF-1.4 garbage \x00\xff").problem
    assert read(b"").problem == "That file is empty."


def test_missing_fields_are_listed_and_the_sent_date_is_flagged():
    raw = PLAIN.replace(b"Trade Date: 2025-03-03\n", b"").replace(b"Commission: 1.99\nPlatform Fee: 1.00\n", b"")
    r = read(raw)
    assert r.missing == ["fees"] and r.values["date"] == "2025-03-03"          # from the Date header
    assert any("when the email was sent" in n for n in r.notes)


def test_a_future_date_is_not_filled_in():
    r = tradeemail.read(PLAIN, INSTRUMENTS, date(2025, 1, 1))
    assert "date" in r.missing


def test_an_order_filled_in_parts_is_flagged():
    raw = PLAIN.replace(b"Filled Quantity: 100\n", b"Filled Quantity: 60\nFilled Quantity: 40\n")
    assert any("more than one quantity" in n for n in read(raw).notes)


def test_an_unknown_sgx_code_points_to_the_lookup():
    r = read(PLAIN.replace(b"Symbol: D05", b"Symbol: Z74").replace(b"D05.SI", b"Z74.SI"))
    assert "stock" in r.missing and any("Z74" in n for n in r.notes)


def test_the_sender_names_the_broker_only_for_its_own_domains():
    assert read(PLAIN.replace(b"tigerbrokers.com.sg", b"tigerbrokers.com.sg.evil.example")).broker is None
    assert read(PLAIN.replace(b"tigerbrokers.com.sg", b"mail.tigerbrokers.com.sg")).broker == "Tiger Brokers"


# ---------- The page ----------

def upload(c, raw, name="trade.eml"):
    return c.post("/trades/email", data={"csrf": token(c), "email": (io.BytesIO(raw), name)},
                  content_type="multipart/form-data")


def test_uploading_fills_in_the_form_and_saves_nothing(app, db_path):
    c = signed_up(app)
    r = upload(c, PLAIN)
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Waiting for you to confirm" in html and "a Tiger Brokers email" in html
    assert 'value="35.20"' in html and 'value="2025-03-03"' in html and 'value="D05.SI" selected' in html
    assert saved(db_path) == []                               # nothing until Save is pressed


def test_an_email_for_a_trade_you_already_have_says_so(app, db_path):
    c = signed_up(app)
    add(c, ticker="D05.SI", date="2025-03-03", quantity="100", price="35.20")
    assert "You already have this trade" in upload(c, PLAIN).get_data(as_text=True)


def test_bad_uploads_are_refused_with_a_reason(app):
    c = signed_up(app)
    assert "an .eml file. In Gmail" in upload(c, PLAIN, "trade.pdf").get_data(as_text=True)
    r = upload(c, US)
    assert r.status_code == 422 and "set aside" in r.get_data(as_text=True)


def test_uploading_needs_a_login_and_the_form_token(app):
    c = app.test_client()
    assert c.post("/trades/email", data={"email": (io.BytesIO(PLAIN), "t.eml")},
                  content_type="multipart/form-data").status_code in (302, 400)
    c = signed_up(app)
    assert c.post("/trades/email", data={"csrf": "wrong", "email": (io.BytesIO(PLAIN), "t.eml")},
                  content_type="multipart/form-data").status_code == 400


def test_uploads_are_limited_per_hour(app, db_path):
    c = signed_up(app)
    conn = db.get_connection(db_path)
    uid = db.get_user_by_email(conn, "ann@example.com")["id"]
    for _ in range(30):
        db.add_login_attempt(conn, f"email:{uid}")
    conn.close()
    assert upload(c, PLAIN).status_code == 429


def test_the_email_is_never_stored(app, db_path):
    c = signed_up(app)
    upload(c, PLAIN)
    conn = db.get_connection(db_path)
    tables = db.tables(conn)
    for t in tables:
        for row in conn.execute(f"SELECT * FROM {t}").fetchall():       # noqa: S608  (test-only, table names from SQLite)
            assert not any(isinstance(v, str) and "Ann Tan" in v for v in row), t
    conn.close()
