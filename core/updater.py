"""Fetch-once-then-incremental updater for the NIFTY 500 stock store.

(c) Dr Shantanu Samanta. For education only - not investment advice.
"""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from typing import Any, Callable

from .nifty_indices_client import NiftyIndicesClient
from .nse_client import NSEClient
from .screener_client import ScreenerClient, is_outdated, latest_periods
from .storage import Storage

START = date(2010, 1, 1)
BENCHMARKS = ("NIFTY 500", "NIFTY 50")
Log = Callable[[str], None]


# ------------------------------------------------------------------ universe
def refresh_universe(nse: NSEClient, st: Storage, log: Log = print) -> list[str]:
    """Update NIFTY 500 membership. Returns symbols that are new to the store."""
    today = date.today().isoformat()
    live = nse.nifty500_list()
    if len(live) < 450:
        raise RuntimeError(f"NIFTY 500 list looks incomplete ({len(live)} rows)")
    uni = st.universe()
    known = set(uni["symbol"]) if not uni.empty else set()
    first = dict(zip(uni["symbol"], uni["first_seen"])) if not uni.empty else {}
    live_syms = {r["symbol"] for r in live}
    rows = [{**r, "in_nifty500": 1, "first_seen": first.get(r["symbol"]) or today, "last_seen": today} for r in live]
    for _, r in uni.iterrows():
        if r["symbol"] not in live_syms:
            rows.append({**r.to_dict(), "in_nifty500": 0})
    st.upsert("universe", rows)
    new = sorted(live_syms - known)
    gone = sorted(s for s in known - live_syms if int(uni.set_index("symbol").at[s, "in_nifty500"] or 0))
    if new:
        log(f"Universe: {len(new)} new symbols: {', '.join(new[:15])}{'…' if len(new) > 15 else ''}")
    if gone:
        log(f"Universe: {len(gone)} left NIFTY 500 (data kept): {', '.join(gone[:15])}")
    return new


class SymbolMapper:
    """Map a bhavcopy symbol on a given date to today's symbol (NSE symbol-change file) or by ISIN."""

    def __init__(self, changes: list[tuple[str, str, str]], tracked: set[str], isin_map: dict[str, str]) -> None:
        self.by_old: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for old, new, eff in changes:
            self.by_old[old].append((eff, new))
        for v in self.by_old.values():
            v.sort()
        self.tracked = tracked
        self.isin_map = isin_map

    def __call__(self, sym: str, isin: str, d_iso: str) -> str | None:
        s = sym
        for _ in range(10):
            nxt = next(((eff, new) for eff, new in self.by_old.get(s, []) if eff > d_iso), None)
            if not nxt:
                break
            s = nxt[1]
            d_iso = nxt[0]  # later changes must come after this one
        if s in self.tracked:
            return s
        return self.isin_map.get(isin)


# ------------------------------------------------------------------ prices
def trading_days(start: date, end: date) -> list[date]:
    """Every calendar day: NSE also holds special weekend sessions (Budget days, Muhurat trading)."""
    d, out = start, []
    while d <= end:
        out.append(d)
        d += timedelta(days=1)
    return out


def ingest_bhavcopies(nse: NSEClient, st: Storage, mapper: SymbolMapper, dates: list[date],
                      only: set[str] | None = None, workers: int = 4, log: Log = print,
                      record_dates: bool = True) -> set[str]:
    """Download bhavcopies for `dates`, keep tracked symbols (or `only`), store. Returns touched months."""
    months: set[str] = set()
    today = date.today()
    done_dates: list[dict[str, Any]] = []

    def work(d: date):
        return d, nse.bhavcopy(d)

    n = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(work, d) for d in dates]
        batch: list[dict[str, Any]] = []
        for fut in as_completed(futs):
            try:
                d, rows = fut.result()
            except Exception as exc:
                log(f"  ! bhavcopy failed: {exc}")
                continue
            n += 1
            if rows is None:
                if (today - d).days > 4:
                    done_dates.append({"trade_date": d.isoformat(), "n_rows": 0})
                continue
            picked: dict[str, dict[str, Any]] = {}
            for r in rows:
                s = mapper(r["symbol"], r["isin"], r["trade_date"])
                if not s or (only is not None and s not in only):
                    continue
                if s in picked and picked[s]["series"] == "EQ":
                    continue
                r = dict(r, symbol=s)
                r.pop("isin", None)
                picked[s] = r
            batch.extend(picked.values())
            done_dates.append({"trade_date": d.isoformat(), "n_rows": len(picked)})
            months.add(d.isoformat()[:7])
            if len(batch) > 50_000:
                st.upsert("prices", batch)
                batch = []
            if n % 250 == 0:
                log(f"  bhavcopy {n}/{len(dates)} files")
        st.upsert("prices", batch)
    if record_dates:
        st.upsert("bhav_dates", done_dates)
    return months


