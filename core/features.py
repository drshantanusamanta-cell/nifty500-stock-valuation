"""Turn stored raw data into daily per-stock frames the analytics understand.

Output columns (same as the index app): trade_date, open, high, low, close, pe, pb, div_yield
plus raw_close, volume, eps_ttm, bvps, dps.

- Prices are adjusted for bonuses, splits and consolidations from NSE corporate-action records
  (bonus a:b -> x b/(a+b); split -> x new FV / old FV); for demergers the factor is the ex-date
  opening gap (open / previous close).
- EPS (Screener, already restated to today's share count) is turned into a daily trailing-12-month
  series: quarterly TTM (sum of last 4 quarters) where available, annual EPS before that. Each figure
  only becomes "known" 45 days (quarter) / 60 days (year) after the period ends.

(c) Dr Shantanu Samanta. For education only - not investment advice.
"""

from __future__ import annotations

import re

import numpy as np
import pandas as pd

LAG = {"Q": 45, "A": 60, "B": 60}
CLEAN_RATIOS = sorted({1 / n for n in range(2, 21)} | {2 / 3, 3 / 4, 2 / 5, 3 / 5})


def adjustment_factors(px: pd.DataFrame, ca: pd.DataFrame | None) -> pd.Series:
    """Cumulative multiplier bringing each day's raw price onto today's share basis."""
    cum = pd.Series(1.0, index=px.index)
    dates = px["trade_date"].to_numpy()
    events = ca.sort_values("ex_date") if ca is not None and not ca.empty else pd.DataFrame(columns=["ex_date"])
    for _, ev in events.iterrows():
        ex = ev["ex_date"]
        before = dates < ex
        if not before.any() or before.all():
            continue
        f = ev.get("factor")
        if ev.get("kind") == "demerger" or f is None or pd.isna(f):
            i = int(np.argmax(~before))  # first row on/after ex-date
            prev_c = px["close"].iloc[i - 1]
            o = px["open"].iloc[i] if "open" in px.columns and pd.notna(px["open"].iloc[i]) else px["close"].iloc[i]
            f = o / prev_c if prev_c and prev_c > 0 else 1.0
            if not (0.05 < f < 0.97):
                continue
        if not (0 < f < 50):
            continue
        cum[before] *= float(f)

    # Fallback for splits/bonuses missing from NSE's records: an unexplained one-day fall of 40 %+
    # whose size matches a clean ratio (1/2, 1/3, ... 1/20, 2/3, 3/4, 2/5, 3/5) at both open and close.
    raw = px["close"].to_numpy(dtype=float)
    opn = px["open"].to_numpy(dtype=float) if "open" in px.columns else raw
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = raw[1:] / raw[:-1]
    cand = np.where((ratio > 0) & (ratio <= 0.6))[0] + 1  # only big one-day falls are examined
    if len(cand):
        ca_dates = pd.to_datetime(ca["ex_date"]) if ca is not None and not ca.empty else pd.Series([], dtype="datetime64[ns]")
        tdates = pd.to_datetime(px["trade_date"])
        for i in cand:
            r = raw[i] / raw[i - 1]
            ro = opn[i] / raw[i - 1] if opn[i] == opn[i] and opn[i] > 0 else r
            nice = min(CLEAN_RATIOS, key=lambda q: abs(np.log(r / q)))
            d_c, d_o = abs(np.log(r / nice)), abs(np.log(ro / nice))
            exact = d_c <= 0.02 and d_o <= 0.2          # close lands exactly on the ratio
            close_enough = min(d_c, d_o) <= 0.05 and max(d_c, d_o) <= 0.12
            if not (exact or close_enough):
                continue
            if (tdates.iloc[i] - tdates.iloc[i - 1]).days > 5:  # thinly traded: gap is not a clean ex-date
                continue
            if len(ca_dates) and (abs((ca_dates - tdates.iloc[i]).dt.days) <= 7).any():
                continue
            cum.iloc[:i] *= nice
    return cum


