"""Add trades from a broker statement (src/statements.py, /trades/statement). Every statement here is made up, in the
layout of a moomoo monthly statement; no real statement or anyone's numbers are ever in the tests."""

import io
from datetime import date

import db
import statements
from test_trades import add, app, db_path, downloads, saved, signed_up, token  # noqa: F401  (fixtures)

INSTRUMENTS = [{"ticker": "D05.SI"}, {"ticker": "ES3.SI"}]
TODAY = date(2025, 4, 1)

STATEMENT = """moomoo   Monthly Statement of Margin Account   Securities   Mar 2025
Account Information  Name Ann Tan  Account Number 99999999  Net Asset Value 5,608.44
Trades - Securities
Direction Symbol Exchange Order Capacity Currency Date/Time Price Quantity Amount
Buy to Open GOOG Alphabet Inc.
Class C US Agency USD 2025/03/06
22:44:10 175.0000 8 1,400.00
Subtotal: 1.10 Number of Transactions: 1 Transaction Amount: 1,400.00 Platform Fees: 0.99 Settlement Fees: 0.03 Consumption Tax: 0.08
Buy to Open D05 DBS Group Holdings Ltd SG Agency SGD 2025/03/07
10:15:02 35.2000 100 3,520.00
Subtotal: 6.24 Number of Transactions: 2 Transaction Amount: 3,520.00 Platform Fees: 0.99 Settlement Fees: 1.09 Trading Fees: 3.70 Consumption Tax: 0.46
Sell to Open D05 DBS Group Holdings Ltd SG Agency SGD 2025/03/10
11:00:00 36.0000 10 360.00
Subtotal: 1.00 Number of Transactions: 1 Platform Fees: 1.00
Sell to Close D05 DBS Group Holdings Ltd SG Agency SGD 2025/03/20
14:01:55 36.5000 40 1,460.00
Subtotal: 5.10 Number of Transactions: 1 Platform Fees: 0.99 Settlement Fees: 1.23 Consumption Tax: 0.40
SGD Total  Buy Total of Transaction Fee: 6.24
Changes in Cash  SGD Starting Cash 0.00
Ending Positions  D05 60
"""


def read(text=STATEMENT):
    return statements.read(text, INSTRUMENTS, TODAY)


# ---------- Reading ----------

def test_sgx_trades_are_found_in_date_order_with_their_fees():
    st = read()
    assert st.broker == "moomoo" and not st.problem
    assert [t.values for t in st.trades] == [
        {"ticker": "D05.SI", "side": "BUY", "date": "2025-03-07", "quantity": "100", "price": "35.2000",
         "fees": "6.24", "note": "From a moomoo statement"},
        {"ticker": "D05.SI", "side": "SELL", "date": "2025-03-20", "quantity": "40", "price": "36.5000",
         "fees": "5.10", "note": "From a moomoo statement"}]


def test_us_trades_and_short_sales_are_set_aside_with_a_reason():
    aside = dict(read().set_aside)
    assert "not on SGX" in aside["Buy to Open 8 GOOG (US, USD) on 6 Mar 2025"]
    assert "short sale" in aside["Sell to Open 10 D05 (SG, SGD) on 10 Mar 2025"]


def test_orders_in_parts_and_fees_that_dont_add_up_are_flagged():
    buy, sell = read().trades
    assert any("Filled in 2 parts" in n for n in buy.notes) and not any("add up" in n for n in buy.notes)
    assert any("don't add up to the subtotal of $5.10" in n for n in sell.notes)      # 0.99 + 1.23 + 0.40 = 2.62


def test_only_the_trades_part_is_read():
    st = read(STATEMENT.replace("Ending Positions  D05 60", "Ending Positions Buy to Open Z74 Singtel SG Agency SGD "
                                "2025/03/31 10:00:00 3.0000 100 300.00 Subtotal: 1.00"))
    assert [t.symbol for t in st.trades] == ["D05", "D05"]                         # nothing from other pages


def test_a_stock_not_in_the_list_yet_is_shown_but_not_ticked():
    st = read(STATEMENT.replace("D05 DBS Group Holdings Ltd SG Agency SGD 2025/03/07", "C6L Singapore Airlines SG Agency SGD 2025/03/07"))
    c6l = next(t for t in st.trades if t.symbol == "C6L")
    assert not c6l.known and any("isn't in SGXray's list" in n for n in c6l.notes)


def test_other_brokers_and_statements_without_trades_say_why():
    assert "moomoo and IBKR statements so far" in read("Tiger Brokers statement Trades - Securities").problem
    assert "no trades section" in read("moomoo Monthly Statement  Changes in Cash").problem
    assert "empty" in read("").problem


def test_a_real_pdf_is_read_and_a_fake_one_refused():
    pdf = _pdf(["moomoo Monthly Statement", "Trades - Securities",
                "Buy to Open D05 DBS Group Holdings Ltd SG Agency SGD 2025/03/07 10:15:02 35.2000 100 3,520.00",
                "Subtotal: 6.24 Platform Fees: 6.24", "Changes in Cash"])
    st = read(statements.pdf_text(pdf))
    assert [t.values["price"] for t in st.trades] == ["35.2000"]
    assert statements.pdf_text(b"not a pdf at all") is None
    assert statements.pdf_text(b"%PDF-1.4 broken \x00\xff") is None


