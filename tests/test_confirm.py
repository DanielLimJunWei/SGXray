"""Confirm your email (w420), tested the way a confused person or an attacker would try it: using someone else's
email, reusing or guessing a link, flooding an inbox, and bot sign-ups that never confirm."""

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db  # noqa: E402
from app import create_app  # noqa: E402
from importer import DEMO_EMAIL  # noqa: E402
from instruments import seed_instruments  # noqa: E402

GOOD = "correct horse battery staple"


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "confirm.db"
    conn = db.get_connection(path)
    db.init_db(conn)
    seed_instruments(conn)
    conn.close()
    return path


@pytest.fixture
def inbox():
    return []


@pytest.fixture
def app(db_path, inbox, monkeypatch):
    monkeypatch.setenv("SGXRAY_SECRET_KEY", "test-only-secret")
    monkeypatch.delenv("SGXRAY_BASE_URL", raising=False)
    monkeypatch.delenv("SGXRAY_HTTPS", raising=False)
    a = create_app(db_path)
    a.config["SEND_EMAIL"] = lambda to, subject, text: inbox.append((to, subject, text)) or True
    a.config["EMAIL_IN_BACKGROUND"] = False
    return a


def csrf(client, path):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(path).get_data(as_text=True)).group(1)


def signup(client, email="ann@example.com"):
    return client.post("/signup", data={"csrf": csrf(client, "/signup"), "email": email,
                                        "password": GOOD, "password2": GOOD})


def link(inbox):
    return re.search(r"http://localhost(/confirm/\S+)", inbox[-1][2]).group(1)


def user(db_path, email="ann@example.com"):
    conn = db.get_connection(db_path)
    row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    conn.close()
    return row


# ---------- The ordinary path ----------

def test_signing_up_sends_a_link_and_shows_a_reminder_until_confirmed(app, db_path, inbox):
    c = app.test_client()
    signup(c)
    assert len(inbox) == 1 and inbox[0][1] == "Confirm your SGXray email"
    page = c.get("/portfolio").get_data(as_text=True)
    assert "Confirm your email: we sent a link to <b>ann@example.com</b>" in page    # usable straight away
    c.get(link(inbox))
    assert "Yes, confirm my email" in c.get("/confirm").get_data(as_text=True)
    assert user(db_path)["email_confirmed_at"] is None             # opening the link alone does nothing
    r = c.post("/confirm", data={"csrf": csrf(c, "/confirm")})
    assert r.headers["Location"].endswith("/portfolio?confirmed=1")
    assert user(db_path)["email_confirmed_at"] is not None
    page = c.get("/portfolio?confirmed=1").get_data(as_text=True)
    assert "Email confirmed" in page and "Send the link again" not in page


def test_confirming_on_another_device_sends_you_to_log_in(app, db_path, inbox):
    signup(app.test_client())
    phone = app.test_client()
    phone.get(link(inbox))
    r = phone.post("/confirm", data={"csrf": csrf(phone, "/confirm")})
    assert r.headers["Location"].endswith("/login")
    assert "Email confirmed. Log in to carry on." in phone.get("/login").get_data(as_text=True)


