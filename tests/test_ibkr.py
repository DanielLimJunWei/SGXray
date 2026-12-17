"""Add trades from an IBKR CSV (src/ibkr.py): an Activity Statement or a Flex Query. Every file here is made up in the
layout IBKR documents; no real statement or anyone's numbers are ever in the tests."""

import io
from datetime import date

import db
import ibkr
import statements
from test_statements import _add
from test_trades import app, db_path, downloads, saved, signed_up, token  # noqa: F401  (fixtures)

INSTRUMENTS = [{"ticker": "D05.SI"}, {"ticker": "ES3.SI"}]
TODAY = date(2025, 4, 1)

ACTIVITY = """Statement,Header,Field Name,Field Value
Statement,Data,BrokerName,Interactive Brokers LLC
Statement,Data,Title,Activity Statement
Account Information,Header,Field Name,Field Value
Account Information,Data,Name,Ann Tan
Account Information,Data,Account,U9999999
Trades,Header,DataDiscriminator,Asset Category,Currency,Symbol,Date/Time,Quantity,T. Price,C. Price,Proceeds,Comm/Fee,Basis,Realized P/L,MTM P/L,Code
Trades,Data,Order,Stocks,SGD,D05,"2025-03-07, 10:15:02",100,35.2,35.3,-3520,-6.24,3526.24,0,10,O
Trades,Data,Order,Stocks,SGD,ES3,"2025-03-12, 09:30:00",1000,3.6,3.61,-3600,-5.5,3605.5,0,10,O
Trades,Data,Order,Stocks,SGD,D05,"2025-03-20, 14:01:55",-40,36.5,36.4,1460,-5.1,-1410.5,44.4,4,C
Trades,SubTotal,,Stocks,SGD,D05,,60,,,,,,,,
Trades,Data,Order,Stocks,USD,AAPL,"2025-03-06, 22:44:10",8,175,176,-1400,-1,1401,0,8,O
Trades,Data,Order,Equity and Index Options,SGD,D05 250418C36,"2025-03-11, 11:00:00",1,0.5,0.4,-50,-2,52,0,-10,O
Trades,Total,,,,,,,,,,,,,,
Open Positions,Header,DataDiscriminator,Asset Category,Currency,Symbol,Quantity
Open Positions,Data,Summary,Stocks,SGD,Z74,500
"""

FLEX = """ClientAccountID,CurrencyPrimary,AssetClass,Symbol,Description,ListingExchange,TradeDate,Quantity,TradePrice,IBCommission,Buy/Sell,Open/CloseIndicator,LevelOfDetail,IBOrderID
U9999999,SGD,STK,D05,DBS GROUP HOLDINGS LTD,SGX,20250307,60,35.2,-3.74,BUY,O,EXECUTION,111
U9999999,SGD,STK,D05,DBS GROUP HOLDINGS LTD,SGX,20250307,40,35.25,-2.50,BUY,O,EXECUTION,111
U9999999,SGD,STK,D05,DBS GROUP HOLDINGS LTD,SGX,20250310,-10,36,-1.00,SELL,O,EXECUTION,112
U9999999,SGD,STK,C6L,SINGAPORE AIRLINES LTD,SGX,20250314,100,6.5,-3.00,BUY,O,EXECUTION,113
"""


def read(text):
    return statements.read(text, INSTRUMENTS, TODAY)


# ---------- Reading ----------

def test_an_activity_statement_gives_its_sgx_trades_with_fees():
    st = read(ACTIVITY)
    assert st.broker == "IBKR" and not st.problem
    assert [t.values for t in st.trades] == [
        {"ticker": "D05.SI", "side": "BUY", "date": "2025-03-07", "quantity": "100", "price": "35.20", "fees": "6.24",
         "note": "From an IBKR statement"},
        {"ticker": "ES3.SI", "side": "BUY", "date": "2025-03-12", "quantity": "1000", "price": "3.60", "fees": "5.50",
         "note": "From an IBKR statement"},
        {"ticker": "D05.SI", "side": "SELL", "date": "2025-03-20", "quantity": "40", "price": "36.50", "fees": "5.10",
         "note": "From an IBKR statement"}]
    assert st.trades[0].when == "7 Mar 2025, 10:15"


def test_us_shares_options_and_other_sections_are_set_aside_or_skipped():
    st = read(ACTIVITY)
    aside = dict(st.set_aside)
    assert "not on SGX" in aside["Bought 8 AAPL (USD) on 6 Mar 2025"]
    assert any("not a stock" in why for what, why in st.set_aside if "D05 250418C36" in what)
    assert "Z74" not in {t.symbol for t in st.trades}                       # positions aren't trades


