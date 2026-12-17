"""SGXray web app (Flask).

Flask turns Python functions into web pages: each @app.route says "when someone opens this
address, run this function", and the function fills an HTML template (in templates/) with
numbers from the same src/ modules the command line uses. So the website and the tests
always agree.

Run it on your computer (debug mode reloads when you save a file):

    python -m flask --app app run --debug

then open http://127.0.0.1:5000
"""

import os
import secrets
import sys
from datetime import date, timedelta
from functools import wraps
from pathlib import Path

import pandas as pd
from flask import (Flask, abort, jsonify, current_app, g, redirect, render_template, request, send_from_directory,
                   session, url_for)

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))      # let the app import db, portfolio, ... from src/

import allocation  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import fmt  # noqa: E402
import glossary  # noqa: E402
from explain import (Explanation, explain_allocation, explain_dividends_received, explain_risk, explain_forecast, explain_holdings,  # noqa: E402
                     explain_income_by_year,
                     explain_performance, explain_periods, explain_sold, explain_stock_chart,
                     explain_total_return, explain_trades, explain_two_returns, explain_value_chart, explain_worth,
                     explain_yields)
from history import period_returns, time_weighted, value_history  # noqa: E402
import insights  # noqa: E402
from importer import DEMO_EMAIL  # noqa: E402
from income import by_year, forecast, portfolio_yield, yields  # noqa: E402
from income import calendar as income_calendar  # noqa: E402
import lessons  # noqa: E402
import news  # noqa: E402
import plans  # noqa: E402
import practice  # noqa: E402
import readiness  # noqa: E402
import ratelimit  # noqa: E402
import risk  # noqa: E402
import sgtime  # noqa: E402
import stories  # noqa: E402
import lookup  # noqa: E402
import pricesource  # noqa: E402
import statements  # noqa: E402
import tradeemail  # noqa: E402
import mailer  # noqa: E402
from performance import compare, per_stock  # noqa: E402
from portfolio import positions, summary  # noqa: E402
from stocks import stock_history  # noqa: E402
import trades  # noqa: E402
import checkin  # noqa: E402
import feedback as feedback_mod  # noqa: E402
import goals as goals_mod  # noqa: E402
import reits  # noqa: E402
import film  # noqa: E402
import updater  # noqa: E402
import whatif  # noqa: E402


