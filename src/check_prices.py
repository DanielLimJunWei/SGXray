"""Checks a price provider against SGXray's own saved prices, before paying for it (w418).

Put the trial key in the .env file (never in code or chat), then run, for example:

    python src/check_prices.py twelvedata
    python src/check_prices.py marketstack --days 400 D05.SI C38U.SI

For each stock (the ten starter ones unless you name some) it fetches the provider's closes, dividends and splits
and compares them with what SGXray already has. It reads the database only; nothing is saved or changed.

What counts as a problem:
- a trading day SGXray has but the provider is missing (or the other way round)
- a close that differs by more than half a cent and 0.5%: a different price, not rounding
- a dividend SGXray has that the provider doesn't (same ex-date, amount within 1%), or the other way round
- a split or bonus issue SGXray has (like DBS's 1-for-10 bonus, ex-date 22 Apr 2024, factor 1.1) that the provider
  doesn't, or the other way round

It pauses between requests (8 seconds for Twelve Data's free plan, which allows 8 a minute).
"""

import argparse
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import db                                   # noqa: E402
import pricesource                          # noqa: E402
from instruments import STARTER_INSTRUMENTS  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PAUSES = {"twelvedata": 8.0, "marketstack": 1.0}
CLOSE_CENTS, CLOSE_SHARE, DIV_SHARE = 0.005, 0.005, 0.01


def load_env(path=ROOT / ".env"):
    """Reads KEY=value lines from .env into the environment (only names not already set). No library needed."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def compare_closes(ours, theirs):
    """(missing from them, extra in them, [(day, ours, theirs)] that differ). Both are {day: close}."""
    missing = sorted(set(ours) - set(theirs))
    extra = sorted(set(theirs) - set(ours))
    differ = [(d, ours[d], theirs[d]) for d in sorted(set(ours) & set(theirs))
              if abs(ours[d] - theirs[d]) > CLOSE_CENTS and abs(ours[d] - theirs[d]) > CLOSE_SHARE * ours[d]]
    return missing, extra, differ


def compare_dividends(ours, theirs):
    """Dividends only one side has, matching on ex-date and amount within 1%. Both are [(day, amount)]."""
    def has(rows, d, a):
        return any(day == d and abs(x - a) <= DIV_SHARE * a for day, x in rows)
    return ([r for r in ours if not has(theirs, *r)], [r for r in theirs if not has(ours, *r)])


def check(conn, tickers, days, pause, today=None, source=pricesource):
    """The comparison, as lines of text, and how many problems were found."""
    today = today or date.today()
    start = today - timedelta(days=days)
    lines, problems, first = [], 0, True

    def wait():
        nonlocal first
        if not first and pause:
            time.sleep(pause)
        first = False

    for ticker in tickers:
        lines.append(f"\n{ticker}")
        ours = {r["price_date"]: float(r["close"]) for r in db.get_prices(conn, ticker, start.isoformat())}
        try:
            wait()
            theirs = dict(source.closes(ticker, start, today - timedelta(days=1)))
        except pricesource.SourceError as e:
            lines.append(f"  closes: couldn't fetch ({e})")
            problems += 1
            continue
        ours = {d: c for d, c in ours.items() if d < today.isoformat()}
        missing, extra, differ = compare_closes(ours, theirs)
        same = len(set(ours) & set(theirs)) - len(differ)
        lines.append(f"  closes: {same} of {len(ours)} days match")
        if missing:
            lines.append(f"  missing at the provider: {len(missing)} days, e.g. {', '.join(missing[:5])}")
        if extra:
            lines.append(f"  days only the provider has: {len(extra)}, e.g. {', '.join(extra[:5])}")
        for d, a, b in differ[:5]:
            lines.append(f"  {d}: SGXray {a:.3f}, provider {b:.3f}")
        if len(differ) > 5:
            lines.append(f"  ... and {len(differ) - 5} more days that differ")
        problems += len(missing) + len(differ)

        try:
            wait()
            their_divs = [r for r in source.dividends(ticker) if r[0] >= start.isoformat()]
        except pricesource.SourceError as e:
            lines.append(f"  dividends: couldn't fetch ({e})")
            problems += 1
        else:
            our_divs = [(r["ex_date"], float(r["amount"])) for r in db.get_dividends(conn, ticker, include_ignored=False)
                        if start.isoformat() <= r["ex_date"] < today.isoformat()]
            only_ours, only_theirs = compare_dividends(our_divs, their_divs)
            lines.append(f"  dividends: {len(our_divs) - len(only_ours)} of {len(our_divs)} match")
            for d, a in only_ours:
                lines.append(f"  dividend missing or different at the provider: {d} {a:.4f}")
            for d, a in only_theirs:
                lines.append(f"  dividend only the provider has: {d} {a:.4f}")
            problems += len(only_ours) + len(only_theirs)

        try:
            wait()
            their_acts = {(d, round(f, 4)) for d, f in source.actions(ticker)}
        except pricesource.SourceError as e:
            lines.append(f"  splits and bonus issues: couldn't fetch ({e})")
            problems += 1
        else:
            our_acts = {(r["ex_date"], round(float(r["factor"]), 4)) for r in db.get_actions(conn, ticker)}
            for d, f in sorted(our_acts - their_acts):
                lines.append(f"  split or bonus issue missing at the provider: {d} x{f}")
            for d, f in sorted(their_acts - our_acts):
                lines.append(f"  split or bonus issue only the provider has: {d} x{f}")
            if our_acts or their_acts:
                lines.append(f"  splits and bonus issues: {len(our_acts & their_acts)} of {len(our_acts)} match")
            problems += len(our_acts ^ their_acts)
    return lines, problems


def main(argv=None):
    from fmt import safe_console
    safe_console()
    parser = argparse.ArgumentParser(description="Compare a price provider with SGXray's saved prices.")
    parser.add_argument("source", choices=["twelvedata", "marketstack"])
    parser.add_argument("tickers", nargs="*", help="e.g. D05.SI C38U.SI (default: the ten starter stocks)")
    parser.add_argument("--days", type=int, default=400, help="how far back to compare (default 400)")
    args = parser.parse_args(argv)
    load_env()
    os.environ["SGXRAY_PRICE_SOURCE"] = args.source
    if not os.environ.get("SGXRAY_PRICE_API_KEY"):
        print("Put the provider's key in .env as SGXRAY_PRICE_API_KEY=... first (never in code or chat).")
        return 2
    conn = db.get_connection()
    tickers = args.tickers or [t for t, *_ in STARTER_INSTRUMENTS]
    print(f"Comparing {pricesource.name()} with SGXray's saved prices for {len(tickers)} stocks, last {args.days} days."
          " Read-only: nothing is saved.")
    lines, problems = check(conn, tickers, args.days, PAUSES[args.source])
    conn.close()
    print("\n".join(lines))
    print(f"\n{'No problems found.' if not problems else f'{problems} problems found: look at each before paying.'}")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
