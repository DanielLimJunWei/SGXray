"""The container and the live-site server settings (w403): what goes into the image, who it runs as, and the
settings that keep secrets out of it."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_the_live_site_refuses_to_start_without_a_secret_key(monkeypatch, tmp_path):
    import app as app_module
    from flask import Flask
    monkeypatch.delenv("SGXRAY_SECRET_KEY", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db.example.com/sgxray")
    with pytest.raises(RuntimeError, match="SGXRAY_SECRET_KEY"):
        app_module._secret_key(Flask("t", instance_path=str(tmp_path)))
    monkeypatch.setenv("SGXRAY_SECRET_KEY", "set-in-render")
    assert app_module._secret_key(Flask("t", instance_path=str(tmp_path))) == "set-in-render"


def test_the_image_holds_only_what_the_site_needs():
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "*" in ignore                                                            # everything out, then allow-list
    allowed = {line[1:] for line in ignore if line.startswith("!")}
    assert allowed == {"app.py", "gunicorn.conf.py", "requirements.lock", "src/", "templates/", "static/",
                       "data/demo_trades.csv"}                                      # no database, secret key, .env


def test_the_container_runs_as_an_ordinary_user_from_a_pinned_image():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "@sha256:" in dockerfile.split("FROM", 1)[1].splitlines()[0]
    assert "\nUSER sgxray\n" in dockerfile and "requirements.lock" in dockerfile


def test_the_server_keeps_no_access_log_and_names_no_version():
    conf = (ROOT / "gunicorn.conf.py").read_text(encoding="utf-8")
    assert "accesslog = None" in conf                                               # reset links never logged
    assert 'gunicorn.http.wsgi.SERVER = "SGXray"' in conf


def test_the_github_checks_are_locked_down():
    """w402: the checks GitHub runs on every push. Outside actions pinned to an exact commit (a tag can be moved
    to new code), read-only access, and both databases tested."""
    import re
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    uses = re.findall(r"uses:\s*(\S+)", ci)
    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses)
    assert "permissions:\n  contents: read" in ci and "write" not in ci
    assert "persist-credentials: false" in ci and ci.count("persist-credentials: false") == ci.count("actions/checkout")
    assert "SGXRAY_TEST_PG" in ci and "pip_audit -r requirements.lock" in ci and "docker build" in ci
    assert "secrets." not in ci                                                     # no secret is needed or used


def test_the_render_settings_hold_no_secrets():
    """w404: render.yaml is on GitHub, so the database address is typed into Render (sync: false) and the secret
    key is made by Render (generateValue). Both live-site settings are on."""
    text = (ROOT / "render.yaml").read_text(encoding="utf-8")
    lines = text.splitlines()
    code = [line.split("#")[0] for line in lines]                 # comments may say "password"; settings mustn't hold one
    assert "postgresql://" not in text
    assert not any("password" in c.lower() for c in code if "key: SGXRAY_SMTP_PASSWORD" not in c)
    secret = ("DATABASE_URL", "SGXRAY_SECRET_KEY", "SGXRAY_SMTP_PASSWORD", "SGXRAY_SMTP_USER", "SGXRAY_PRICE_API_KEY")
    after = {k: lines[i + 1].strip() for i, line in enumerate(lines) for k in secret if f"key: {k}" in line}
    assert after == {"DATABASE_URL": "sync: false", "SGXRAY_SECRET_KEY": "generateValue: true",
                     "SGXRAY_SMTP_PASSWORD": "sync: false", "SGXRAY_SMTP_USER": "sync: false",
                     "SGXRAY_PRICE_API_KEY": "sync: false"}                                  # typed into Render
    assert "region: singapore" in text and "autoDeployTrigger: checksPass" in text
    for key in ("SGXRAY_HTTPS", "SGXRAY_PROXIES"):
        assert lines[[i for i, l in enumerate(lines) if f"key: {key}" in l][0] + 1].strip() == 'value: "1"'