def test_a_flex_query_joins_fills_and_sets_aside_short_sales():
    st = read(FLEX)
    d05 = [t for t in st.trades if t.symbol == "D05"]
    assert len(d05) == 1
    assert d05[0].values["quantity"] == "100" and d05[0].values["price"] == "35.22" and d05[0].values["fees"] == "6.24"
    assert any("Filled in 2 parts" in n for n in d05[0].notes)
    assert any("short sale" in why for _, why in st.set_aside)
    c6l = next(t for t in st.trades if t.symbol == "C6L")
    assert not c6l.known and c6l.name == "SINGAPORE AIRLINES LTD"


def test_flex_columns_in_any_order_and_dates_in_any_safe_format():
    text = ("TradePrice,Quantity,Symbol,TradeDate,CurrencyPrimary,ListingExchange,Buy/Sell,IBCommission\n"
            "35.2,100,D05,2025-03-07,SGD,SGX,BUY,-6.24\n"
            "36.5,-40,D05,20/03/2025,SGD,SGX,SELL,-5.10\n"
            "36.0,-10,D05,03/04/2025,SGD,SGX,SELL,-1\n")
    st = read(text)
    assert [(t.values["side"], t.values["date"]) for t in st.trades] == [("BUY", "2025-03-07"), ("SELL", "2025-03-20")]
    assert any("could be read two ways" in why for _, why in st.set_aside)  # 3 April or 4 March?


def test_orders_are_kept_when_fills_are_listed_too():
    text = FLEX.replace("EXECUTION,111\nU9999999,SGD,STK,D05,DBS GROUP HOLDINGS LTD,SGX,20250307,40,35.25,-2.50,BUY,O,"
                        "EXECUTION,111", "EXECUTION,111\nU9999999,SGD,STK,D05,DBS GROUP HOLDINGS LTD,SGX,20250307,100,"
                        "35.22,-6.24,BUY,O,ORDER,111")
    st = read(text)
    assert [(t.symbol, t.values["quantity"]) for t in st.trades] == [("D05", "100"), ("C6L", "100")]


def test_a_pdf_statement_or_a_file_without_trades_says_what_to_download():
    assert "as CSV" in read("Interactive Brokers, Activity Statement, Net Asset Value").problem
    assert "couldn't find any trades" in read(ACTIVITY.split("Trades,Header")[0] + "Trades,Header,Symbol,Quantity,"
                                              "T. Price,Date/Time\n").problem


def test_nothing_from_the_account_part_is_read():
    st = read(ACTIVITY)
    text = repr([t.values for t in st.trades]) + repr(st.set_aside) + repr([t.name for t in st.trades])
    assert "U9999999" not in text and "Ann Tan" not in text


def test_a_csv_upload_is_decoded_and_binary_is_refused():
    assert statements.csv_text(ACTIVITY.encode("utf-8-sig")).startswith("Statement,Header")
    assert statements.csv_text(b"\x00\x01binary") is None
    assert ibkr.looks_like(ACTIVITY) and ibkr.looks_like(FLEX) and not ibkr.looks_like("moomoo Monthly Statement")


# ---------- The page ----------

def _upload(c, text=ACTIVITY, name="U9999999_activity.csv"):
    return c.post("/trades/statement", data={"csrf": token(c), "statement": (io.BytesIO(text.encode()), name)},
                  content_type="multipart/form-data")


def test_uploading_an_ibkr_csv_lists_its_trades_and_adds_the_ticked_ones(app, db_path):
    c = signed_up(app)
    page = _upload(c).get_data(as_text=True)
    assert "3 SGX trades found" in page and "Set aside (2)" in page
    assert saved(db_path) == []
    r = _add(c, page, [0, 1, 2])
    assert r.status_code == 302 and "statement_added=3" in r.headers["Location"]
    assert [(t["side"], t["quantity"], t["fees"]) for t in saved(db_path)] == [("BUY", 100, 6.24), ("BUY", 1000, 5.5),
                                                                                ("SELL", 40, 5.1)]


def test_the_monthly_reminder_names_ibkr_for_ibkr_users(app, db_path):
    c = signed_up(app)
    _add(c, _upload(c).get_data(as_text=True), [0])
    conn = db.get_connection(db_path)
    uid = db.get_user_by_email(conn, "ann@example.com")["id"]
    with conn:
        conn.execute("DELETE FROM security_log WHERE event = 'statement_read'")
    assert statements.reminder(conn, uid, date(2026, 12, 5))["broker"] == "IBKR"
    conn.close()
