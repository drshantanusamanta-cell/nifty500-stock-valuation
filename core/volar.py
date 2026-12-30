"""Volar-style ranking: how much a stock gained for the falls it put its holder through.

An independent volatility-adjusted return score (the original Volar formula is unpublished). The recommended
formula was picked from a back-test of 23,360 combinations on NIFTY 500 stocks, Feb 2011 - Dec 2026; the
stored results are in data/volar/.

    score = average, over 6, 9 and 12 months, of the cross-sectional Z-score of
            (stock's log return - NIFTY 500's log return) / downside deviation of the last 252 daily returns

(c) Dr Shantanu Samanta. For education only - not investment advice.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .features import adjustment_factors
from .storage import DATA_DIR, Storage

VOLAR_DIR = Path(DATA_DIR) / "volar"
MIN_HISTORY = 273          # trading days a stock must have been listed
MIN_VALUE = 1e7            # median 60-day traded value, rupees (1 crore)
BUY_RANK, EXIT_RANK = 30, 60

# name -> horizons (trading days), return type, days of downside deviation, power applied to it
# "risk": "std" uses the standard deviation of all days instead of the downside deviation
FORMULAS: dict[str, dict[str, Any]] = {
    "Most consistent (recommended)": {"h": (126, 189, 252), "ret": "excess", "dwin": 252, "pow": 1.0},
    "Highest back-test score": {"h": (252,), "ret": "simple", "dwin": 63, "pow": 0.5},
    "Smoother ride": {"h": (126, 189, 252), "ret": "simple", "dwin": 252, "pow": 2.0},
    "Plain 12-month return (comparison)": {"h": (252,), "ret": "simple", "dwin": 252, "pow": 0.0},
    "Sharpe-style (up and down days)": {"h": (126, 189, 252), "ret": "excess", "dwin": 252, "pow": 1.0, "risk": "std"},
}
STRENGTH = ["Strong", "Middle", "Weak"]
STEADINESS = ["Steady", "Average", "Jumpy"]


def load_panel(st: Storage, symbols: list[str]) -> dict[str, Any]:
    """Split/bonus-adjusted closes and traded value for about the last 20 months, plus the NIFTY 500 close."""
    last = st.df("SELECT MAX(trade_date) AS d FROM prices")["d"].iloc[0]
    since = (pd.Timestamp(last) - timedelta(days=600)).strftime("%Y-%m-%d")
    px = st.df("SELECT symbol, trade_date, open, close, volume FROM prices WHERE trade_date >= ? "
               "ORDER BY symbol, trade_date", (since,))
    px = px[px["symbol"].isin(set(symbols))]
    ca = st.corp_actions()
    ca_by = {s: g for s, g in ca.groupby("symbol")} if not ca.empty else {}
    close, value = {}, {}
    for sym, g in px.groupby("symbol", sort=False):
        g = g.reset_index(drop=True)
        close[sym] = pd.Series((g["close"] * adjustment_factors(g, ca_by.get(sym))).to_numpy(), index=g["trade_date"])
        value[sym] = pd.Series((g["close"] * g["volume"]).to_numpy(), index=g["trade_date"])
    c = pd.DataFrame(close).sort_index()
    v = pd.DataFrame(value).reindex(index=c.index, columns=c.columns)
    b = st.index_df("NIFTY 500").set_index("trade_date")["close"]
    return {"close": c, "value": v, "bench": b}


def _z(x: pd.Series) -> pd.Series:
    sd = x.std(ddof=0)
    return ((x - x.mean()) / sd).clip(-3, 3) if sd and sd > 0 else x * 0.0


def score_day(panel: dict[str, Any], formula: str, back: int = 0) -> pd.DataFrame:
    """Every eligible stock, ranked, as of `back` trading days before the latest one."""
    f = FORMULAS[formula]
    raw = panel["close"]
    n = len(raw) - back
    traded = raw.iloc[n - 1].notna()
    raw = raw.iloc[:n]
    c = raw.ffill()
    first = raw.notna().to_numpy().argmax(axis=0)
    ok = traded.to_numpy() & ((n - 1 - first) >= MIN_HISTORY) & \
        (panel["value"].iloc[max(0, n - 60):n].fillna(0).median().to_numpy() >= MIN_VALUE)
    c = c.loc[:, ok]
    if c.empty:
        return pd.DataFrame()
    log = np.log(c)
    r = log.diff()

    def downside(w: int) -> pd.Series:
        return np.sqrt((r.iloc[-w:].clip(upper=0) ** 2).mean()).clip(lower=1e-4)

    def total(w: int) -> pd.Series:
        return r.iloc[-w:].std(ddof=0).clip(lower=1e-4)

    risk = total if f.get("risk") == "std" else downside
    b = np.log(panel["bench"].reindex(c.index).ffill().bfill())
    score = strength = 0.0
    for h in f["h"]:
        g = log.iloc[-1] - log.iloc[-1 - h]
        ret = g - (b.iloc[-1] - b.iloc[-1 - h]) if f["ret"] == "excess" else np.expm1(g)
        score = score + _z(ret / risk(f["dwin"]) ** f["pow"])
    for h in (126, 189, 252):  # matrix axes are the same for every formula
        strength = strength + _z(log.iloc[-1] - log.iloc[-1 - h])
    dd252 = downside(252)
    q = c.iloc[-253:]
    out = pd.DataFrame({
        "score": score / len(f["h"]),
        "strength_pct": strength.rank(pct=True) * 100,
        "steady_pct": (-dd252).rank(pct=True) * 100,
        "ret_6m": np.expm1(log.iloc[-1] - log.iloc[-127]) * 100,
        "ret_12m": np.expm1(log.iloc[-1] - log.iloc[-253]) * 100,
        "downside_ann": dd252 * np.sqrt(252) * 100,
        "worst_fall": (q / q.cummax() - 1).min() * 100,
        "close": c.iloc[-1],
    })
    out["strength"] = np.select([out["strength_pct"] >= 70, out["strength_pct"] >= 30], STRENGTH[:2], STRENGTH[2])
    out["steadiness"] = np.select([out["steady_pct"] >= 70, out["steady_pct"] >= 30], STEADINESS[:2], STEADINESS[2])
    out = out.sort_values("score", ascending=False)
    out.insert(0, "rank", np.arange(1, len(out) + 1))
    out.index.name = "symbol"
    return out


def market_state(panel: dict[str, Any], eligible: list[str]) -> dict[str, Any]:
    """Two checks: NIFTY 500 above its 200-day average, and over half the stocks above theirs."""
    b = panel["bench"].iloc[-200:]
    c = panel["close"].ffill()[eligible].iloc[-200:]
    above = c.iloc[-1] > c.mean().where(c.notna().all())
    idx_ok, breadth = bool(b.iloc[-1] > b.mean()), float(above.mean() * 100)
    k = int(idx_ok) + int(breadth > 50)
    return {"index_ok": idx_ok, "index_gap": float(b.iloc[-1] / b.mean() - 1) * 100, "breadth": breadth,
            "exposure": k / 2, "label": ("Unsupportive", "Mixed", "Supportive")[k]}


def action(rank: float, exposure: float) -> str:
    if rank <= BUY_RANK:
        return "BUY" if exposure == 1 else ("BUY HALF SIZE" if exposure == 0.5 else "WAIT (market weak)")
    return "HOLD if owned" if rank <= EXIT_RANK else "AVOID / EXIT"


def load_backtest() -> dict[str, Any] | None:
    try:
        return json.loads((VOLAR_DIR / "backtest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
