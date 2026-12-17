# US stocks in SGXray (s05): the plan

Written 17 Dec 2026. To build after the 31 Dec launch, so the SGX version goes out solid first.

**The goal:** a Singapore investor who also holds US shares (bought through moomoo, Tiger, Webull or IBKR) sees
their whole portfolio in Singapore dollars, with the things that are different about US shares explained:
the US dollar, the dividend tax, and the US estate tax. As with SGX, SGXray explains and never advises.

## What stays the same

Most of SGXray already works for any share: trades, average cost, realised and unrealised profit, splits and bonus
issues, the X-ray's layers, XIRR and time-weighted returns, goals, the check-in, the trade email and statement
readers. The plan below is only what's different.

## 1. Currency: everything in S$, with the US dollar as its own layer

US shares are priced in US$, but the person spends and saves in S$.

- **Daily USD/SGD rate**, saved like a price (a new `fx_rates` table: date, currency, rate). Source to check:
  MAS's published exchange rates (free, official), or the licensed price provider if it includes currencies.
- **Each trade keeps its own currency** (`trades.currency`, `instruments.currency`, default SGD). A US trade is
  stored in US$ as the broker shows it, and changed into S$ at that day's rate when SGXray adds things up, so a
  correction to a rate never needs the trade itself changed.
- **The X-ray gets a fourth layer: the currency.** A US share's gain splits into:
  - the share price moving (in US$, changed at the rate on the day you bought)
  - the US dollar moving against the S$
  - dividends

  Example: you bought at US$100 when US$1 = S$1.35, and it's now US$110 at S$1.30. The price gain is
  US$10 × 1.35 = S$13.50. The currency loss is US$110 × (1.30 − 1.35) = −S$5.50.

  This is the piece no Singapore tracker shows clearly, and the one most likely to surprise people. The band
  only appears when the portfolio holds something not in S$.
- **Holdings show both:** the US$ price and value as the broker shows them, and the S$ value that SGXray adds up.

## 2. Dividends after the US tax

- **Singapore has no tax treaty with the US**, so 30% of a US dividend is withheld before it reaches a Singapore
  resident. US$100 declared arrives as US$70.
- Dividends are saved as declared (per share, in US$), and SGXray shows **received = declared × (1 − 30%)**. The
  dividend calendar, the 12-month forecast, goals ("$300 of dividends a month") and the X-ray's dividend layer all
  use the received amount, because that's the money you actually get.
- The rate is a setting per person (default 30%), for the rare case where a broker's statement shows otherwise.
  The statement readers can check it: moomoo and IBKR list the tax withheld beside each dividend.
- **Explainers:**
  - ⓘ on the dividends table: why it's 30%, and the W-8BEN form brokers ask you to sign. Without it, the
    withholding can be higher.
  - Lesson point: ETFs based in Ireland that hold US shares have only 15% withheld on the dividends they receive,
    which is why many Singapore investors hold them. Explained as a fact, never as "buy this".
- Singapore doesn't tax capital gains or these dividends again, so there's nothing more to work out.

## 3. A fair comparison: the S&P 500 beside the STI

- US holdings are compared with the S&P 500 (through an S&P 500 ETF, with its dividends after the same 30%), in S$,
  so the comparison includes the currency, just like the real choice did.
- A mixed portfolio shows each part against its own market, and the whole against a blend in the same
  proportions as your money (e.g. 60% STI, 40% S&P 500), so the whole number is fair too.
- The per-stock "helped or hurt" view compares each US share with the S&P 500.

## 4. Part shares

moomoo, Tiger and Webull sell US shares in fractions (0.35 of a share). `trades.quantity` is a whole number today.

- Change it to a decimal (up to 6 places, like the brokers). A database change, done by `_migrate`, with tests on
  SQLite and PostgreSQL.
- Every place that shows a share count shows up to the decimals needed (`0.35`, `12`).
- **Unchanged:** SGX trades stay whole numbers, because SGX trades in whole shares. The trade form checks this.

## 5. Fees, the market's hours and prices

- **Fees:** US trades usually have a platform fee plus a currency conversion cost.
  - The conversion cost goes in the fees: the difference between the broker's rate and the day's rate.
  - "Fees as a share of what you invested" counts it. It's often the biggest cost and the least visible.
- **Hours:** US markets close at 4am or 5am Singapore time, depending on US daylight saving. The price update gets a
  second run in the morning for US shares. "Prices as of" shows each market's own date.
- **Prices and the licence:** the licensed provider must cover US exchanges as well as SGX, with public display
  allowed for both. Ask Marketstack (and Twelve Data) about both in the same conversation. US prices on Yahoo
  are fine on your own computer only, as now.
- **Adding a US share:** the stock lookup accepts US tickers (`AAPL`, `VOO`), checked against a strict pattern and
  confirmed with the provider as listed on NYSE or Nasdaq. Same safety rule as SGX codes: only a code
  shaped like a ticker is ever sent anywhere.

## 6. The US estate tax: one calm Watch out

If someone who isn't a US citizen or resident dies holding more than US$60,000 of US shares, the US can tax the
estate at up to 40%. Few beginners know this.

- A "Watch out" appears only once US holdings pass about US$60,000, saying what it is in two lines and linking to
  the lesson. Never alarming, never advice.
- Below that, it's only in the lesson.

## 7. Learning

A new lesson, **"Investing in US shares from Singapore"**, taught with a demo US holding's real numbers:

- the US dollar
- the 30% dividend tax and W-8BEN
- Ireland-based ETFs and the 15%
- the estate tax
- part shares
- the conversion fee

Tappable terms added to the glossary: withholding tax, W-8BEN, exchange rate, currency gain, domicile, S&P 500.

## 8. Statements and emails

The moomoo, IBKR and trade email readers already find US trades and set them aside. Once US shares are supported,
they're listed to add instead, with their currency, and the US$ dividends and tax withheld are read too.

## 9. The demo

Add one or two US holdings to the demo portfolio (e.g. an S&P 500 ETF bought monthly), so the currency layer, the
dividend tax and the S&P 500 comparison can all be seen before anyone signs up.

## Order of building

| Step | What | Rough size |
|---|---|---|
| 1 | Currency columns, the `fx_rates` table, saving the daily rate, part shares (database changes) | 2–3 days |
| 2 | US tickers in the lookup, US prices and dividends from the provider, the morning price run | 1–2 days |
| 3 | Everything added up in S$; holdings in both currencies | 2 days |
| 4 | Dividends after the 30%, the setting, the calendar and forecast | 1 day |
| 5 | The X-ray's currency layer, the S&P 500 and blended comparison | 2–3 days |
| 6 | Explainers, the estate-tax Watch out, the lesson, glossary terms, the demo | 2 days |
| 7 | Statement and email readers list US trades; full tests on both databases; checks against a hand calculation | 1–2 days |

About two to three weeks of building, in that order: each step works and is tested before the next.

## To check before starting

- The licensed provider's price for adding US exchanges, and written permission to show US prices publicly.
- Where SGXray gets the daily USD/SGD rate, and whether that source may be shown publicly. MAS first.
- Whether moomoo's and IBKR's statements show the dividend tax withheld line by line (from real samples).
- Each fact in the explainers (30%, US$60,000, up to 40%, Ireland 15%) against an official source at the time of
  writing, with the source named in the lesson like the other lessons.

SGXray is educational, not financial advice.