def _bonus_factor(ev: pd.Series) -> float:
    """Old shares / new shares for the bonus part of an event (a split does not change share capital)."""
    if "bonus" not in str(ev["kind"]):
        return 1.0
    m = re.search(r"bonus[^0-9]*(\d+)\s*:\s*(\d+)", str(ev.get("subject") or ""), re.I)
    if m and int(m.group(1)) > 0 and int(m.group(2)) > 0:
        return int(m.group(2)) / (int(m.group(1)) + int(m.group(2)))
    return float(ev["factor"]) if ev["kind"] == "bonus" and pd.notna(ev["factor"]) else 1.0


def _shares_from_profit(f: pd.DataFrame, a: pd.DataFrame) -> pd.Series:
    """Shares (crore, today's basis) = annual net profit / EPS. Used when share capital is not available."""
    sh = a.copy()
    sh["shares"] = np.where((sh["eps"].abs() > 0.01) & (sh["net_profit"] * sh["eps"] > 0),
                            sh["net_profit"] / sh["eps"], np.nan)
    sh = sh.set_index("period_end")["shares"]
    if sh.notna().any():
        sh = sh.interpolate(limit_direction="both")
        # Calibrate to today's actual share count (market cap / price): net profit can include minority
        # interests, which would otherwise overstate shares and understate book value per share.
        s_now = f.loc[f["kind"] == "S", "equity"].dropna()
        if len(s_now) and sh.iloc[-1] > 0:
            k = float(s_now.iloc[-1]) / float(sh.iloc[-1])
            if 0.5 < k < 2.0:
                sh = sh * k
    return sh


def _shares(f: pd.DataFrame, a: pd.DataFrame, b: pd.DataFrame, ca: pd.DataFrame | None) -> pd.Series:
    """Shares outstanding (crore, today's basis) at each balance-sheet date.

    The actual count today (market cap / price) is carried back with the published share capital, adjusted for
    later bonuses. Net profit / EPS is not reliable for this: net profit includes minority interests (GRASIM,
    BAJAJFINSV came out at about twice their real count) and EPS uses the year's average shares (RBLBANK after
    its share issue). It is only a cross-check: where the capital figure is out of line with it and the estimate
    is stable from year to year, the estimate is used (e.g. bonuses missing from NSE's records).
    """
    est = _shares_from_profit(f, a)
    cap = b.set_index("period_end")["share_cap"].dropna() if "share_cap" in b.columns else pd.Series(dtype=float)
    cap = cap[cap > 0]
    now = f.loc[f["kind"] == "S", "equity"].dropna()
    if cap.empty or (now.empty and est.dropna().empty):
        return est
    last = cap.index[-1]
    sh = cap / cap.iloc[-1] * (float(now.iloc[-1]) if len(now) else float(est.dropna().iloc[-1]))
    if ca is not None and not ca.empty:
        for _, ev in ca.iterrows():
            ex = pd.Timestamp(ev["ex_date"])
            if ex <= last:  # a bonus after the last balance sheet is already in today's count
                sh[sh.index < ex] /= _bonus_factor(ev)
    raw = a.set_index("period_end")
    raw = (raw["net_profit"] / raw["eps"]).where((raw["eps"].abs() > 0.01) & (raw["net_profit"] * raw["eps"] > 0)).dropna()
    typical = raw.rolling(5, center=True, min_periods=1).median()
    for d in sh.index[:-1]:
        if d not in raw.index or 0.25 <= sh[d] / raw[d] <= 1.6:
            continue
        sh[d] = raw[d] if len(raw) >= 3 and abs(raw[d] / typical[d] - 1) <= 0.25 else sh[d]
    return sh