def update_prices(nse: NSEClient, st: Storage, new_symbols: list[str], workers: int = 4, log: Log = print) -> set[str]:
    uni = st.universe()
    tracked = set(uni["symbol"])
    isin_map = {r["isin"]: r["symbol"] for _, r in uni.iterrows() if r["isin"]}
    try:
        changes = nse.symbol_changes()
    except Exception as exc:
        log(f"! symbol-change file failed ({exc}); continuing without it")
        changes = []
    mapper = SymbolMapper(changes, tracked, isin_map)
    have = st.ingested_dates()
    all_days = trading_days(START, date.today())
    todo = [d for d in all_days if d.isoformat() not in have]
    log(f"Prices: {len(todo)} trading days to fetch")
    months = ingest_bhavcopies(nse, st, mapper, todo, workers=workers, log=log)

    # Newly added stocks need their history from 2010 (one-time rescan of past files, only for them)
    if new_symbols and have:
        with st.connect() as c:
            has_px = {r[0] for r in c.execute("SELECT DISTINCT symbol FROM prices WHERE trade_date < ?",
                                              ((date.today() - timedelta(days=30)).isoformat(),))}
        need = set(new_symbols) - has_px
        if need:
            past = [d for d in all_days if d.isoformat() in have]
            log(f"Prices: backfilling {len(need)} new symbols from 2010 ({len(past)} files)")
            months |= ingest_bhavcopies(nse, st, mapper, past, only=need, workers=workers, log=log,
                                        record_dates=False)
    return months


# ------------------------------------------------------------------ benchmarks
def update_indices(ni: NiftyIndicesClient, st: Storage, log: Log = print) -> None:
    for name in BENCHMARKS:
        df = st.index_df(name)
        start = START if df.empty else date.fromisoformat(df["trade_date"].iloc[-1]) - timedelta(days=10)
        rows = ni.fetch_index_history(index_name=name, start_date=start, end_date=date.today())
        st.upsert("index_daily", [{"index_name": name, **{k: r.get(k) for k in
                                   ("trade_date", "close", "pe", "pb", "div_yield")}} for r in rows])
        log(f"Index {name}: {len(rows)} rows from {start}")


def update_gsec(ni: NiftyIndicesClient, st: Storage, log: Log = print) -> None:
    try:
        rows = ni.fetch_india_10y_gsec()
        st.upsert("gsec_yield", rows)
        log(f"G-Sec: {len(rows)} rows")
    except Exception as exc:
        log(f"! G-Sec refresh failed: {exc}")


# ------------------------------------------------------------------ fundamentals
def update_fundamentals(sc: ScreenerClient, st: Storage, rotate: int = 100, only: list[str] | None = None,
                        log: Log = print) -> int:
    uni = st.universe()
    members = list(uni.loc[uni["in_nifty500"] == 1, "symbol"])
    status = st.fund_status()
    fetched = dict(zip(status["symbol"], status["fetched_on"])) if not status.empty else {}
    if only:
        todo = list(only)
    else:
        missing = [s for s in members if s not in fetched]
        stale = sorted((s for s in members if s in fetched), key=lambda s: fetched[s])[:max(0, rotate - len(missing))]
        todo = missing + stale
    log(f"Fundamentals: fetching {len(todo)} companies from Screener.in")
    ok = 0
    for i, s in enumerate(todo, 1):
        try:
            rows, basis = sc.fetch(s)
        except Exception as exc:
            log(f"  ! {s}: {exc}")
            continue
        if rows and is_outdated(rows):
            log(f"  ! {s}: latest accounts look old on both pages ({basis}: {latest_periods(rows)})")
        if rows:
            st.delete_fundamentals(s)
            st.upsert("fundamentals", [{"symbol": s, **{k: r.get(k) for k in
                                         ("kind", "period_end", "eps", "net_profit", "payout_pct", "equity", "share_cap")}}
                                       for r in rows])
            ok += 1
        st.upsert("fund_status", [{"symbol": s, "basis": basis or "none", "fetched_on": date.today().isoformat(),
                                   "n_rows": len(rows)}])
        if i % 50 == 0:
            log(f"  fundamentals {i}/{len(todo)}")
    return ok


# ------------------------------------------------------------------ corporate actions
def update_corp_actions(nse: NSEClient, st: Storage, workers: int = 3, log: Log = print) -> int:
    """Per-symbol history once (from 2010) for stocks not yet fetched, then a market-wide sweep of recent weeks."""
    uni = st.universe()
    tracked = set(uni["symbol"])
    isin_map = {r["isin"]: r["symbol"] for _, r in uni.iterrows() if r["isin"]}
    status = st.df("SELECT symbol FROM ca_status")
    done = set(status["symbol"]) if not status.empty else set()
    todo = sorted(tracked - done)
    today = date.today()
    rows: list[dict[str, Any]] = []
    stat: list[dict[str, Any]] = []
    if todo:
        log(f"Corporate actions: full history for {len(todo)} symbols")

        def one(sym: str):
            return sym, nse.corporate_actions(sym, START, today)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for fut in as_completed([pool.submit(one, s) for s in todo]):
                try:
                    sym, evs = fut.result()
                except Exception as exc:
                    log(f"  ! corporate actions: {exc}")
                    continue
                rows += [dict(e, symbol=sym) for e in evs]
                stat.append({"symbol": sym, "fetched_on": today.isoformat()})
    try:
        recent = nse.corporate_actions(None, today - timedelta(days=45), today + timedelta(days=7))
        for e in recent:
            sym = e["symbol"] if e["symbol"] in tracked else isin_map.get(e["isin"])
            if sym:
                rows.append(dict(e, symbol=sym))
    except Exception as exc:
        log(f"  ! corporate actions (recent sweep): {exc}")
    st.upsert("corp_actions", [{k: r.get(k) for k in ("symbol", "ex_date", "kind", "factor", "subject")} for r in rows])
    st.upsert("ca_status", stat)
    log(f"Corporate actions: {len(rows)} events stored")
    return len(rows)
