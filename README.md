# NSE Stocks Sector-wise Valuation and Relative Strength Dashboard (Streamlit)

**by Dr Shantanu Samanta**

The stock-level twin of the *Nifty Indices Valuation & RS Terminal*: every current **NIFTY 500** stock, valued against its own history and ranked by relative strength against **NIFTY 500** (default) or **NIFTY 50**.

## Features
- **Stock picker:** type a symbol to open it directly, or part of a name to get a list of probable scrips. You can also browse by industry.
- **Linked charts** (one crosshair through every panel): split/bonus-adjusted candlesticks, Z-score coloured from deep value to very expensive, ratio vs rolling mean, and RS vs NIFTY 500 / NIFTY 50.
- **7 valuation Z-scores:** PEG, P/E, P/B, P/B-to-growth, dividend yield, earnings yield, bond-equity gap. P/B is the default for financial-services stocks.
- **🧪 Backtest Lab:** build your own entry rule from 34 valuation and momentum metrics (P/E, P/B, PEG YoY and 3Y/5Y-CAGR, P/B-to-growth, yields, bond-equity gap and their Z-scores; RS-Ratio/Momentum, RS vs its 50/200-DMA, Mansfield RS, 1/3/6M alpha; 1–12M returns, price vs 50/200-DMA, RSI, distance from 52-week high). Conditions combine with AND/OR, support "crosses above/below", and can require an RRG quadrant. Presets cover the original PEG Z < −1 test and the four bucket rules. Results show forward returns at 1M, 3M, 6M, 1Y, 3Y and 5Y, absolute and vs the benchmark, for fresh signals vs every day vs all days, with a downloadable signal list. **🔎 Who meets this rule today?** runs the same rule across all 500 stocks using a nightly snapshot of every metric (default settings), lists the matches, opens any of them, and exports CSV.
- **Relative strength:** NIFTY 500 breadth summary, industry rotation chart, 4 signal buckets (*Value Inflection*, *Momentum Leaders*, *Extended / Exhaustion*, *Value Traps*), RRG, and a leaderboard.
- **NIFTY 500 screener** and **valuation matrix**, with CSV export.

- **🧗 Volar Rank:** ranks stocks by gain over NIFTY 500 per unit of downside volatility (6, 9 and 12 months). Shows a Strength × Steadiness decision matrix, buy (rank 1–30) / hold (to 60) / exit actions, a holdings check, a market filter and the back-test of 23,360 formula combinations. Code in `core/volar.py` and `core/volar_tab.py`; stored results in `data/volar/` (fixed, not part of the nightly update). An independent score, not the original Volar formula.

## How the numbers are built
| Item | Source | How |
|---|---|---|
| Daily prices (from 2010) | NSE daily bhavcopy (official) | Adjusted for splits/bonuses/rights using NSE's own previous-close field: on an ex-date NSE quotes an adjusted previous close, so factor = prev close ÷ actual last close |
| EPS, book value, dividends | Screener.in (consolidated, standalone fallback) | Screener restates past EPS to today's share count, so it pairs with adjusted prices. Book value per share = (equity + reserves) ÷ (net profit ÷ EPS) |
| Daily P/E | computed | adjusted price ÷ trailing-12-month EPS (sum of last 4 quarters where available, annual EPS before that). A result counts only 45 days (quarter) / 60 days (year) after the period ends, so there is no look-ahead |
| P/B, dividend yield | computed | adjusted price ÷ book value per share; dividend per share (EPS × payout %) ÷ price |
| Benchmarks | NSE Indices | NIFTY 500 and NIFTY 50 daily closes from 2010 |
| 10Y G-Sec | FRED (INDIRLTLT01STM) | monthly |

**Coverage:** prices and relative strength run from 2010. Screener's public pages give about 11 years of annual results and 12 quarters, so valuation ratios start around 2015–16. Loss-making periods (EPS ≤ 0) leave P/E and PEG blank.

**Price adjustment:** bonus, split and consolidation records come from NSE's corporate-actions feed (2010 onwards); a demerger uses the ex-date opening gap. Where NSE has no record (e.g. JSW Steel's 2017 split), a one-day fall of 40 %+ that lands on a clean ratio (½, ⅓ … 1/20, ⅔, ¾) at both open and close is treated as a split/bonus.

### Known limits
- A few old **demergers missing from NSE's records** stay as a one-day drop in the adjusted price: Adani Enterprises (Jun 2015), CG Power (Mar 2016), Jindal Stainless (Nov 2015), IIFL (May 2019). Their RS history before those dates is affected.
- **Dividend yield** uses annual dividend per share (EPS × payout %), so a year with special dividends reads high (e.g. TCS).
- **Book value per share** is calibrated to today's share count (Screener market cap ÷ price); it matches Screener within about 2 % on spot checks.
- REITs (Embassy, Brookfield India, Bagmane) have prices and RS; their P/E-type ratios are not meaningful.

## Data: fetched once, stored permanently, updated daily
```
data/history/
  universe.csv                 NIFTY 500 members (+ past members, kept and flagged)
  prices/YYYY/YYYY-MM.csv.gz   one file per month (unadjusted OHLC, prev close, volume)
  fundamentals.csv             quarterly + annual EPS, net profit, payout, book equity
  fund_status.csv              when each company's fundamentals were last refreshed
  corp_actions.csv             bonus / split / consolidation / demerger events (NSE)
  indices.csv                  NIFTY 500 / NIFTY 50
  gsec_10y.csv, bhav_dates.csv
```
- The **2010 history is downloaded once**. After that, only trading days not yet stored are fetched.
- A **GitHub Action** (`.github/workflows/update-data.yml`) runs every weekday at **19:22 IST**. It adds the day's bhavcopy, refreshes about 100 companies' fundamentals in rotation (so every stock is re-checked weekly), backfills any **new NIFTY 500 entrant** from 2010 once, and commits only the changed files. Stocks that leave the index keep their data.
- The app builds a local SQLite database (`data/stocks.db`, not committed) from these files on first start, and picks up each daily push automatically.

Manual update:
```bash
python update_data.py                 # new days + ~100 fundamentals
python update_data.py --rotate 500    # refresh every company's fundamentals
```

**Precomputed nightly outputs** (default scores, today's metric snapshot) are not committed to `main`, since they change completely every night. The Action force-pushes them to the repo's **`cache` branch** (one commit, no history), and the app downloads them from there.

## Owner tools (password protected)
The data sync / reload buttons sit in a locked **🔒 Owner tools** section of the sidebar. To enable it, open the app on share.streamlit.io → **Settings → Secrets** and add:
```toml
OWNER_PASSWORD = "choose-a-strong-password"
```
Without this secret the owner tools stay locked for everyone. The password is never stored in the code or the repo (`.streamlit/secrets.toml` is git-ignored for local use). Five wrong attempts lock the form for a minute.

## Run locally
```bash
pip install -r requirements.txt
streamlit run app.py
```

## Deploy on Streamlit Community Cloud
Repository `drshantanusamanta-cell/nifty500-stock-valuation`, branch `main`, main file `app.py`.

---
© Dr Shantanu Samanta · Educational tool, not investment advice.