def _events(fund: pd.DataFrame, ca: pd.DataFrame | None = None) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """(eps_ttm events, bvps events, dps events) as frames with eff_date + value."""
    if fund.empty:
        e = pd.DataFrame(columns=["eff_date", "value"])
        return e, e, e
    f = fund.copy()
    f["period_end"] = pd.to_datetime(f["period_end"])
    f["eff_date"] = f["period_end"] + pd.to_timedelta(f["kind"].map(LAG), unit="D")

    a = f[f["kind"] == "A"].sort_values("period_end")
    q = f[f["kind"] == "Q"].sort_values("period_end")
    b = f[f["kind"] == "B"].sort_values("period_end")

    # EPS TTM events
    ev = [a[["eff_date", "eps"]].rename(columns={"eps": "value"})]
    if len(q) >= 4:
        qe = q.set_index("period_end")["eps"]
        rows = []
        for i in range(3, len(q)):
            win = q.iloc[i - 3:i + 1]
            span = (win["period_end"].iloc[-1] - win["period_end"].iloc[0]).days
            if 240 <= span <= 300 and win["eps"].notna().all():
                rows.append({"eff_date": q["eff_date"].iloc[i], "value": float(win["eps"].sum())})
        if rows:
            ev.append(pd.DataFrame(rows))
        del qe
    eps_ev = pd.concat(ev).dropna().sort_values("eff_date").drop_duplicates("eff_date", keep="last")

    sh = _shares(f, a, b, ca)
    bv_rows = []
    for _, r in b.iterrows():
        if pd.isna(r["equity"]) or sh.dropna().empty:
            continue
        s = sh[sh.index <= r["period_end"]].dropna()
        shares = s.iloc[-1] if len(s) else sh.dropna().iloc[0]
        if shares and shares > 0:
            bv_rows.append({"eff_date": r["eff_date"], "value": r["equity"] / shares})
    bv_ev = pd.DataFrame(bv_rows, columns=["eff_date", "value"])

    dps = a.copy()
    dps["value"] = np.where(dps["eps"] > 0, dps["eps"] * dps["payout_pct"].fillna(0) / 100.0, 0.0)
    dps_ev = dps[["eff_date", "value"]].dropna()
    return eps_ev, bv_ev, dps_ev


def _asof(dates: pd.Series, ev: pd.DataFrame) -> np.ndarray:
    if ev.empty:
        return np.full(len(dates), np.nan)
    left = pd.DataFrame({"dt": pd.to_datetime(dates).to_numpy()})
    m = pd.merge_asof(left.sort_values("dt"), ev.sort_values("eff_date"), left_on="dt", right_on="eff_date",
                      direction="backward")
    return m["value"].to_numpy(dtype=float)


def stock_frame(px: pd.DataFrame, fund: pd.DataFrame, ca: pd.DataFrame | None = None) -> pd.DataFrame:
    """px: prices rows of one symbol (raw). fund / ca: fundamentals / corporate actions of the same symbol."""
    if px.empty:
        return pd.DataFrame(columns=["trade_date", "open", "high", "low", "close", "pe", "pb", "div_yield"])
    px = px.sort_values("trade_date").reset_index(drop=True)
    cum = adjustment_factors(px, ca)
    out = pd.DataFrame({"trade_date": px["trade_date"], "raw_close": px["close"], "volume": px.get("volume")})
    for k in ("open", "high", "low", "close"):
        out[k] = px[k] * cum if k in px.columns else np.nan
    eps_ev, bv_ev, dps_ev = _events(fund, ca)
    out["eps_ttm"] = _asof(out["trade_date"], eps_ev)
    out["bvps"] = _asof(out["trade_date"], bv_ev)
    out["dps"] = _asof(out["trade_date"], dps_ev)
    out["pe"] = np.where(out["eps_ttm"] > 0, out["close"] / out["eps_ttm"], np.nan)
    out["pb"] = np.where(out["bvps"] > 0, out["close"] / out["bvps"], np.nan)
    out["div_yield"] = np.where(out["dps"].notna() & (out["close"] > 0), out["dps"] / out["close"] * 100.0, np.nan)
    return out


def all_frames(prices: pd.DataFrame, fundamentals: pd.DataFrame, ca: pd.DataFrame | None = None) -> pd.DataFrame:
    """Concatenate stock_frame for every symbol; column `index_name` = symbol (analytics convention)."""
    fund_by = {s: g for s, g in fundamentals.groupby("symbol")} if not fundamentals.empty else {}
    ca_by = {s: g for s, g in ca.groupby("symbol")} if ca is not None and not ca.empty else {}
    parts = []
    for sym, g in prices.groupby("symbol", sort=False):
        fr = stock_frame(g, fund_by.get(sym, pd.DataFrame(columns=fundamentals.columns)), ca_by.get(sym))
        fr.insert(0, "index_name", sym)
        parts.append(fr)
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
