"""Universe-wide scoring (valuation Z-scores + relative strength for all NIFTY 500 stocks).

Shared by the app (on-demand, cached) and update_data.py (nightly precompute at default settings,
saved to data/history/summary_latest.json so the app opens instantly).

(c) Dr Shantanu Samanta. For education only - not investment advice.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd

from .analytics import compute_screener_summaries
from .features import all_frames
from .rs_analytics import build_sectoral_plain_summary, classify_combined_signal, compute_universe_relative_strength
from .storage import HIST, Storage

SUMMARY_FILE = HIST / "summary_latest.json"
DEFAULTS = {"lookback_years": 3.0, "window_mode": "calendar"}
COLS = ["index_name", "trade_date", "close", "pe", "pb", "div_yield"]


def members(st: Storage) -> list[dict[str, Any]]:
    uni = st.universe()
    uni = uni[uni["in_nifty500"] == 1].sort_values("symbol")
    return [{"index_name": r["symbol"], "category": r["industry"] or "Other", "name": r["name"]}
            for _, r in uni.iterrows()]


def score_universe(st: Storage, lookback_years: float, window_mode: str, benchmarks: tuple[str, ...],
                   gsec_override: float | None = None) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Returns (summaries by symbol, {benchmark: rs_universe})."""
    cat = members(st)
    syms = {m["index_name"] for m in cat}
    cmap = {m["index_name"]: m for m in cat}
    since = (date.today() - timedelta(days=int((lookback_years + 3) * 365.25))).isoformat()
    px = st.all_prices(since)
    px = px[px["symbol"].isin(syms)]
    frames = all_frames(px, st.fundamentals(), st.corp_actions())
    gsec = st.gsec()
    summaries = compute_screener_summaries(frames[COLS], lookback_years=lookback_years, window_mode=window_mode,
                                           gsec_df=gsec, gsec_override=gsec_override)
    rs: dict[str, dict[str, Any]] = {}
    for b in benchmarks:
        bmk = st.index_df(b)
        bmk = bmk[bmk["trade_date"] >= since].assign(index_name=b)
        all_df = pd.concat([frames[COLS], bmk[COLS]], ignore_index=True)
        u = compute_universe_relative_strength(all_df, benchmark_name=b, catalog_map=cmap,
                                               val_summaries=summaries, metric="composite")
        u["items"] = [it for it in u.get("items", []) if it["index_name"] in syms]
        rs[b] = u
    return summaries, rs


def reclassify(rs_universe: dict[str, Any], summaries: dict[str, Any], metric: str, benchmark: str) -> dict[str, Any]:
    """Re-run the value+momentum signal for a different valuation basis without recomputing RS."""
    if metric == "composite":
        return rs_universe
    items = []
    for it in rs_universe.get("items", []):
        sig = classify_combined_signal(summaries.get(it["index_name"]), it, metric=metric)
        items.append({**it, **sig})
    return {"items": items, "sectoral_summary": build_sectoral_plain_summary(items, benchmark)}


def _clean(o: Any) -> Any:
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return None if f != f or f in (float("inf"), float("-inf")) else round(f, 4)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return o


def write_precomputed(st: Storage, benchmarks: tuple[str, ...] = ("NIFTY 500", "NIFTY 50")) -> bool:
    summaries, rs = score_universe(st, DEFAULTS["lookback_years"], DEFAULTS["window_mode"], benchmarks)
    asof = st.df("SELECT MAX(trade_date) AS d FROM prices")["d"].iloc[0]
    payload = _clean({"asof": asof, **DEFAULTS, "summaries": summaries, "rs": rs})
    data = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if SUMMARY_FILE.exists() and SUMMARY_FILE.read_bytes() == data:
        return False
    SUMMARY_FILE.write_bytes(data)
    return True


def read_precomputed(asof: str) -> dict[str, Any] | None:
    """Precomputed defaults, if they match the latest stored trading day."""
    if not SUMMARY_FILE.exists():
        return None
    try:
        d = json.loads(SUMMARY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if d.get("asof") == asof else None