def _pdf(lines):
    """A one-page PDF with these lines of text: built by hand, so the test needs no PDF-making library."""
    body = "BT /F1 9 Tf 20 780 Td 11 TL " + " ".join(
        "(" + ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj T*" for ln in lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R "
            "/Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(body)} >>\nstream\n{body}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


# ---------- The page ----------

def _paste(c, text=STATEMENT):
    return c.post("/trades/statement", data={"csrf": token(c), "statement_text": text})


def _fields(page):
    """The statement table's fields as the browser would send them: inputs, and each select's chosen option."""
    import re
    data = {}
    for tag in re.findall(r'<input [^>]*>', page):
        name, value = re.search(r'name="([^"]*)"', tag), re.search(r'value="([^"]*)"', tag)
        if name and value and re.fullmatch(r'n|t-\d+-\w+', name.group(1)):
            data[name.group(1)] = value.group(1)
    for name, body in re.findall(r'<select name="(t-\d+-\w+)">(.*?)</select>', page, re.S):
        chosen = re.search(r'<option value="([^"]*)" selected>', body)
        data[name] = chosen.group(1) if chosen else ""
    return data


def _add(c, page, picks, **changes):
    data = {"csrf": token(c), **_fields(page), **changes}
    data.update({f"pick-{i}": "1" for i in picks})
    return c.post("/trades/statement/add", data=data)


def test_pasting_a_statement_lists_its_trades_and_saves_nothing(app, db_path):
    c = signed_up(app)
    page = _paste(c).get_data(as_text=True)
    assert "2 SGX trades found" in page and "Set aside (2)" in page and "Bought 100 D05" in page
    assert saved(db_path) == []


def test_ticked_trades_are_added_oldest_first_through_the_normal_checks(app, db_path):
    c = signed_up(app)
    r = _add(c, _paste(c).get_data(as_text=True), [0, 1])
    assert r.status_code == 302 and "statement_added=2" in r.headers["Location"]
    rows = saved(db_path)
    assert [(t["side"], t["quantity"], t["fees"]) for t in rows] == [("BUY", 100, 6.24), ("SELL", 40, 5.10)]


def test_a_trade_that_fails_the_checks_is_reported_not_added(app, db_path):
    c = signed_up(app)
    r = _add(c, _paste(c).get_data(as_text=True), [1])          # the sell alone: no shares held yet
    assert r.status_code == 422 and "These couldn't be added" in r.get_data(as_text=True)
    assert saved(db_path) == []


def test_a_trade_you_already_have_is_unticked(app):
    c = signed_up(app)
    add(c, ticker="D05.SI", date="2025-03-07", quantity="100", price="35.20")
    page = _paste(c).get_data(as_text=True)
    assert "You already have this trade" in page
    assert 'name="pick-0" value="1">' in page                    # shown, but not ticked


def test_bad_uploads_and_other_brokers_are_refused_with_a_reason(app):
    c = signed_up(app)
    r = c.post("/trades/statement", data={"csrf": token(c), "statement": (io.BytesIO(b"hello"), "statement.pdf")},
               content_type="multipart/form-data")
    assert r.status_code == 422 and "couldn&#39;t be read as a statement" in r.get_data(as_text=True)
    assert "moomoo and IBKR statements so far" in _paste(c, "Tiger statement Trades - Securities").get_data(as_text=True)


def test_statements_need_a_login_and_the_form_token(app):
    assert app.test_client().post("/trades/statement", data={"statement_text": STATEMENT}).status_code in (302, 400)
    c = signed_up(app)
    assert c.post("/trades/statement", data={"csrf": "wrong", "statement_text": STATEMENT}).status_code == 400


def test_the_statement_is_never_stored(app, db_path):
    c = signed_up(app)
    _paste(c)
    conn = db.get_connection(db_path)
    for t in db.tables(conn):
        for row in conn.execute(f"SELECT * FROM {t}").fetchall():          # noqa: S608  (test only)
            assert not any(isinstance(v, str) and ("99999999" in v or "Ann Tan" in v) for v in row), t
    conn.close()


# ---------- The monthly reminder ----------

def _uid(db_path, email="ann@example.com"):
    conn = db.get_connection(db_path)
    uid = db.get_user_by_email(conn, email)["id"]
    return conn, uid


def test_the_reminder_is_only_for_people_who_use_statements(app, db_path):
    c = signed_up(app)
    conn, uid = _uid(db_path)
    assert statements.reminder(conn, uid, date(2026, 12, 5)) is None             # never used a statement
    add(c, note="From a moomoo statement")
    assert statements.reminder(conn, uid, date(2026, 12, 5)) == {"broker": "moomoo", "month": "November", "key": "2026-12"}
    assert statements.reminder(conn, uid, date(2026, 12, 2)) is None             # too early: not out yet
    assert statements.reminder(conn, uid, date(2027, 1, 4))["month"] == "December"
    conn.close()


def test_reading_a_statement_or_not_this_month_hides_it_until_next_month(app, db_path, monkeypatch):
    import sgtime
    monkeypatch.setattr(sgtime, "today", lambda: date(2026, 12, 5))
    c = signed_up(app)
    add(c, note="From a moomoo statement")
    assert "statement for November should be out" in c.get("/portfolio").get_data(as_text=True)
    r = c.post("/statement-reminder/off", data={"csrf": token(c, "/portfolio"), "next": "/portfolio"})
    assert r.headers["Location"].endswith("/portfolio")
    assert "should be out" not in c.get("/portfolio").get_data(as_text=True)
    conn, uid = _uid(db_path)
    assert statements.reminder(conn, uid, date(2027, 1, 4)) is not None          # back next month
    with conn:
        conn.execute("UPDATE users SET statement_reminder_off = NULL")
        conn.execute("INSERT INTO security_log (user_id, event, at) VALUES (?, 'statement_read', '2026-12-04T09:00:00')",
                     (uid,))
    assert statements.reminder(conn, uid, date(2026, 12, 5)) is None             # this month's already read
    conn.close()


def test_the_reminder_never_sends_you_off_site_and_skips_the_demo(app, db_path, monkeypatch):
    import sgtime
    monkeypatch.setattr(sgtime, "today", lambda: date(2026, 12, 5))
    c = signed_up(app)
    add(c, note="From a moomoo statement")
    r = c.post("/statement-reminder/off", data={"csrf": token(c, "/portfolio"), "next": "https://evil.example/"})
    assert r.headers["Location"].endswith("/portfolio")
    assert "should be out" not in c.get("/demo").get_data(as_text=True)


# ---------- The fix-up table: change, untick or type in trades before adding ----------

def test_a_found_trade_can_be_changed_before_it_is_added(app, db_path):
    c = signed_up(app)
    r = _add(c, _paste(c).get_data(as_text=True), [0], **{"t-0-price": "35.10", "t-0-fees": "6.00"})
    assert r.status_code == 302
    assert [(t["price"], t["fees"]) for t in saved(db_path)] == [(35.10, 6.00)]


def test_a_trade_the_reader_missed_can_be_typed_in_alongside(app, db_path):
    c = signed_up(app)
    page = _paste(c).get_data(as_text=True)
    assert "Missing one? Type it in here" in page and 'name="t-2-kind" value="typed"' in page
    r = _add(c, page, [0], **{"t-2-ticker": "ES3.SI", "t-2-side": "BUY", "t-2-date": "2025-03-12",
                              "t-2-quantity": "300", "t-2-price": "3.60"})
    assert r.status_code == 302 and "statement_added=2" in r.headers["Location"]
    assert sorted(t["ticker"] for t in saved(db_path)) == ["D05.SI", "ES3.SI"]


def test_empty_typed_rows_are_skipped_and_nothing_at_all_says_so(app, db_path):
    c = signed_up(app)
    page = c.get("/trades?by_hand=1").get_data(as_text=True)
    assert page.count('value="typed"') == 5 and "Type in the SGX trades from your statement" in page
    r = _add(c, page, [])
    assert r.status_code == 422 and "Nothing was ticked or typed in" in r.get_data(as_text=True)
    assert saved(db_path) == []


def test_typing_in_trades_by_hand_for_any_broker(app, db_path):
    c = signed_up(app)
    page = c.get("/trades?by_hand=1").get_data(as_text=True)
    r = _add(c, page, [], **{"t-0-ticker": "D05.SI", "t-0-date": "2025-03-07", "t-0-quantity": "100",
                             "t-0-price": "35.20", "t-0-fees": "6.24",
                             "t-1-ticker": "D05.SI", "t-1-side": "SELL", "t-1-date": "2025-03-20",
                             "t-1-quantity": "40", "t-1-price": "36.50"})
    assert r.status_code == 302
    assert [(t["side"], t["quantity"]) for t in saved(db_path)] == [("BUY", 100), ("SELL", 40)]


def test_a_row_that_fails_stays_in_the_table_with_its_reason_and_values(app, db_path):
    c = signed_up(app)
    page = c.get("/trades?by_hand=1").get_data(as_text=True)
    r = _add(c, page, [], **{"t-0-ticker": "D05.SI", "t-0-date": "2025-03-07", "t-0-quantity": "100",
                             "t-0-price": "35.20",
                             "t-1-ticker": "ES3.SI", "t-1-date": "2025-03-08", "t-1-quantity": "300",
                             "t-1-price": "3.60"})                     # 8 Mar 2025 is a Saturday
    body = r.get_data(as_text=True)
    assert r.status_code == 422 and "1 added" in body and "ES3 on 8 Mar 2025" in body and "Saturday" in body
    assert 'value="300"' in body and 'value="100"' not in body      # the added one is gone, the failed one kept
    assert [t["ticker"] for t in saved(db_path)] == ["D05.SI"]


def test_a_statement_that_cant_be_read_offers_the_table_instead(app):
    c = signed_up(app)
    body = _paste(c, "Tiger statement Trades - Securities").get_data(as_text=True)
    assert "moomoo and IBKR statements so far" in body and body.count('value="typed"') == 5