def test_accounts_that_existed_before_count_as_confirmed(tmp_path):
    path = tmp_path / "old.db"
    conn = db.get_connection(path)
    key = "SERIAL PRIMARY KEY" if db.is_postgres(conn) else "INTEGER PRIMARY KEY"
    conn.execute(f"CREATE TABLE users (id {key}, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, "
                 "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
    conn.execute("INSERT INTO users (email, password_hash) VALUES ('old@example.com', 'x')")
    conn.commit()
    db.init_db(conn)                                               # the migration
    assert conn.execute("SELECT email_confirmed_at FROM users").fetchone()[0] is not None
    conn.close()


# ---------- Links ----------

def test_a_link_works_once_and_a_new_one_replaces_the_old(app, db_path, inbox):
    c = app.test_client()
    signup(c)
    first = link(inbox)
    c.post("/confirm/resend", data={"csrf": csrf(c, "/portfolio"), "next": "/portfolio"})
    assert "A new link is on its way" in c.get("/portfolio").get_data(as_text=True)
    other = app.test_client()
    other.get(first)
    assert other.get("/confirm").status_code == 410                # the old link stopped working
    other.get(link(inbox))
    other.post("/confirm", data={"csrf": csrf(other, "/confirm")})
    again = app.test_client()
    again.get(link(inbox))
    assert again.get("/confirm").status_code == 410                # used up


def test_a_made_up_or_expired_link_does_nothing(app, db_path, inbox):
    c = app.test_client()
    c.get("/confirm/not-a-real-token")
    assert c.get("/confirm").status_code == 410
    signup(app.test_client())
    conn = db.get_connection(db_path)
    conn.execute("UPDATE email_confirmations SET expires_at = '2000-01-01T00:00:00'")
    conn.commit()
    conn.close()
    c.get(link(inbox))
    assert c.get("/confirm").status_code == 410
    assert user(db_path)["email_confirmed_at"] is None


def test_only_a_hash_of_the_link_is_stored_and_never_logged(app, db_path, inbox):
    signup(app.test_client())
    token = link(inbox).rsplit("/", 1)[1]
    conn = db.get_connection(db_path)
    stored = [r[0] for r in conn.execute("SELECT token_hash FROM email_confirmations")]
    log = [tuple(r) for r in conn.execute("SELECT * FROM security_log")]
    conn.close()
    assert stored and token not in stored and not any(token in str(r) for r in log)


def test_the_link_can_be_resent_only_a_few_times_an_hour(app, inbox):
    c = app.test_client()
    signup(c)
    for _ in range(5):
        c.post("/confirm/resend", data={"csrf": csrf(c, "/portfolio"), "next": "/portfolio"})
    assert len(inbox) == 1 + 3                                     # sign-up's, then 3 resends
    assert "That's a few links already" in c.get("/portfolio").get_data(as_text=True)


def test_resend_never_sends_you_to_another_site(app, inbox):
    c = app.test_client()
    signup(c)
    r = c.post("/confirm/resend", data={"csrf": csrf(c, "/portfolio"), "next": "https://evil.example/"})
    assert r.headers["Location"].endswith("/portfolio")


# ---------- Someone else's email ----------

def test_the_owner_of_the_email_can_remove_an_unconfirmed_account(app, db_path, inbox):
    signup(app.test_client(), "victim@example.com")                # someone used victim's email
    victim = app.test_client()
    victim.get(link(inbox))
    page = victim.get("/confirm?remove=1").get_data(as_text=True)
    assert "Remove this account?" in page and user(db_path, "victim@example.com") is not None   # asks first
    r = victim.post("/confirm/remove", data={"csrf": csrf(victim, "/confirm?remove=1")})
    assert r.status_code == 200 and "Account removed" in r.get_data(as_text=True)
    assert user(db_path, "victim@example.com") is None
    signup(app.test_client(), "victim@example.com")                 # the email is free again
    assert user(db_path, "victim@example.com") is not None


def test_a_confirmed_account_can_never_be_removed_by_link(app, db_path, inbox):
    c = app.test_client()
    signup(c)
    token_path = link(inbox)
    c.get(token_path)
    session_copy = csrf(c, "/confirm?remove=1")
    db_conn = db.get_connection(db_path)
    db_conn.execute("UPDATE users SET email_confirmed_at = created_at")     # confirmed meanwhile
    db_conn.commit()
    db_conn.close()
    assert c.post("/confirm/remove", data={"csrf": session_copy}).status_code == 410
    assert user(db_path) is not None


def test_remove_needs_the_form_token(app, db_path, inbox):
    signup(app.test_client())
    c = app.test_client()
    c.get(link(inbox))
    assert c.post("/confirm/remove", data={"csrf": "wrong"}).status_code == 400
    assert user(db_path) is not None


# ---------- Bot sign-ups ----------

def _age(db_path, email, days):
    conn = db.get_connection(db_path)
    conn.execute("UPDATE users SET created_at = ? WHERE email = ?",
                 (db.utc_text(days=-days).replace("T", " "), email))
    conn.commit()
    conn.close()


def test_empty_unconfirmed_accounts_are_deleted_after_a_week(app, db_path):
    for email in ("bot@example.com", "busy@example.com", "new@example.com", "done@example.com"):
        signup(app.test_client(), email)
    c = app.test_client()
    c.post("/login", data={"csrf": csrf(c, "/login"), "email": "busy@example.com", "password": GOOD})
    c.post("/goals", data={"csrf": csrf(c, "/goals"), "kind": "worth", "target": "10000", "by_month": ""})
    for email in ("bot@example.com", "busy@example.com", "done@example.com"):
        _age(db_path, email, 8)
    conn = db.get_connection(db_path)
    conn.execute("UPDATE users SET email_confirmed_at = created_at WHERE email = 'done@example.com'")
    conn.commit()
    assert db.prune_unconfirmed(conn) == 1
    left = {r[0] for r in conn.execute("SELECT email FROM users WHERE practice_of IS NULL")}
    conn.close()
    assert "bot@example.com" not in left                           # empty, unconfirmed, a week old
    assert {"busy@example.com", "new@example.com", "done@example.com"} <= left   # in use, too new, or confirmed


def test_the_demo_account_is_never_cleaned_up(db_path):
    conn = db.get_connection(db_path)
    db.create_user(conn, DEMO_EMAIL, "!no-login")
    conn.execute("UPDATE users SET created_at = '2020-01-01 00:00:00'")
    conn.commit()
    assert db.prune_unconfirmed(conn) == 0
    conn.close()


# ---------- Before the email service is set up on the live site ----------

def test_without_email_nothing_is_asked_or_cleaned_up(app, db_path, inbox):
    app.config["CONFIRM_EMAILS"] = False
    c = app.test_client()
    signup(c)
    assert inbox == [] and "Confirm your email" not in c.get("/portfolio").get_data(as_text=True)