def create_app(db_path=None):
    """Builds the app. Tests pass their own temporary database; normally it's data/sgxray.db."""
    problem = pricesource.startup_problem(live=os.environ.get("SGXRAY_HTTPS") == "1")
    if problem:
        raise RuntimeError(problem)              # e.g. the live site set to Yahoo, or a provider with no key
    app = Flask(__name__)
    app.config["DB_PATH"] = db_path
    app.config.update(
        SECRET_KEY=_secret_key(app),                 # signs the session cookie so it can't be forged
        SESSION_COOKIE_HTTPONLY=True,                # page scripts can't read the cookie (stops script theft)
        SESSION_COOKIE_SAMESITE="Lax",               # other websites can't send it along with their forms
        SESSION_COOKIE_SECURE=os.environ.get("SGXRAY_HTTPS") == "1",   # HTTPS only, on the live site
        PERMANENT_SESSION_LIFETIME=timedelta(days=7),
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,          # refuse uploads over 2 MB
        MARKET_DOWNLOAD=trades.download_market_data, # tests swap in a fake, so they never use the internet
        TICKER_LOOKUP=lookup.info,              # the same for looking up a new SGX code
        SEND_EMAIL=mailer.send,                       # tests swap in a fake inbox
        EMAIL_IN_BACKGROUND=True,                     # so a real account doesn't answer slower than a made-up one
        # w420: ask new accounts to confirm their email, only when emails can actually go out (an email service, or
        # the dev outbox on your own computer). On the live site before the email service, it's off: no reminder,
        # and no unconfirmed account is ever cleaned up, since nobody could have confirmed.
        CONFIRM_EMAILS=mailer.configured() or not mailer.live(),
    )
    # Behind a hosting proxy (Render), every request arrives FROM the proxy, so without this every visitor would
    # share one network address: 20 wrong logins by anyone would lock everyone out, and 5 sign-ups an hour would
    # be the whole site's limit (audit 4). SGXRAY_PROXIES = how many proxies sit in front (1 on Render). Only that
    # many hops of X-Forwarded-For are trusted, so a visitor can't type in a fake address to dodge the limits; off
    # (0) on your own computer, where the header is ignored completely. The Host header is never trusted.
    hops = int(os.environ.get("SGXRAY_PROXIES", "0") or 0)
    if hops > 0:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=0, x_port=0, x_prefix=0)

    conn = db.get_connection(db_path)       # make sure the tables exist once, at start-up
    db.init_db(conn)
    db.prune(conn)                          # and delete what's past its keep-by date
    if app.config["CONFIRM_EMAILS"]:
        db.prune_unconfirmed(conn)          # empty accounts never confirmed in a week: bots and mistyped emails
    conn.close()

    _add_filters(app)
    app.jinja_env.globals.update(film_shape=film.shape)      # each login board's little chart
    app.jinja_env.globals.update(glossary=glossary.TERMS, glossary_entry=glossary.entry,
                                 term_button=glossary.button)   # tap-a-term
    app.teardown_appcontext(_close_db)
    app.before_request(_load_user_and_check_csrf)
    app.after_request(_security_headers)
    app.context_processor(_lesson_spot)             # "See it in the demo" from a lesson: the highlight and its panel
    app.context_processor(lambda: {"current_user": g.get("user"), "csrf_token": _csrf_token,
                                   "csp_nonce": g.get("csp_nonce", ""), "today": sgtime.today().isoformat(),
                                   "minutes": auth.RESET_MINUTES, "price_source": pricesource.name(),
                                   "news_on": news.is_on(), "confirm_due": _confirm_due(),
                                   "statement_due": _statement_due()})

    if updater.enabled():
        updater.start(db_path)          # new closing prices arrive by themselves after about 5:45pm (w410)

    @app.get("/healthz")
    def healthz():
        """For Render: "ok" if the app is running and can reach its database, else 503, so a broken new version is
        never switched to and a stuck one is restarted. Says nothing else: no versions, counts or settings."""
        try:
            get_db().execute("SELECT 1").fetchone()
        except Exception:                                   # noqa: BLE001  any database failure is "not healthy"
            current_app.logger.exception("health check: database unreachable")
            return "database unreachable", 503, {"Content-Type": "text/plain; charset=utf-8"}
        return "ok", 200, {"Content-Type": "text/plain; charset=utf-8"}

    @app.get("/prices/latest")
    def prices_latest():
        """A label that changes whenever new closing prices are saved, e.g. {"version": "2026-11-12/6043"}. Open portfolio pages
        ask this every couple of minutes (static/js/live.js) and update themselves when it changes. It
        carries no personal data, so it needs no login."""
        # Every open page asks this, so the answer is worked out at most every 30 seconds per server process
        # instead of adding up the whole prices table each time. "next": seconds until it's worth asking again
        # (2 minutes while a close is due, else until about 5:45pm on the next trading day, at most 6 hours).
        import time
        cache, now = app.extensions.setdefault("sgxray_prices", {}), time.monotonic()
        if cache.get("until", 0) <= now:
            conn = get_db()
            cache.update(version=updater.prices_version(conn), next=updater.seconds_to_next_close(conn), at=now,
                         until=now + 30)
        wait = max(0, cache["next"] - int(now - cache["at"]))
        response = jsonify(version=cache["version"], next=min(max(wait, 120), 6 * 3600))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/")
    def home():
        return render_template("home.html", account_deleted=session.pop("account_deleted", False))

    @app.get("/demo")
    def demo():
        """The sample portfolio: anyone can look, nobody can change it (GET only)."""
        user = db.get_user_by_email(get_db(), DEMO_EMAIL)
        return _portfolio_page(user["id"] if user else None, mode="demo")

    # ---------- Learn: the "Before you invest" lesson path (w313) ----------
    # Open to everyone, logged in or not. Logged in, finished lessons are saved to your account;
    # logged out, static/js/learn.js remembers them in this browser only.

    @app.get("/learn")
    def learn():
        done = db.lessons_read(get_db(), g.user["id"]) if g.get("user") else set()
        ready = [x for x in lessons.LESSONS if x.ready]
        first_unread = next((x for x in ready if x.slug not in done), None)
        return render_template("learn/index.html", lessons=lessons.LESSONS, done=done,
                               read_count=sum(1 for x in lessons.LESSONS if x.slug in done),
                               first_unread=first_unread)

    @app.get("/learn/<slug>")
    def lesson(slug):
        item = lessons.get(slug) or abort(404)
        conn = get_db()
        facts = lessons.facts_for(conn, item.slug)          # the demo's live numbers for its "In the demo" box
        done = db.lessons_read(conn, g.user["id"]) if g.get("user") else set()
        return render_template(f"learn/{item.slug}.html", lesson=item, total=len(lessons.LESSONS),
                               next=lessons.next_lesson(item), done=item.slug in done, **facts)

    @app.post("/learn/<slug>/done")
    def lesson_done(slug):
        """"Done, next lesson": saved to your account if you're logged in, then on to the next one."""
        item = lessons.get(slug) or abort(404)
        if g.get("user"):
            db.mark_lesson_read(get_db(), g.user["id"], item.slug)
        nxt = lessons.next_lesson(item)
        return redirect(url_for("lesson", slug=nxt.slug) if nxt else url_for("ready"))

    @app.route("/learn/ready", methods=["GET", "POST"])
    def ready():
        """"Am I ready to start?" (w321). The answers are personal, so nothing is saved: they arrive in the
        POST body (never the address, so not in history or server logs), the result is shown once, and they're
        gone. No database write, no security-log event."""
        conn = get_db()
        demo_uid = lessons.demo_user_id(conn)
        dip = lessons.biggest_dip(conn, demo_uid) if demo_uid else None     # the "a fall" question uses the demo's
        fall = "%.0f%%" % (-dip["fall_pct"] * 100) if dip else "15%"
        answers = readiness.answers_from(request.form) if request.method == "POST" else {}
        return render_template("learn/ready.html", questions=readiness.QUESTIONS, fall=fall, dip=dip,
                               result=readiness.check(answers) if request.method == "POST" else None,
                               chosen=answers)

    # ---------- Market today: the day's Singapore business headlines ----------
    # Open to everyone. Logged in, the story cards also say which stocks you own (from the session's user id,
    # never the address), so the page is never cached by the browser (see _security_headers).

    @app.get("/news")
    def market_today():
        conn = get_db()
        uid = g.user["id"] if g.get("user") else None
        owned = stories.holdings(conn, uid)
        twin = conn.execute("SELECT id FROM users WHERE practice_of = ?", (uid,)).fetchone() if uid else None
        practice_owned = stories.holdings(conn, twin["id"]) if twin else {}
        items = stories.build(conn, news.recent(conn, limit=80), owned, practice_owned)
        groups = {"all": items, "mine": stories.mine(items, owned)}
        tabs = [("all", "All"), ("mine", "Your stocks")]      # logged out, "Your stocks" asks you to log in
        show = request.args.get("show", "all")
        show = show if show in dict(tabs) else "all"       # only a known tab, whatever the address says
        day_ago = (_sgt_now() - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M")
        todays = [it for it in items if it["published"] >= day_ago]      # the last 24 hours, not since midnight
        names = {r["ticker"]: r["name"] for r in db.get_instruments(conn)}
        most = [{"ticker": t, "code": t.removesuffix(".SI"), "name": names.get(t, t), "count": n,
                 "move": news.day_move(conn, t), "owned": t in owned}
                for t, n in news.most_mentioned(todays or items)]
        return render_template("news.html", feed=groups[show], show=show, tabs=tabs,
                               counts={k: len(v) for k, v in groups.items()}, owned=owned,
                               most=most, most_today=bool(todays), since=news.window_words(), news_on=news.is_on(),
                               checked=news.last_checked(conn))

    # ---------- Practice portfolio (w320) ----------
    # Pretend trades at real SGX prices. They belong to the account's hidden "practice twin", found from the
    # logged-in user's id in the session (never from the address), so nobody can reach anyone else's.

    def _twin():
        return db.practice_user(get_db(), g.user["id"])

    @app.get("/practice")
    @login_required
    def practice_page():
        twin = _twin()
        return _portfolio_page(twin["id"], mode="practice", cash=practice.cash(get_db(), twin["id"]),
                               start_cash=practice.START_CASH)

    @app.route("/practice/trades", methods=["GET", "POST"])
    @login_required
    def practice_trades():
        conn, twin = get_db(), _twin()
        problems, values = None, {"side": "BUY"}
        if request.method == "POST":
            tid, problems = practice.place(conn, twin, request.form, current_app.config["MARKET_DOWNLOAD"])
            if not problems:
                db.log_security_event(conn, "practice_trade", g.user["id"], request.remote_addr)
                return redirect(url_for("practice_trades", saved=tid))
            values = {"ticker": request.form.get("ticker", "")[:16], "side": request.form.get("side", "BUY")[:4],
                      "quantity": request.form.get("quantity", "")[:12], "note": request.form.get("note", "")[:300]}
        return _practice_trades_page(conn, twin, values, problems), (422 if problems else 200)

    @app.post("/practice/fees")
    @login_required
    def practice_fees():
        conn, twin = get_db(), _twin()
        if request.form.get("typical") == "1":
            db.set_practice_fees(conn, twin["id"], None, None)
            return redirect(url_for("practice_trades", fees="typical"))
        rate, minimum, problem = practice.fee_problem(request.form.get("rate", ""), request.form.get("minimum", ""))
        if problem:
            return _practice_trades_page(conn, twin, {"side": "BUY"}, None, fee_error=problem), 422
        db.set_practice_fees(conn, twin["id"], rate, minimum)
        return redirect(url_for("practice_trades", fees="saved"))

    @app.route("/practice/reset", methods=["GET", "POST"])
    @login_required
    def practice_reset():
        """GET asks "are you sure?"; only the POST from that page deletes the practice trades."""
        conn, twin = get_db(), _twin()
        if request.method == "GET":
            return render_template("practice_reset.html", count=db.count_trades(conn, twin["id"]))
        db.delete_all_trades(conn, twin["id"])
        db.log_security_event(conn, "practice_reset", g.user["id"], request.remote_addr)
        return redirect(url_for("practice_trades", reset=1))

    @app.post("/practice/trades/<int:trade_id>/undo")
    @login_required
    def practice_undo(trade_id):
        """Undoes a practice trade, only until that stock's next closing price arrives (practice.undoable)."""
        conn, twin = get_db(), _twin()
        trade = db.get_trade(conn, twin["id"], trade_id) or abort(404)
        problem = practice.undo_problem(conn, twin["id"], trade)
        if problem:
            return _practice_trades_page(conn, twin, {"side": "BUY"}, [problem]), 422
        db.delete_trade(conn, twin["id"], trade_id)
        db.log_security_event(conn, "practice_undo", g.user["id"], request.remote_addr)
        return redirect(url_for("practice_trades", undone=1))

    @app.post("/practice/trades/<int:trade_id>/note")
    @login_required
    def practice_note(trade_id):
        return _save_note(_twin()["id"], trade_id, {"trades": "practice_trades", "portfolio": "practice_page"})

    @app.post("/trades/<int:trade_id>/note")
    @login_required
    def trade_note(trade_id):
        return _save_note(g.user["id"], trade_id, {"trades": "trades_page", "portfolio": "portfolio"})

    def _save_note(owner_id, trade_id, places):
        """Edit note in place: changes only the note, for real and practice trades alike. owner_id comes from
        the session (the user, or their practice twin), never the form, so another person's trade is a 404.
        Back goes to one of two fixed pages, never an address from the form."""
        conn = get_db()
        db.get_trade(conn, owner_id, trade_id) or abort(404)
        endpoint = places.get(request.form.get("back"), places["trades"])
        note = trades.clean_note(request.form.get("note", ""))
        if len(note) > trades.NOTE_MAX:
            return redirect(url_for(endpoint, note="long"))
        db.set_note(conn, owner_id, trade_id, note)
        db.log_security_event(conn, "note_edited", g.user["id"], request.remote_addr)
        return redirect(url_for(endpoint, note="saved" if note else "cleared"))

    def _practice_trades_page(conn, twin, values, problems, fee_error=None, lookup_error=None, lookup_code=None):
        names = {r["ticker"]: r["name"] for r in db.get_instruments(conn)}
        rows = [{**dict(t), "name": names.get(t["ticker"], ""), "undoable": practice.undoable(conn, t)}
                for t in db.get_trades(conn, twin["id"])]
        rows.reverse()
        rate, minimum, typical = practice.fee_settings(twin)
        prices = {tk: db.latest_close(conn, tk) for tk in names}
        tickers = _tickers(conn)                      # every stock the real trade form has; prices come when you trade
        added = request.args.get("added", "")
        added = {"ticker": added, "name": names[added]} if added in names else None   # only a ticker that's really listed
        if added and request.method == "GET":
            values = {**values, "ticker": added["ticker"]}
        return render_template("practice_trades.html", values=values, problems=problems,
                               tickers=tickers, prices=prices, cash=practice.cash(conn, twin["id"]),
                               start_cash=practice.START_CASH, rate=rate, minimum=minimum, typical=typical,
                               example=practice.fee(1000, rate, minimum), fee_error=fee_error,
                               saved=request.args.get("saved", type=int), reset=request.args.get("reset") == "1",
                               fees_note=request.args.get("fees", ""), trades_ex=explain_trades(rows),
                               added=added, lookup_error=lookup_error, lookup_code=lookup_code,
                               undone=request.args.get("undone") == "1", note_flash=request.args.get("note", ""),
                               next_update=updater.next_update(), **_stock_filter(rows, names))

    @app.get("/portfolio")
    @login_required
    def portfolio():
        """Your own portfolio. Only ever g.user's trades: the id comes from the signed session, never the URL."""
        return _portfolio_page(g.user["id"], mode="own")

    # ---------- Your trades: add, change, delete ----------
    # Every query below has the logged-in user's id in it, taken from the session. A trade id in the
    # address that isn't yours is treated exactly like one that doesn't exist (404), so nobody can
    # see or change someone else's trades by editing the number.

    @app.route("/trades", methods=["GET", "POST"])
    @login_required
    def trades_page():
        conn, uid = get_db(), g.user["id"]
        if request.method == "GET":
            by_hand = _typed_rows(TYPED_ROWS_ALONE) if request.args.get("by_hand") == "1" else None
            return _trades_page(conn, uid, values={"side": "BUY", "date": sgtime.today().isoformat()},
                                statement_rows=by_hand)
        values = trades.form_values(request.form)
        trade, problems = trades.check(conn, uid, values)
        if problems:
            return _trades_page(conn, uid, values=values, problems=problems), 422
        tid = db.add_trade(conn, uid, trade["ticker"], trade["trade_date"], trade["side"],
                           trade["quantity"], trade["price"], trade["fees"], trade["note"])
        db.log_security_event(conn, "trade_added", uid, request.remote_addr)
        return redirect(url_for("trades_page", saved=tid, **_market_note(conn, trade)))

    @app.post("/trades/existing")
    @login_required
    def add_existing():
        """"Add a stock I already own": shares, average cost and roughly when, saved as one approximate buy."""
        conn, uid = get_db(), g.user["id"]
        values, problems = trades.existing_values(request.form)
        trade = None
        if not problems:
            trade, problems = trades.check(conn, uid, values)
        if problems:
            return _trades_page(conn, uid, values={"side": "BUY", "date": sgtime.today().isoformat()},
                                existing_problems=problems, existing_values=request.form), 422
        tid = db.add_trade(conn, uid, trade["ticker"], trade["trade_date"], "BUY", trade["quantity"], trade["price"],
                           0.0, trade["note"])
        db.mark_approx(conn, uid, tid)
        db.log_security_event(conn, "trade_added", uid, request.remote_addr)
        return redirect(url_for("trades_page", saved=tid, existing=1, **_market_note(conn, trade)))

    @app.post("/trades/email")
    @login_required
    def trade_email():
        """Upload a trade email: read in memory, never stored, and used only to fill in the trade form. Nothing is
        saved until you check it and press Save, which goes through the normal /trades checks."""
        conn, uid = get_db(), g.user["id"]
        blank = {"side": "BUY", "date": sgtime.today().isoformat()}
        key = f"email:{uid}"
        if auth.limited(conn, key, EMAILS_PER_HOUR, 60):
            return _trades_page(conn, uid, values=blank, email_error="That's a lot of emails in an hour. "
                                "Try again later, or type the trade in below."), 429
        auth.count(conn, key)
        upload = request.files.get("email")
        if upload is None or not upload.filename:
            return _trades_page(conn, uid, values=blank, email_error="Choose an email file (.eml) first."), 422
        if not upload.filename.lower().endswith(".eml"):
            return _trades_page(conn, uid, values=blank, email_error="That isn't an .eml file. In Gmail, open the "
                                "email, then ⋮ → Download message, and upload the file it saves."), 422
        reading = tradeemail.read(upload.read(), db.get_instruments(conn), sgtime.today())
        db.log_security_event(conn, "trade_email_read", uid, request.remote_addr)
        if reading.problem or reading.set_aside:
            return _trades_page(conn, uid, values=blank, email_error=reading.problem or reading.set_aside), 422
        values = {**blank, **{k: v for k, v in reading.values.items() if v}}
        return _trades_page(conn, uid, values=values, email_read=reading, email_same=_same_trade(conn, uid, values))

    @app.post("/trades/statement")
    @login_required
    def trade_statement():
        """Upload a broker statement (moomoo PDF, IBKR CSV) or paste its text: read in memory, never stored. The SGX trades found are
        listed for you to tick and add; nothing is saved here."""
        conn, uid = get_db(), g.user["id"]
        blank = {"side": "BUY", "date": sgtime.today().isoformat()}
        key = f"statement:{uid}"
        if auth.limited(conn, key, EMAILS_PER_HOUR, 60):
            return _trades_page(conn, uid, values=blank, statement_error="That's a lot of statements in an hour. "
                                "Try again later."), 429
        auth.count(conn, key)
        upload = request.files.get("statement")
        pasted = request.form.get("statement_text", "")[:statements.MAX_TEXT]
        if upload is not None and upload.filename:
            name = upload.filename.lower()
            raw = upload.read()
            text = (statements.pdf_text(raw) if name.endswith(".pdf")
                    else statements.csv_text(raw) if name.endswith(".csv") else None)
            if text is None:
                return _trades_page(conn, uid, values=blank, statement_error="That file couldn't be read as a "
                                    "statement. Upload moomoo's statement as a PDF, or IBKR's Activity Statement or "
                                    "Flex Query as a CSV, or type the trades in from it below.",
                                    statement_rows=_typed_rows(TYPED_ROWS_ALONE)), 422
        elif pasted.strip():
            text = pasted
        else:
            return _trades_page(conn, uid, values=blank, statement_error="Choose a statement file, or paste its text."), 422
        st = statements.read(text, db.get_instruments(conn), sgtime.today())
        db.log_security_event(conn, "statement_read", uid, request.remote_addr)
        if st.problem:
            return _trades_page(conn, uid, values=blank, statement_error=st.problem,
                                statement_rows=_typed_rows(TYPED_ROWS_ALONE)), 422
        return _trades_page(conn, uid, values=blank, statement=st, statement_rows=_found_rows(conn, uid, st))

    @app.post("/trades/statement/add")
    @login_required
    def trade_statement_add():
        """Adds the statement table's trades, oldest first, each through the normal checks: the ticked rows the
        reader found and any row typed in. The values come from the form (you could have changed them), so
        they're checked exactly like a trade typed in. Rows that can't be added come back with the reason."""
        conn, uid = get_db(), g.user["id"]
        rows = _rows_from_form(request.form)
        todo = sorted((r for r in rows if r["pick"] and not _row_blank(r["values"])),
                      key=lambda r: r["values"].get("date", ""))
        added, picked = 0, []
        for r in todo:
            trade, why = trades.check(conn, uid, r["values"])
            if why:
                r["problem"] = " ".join(why)
                continue
            db.add_trade(conn, uid, trade["ticker"], trade["trade_date"], trade["side"], trade["quantity"],
                         trade["price"], trade["fees"], trade["note"])
            r["added"] = True
            picked.append(trade)
            added += 1
        if added:
            db.log_security_event(conn, "trade_added", uid, request.remote_addr)
            first = {}                                   # each stock's earliest new trade: prices from then on
            for t in picked:
                first.setdefault(t["ticker"], t["trade_date"])
            for ticker, day in first.items():
                _market_note(conn, {"ticker": ticker, "trade_date": day})
        blank = {"side": "BUY", "date": sgtime.today().isoformat()}
        failed = [r for r in todo if r.get("problem")]
        if failed:
            left = [r for r in rows if not r.get("added") and not _row_blank(r["values"])]
            return _trades_page(conn, uid, values=blank, statement_added=added,
                                statement_problems=[f"{_row_name(r)}: {r['problem']}" for r in failed],
                                statement_rows=left + _typed_rows(TYPED_ROWS)), 422
        if not todo:
            return _trades_page(conn, uid, values=blank, statement_error="Nothing was ticked or typed in, so nothing "
                                "was added.", statement_rows=[r for r in rows if not _row_blank(r["values"])]
                                + _typed_rows(TYPED_ROWS)), 422
        return redirect(url_for("trades_page", statement_added=added))

    @app.post("/statement-reminder/off")
    @login_required
    def statement_reminder_off():
        """"Not this month": the reminder stays away until next month. Back to the page it was on (only this site)."""
        conn = get_db()
        with conn:
            conn.execute("UPDATE users SET statement_reminder_off = ? WHERE id = ?",
                         (sgtime.today().strftime("%Y-%m"), g.user["id"]))
        return redirect(auth.safe_next(request.form.get("next")))

    def _same_trade(conn, uid, v):
        """A trade you already have with the same stock, day, side, shares and price: likely this email again."""
        for t in db.get_trades(conn, uid):
            if (t["ticker"], t["trade_date"], t["side"], str(t["quantity"])) == (v.get("ticker"), v.get("date"),
                    v.get("side"), v.get("quantity")) and f"{t['price']:g}" == f"{float(v.get('price') or 0):g}":
                return dict(t)
        return None

    @app.route("/trades/<int:trade_id>/edit", methods=["GET", "POST"])
    @login_required
    def edit_trade(trade_id):
        conn, uid = get_db(), g.user["id"]
        old = db.get_trade(conn, uid, trade_id) or abort(404)
        if request.method == "GET":
            return render_template("trade_edit.html", trade=old, values=trades.trade_values(old), tickers=_tickers(conn))
        values = trades.form_values(request.form)
        trade, problems = trades.check(conn, uid, values, replacing=trade_id)
        if problems:
            return render_template("trade_edit.html", trade=old, values=values, tickers=_tickers(conn),
                                   problems=problems), 422
        db.update_trade(conn, uid, trade_id, trade)
        db.log_security_event(conn, "trade_edited", uid, request.remote_addr)
        return redirect(url_for("trades_page", saved=trade_id, **_market_note(conn, trade)))

    @app.route("/trades/<int:trade_id>/delete", methods=["GET", "POST"])
    @login_required
    def delete_trade(trade_id):
        """GET asks "are you sure?"; only the POST from that page deletes. No script needed."""
        conn, uid = get_db(), g.user["id"]
        trade = db.get_trade(conn, uid, trade_id) or abort(404)
        names = {r["ticker"]: r["name"] for r in db.get_instruments(conn)}
        problems = trades.check_delete(conn, uid, trade_id)
        if trade["plan_id"]:                          # deleting it alone would just be recorded again next update
            problems = ["This buy was recorded by your monthly plan, so deleting it on its own would bring it "
                        "back at the next price update. To match your bank's statement, change it instead; to "
                        "end the plan, stop or delete it under Monthly plans."]
        if request.method == "GET" or problems:
            return render_template("trade_delete.html", trade=trade, name=names.get(trade["ticker"], ""),
                                   problems=problems), (422 if problems and request.method == "POST" else 200)
        db.delete_trade(conn, uid, trade_id)
        db.log_security_event(conn, "trade_deleted", uid, request.remote_addr)
        return redirect(url_for("trades_page", deleted=1))

    # ---------- Regular savings plans (w314) ----------

    @app.post("/plans")
    @login_required
    def add_plan():
        conn, uid = get_db(), g.user["id"]
        v, problems = plans.from_form(conn, request.form)
        if problems:
            return _trades_page(conn, uid, values={"side": "BUY", "date": sgtime.today().isoformat()},
                                plan_problems=problems, plan_values=request.form), 422
        needed = trades.needs_market_data(conn, v["ticker"], v["start_month"] + "-01")
        if needed:
            current_app.config["MARKET_DOWNLOAD"](conn, needed)      # its past prices, so past months can be filled in
        pid = plans.add(conn, uid, v)
        added = plans.catch_up(conn, plans.get(conn, uid, pid))
        db.log_security_event(conn, "plan_added", uid, request.remote_addr)
        return redirect(url_for("trades_page", plan_added=added) + "#plans")

    @app.post("/plans/<int:plan_id>/stop")
    @login_required
    def stop_plan(plan_id):
        conn, uid = get_db(), g.user["id"]
        plans.get(conn, uid, plan_id) or abort(404)
        plans.stop(conn, uid, plan_id)
        db.log_security_event(conn, "plan_stopped", uid, request.remote_addr)
        return redirect(url_for("trades_page", plan_stopped=1) + "#plans")

    @app.route("/plans/<int:plan_id>/delete", methods=["GET", "POST"])
    @login_required
    def delete_plan(plan_id):
        """GET asks "are you sure?"; only the POST from that page deletes the plan and its trades."""
        conn, uid = get_db(), g.user["id"]
        plan = plans.get(conn, uid, plan_id) or abort(404)
        if request.method == "GET":
            summary_ = next(p for p in plans.for_user(conn, uid) if p["id"] == plan_id)
            names = {r["ticker"]: r["name"] for r in db.get_instruments(conn)}
            return render_template("plan_delete.html", plan=summary_, name=names.get(plan["ticker"], ""))
        plans.delete(conn, uid, plan_id)
        db.log_security_event(conn, "plan_deleted", uid, request.remote_addr)
        return redirect(url_for("trades_page", plan_deleted=1) + "#plans")


    # Feedback (s06): open to everyone, linked from every page's footer. Form token, and PER_HOUR messages an hour per
    # person or network address. Only ever saved, never emailed or shown to anyone else.
    @app.route("/feedback", methods=["GET", "POST"])
    def feedback_page():
        user = g.get("user")
        if request.method == "GET":
            return render_template("feedback.html", values={"page": feedback_mod.clean_page(request.args.get("from"))},
                                   problems=[], sent=request.args.get("sent") == "1")
        conn = get_db()
        values, problems = feedback_mod.from_form(request.form, logged_in=user is not None)
        key = "feedback:" + (f"user:{user['id']}" if user else f"ip:{request.remote_addr or '?'}")
        if not problems and auth.limited(conn, key, feedback_mod.PER_HOUR, 60):
            problems = ["That's a lot of feedback in an hour. Thank you! Try again a little later."]
        if problems:
            return render_template("feedback.html", values=values, problems=problems, sent=False), 422
        auth.count(conn, key)
        db.add_feedback(conn, user["id"] if user else None, values["page"], values["message"], values["reply_to"])
        return redirect(url_for("feedback_page", sent=1))

    # The monthly check-in (s11): one calm look at a month, from your own portfolio. ?month=YYYY-MM picks another
    # month; anything not in your history falls back to the latest complete one.
    @app.get("/check-in")
    @login_required
    def check_in():
        conn, uid = get_db(), g.user["id"]
        all_months = checkin.months(conn, uid)
        if not all_months:
            return render_template("checkin.html", r=None, months=[], month=None)
        latest = value_history(conn, uid).index[-1].date().isoformat()
        month = request.args.get("month", "")[:7]
        if month not in all_months:
            month = checkin.default_month(all_months, latest)
        r = checkin.summary(conn, uid, month)
        names = {i["ticker"]: i["name"] for i in db.get_instruments(conn)}
        return render_template("checkin.html", r=r, months=all_months, month=month, names=names,
                               ex=checkin.explain(r) if r else None, upcoming=checkin.coming_up(conn, uid),
                               goals=goals_mod.progress(conn, uid), latest=latest)

    # Goals (s16): your own goals only. Every query has your user id in it; a goal number in the address that isn't
    # yours is a 404.
    def _goals_page(conn, uid, problems=None, values=None, status=200):
        rows = goals_mod.progress(conn, uid)
        return render_template("goals.html", goals=rows, goals_ex=goals_mod.explain(rows), problems=problems or [],
                               values=values or {}, full=len(rows) >= db.GOALS_MAX, goals_max=db.GOALS_MAX,
                               next_month=goals_mod.next_month(sgtime.today()), flash=request.args.get("done")), status

    @app.get("/goals")
    @login_required
    def goals_page():
        return _goals_page(get_db(), g.user["id"])

    @app.post("/goals")
    @login_required
    def add_goal():
        conn, uid = get_db(), g.user["id"]
        values, problems = goals_mod.from_form(request.form)
        if not problems and len(db.get_goals(conn, uid)) >= db.GOALS_MAX:
            problems = [f"You have {db.GOALS_MAX} goals, the most SGXray keeps. Remove one first."]
        if problems:
            return _goals_page(conn, uid, problems, request.form, 422)
        db.add_goal(conn, uid, values["kind"], values["target"], values["by_month"], sgtime.today().isoformat())
        return redirect(url_for("goals_page", done="added"))

    @app.post("/goals/<int:goal_id>/remove")
    @login_required
    def remove_goal(goal_id):
        db.remove_goal(get_db(), g.user["id"], goal_id) or abort(404)
        return redirect(url_for("goals_page", done="removed"))

    # The "what if" calculator (s12): open to everyone, saves nothing about you. A plain GET form, so a result can be
    # bookmarked or shared. The first time anyone tries a stock from before SGXray's saved prices, its older history
    # is fetched from Yahoo once and kept (db.want_history); that's limited per person or network address.
    @app.get("/what-if")
    def what_if():
        conn = get_db()
        values, problems = whatif.from_args(conn, request.args)
        result, history_note = None, None
        if not problems:
            ticker, start = values["ticker"], values["start"]
            if whatif.needs_history(conn, ticker, start) and db.want_history(conn, ticker, f"{start}-01"):
                user = g.get("user")
                key = "history:" + (f"user:{user['id']}" if user else f"ip:{request.remote_addr or '?'}")
                if auth.limited(conn, key, whatif.DOWNLOADS_PER_HOUR, 60):
                    history_note = "later"          # the daily update will fetch it anyway (it's in history_wanted)
                else:
                    auth.count(conn, key)
                    if not current_app.config["MARKET_DOWNLOAD"](conn, [ticker]):
                        history_note = "failed"
            result = whatif.simulate(conn, ticker, values["amount"], start, values["fee_rate"] / 100, values["fee_min"])
        return render_template("what_if.html", values=values, problems=problems, r=result, history_note=history_note,
                               tickers=db.get_instruments(conn), earliest=whatif.EARLIEST,
                               this_month=sgtime.today().strftime("%Y-%m"), defaults=whatif.DEFAULT,
                               ex=whatif.explain(result) if result and result.buys else None,
                               chart=whatif.chart(result) if result and result.buys else None,
                               chart_phone=whatif.chart(result, w=400, h=300, left=66, max_years=4)
                               if result and result.buys else None,
                               name={i["ticker"]: i["name"] for i in db.get_instruments(conn)}.get(values["ticker"], "")), \
            (422 if problems else 200)

    @app.post("/trades/lookup")
    @login_required
    def lookup_ticker():
        """Adds any SGX stock, REIT or ETF to the picker, after checking it on Yahoo (w309)."""
        conn, uid = get_db(), g.user["id"]
        typed = request.form.get("code", "")[:16]
        back = "practice_trades" if request.form.get("then") == "practice" else "trades_page"   # only these two
        ticker = lookup.normalise(typed)
        if ticker is None:
            return _lookup_failed(conn, uid, typed, "An SGX code is up to 6 letters and numbers, like C6L or D05.")
        if any(r["ticker"] == ticker for r in db.get_instruments(conn)):
            return redirect(url_for(back, added=ticker))                    # already listed: just pick it
        key = f"lookup:{uid}"
        if auth.limited(conn, key, lookup.LOOKUPS_PER_HOUR, 60):
            return _lookup_failed(conn, uid, typed, "That's a lot of lookups. Try again in an hour.", 429)
        auth.count(conn, key)
        info = current_app.config["TICKER_LOOKUP"](ticker)
        if info is None:
            return _lookup_failed(conn, uid, typed, f"{pricesource.name()} couldn't be reached just now. Try again in a minute.", 503)
        found = lookup.describe(info)
        if found is None:
            return _lookup_failed(conn, uid, typed, f"We couldn't find {ticker} on SGX. Check the code: "
                                  "it's the short one, like C6L, not the company name.")
        name, type_, sector = found
        db.save_instrument(conn, ticker, name, type_, sector)
        db.log_security_event(conn, "ticker_added", uid, request.remote_addr)
        return redirect(url_for(back, added=ticker))

    def _lookup_failed(conn, uid, typed, message, status=422):
        if request.form.get("then") == "practice":
            return _practice_trades_page(conn, _twin(), {"side": "BUY"}, None, lookup_error=message,
                                         lookup_code=typed), status
        return _trades_page(conn, uid, values={"side": "BUY", "date": sgtime.today().isoformat()},
                            lookup_error=message, lookup_code=typed), status

    def _market_note(conn, trade):
        """Downloads prices first if this trade needs some (a new stock, or an earlier date).
        If the download fails the trade is still saved; the page says prices come with the next update."""
        needed = trades.needs_market_data(conn, trade["ticker"], trade["trade_date"])
        if not needed:
            return {}
        ok = current_app.config["MARKET_DOWNLOAD"](conn, needed)
        if db.get_latest_price_date(conn, trade["ticker"]) is None and trade["trade_date"] > _last_close_day():
            return {"prices": "tonight"}            # bought today: its first close doesn't exist until ~5:30pm
        return {} if ok else {"prices": "later"}

    def _trades_page(conn, uid, values, problems=None, lookup_error=None, lookup_code=None,
                     plan_problems=None, plan_values=None, existing_problems=None, existing_values=None,
                     email_read=None, email_error=None, email_same=None, statement=None,
                     statement_error=None, statement_added=None, statement_problems=None, statement_rows=None):
        names = {r["ticker"]: r["name"] for r in db.get_instruments(conn)}
        for p in conn.execute("SELECT * FROM plans WHERE user_id = ?", (uid,)).fetchall():
            plans.catch_up(conn, p)                    # any month whose close has arrived since
        rows = [{**dict(t), "name": names.get(t["ticker"], "")} for t in db.get_trades(conn, uid)]
        for r in rows:
            r["close_that_day"] = trades.price_check(conn, r)   # a price far from that day's close: likely a typo
        rows.reverse()                                          # newest first: the one you just added is on top
        # "Correct the number of shares" (holdings Change): the trade form prefilled with the difference.
        correction = None
        if request.method == "GET" and request.args.get("stock") in names and request.args.get("hold") is not None:
            correction = _correction(conn, uid, request.args["stock"], request.args.get("hold", ""), names)
            if correction and correction.get("side"):
                values = {**values, "ticker": correction["ticker"], "side": correction["side"],
                          "quantity": str(correction["qty"]), "date": sgtime.today().isoformat(),
                          "price": "", "fees": "", "note": correction["note"]}
        saved = request.args.get("saved", type=int)
        added = request.args.get("added", "")
        added = {"ticker": added, "name": names[added]} if added in names else None   # only a ticker that's really listed
        if added and request.method == "GET":
            values = {**values, "ticker": added["ticker"]}      # pick the stock that was just added
        return render_template("trades.html", trades_ex=explain_trades(rows), values=values,
                               tickers=_tickers(conn), problems=problems,
                               saved=saved, deleted=request.args.get("deleted") == "1",
                               prices_later=request.args.get("prices") == "later",
                               prices_tonight=request.args.get("prices") == "tonight", added=added,
                               lookup_error=lookup_error, lookup_code=lookup_code,
                               plans=[{**p, "name": names.get(p["ticker"], "")} for p in plans.for_user(conn, uid)],
                               plan_problems=plan_problems, plan_values=plan_values or {},
                               plan_added=request.args.get("plan_added", type=int),
                               plan_stopped=request.args.get("plan_stopped") == "1",
                               plan_deleted=request.args.get("plan_deleted") == "1",
                               this_month=sgtime.today().strftime("%Y-%m"),
                               existing_problems=existing_problems, existing_values=existing_values or {},
                               existing_saved=request.args.get("existing") == "1",
                               note_flash=request.args.get("note", ""), correction=correction,
                               email_read=email_read, email_error=email_error, email_same=email_same,
                               statement=statement, statement_rows=statement_rows,
                               statement_error=statement_error, statement_problems=statement_problems,
                               statement_added=statement_added if statement_added is not None
                               else request.args.get("statement_added", type=int),
                               **_stock_filter(rows, names))

    def _found_rows(conn, uid, st):
        """The statement table: each trade the reader found (ticked unless you already have it or the code isn't
        listed), then a few empty rows for any it missed."""
        rows = []
        for t in st.trades:
            same = bool(_same_trade(conn, uid, t.values))
            notes = (["You already have this trade, so it's unticked."] if same else []) + list(t.notes)
            values = dict(t.values)
            price = str(values.get("price", ""))
            if "." in price:                         # "35.2000" -> "35.20": the same number, as people write it
                whole, cents = price.split(".", 1)
                values["price"] = f"{whole}.{cents.rstrip('0').ljust(2, '0')}"
            rows.append({"kind": "found", "values": values, "pick": t.known and not same, "notes": notes,
                         "label": f"{'Bought' if t.values['side'] == 'BUY' else 'Sold'} "
                                  f"{int(t.values['quantity']):,} {t.symbol} {t.name} · {t.when}"})
        return rows + _typed_rows(TYPED_ROWS if rows else TYPED_ROWS_ALONE)

    def _correction(conn, uid, ticker, typed, names):
        """What "my broker says I hold N" means for one stock: {"ticker", "name", "have", "hold", "side", "qty",
        "note"} (side None when they already match), or {"problem"} for a number that isn't one."""
        typed = typed.replace(",", "").strip()[:12]
        if not typed.isdigit() or int(typed) > trades.MAX_SHARES:
            return {"ticker": ticker, "name": names[ticker], "problem": "Type how many shares your broker shows, like 210."}
        df = positions(conn, uid)
        have = int(df.loc[df["ticker"] == ticker, "shares"].sum()) if df is not None and not df.empty else 0
        hold, diff = int(typed), int(typed) - have
        side = None if diff == 0 else ("BUY" if diff > 0 else "SELL")
        return {"ticker": ticker, "name": names[ticker], "have": have, "hold": hold, "side": side, "qty": abs(diff),
                "note": f"Correction: my broker shows {hold:,} shares" if side else ""}

    # ---------- Accounts ----------

    @app.route("/signup", methods=["GET", "POST"])
    def signup():
        if g.get("user"):
            return redirect(url_for("portfolio"))
        if request.method == "GET":
            return render_template("signup.html")
        conn = get_db()
        if auth.limited(conn, "signup:" + (request.remote_addr or "?"), auth.SIGNUPS_PER_HOUR, 60):
            return render_template("signup.html", error="Too many new accounts from here. Try again in an hour."), 429
        email = request.form.get("email", "").strip().lower()[:254]
        password = request.form.get("password", "")
        problem = auth.email_problem(email) or auth.password_problem(password, email)
        if not problem and request.form.get("password2", "") != password:
            problem = "The two passwords don't match."
        if problem:
            return render_template("signup.html", error=problem, email=email), 422
        auth.count(conn, "signup:" + (request.remote_addr or "?"))
        hashed = auth.hash_password(password)          # always, so an existing email isn't answered faster
        taken = "We couldn't create an account with that email. If it's yours, log in instead."
        if db.get_user_by_email(conn, email):
            # Saying "that email is taken" would confirm who has an account. This calm message doesn't,
            # and the sign-up limit stops anyone checking many emails. (With email sending, the fully
            # private version is "check your inbox" for both cases.)
            return render_template("signup.html", error=taken, email=email), 422
        try:
            uid = db.create_user(conn, email, hashed)
        except db.IntegrityError:                 # the same email signed up a split second earlier
            return render_template("signup.html", error=taken, email=email), 422
        db.log_security_event(conn, "signup", uid, request.remote_addr)
        _send_confirmation(conn, uid, email)
        _start_session(db.get_user(conn, uid))
        return redirect(url_for("portfolio"))

    # ---------- Confirm your email (w420) ----------
    # You can use SGXray straight away; a reminder shows until you open the link in the sign-up email and press
    # "Yes, confirm my email". The same link lets someone whose email was used without asking remove the account,
    # only while it's unconfirmed. Like reset links, opening it does nothing by itself: its secret moves into this
    # browser's session and out of the address bar, and a button does the rest.

    @app.get("/confirm/<token>")
    def confirm_link(token):
        session["confirm_token"] = token[:100]
        return redirect(url_for("confirm_page"))

    @app.route("/confirm", methods=["GET", "POST"])
    def confirm_page():
        conn, token = get_db(), session.get("confirm_token")
        user = db.email_confirmation_user(conn, token) if token else None
        if user is None:
            session.pop("confirm_token", None)
            return render_template("confirm.html", expired=True, hours=db.CONFIRM_HOURS), 410
        if request.method == "GET":
            return render_template("confirm.html", email=user["email"], removing=request.args.get("remove") == "1")
        if not db.confirm_email(conn, token):
            session.pop("confirm_token", None)
            return render_template("confirm.html", expired=True, hours=db.CONFIRM_HOURS), 410
        session.pop("confirm_token", None)
        db.log_security_event(conn, "email_confirmed", user["id"], request.remote_addr)
        if g.get("user") and g.user["id"] == user["id"]:
            return redirect(url_for("portfolio", confirmed=1))
        session["email_confirmed"] = True
        return redirect(url_for("login"))

    @app.post("/confirm/remove")
    def confirm_remove():
        conn, token = get_db(), session.get("confirm_token")
        uid = db.remove_unconfirmed(conn, token) if token else None
        session.pop("confirm_token", None)
        if uid is None:
            return render_template("confirm.html", expired=True, hours=db.CONFIRM_HOURS), 410
        db.log_security_event(conn, "account_removed_unconfirmed", None, request.remote_addr)
        if g.get("user") and g.user["id"] == uid:
            session.clear()                             # it was this browser's own account: it's gone now
        return render_template("confirm_removed.html")

    @app.post("/confirm/resend")
    @login_required
    def confirm_resend():
        conn, uid = get_db(), g.user["id"]
        back = auth.safe_next(request.form.get("next"))
        if g.user["email_confirmed_at"]:
            return redirect(back)
        key = f"confirm:{uid}"
        if auth.limited(conn, key, CONFIRMS_PER_HOUR, 60):
            session["confirm_flash"] = "wait"
            return redirect(back)
        auth.count(conn, key)
        session["confirm_flash"] = "sent" if _send_confirmation(conn, uid, g.user["email"]) else "failed"
        return redirect(back)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.get("user"):
            return redirect(url_for("portfolio"))
        next_url = auth.safe_next(request.values.get("next"))
        conn, ip = get_db(), request.remote_addr
        if request.method == "GET":
            # Reopening the page while locked still shows the timer: this browser's own session remembers which
            # email it locked (nobody else's browser has it), and the network address counts too.
            locked_email = session.get("lock_email")
            state = auth.login_state(conn, locked_email, ip)
            if not state["until"]:
                session.pop("lock_email", None)
            return render_template("login.html", next=next_url, reset_done=session.pop("password_reset", False),
                                   email_confirmed=session.pop("email_confirmed", False),
                                   lock=_lock(state, fresh=False), tries=auth.MAX_ATTEMPTS,
                                   email=locked_email if state["until"] else None)
        email = request.form.get("email", "").strip().lower()[:254]
        password = request.form.get("password", "")[:auth.MAX_LENGTH]
        state = auth.login_state(conn, email, ip)
        if state["until"]:
            session["lock_email"] = email
            db.log_security_event(conn, "login_blocked", None, ip)
            return render_template("login.html", email=email, next=next_url, lock=_lock(state, fresh=False),
                                   tries=auth.MAX_ATTEMPTS), 429
        user = auth.check_login(conn, email, password)
        if user is None:
            auth.record_failure(conn, email, ip)
            db.log_security_event(conn, "login_failed", None, ip)
            state = auth.login_state(conn, email, ip)
            if state["until"]:
                session["lock_email"] = email
            # The same words whether the email exists or the password is wrong: tries are counted for any email
            # typed, so "2 tries left" says nothing about whether it has an account.
            return render_template("login.html", email=email, next=next_url, error="That email and password don't match.",
                                   lock=_lock(state, fresh=True), left=state["left"], next_minutes=state["next_minutes"],
                                   tries=auth.MAX_ATTEMPTS), (429 if state["until"] else 401)
        db.clear_login_attempts(conn, "email:" + email)
        db.log_security_event(conn, "login", user["id"], ip)
        _start_session(user)
        return redirect(next_url)

    @app.post("/logout")
    def logout():
        if g.get("user"):
            db.log_security_event(get_db(), "logout", g.user["id"], request.remote_addr)
        db.end_session(get_db(), session.get("sid"))     # the server forgets it: a copied cookie stops working
        session.clear()
        if request.form.get("then") == "login":          # "Log in as someone else" on the account page.
            return redirect(url_for("login"))            # A fixed choice, never a web address from the form.
        return redirect(url_for("home"))

    # ---------- Forgot your password? ----------
    # You type your email; if it has an account, SGXray emails a one-time link that works for
    # RESET_MINUTES. The page says the same thing either way, so it can't be used to find out who
    # has an account. Opening the link moves its secret into your session and out of the address bar.

    @app.route("/forgot", methods=["GET", "POST"])
    def forgot():
        if g.get("user"):
            return redirect(url_for("account"))
        if request.method == "GET":
            return render_template("forgot.html")
        conn, ip = get_db(), request.remote_addr or "?"
        email = request.form.get("email", "").strip().lower()[:254]
        if auth.email_problem(email):
            return render_template("forgot.html", error=auth.email_problem(email), email=email), 422
        if (auth.limited(conn, "reset-ip:" + ip, auth.RESETS_PER_HOUR_IP, 60)
                or auth.limited(conn, "reset-email:" + email, auth.RESETS_PER_HOUR_EMAIL, 60)):
            # The same for every email, so it reveals nothing about which ones have accounts.
            return render_template("forgot.html", email=email,
                                   error="Too many reset requests. Try again in an hour."), 429
        auth.count(conn, "reset-ip:" + ip)
        auth.count(conn, "reset-email:" + email)
        user = db.get_user_by_email(conn, email)
        if user is not None and not user["password_hash"].startswith("!"):     # not the no-login demo
            base = _site_address()
            if base is None:
                db.log_security_event(conn, "reset_not_sent", user["id"], ip)
            else:
                token = db.create_password_reset(conn, user["id"], auth.RESET_MINUTES)
                db.log_security_event(conn, "reset_requested", user["id"], ip)   # never the link itself
                _email_later(email, "Reset your SGXray password", _reset_email(base + "/reset/" + token))
        return render_template("forgot.html", sent=True, email=email)

    @app.get("/reset/<token>")
    def reset_link(token):
        """The link from the email. Nothing is used up here (some email apps open links to scan them):
        the secret goes into this browser's session, and the address bar is cleaned of it."""
        session["reset_token"] = token[:100]
        return redirect(url_for("reset_password"))

    @app.route("/reset", methods=["GET", "POST"])
    def reset_password():
        conn, token = get_db(), session.get("reset_token")
        user = db.password_reset_user(conn, token) if token else None
        if user is None:
            session.pop("reset_token", None)
            return render_template("reset.html", expired=True), 410
        if request.method == "GET":
            return render_template("reset.html", email=user["email"])
        new = request.form.get("password", "")
        problem = auth.password_problem(new, user["email"])
        if not problem and request.form.get("password2", "") != new:
            problem = "The two passwords don't match."
        if problem:
            return render_template("reset.html", email=user["email"], error=problem), 422
        if not db.use_password_reset(conn, token, user["id"], auth.hash_password(new)):
            session.pop("reset_token", None)
            return render_template("reset.html", expired=True), 410
        db.clear_login_attempts(conn, "email:" + user["email"])
        db.log_security_event(conn, "password_reset", user["id"], request.remote_addr)
        session.clear()                                   # this browser too: log in with the new password
        session["password_reset"] = True
        return redirect(url_for("login"))

    @app.get("/account")
    @login_required
    def account():
        """The overview: your email, when you joined, and the way to change your password.
        Later rows (export my data, delete my account: w411) go in the same list."""
        return render_template("account.html", joined=_singapore_day(g.user["created_at"]),
                               changed=session.pop("password_changed", False))

    @app.route("/account/password", methods=["GET", "POST"])
    @login_required
    def account_password():
        if request.method == "GET":
            return render_template("account_password.html")
        conn = get_db()
        current = request.form.get("current", "")[:auth.MAX_LENGTH]
        new = request.form.get("password", "")
        key = f"pwchange:{g.user['id']}"
        if auth.limited(conn, key, auth.PASSWORD_TRIES, auth.WINDOW_MINUTES):
            return render_template("account_password.html", error=f"Too many tries. Wait {auth.WINDOW_MINUTES} minutes."), 429
        if auth.check_login(conn, g.user["email"], current) is None:
            auth.count(conn, key)
            db.log_security_event(conn, "password_change_failed", g.user["id"], request.remote_addr)
            return render_template("account_password.html", error="Your current password isn't right."), 401
        problem = auth.password_problem(new, g.user["email"])
        if not problem and request.form.get("password2", "") != new:
            problem = "The two new passwords don't match."
        if problem:
            return render_template("account_password.html", error=problem), 422
        db.set_password_hash(conn, g.user["id"], auth.hash_password(new))
        db.log_security_event(conn, "password_changed", g.user["id"], request.remote_addr)
        _start_session(db.get_user(conn, g.user["id"]))                      # a fresh session for this device
        db.end_other_sessions(conn, g.user["id"], session.get("sid"))        # every other device is logged out
        # Back to the overview (post, then redirect: refreshing can't send the form twice). The note is a
        # one-time flag in this device's signed session, so a link can't fake "Password changed".
        session["password_changed"] = True
        return redirect(url_for("account"))

    # ---------- Your data (audit 4, Singapore's PDPA): download it, or delete everything ----------

    @app.get("/account/data")
    @login_required
    def account_data():
        """"Download my data": everything SGXray keeps about you, as one JSON file. Your own data only (the id
        comes from the session). A GET changes nothing, and another site can't read the answer (no CORS)."""
        import json
        body = json.dumps(db.export_data(get_db(), g.user["id"]), indent=2, ensure_ascii=False)
        db.log_security_event(get_db(), "data_downloaded", g.user["id"], request.remote_addr)
        response = current_app.response_class(body, mimetype="application/json")
        response.headers["Content-Disposition"] = f'attachment; filename="sgxray-my-data-{sgtime.today()}.json"'
        return response

    @app.route("/account/delete", methods=["GET", "POST"])
    @login_required
    def account_delete():
        """GET explains what goes; the POST needs your current password (someone at your unlocked computer can't
        do it), with the same tries limit as changing it. Then the account and everything in it is gone."""
        if request.method == "GET":
            return render_template("account_delete.html")
        conn = get_db()
        key = f"pwchange:{g.user['id']}"
        if auth.limited(conn, key, auth.PASSWORD_TRIES, auth.WINDOW_MINUTES):
            return render_template("account_delete.html", error=f"Too many tries. Wait {auth.WINDOW_MINUTES} minutes."), 429
        if auth.check_login(conn, g.user["email"], request.form.get("current", "")[:auth.MAX_LENGTH]) is None:
            auth.count(conn, key)
            db.log_security_event(conn, "account_delete_failed", g.user["id"], request.remote_addr)
            return render_template("account_delete.html", error="Your password isn't right."), 401
        db.delete_user(conn, g.user["id"])
        db.log_security_event(conn, "account_deleted")            # no id or address: the account is gone
        db.clear_login_attempts(conn, key)
        session.clear()
        session["account_deleted"] = True
        return redirect(url_for("home"))

    @app.get("/privacy")
    def privacy():
        return render_template("privacy.html", contact=_contact_email())

    @app.get("/terms")
    def terms():
        return render_template("terms.html", contact=_contact_email())

    def _portfolio_page(uid, mode, **extra):
        """extra: anything else the page needs (the practice portfolio passes its pretend cash). Holdings and
        dividends are worked out once for the whole page (portfolio.shared_results), not once per section."""
        import portfolio
        with portfolio.shared_results():
            return _portfolio_page_once(uid, mode, **extra)

    def _portfolio_page_once(uid, mode, **extra):
        conn = get_db()
        extra.setdefault("prices_version", updater.prices_version(conn))          # for live.js to notice new prices
        extra.setdefault("next_close", updater.last_trading_day().isoformat())  # the close it should have by now
        extra.setdefault("next_update", updater.next_update())                  # "about 5:45pm today"
        df = positions(conn, uid) if uid else None
        if df is None or df.empty:
            return render_template("dashboard.html", s=None, mode=mode, **extra)

        names = {r["ticker"]: r["name"] for r in db.get_instruments(conn)}
        held = df[df["shares"] > 0].sort_values("value", ascending=False)
        holdings = [{**row, "name": names.get(row["ticker"], "")} for row in held.to_dict("records")]
        # The STI comparisons need STI ETF prices; without them they raise ValueError -> None ("n/a").
        vs = _or_none(compare, conn, uid)
        y = yields(conn, uid)
        f = forecast(conn, uid)
        h = _or_none(value_history, conn, uid)
        s = summary(df)
        day = insights.day_change(conn, uid, h) if h is not None else None
        periods = _or_none(period_returns, conn, uid, None, h) if h is not None else None
        sold = _records(pd.DataFrame(insights.sold_out(conn, uid)), names) if insights.sold_out(conn, uid) else []
        w = insights.weights(df)
        for row in holdings:
            row["weight"] = w.get(row["ticker"], float("nan"))
        waiting = _waiting_for_close(conn, uid, s["missing_prices"])
        # Only when every missing price is a stock bought today: then unknown numbers read "pending".
        g.waiting_for_close = bool(waiting) and len(waiting) == len(s["missing_prices"])
        g.no_price = bool(s["missing_prices"]) and not g.waiting_for_close      # then they read "no price yet"
        no_price = {tk: names.get(tk, tk) for tk in s["missing_prices"] if tk not in waiting}
        approx = sorted({names.get(t["ticker"], t["ticker"]) for t in db.get_trades(conn, uid)
                         if t["approx"] and t["ticker"] in {h["ticker"] for h in holdings}})
        return render_template(
            "dashboard.html",
            mode=mode,
            s=s,
            approx=approx,
            note_flash=request.args.get("note", ""),
            waiting=waiting,
            no_price=no_price,
            vs=vs,
            twr=_or_none(time_weighted, conn, uid, None, h),     # the history worked out above, not again
            # Every figure gets a "What does this mean?" box, whatever state it's in (the page rule).
            twr_ex=_or_none(explain_two_returns, conn, uid) or Explanation(
                ["There's nothing to compare with yet: no STI ETF prices are saved. They come with the next price update."]),
            divs_ex=explain_dividends_received(conn, uid),
            holdings=holdings,
            holdings_ex=_notes_good(explain_holdings(conn, uid), why := _why_notes(conn, uid, holdings), holdings),
            why=why,
            alloc=(alloc := allocation.split(df, {r["ticker"]: dict(r) for r in db.get_instruments(conn)})),
            alloc_ex=explain_allocation(alloc),
            risk_view=(risk_view := risk.risk(conn, uid, h) if h is not None else None),
            risk_ex=explain_risk(risk_view),
            stocks=_records(_or_none(per_stock, conn, uid), names),
            vs_ex=_or_none(explain_performance, conn, uid),
            yields=_records(y, names),
            total_yield=portfolio_yield(y, df),
            income_12m=y["income_12m"].sum(),
            total_on_cost=_on_cost(y, df),
            bought_after_prices=y.empty and bool((df["shares"] > 0).any()),   # held now, but not at the latest close
            yields_ex=explain_yields(conn, uid),
            forecast=_records(f, names),
            forecast_total=f["total"].sum(),
            calendar=income_calendar(f, s["prices_as_of"]),
            forecast_ex=explain_forecast(conn, uid),
            chart=_monthly_chart(h),
            years=_bar_layout(by_year(conn, uid)),
            years_ex=explain_income_by_year(conn, uid),
            stock_charts=_stock_charts(conn, uid, holdings, s["prices_as_of"]),
            day=day, worth_ex=explain_worth(conn, uid, day),
            simple=insights.simple_return(conn, uid), total_ex=explain_total_return(conn, uid),
            periods=periods, periods_ex=explain_periods(periods) if periods else None,
            sold=sold, sold_ex=explain_sold(sold) if sold else None,
            chart_ex=explain_value_chart(conn, uid, h) if h is not None else None,
            reit_rows=(reit_rows := reits.health(conn, uid)),
            reits_ex=reits.explain(reit_rows) if reit_rows else None,
            goals=(my_goals := goals_mod.progress(conn, uid) if mode == "own" else []),
            goals_ex=goals_mod.explain(my_goals) if my_goals else None,
            **extra,
        )

    # ---------- Errors: a calm, generic page; the details go to the server log only ----------
    messages = {
        400: "Something in that request wasn't right. If you were filling in a form, go back, refresh the page and try again.",
        404: "There's nothing at this address.",
        405: "That page can't be used that way.",
        413: "That file is too big.",
        429: "That's a lot of pages in a short time. Please wait a minute, then carry on.",
        500: "Something went wrong on our side. It's been noted; please try again later.",
    }
    for code, text in messages.items():
        app.register_error_handler(code, lambda e, code=code, text=text: (
            render_template("error.html", code=code, message=text), code))

    @app.get("/design-system/<path:name>")
    def design_system(name):
        """The design preview page, for working on the look. Only in debug mode, never on the live site."""
        if not app.debug:
            abort(404)
        return send_from_directory(ROOT / "design-system", name)

    return app


def _last_close_day():
    """The newest day whose SGX closing price is final ('YYYY-MM-DD'): today after ~5:30pm, else yesterday."""
    from market import last_complete_day
    return last_complete_day().isoformat()


def _waiting_for_close(conn, uid, missing):
    """Of the stocks with no price, the ones only bought today: they're waiting for tonight's close,
    not broken. Returns {ticker: name}."""
    if not missing:
        return {}
    last = _last_close_day()
    first = {}
    for t in db.get_trades(conn, uid):
        first.setdefault(t["ticker"], t["trade_date"])        # trades come oldest first
    names = {r["ticker"]: r["name"] for r in db.get_instruments(conn)}
    return {tk: names.get(tk, tk) for tk in missing if first.get(tk, "") > last}


def _why_notes(conn, uid, holdings):
    """Your "why I bought / sold" notes, shown again beside each stock on the portfolio (w317).

    Returns {ticker: {"id", "title", "link", "notes": [trades, oldest first], "now": price or None,
    "held": bool}}. Only stocks with at least one note are in it. "now" is None when there's no saved
    price yet, so the box says "no price yet" instead of a blank.
    """
    prices = {h["ticker"]: h["price"] for h in holdings}
    names = {r["ticker"]: r["name"] for r in db.get_instruments(conn)}
    out = {}
    for t in db.get_trades(conn, uid):
        if not t["note"]:
            continue
        tk = t["ticker"]
        entry = out.setdefault(tk, {"id": "why-" + tk.replace(".", "-"), "notes": [], "held": tk in prices})
        entry["notes"].append(dict(t))
    for tk, entry in out.items():
        only_buys = all(n["side"] == "BUY" for n in entry["notes"])
        entry["link"] = "Why you bought" if only_buys else "Your notes"
        entry["title"] = f"{entry['link']} {names.get(tk, tk)}" if only_buys else f"Your notes on {names.get(tk, tk)}"
        p = prices.get(tk)
        entry["now"] = p if p is not None and p == p else None          # NaN (no price saved) -> None
    return out


def _stock_filter(rows, names):
    """"See this stock's trades" (holdings Change): ?stock=D05.SI shows only that stock's rows. Only a ticker
    that's really listed is used, so the address can't put anything else on the page."""
    stock = request.args.get("stock", "")
    if stock not in names:
        return {"only": None, "trades": rows}
    return {"only": {"ticker": stock, "name": names[stock]}, "trades": [r for r in rows if r["ticker"] == stock]}


def _notes_good(ex, why, holdings):
    """Holdings' "Going well": a "why I bought" note for every stock you hold (the habit that stops panic selling)."""
    held = [h["ticker"] for h in holdings]
    if len(held) >= 2 and all(tk in why for tk in held):
        ex.good.append(f"You've written down why you bought every one of your {len(held)} stocks. When a price "
                       f"drops, rereading your own reason is the best check on whether to hold or sell, and it "
                       f"stops a scary week from making the decision for you.")
    return ex


def _on_cost(y, positions_df):
    """The whole portfolio's yield on cost: a year's dividends / what you paid for what you hold."""
    held_cost = positions_df.loc[positions_df["shares"] > 0, "cost"].sum()
    return y["income_12m"].sum() / held_cost if len(y) and held_cost else float("nan")


TYPED_ROWS = 2              # empty rows under the trades a statement reader found, for any it missed
TYPED_ROWS_ALONE = 5        # when nothing could be read: type the trades in from the statement instead
MAX_STATEMENT_ROWS = 200
ROW_FIELDS = ("ticker", "side", "date", "quantity", "price", "fees", "note")


def _typed_rows(n):
    return [{"kind": "typed", "values": {"side": "BUY"}, "pick": True, "notes": [], "label": None}
            for _ in range(n)]


def _row_blank(values):
    """An empty typed-in row (the side has a default, so it doesn't count): skipped without a word."""
    return not any(str(values.get(k, "")).strip() for k in ("ticker", "date", "quantity", "price", "fees"))


def _row_name(r):
    """'D05 on 7 Jun 2025': which row a problem is about, as people write dates."""
    v = r["values"]
    when = v.get("date") or "no date"
    try:
        d = date.fromisoformat(when)
        when = f"{d.day} {d:%b %Y}"
    except ValueError:
        pass                                     # not a real date: that's the problem being reported
    return f"{v.get('ticker', '').removesuffix('.SI') or 'A row with no stock'} on {when}"


def _rows_from_form(form):
    """The statement table as submitted: found rows count only when ticked, typed rows whenever filled in."""
    try:
        n = min(int(form.get("n", "0")), MAX_STATEMENT_ROWS)
    except ValueError:
        n = 0
    rows = []
    for i in range(n):
        kind = "found" if form.get(f"t-{i}-kind") == "found" else "typed"
        values = trades.form_values({k: form.get(f"t-{i}-{k}", "") for k in ROW_FIELDS})
        rows.append({"kind": kind, "values": values, "notes": [], "label": None,
                     "pick": kind == "typed" or form.get(f"pick-{i}") == "1"})
    return rows


def _tickers(conn):
    """The starter list for the form's stock picker, by name."""
    return sorted(({"ticker": r["ticker"], "name": r["name"], "type": r["type"]} for r in db.get_instruments(conn)),
                  key=lambda r: r["name"].lower())


def _or_none(fn, *args):
    """Runs fn; if it can't (ValueError, e.g. no STI ETF prices yet), the page shows n/a instead of crashing."""
    try:
        return fn(*args)
    except ValueError:
        return None


def _records(df, names):
    """A table as a list of dicts for the template, each with the stock's full name."""
    if df is None:
        return None
    return [{**row, "name": names.get(row["ticker"], "")} for row in df.to_dict("records")]


def _stock_charts(conn, uid, holdings, as_of):
    """One price chart per stock you hold: its data for the page's script, and its explanation."""
    charts = []
    for r in holdings:
        h = stock_history(conn, uid, r["ticker"])
        if h and h["prices"]:
            charts.append({"ticker": r["ticker"], "name": r["name"], "id": "chart-" + r["ticker"].replace(".", "-"),
                           "data": h, "ex": explain_stock_chart(conn, uid, r["ticker"], h),
                           "w52": insights.week52(conn, r["ticker"], as_of) if as_of else None})
    return charts


def _bar_layout(rows, left=64, right=760, top=28, bottom=196):
    """Positions for the dividends-by-year bars, worked out here so the chart is plain SVG (no script needed)."""
    if not rows or not any(r["total"] for r in rows):
        return []
    top_value = max(r["total"] for r in rows)
    slot = (right - left) / len(rows)
    width = min(120, slot * 0.5)
    out = []
    for i, r in enumerate(rows):
        h = (r["total"] / top_value) * (bottom - top) if top_value else 0
        x = left + slot * i + (slot - width) / 2
        out.append({**r, "x": round(x, 1), "w": round(width, 1), "y": round(bottom - h, 1), "h": round(h, 1),
                    "cx": round(x + width / 2, 1), "base": bottom})
    return out


DAILY_UNDER_DAYS = 92       # the X-ray chart shows every trading day until the history is about 3 months long


def _monthly_chart(h):
    """The X-ray chart's data, as plain numbers for the page's script: the last trading day of each month,
    or, while the history is under about 3 months long, every trading day (a few weeks would otherwise be one
    month end: a single dot that only shows when you point at it).

    Layers stack from the bottom: your money, then price gains (worth - money in), then dividends.
    A day with an unknown value (a held stock had no price) is left out rather than drawn as a dip.
    """
    if h is None or h.empty:
        return []
    h = h.dropna(subset=["value"])
    if h.empty:
        return []
    months = h.groupby(h.index.to_period("M")).tail(1)
    daily = (h.index[-1] - h.index[0]).days < DAILY_UNDER_DAYS
    points = h if daily else months
    return [{
        "date": day.strftime("%Y-%m-%d"),
        "label": f"{day.day} {day:%b}" if daily else day.strftime("%b %Y"),
        "unit": "day" if daily else "month",
        "money": round(float(r.net_invested), 2),
        "gains": round(float(r.value - r.net_invested), 2),
        "divs": round(float(r.dividends), 2),
        "sti": round(float(r.sti_value + r.sti_dividends), 2) if r.sti_value == r.sti_value else None,
    } for day, r in points.iterrows()]


# ---------- Accounts: secret key, sessions, form protection ----------

def _secret_key(app):
    """The key that signs session cookies. On the live site it comes from the SGXRAY_SECRET_KEY setting.
    On your computer it's made once, at random, and kept in instance/secret_key (which Git ignores),
    so it's never in the code or on GitHub."""
    key = os.environ.get("SGXRAY_SECRET_KEY")
    if key:
        return key
    if os.environ.get("DATABASE_URL"):
        # The live site (PostgreSQL) never makes up its own key: a server's disk is wiped on restart, so a made-up
        # key would log everyone out each time, and each worker could make a different one. Refuse to start instead.
        raise RuntimeError("SGXRAY_SECRET_KEY must be set when DATABASE_URL is (the live site)")
    path = Path(app.instance_path) / "secret_key"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


def _start_session(user):
    """A brand-new session for this user. The old one is thrown away (so a session id someone planted
    before you logged in is useless), and the new one is recorded on the server, so logging out or
    changing your password can really end it."""
    conn = get_db()
    db.end_session(conn, session.get("sid"))
    session.clear()
    session.permanent = True
    session["sid"] = db.create_session(conn, user["id"])
    session["csrf"] = auth.new_csrf_token()


def _csrf_token():
    if "csrf" not in session:
        session["csrf"] = auth.new_csrf_token()
    return session["csrf"]


def _load_user_and_check_csrf():
    g.csp_nonce = secrets.token_urlsafe(16)
    g.user = None
    if session.get("sid"):
        g.user = db.session_user(get_db(), session["sid"])
        if g.user is None:
            session.clear()                            # logged out, expired, or ended by a password change
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if not auth.csrf_ok(session.get("csrf"), request.form.get("csrf")):
            abort(400, "This form has expired. Go back, refresh the page and try again.")
    _rate_limit()


CONFIRMS_PER_HOUR = 3       # "Send the link again": a few, in case one lands in spam
EMAILS_PER_HOUR = 30        # trade emails read per person per hour: far more than anyone forwards


# Saved changes counted against ratelimit.CHANGES_PER_HOUR (logins, sign-ups and lookups have their own limits).
CHANGE_ENDPOINTS = {"statement_reminder_off", "trades_page", "add_existing", "edit_trade", "delete_trade", "add_plan", "stop_plan", "delete_plan",
                    "trade_note", "practice_note", "practice_trades", "practice_undo", "practice_fees", "practice_reset",
                    "lesson_done", "add_goal", "remove_goal"}


def _rate_limit():
    """Page views per minute (per person, or per network address when logged out) and saved changes per hour per
    person: see src/ratelimit.py. Static files and the live-prices check don't count."""
    if request.endpoint in ("static", "prices_latest", "healthz"):
        return
    user = g.get("user")
    who = f"user:{user['id']}" if user else f"ip:{request.remote_addr or '?'}"
    pages = current_app.extensions.setdefault("sgxray_pages", ratelimit.Window(60))
    if not user and request.endpoint == "demo":
        allowed = pages.allow(who + ":demo", ratelimit.DEMO_PER_MINUTE)
    else:
        allowed = pages.allow(who, ratelimit.PAGES_PER_MINUTE)
    if not allowed:
        abort(429)
    if user and request.method == "POST" and request.endpoint in CHANGE_ENDPOINTS:
        conn, key = get_db(), f"changes:{user['id']}"
        if auth.limited(conn, key, ratelimit.CHANGES_PER_HOUR, 60):
            abort(429)
        auth.count(conn, key)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.get("user") is None:
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


# ---------- Database: one connection per page view, closed afterwards ----------

def get_db():
    if "conn" not in g:
        g.conn = db.get_connection(current_app.config["DB_PATH"])
    return g.conn


def _close_db(_error=None):
    conn = g.pop("conn", None)
    if conn is not None:
        conn.close()


# Who supplies SGXray's prices and dividends is named on every page's footer, the terms and the privacy policy, from
# the one setting that also picks the provider (SGXRAY_PRICE_SOURCE, src/pricesource.py), so they can't disagree.

# SGXray's data protection contact, shown on /privacy and /terms. SGXRAY_CONTACT_EMAIL overrides it (for example a
# domain address later); a blank setting falls back to this one.
CONTACT_EMAIL = "sgxray.app@gmail.com"


def _contact_email():
    return os.environ.get("SGXRAY_CONTACT_EMAIL", "").strip() or CONTACT_EMAIL


# ---------- Safety headers on every response ----------

def _security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"        # browsers must trust our file types
    response.headers["X-Frame-Options"] = "DENY"                  # no one can show SGXray inside their own page
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
    # Cross-origin isolation (ZAP, audit 4b): other sites' windows can't reach into ours, and our files can't be
    # pulled into other sites' pages. Everything SGXray loads is its own, so nothing breaks.
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["Cross-Origin-Embedder-Policy"] = "require-corp"
    # Content Security Policy: the browser only runs scripts from SGXray itself (every library is served from static/),
    # or an inline script carrying this page's random nonce. An injected <script> has no nonce, so it won't run.
    nonce = g.get("csp_nonce", "")
    response.headers["Content-Security-Policy"] = "; ".join([
        "default-src 'self'",
        f"script-src 'self' 'nonce-{nonce}'",
        "style-src 'self'",                       # no inline style="" or <style> either (ZAP, audit 4b)
        "font-src 'self'",                        # fonts are served by SGXray itself: no visitor data goes to Google
        "img-src 'self' data: blob:",
        "connect-src 'self'",
        "object-src 'none'", "base-uri 'self'", "form-action 'self'", "frame-ancestors 'none'",
    ])
    if os.environ.get("SGXRAY_HTTPS") == "1":                    # the live site: always HTTPS from now on
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if request.endpoint in ("reset_link", "reset_password", "forgot"):
        response.headers["Referrer-Policy"] = "no-referrer"       # the reset link's secret is never passed on
    if g.get("user") or request.endpoint in ("login", "signup", "account", "account_password", "forgot", "home",
                                             "reset_link", "reset_password", "ready", "market_today"):
        # Private pages aren't kept in the browser cache. Logged in, that's EVERY page (audit 4: Learn shows your
        # progress and the top bar is yours, so someone opening the same browser later mustn't see them).
        response.headers["Cache-Control"] = "no-store"
    return response


def _site_address():
    """SGXray's own address for links in emails. On the live site it must come from SGXRAY_BASE_URL:
    building it from the visitor's request would let an attacker send a reset email whose link
    points at THEIR site (host-header poisoning). On your own computer, the address you're using."""
    base = os.environ.get("SGXRAY_BASE_URL", "").rstrip("/")
    if base:
        return base
    return None if mailer.live() else request.host_url.rstrip("/")


def _email_later(to, subject, text):
    """Sends in the background, so the page answers just as fast whether or not an email went out."""
    send = current_app.config["SEND_EMAIL"]
    if current_app.config["EMAIL_IN_BACKGROUND"]:
        import threading
        threading.Thread(target=send, args=(to, subject, text), daemon=True).start()
    else:
        send(to, subject, text)


def _send_confirmation(conn, uid, email):
    """Emails a new "confirm your email" link (w420). False if it couldn't be: confirmation is off, or the site's
    own address isn't set, so a link can't be built safely."""
    if not current_app.config["CONFIRM_EMAILS"]:
        return False
    base = _site_address()
    if base is None:
        db.log_security_event(conn, "confirm_not_sent", uid, request.remote_addr)
        return False
    token = db.create_email_confirmation(conn, uid)
    db.log_security_event(conn, "confirm_sent", uid, request.remote_addr)     # never the link itself
    _email_later(email, "Confirm your SGXray email", _confirm_email(base + "/confirm/" + token))
    return True


def _confirm_email(link):
    return (f"Welcome to SGXray. To confirm this is your email, open this link within {db.CONFIRM_HOURS} hours and "
            f"press \"Yes, confirm my email\":\n\n"
            f"{link}\n\n"
            f"Didn't sign up? Someone may have typed your email by mistake. Open the same link and choose \"I didn't "
            f"sign up\" to remove the account, or ignore this email: an empty account that's never confirmed is "
            f"deleted after {db.UNCONFIRMED_DAYS} days.\n\n"
            f"SGXray")


def _statement_due():
    """The monthly statement reminder, on your portfolio and the check-in only (never the demo or practice)."""
    user = g.get("user")
    if not user or request.endpoint not in ("portfolio", "check_in"):
        return None
    return statements.reminder(get_db(), user["id"], sgtime.today())


def _confirm_due():
    """The reminder at the top of the page: for a logged-in account whose email isn't confirmed yet, while
    confirmation is on. With the result of "Send the link again", shown once."""
    user = g.get("user")
    if not user or user["email_confirmed_at"] or not current_app.config["CONFIRM_EMAILS"]:
        return None
    if request.endpoint in ("confirm_page", "confirm_link", "confirm_remove"):
        return None                                     # the confirm page itself already says it
    return {"email": user["email"], "flash": session.pop("confirm_flash", None)}


def _reset_email(link):
    return (f"Someone (hopefully you) asked to reset the password for your SGXray account.\n\n"
            f"To choose a new password, open this link within {auth.RESET_MINUTES} minutes. It works once:\n\n"
            f"{link}\n\n"
            f"If it wasn't you, ignore this email: your password stays the same.\n\n"
            f"SGXray")


def _lesson_spot():
    """?lesson=<slug> on the demo (or Trades, for the fees lesson): what to highlight, from lessons.SPOTS only, so
    the address can't put anything else on the page. Nothing for any other page or an unknown lesson."""
    slug = request.args.get("lesson")
    if not slug or request.endpoint not in ("demo", "trades_page"):
        return {"lesson_spot": None}
    return {"lesson_spot": lessons.spot(get_db(), slug, request.endpoint, logged_in=bool(g.get("user")))}


def _lock(state, fresh):
    """What the log-in page needs to show a lock: seconds left (for its countdown) and whole minutes, or None.
    fresh: this very try started the lock, so the lightbox's bulb bursts (reopening the page just shows it dark)."""
    if not state["until"]:
        return None
    return {"seconds": state["seconds"], "minutes": -(-state["seconds"] // 60), "fresh": fresh}


def _sgt_now():
    from datetime import datetime, timezone
    return datetime.now(timezone(timedelta(hours=8)))


def _singapore_day(stamp):
    """'2026-11-10 17:30:00' (UTC, as SQLite saves it) -> '2026-11-11', the date in Singapore (UTC+8,
    no daylight saving), so someone who joined at 1am Singapore time sees the right day."""
    from datetime import datetime
    try:
        return (datetime.fromisoformat(str(stamp)[:19]) + timedelta(hours=8)).date().isoformat()
    except ValueError:
        return str(stamp)[:10]


# ---------- Template filters: how numbers look, from fmt.py so every screen agrees ----------

def _gap_word():
    """What an unknown number says instead of "n/a" (the page rule): "pending" while every missing
    price is a stock bought today, "no price yet" when a price is missing for any other reason.
    Both are tap-a-terms. None when the page has no missing price (then the formatter decides)."""
    if g.get("waiting_for_close"):
        return glossary.button("pending", "pending")
    if g.get("no_price"):
        return glossary.button("no-price", "no price yet")
    return None


def _pending_or(formatter):
    """Numbers that need a missing price say why ("pending" / "no price yet"), so the page reads as
    waiting, not broken."""
    def show(x, *args, **kwargs):
        if fmt.missing(x) and _gap_word():
            return _gap_word()
        return formatter(x, *args, **kwargs)
    return show


def _add_filters(app):
    app.add_template_filter(_pending_or(fmt.money), "money")      # {{ x|money }}, {{ x|money(signed=True) }}
    app.add_template_filter(_pending_or(fmt.pct), "pct")
    app.add_template_filter(_pending_or(fmt.num), "num")

    @app.template_filter("trend")
    def trend(x):
        """CSS class for colour: up / down / '' (never colour alone: the arrow filter adds a symbol)."""
        if fmt.missing(x) or round(x, 2) == 0:
            return ""
        return "up" if x > 0 else "down"

    @app.template_filter("arrow")
    def arrow(x):
        if fmt.missing(x) or round(x, 2) == 0:
            return ""
        return "▲" if x > 0 else "▼"

    @app.template_filter("rawnum")
    def rawnum(x):
        """A plain number for data attributes; empty when unknown, so a page never shows 'nan'."""
        return "" if fmt.missing(x) else repr(float(x))

    @app.template_filter("span")
    def span(days):
        """380 -> '1 year', 120 -> '4 months', 20 -> '20 days': how long, in words."""
        from explain import _span
        return _span(int(days))

    @app.template_filter("pct1")
    def pct1(x):
        """+75.7% (one decimal, for short labels) / n/a."""
        if fmt.missing(x):
            return _gap_word() or "n/a"
        return f"{x:+.1%}"

    @app.template_filter("clock")
    def clock(hhmm):
        """'08:33' -> '8:33am', '17:05' -> '5:05pm' (Singapore time, as the news is saved)."""
        try:
            h, m = (int(x) for x in str(hhmm)[:5].split(":"))
        except ValueError:
            return str(hhmm)
        return f"{(h % 12) or 12}:{m:02d}{'am' if h < 12 else 'pm'}"

    @app.template_filter("shortdate")
    def shortdate(iso):
        """'2026-11-06' -> '6 Nov 2026'."""
        if not iso:
            return "n/a"
        d = date.fromisoformat(str(iso)[:10])
        return f"{d.day} {d:%b %Y}"

    @app.template_filter("longdate")
    def longdate(iso):
        """'2026-11-07' -> '7 November 2026'."""
        if not iso:
            return "n/a"
        d = date.fromisoformat(str(iso)[:10])
        return f"{d.day} {d:%B %Y}"


app = create_app()
