"""SQLite working store rebuilt from the permanent history files kept in the GitHub repo.

Permanent store (committed, survives Streamlit Cloud reboots):
    data/history/universe.csv                    NIFTY 500 members (+ past members still tracked)
    data/history/prices/YYYY/YYYY-MM.csv.gz      daily unadjusted OHLC, prev close, volume (one file / month)
    data/history/fundamentals.csv                quarterly + annual EPS, net profit, payout, book equity
    data/history/fund_status.csv                 when each stock's fundamentals were last fetched
    data/history/indices.csv                     NIFTY 500 / NIFTY 50 daily close (+ P/E, P/B, DY)
    data/history/gsec_10y.csv                    India 10Y G-Sec (monthly, FRED)
    data/history/bhav_dates.csv                  trading days already ingested
    data/history/corp_actions.csv                bonus / split / consolidation / demerger events (NSE)
Working store (local, rebuilt automatically, not committed): data/stocks.db

(c) Dr Shantanu Samanta. For education only - not investment advice.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DB_PATH = DATA_DIR / "stocks.db"
HIST = DATA_DIR / "history"
PRICES_DIR = HIST / "prices"

# table -> (csv file, columns, primary key, gzip?)
FLAT = {
    "universe": ("universe.csv", ["symbol", "name", "industry", "isin", "in_nifty500", "first_seen", "last_seen"], ["symbol"]),
    "fundamentals": ("fundamentals.csv", ["symbol", "kind", "period_end", "eps", "net_profit", "payout_pct", "equity", "share_cap"],
                     ["symbol", "kind", "period_end"]),
    "fund_status": ("fund_status.csv", ["symbol", "basis", "fetched_on", "n_rows"], ["symbol"]),
    "index_daily": ("indices.csv", ["index_name", "trade_date", "close", "pe", "pb", "div_yield"], ["index_name", "trade_date"]),
    "gsec_yield": ("gsec_10y.csv", ["obs_date", "yield_pct"], ["obs_date"]),
    "bhav_dates": ("bhav_dates.csv", ["trade_date", "n_rows"], ["trade_date"]),
    "corp_actions": ("corp_actions.csv", ["symbol", "ex_date", "kind", "factor", "subject"], ["symbol", "ex_date", "kind"]),
    "ca_status": ("ca_status.csv", ["symbol", "fetched_on"], ["symbol"]),
}
PRICE_COLS = ["symbol", "trade_date", "series", "open", "high", "low", "close", "prev_close", "volume"]
NUMERIC = {"eps", "net_profit", "payout_pct", "equity", "share_cap", "close", "pe", "pb", "div_yield", "yield_pct",
           "open", "high", "low", "prev_close", "volume", "in_nifty500", "n_rows", "factor"}


def _fmt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        if v != v:
            return ""
        return f"{v:.4f}".rstrip("0").rstrip(".")
    return str(v)


def _parse(col: str, v: str) -> Any:
    if col in NUMERIC:
        if v == "" or v is None:
            return None
        try:
            return float(v)
        except ValueError:
            return None
    return v


def _sig(p: Path) -> str:
    st = p.stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def _hash(p: Path) -> str:
    return hashlib.sha1(p.read_bytes()).hexdigest()


def _write_if_changed(path: Path, data: bytes) -> bool:
    if path.exists() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    return True


class Storage:
    def __init__(self, db_path: Path | str = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()
        self.sync_from_history()

    def connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path, timeout=60, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL;")
        c.execute("PRAGMA synchronous=NORMAL;")
        return c

    def _init(self) -> None:
        with self.connect() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS universe (symbol TEXT PRIMARY KEY, name TEXT, industry TEXT, isin TEXT,
                    in_nifty500 INTEGER DEFAULT 0, first_seen TEXT, last_seen TEXT);
                CREATE TABLE IF NOT EXISTS prices (symbol TEXT NOT NULL, trade_date TEXT NOT NULL, series TEXT,
                    open REAL, high REAL, low REAL, close REAL, prev_close REAL, volume REAL,
                    PRIMARY KEY (symbol, trade_date));
                CREATE INDEX IF NOT EXISTS idx_prices_date ON prices (trade_date);
                CREATE TABLE IF NOT EXISTS fundamentals (symbol TEXT NOT NULL, kind TEXT NOT NULL, period_end TEXT NOT NULL,
                    eps REAL, net_profit REAL, payout_pct REAL, equity REAL, share_cap REAL, PRIMARY KEY (symbol, kind, period_end));
                CREATE TABLE IF NOT EXISTS fund_status (symbol TEXT PRIMARY KEY, basis TEXT, fetched_on TEXT, n_rows REAL);
                CREATE TABLE IF NOT EXISTS index_daily (index_name TEXT NOT NULL, trade_date TEXT NOT NULL,
                    close REAL, pe REAL, pb REAL, div_yield REAL, PRIMARY KEY (index_name, trade_date));
                CREATE TABLE IF NOT EXISTS gsec_yield (obs_date TEXT PRIMARY KEY, yield_pct REAL);
                CREATE TABLE IF NOT EXISTS bhav_dates (trade_date TEXT PRIMARY KEY, n_rows REAL);
                CREATE TABLE IF NOT EXISTS corp_actions (symbol TEXT NOT NULL, ex_date TEXT NOT NULL, kind TEXT NOT NULL,
                    factor REAL, subject TEXT, PRIMARY KEY (symbol, ex_date, kind));
                CREATE TABLE IF NOT EXISTS ca_status (symbol TEXT PRIMARY KEY, fetched_on TEXT);
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
                """
            )
            if "share_cap" not in {r["name"] for r in c.execute("PRAGMA table_info(fundamentals)")}:  # older stocks.db
                c.execute("ALTER TABLE fundamentals ADD COLUMN share_cap REAL")

    # ------------------------------------------------------------ generic upsert
    @staticmethod
    def _upsert(c: sqlite3.Connection, table: str, cols: list[str], pk: list[str], rows: Iterable[Iterable[Any]]) -> None:
        upd = ", ".join(f"{k} = excluded.{k}" for k in cols if k not in pk)
        sql = (f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
               f"ON CONFLICT({', '.join(pk)}) DO " + (f"UPDATE SET {upd}" if upd else "NOTHING"))
        c.executemany(sql, rows)

    def upsert(self, table: str, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        if table == "prices":
            cols, pk = PRICE_COLS, ["symbol", "trade_date"]
        else:
            _, cols, pk = FLAT[table]
        with self.connect() as c:
            self._upsert(c, table, cols, pk, [[r.get(k) for k in cols] for r in rows])

    def delete_fundamentals(self, symbol: str) -> None:
        with self.connect() as c:
            c.execute("DELETE FROM fundamentals WHERE symbol = ?", (symbol,))

    # ------------------------------------------------------------ history -> db
    def _history_files(self) -> list[Path]:
        files = [HIST / f for f, _, _ in FLAT.values() if (HIST / f).exists()]
        if PRICES_DIR.exists():
            files += sorted(PRICES_DIR.glob("*/*.csv.gz"))
        return files

    def sync_from_history(self) -> bool:
        files = self._history_files()
        if not files:
            return False
        with self.connect() as c:
            row = c.execute("SELECT value FROM meta WHERE key='history_files'").fetchone()
            known = json.loads(row["value"]) if row else {}
            changed = []
            for p in files:
                rel = p.relative_to(HIST).as_posix()
                prev = known.get(rel) or {}
                sig = _sig(p)
                if prev.get("sig") == sig:
                    continue
                h = _hash(p)
                if prev.get("hash") != h:
                    changed.append((p, rel, h))
                known[rel] = {"sig": sig, "hash": h}
            for p, rel, h in changed:
                if p.suffix == ".gz":
                    with gzip.open(p, "rt", newline="", encoding="utf-8") as fh:
                        rd = list(csv.DictReader(fh))
                    self._upsert(c, "prices", PRICE_COLS, ["symbol", "trade_date"],
                                 [[_parse(k, r.get(k, "")) for k in PRICE_COLS] for r in rd])
                else:
                    table = next(t for t, (f, _, _) in FLAT.items() if f == p.name)
                    _, cols, pk = FLAT[table]
                    with open(p, newline="", encoding="utf-8") as fh:
                        rd = list(csv.DictReader(fh))
                    if table == "fundamentals":  # file is the full truth for each symbol it lists
                        syms = {r["symbol"] for r in rd}
                        c.executemany("DELETE FROM fundamentals WHERE symbol = ?", [(s,) for s in syms])
                    self._upsert(c, table, cols, pk, [[_parse(k, r.get(k, "")) for k in cols] for r in rd])
            c.execute("INSERT INTO meta (key, value) VALUES ('history_files', ?) "
                      "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (json.dumps(known),))
        return bool(changed)

    # ------------------------------------------------------------ db -> history
    def export_history(self, months: Iterable[str] | None = None) -> list[Path]:
        changed: list[Path] = []
        HIST.mkdir(parents=True, exist_ok=True)
        with self.connect() as c:
            if months is None:
                months = [r[0] for r in c.execute("SELECT DISTINCT substr(trade_date,1,7) FROM prices ORDER BY 1")]
            for ym in sorted(set(months)):
                rows = c.execute(f"SELECT {', '.join(PRICE_COLS)} FROM prices WHERE trade_date >= ? AND trade_date < ? "
                                 "ORDER BY symbol, trade_date", (f"{ym}-01", f"{ym}-32")).fetchall()
                if not rows:
                    continue
                buf = io.StringIO()
                w = csv.writer(buf, lineterminator="\n")
                w.writerow(PRICE_COLS)
                for r in rows:
                    w.writerow([_fmt(r[k]) for k in PRICE_COLS])
                raw = io.BytesIO()
                with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, compresslevel=9) as gz:
                    gz.write(buf.getvalue().encode("utf-8"))
                p = PRICES_DIR / ym[:4] / f"{ym}.csv.gz"
                if _write_if_changed(p, raw.getvalue()):
                    changed.append(p)
            for table, (fname, cols, pk) in FLAT.items():
                rows = c.execute(f"SELECT {', '.join(cols)} FROM {table} ORDER BY {', '.join(pk)}").fetchall()
                buf = io.StringIO()
                w = csv.writer(buf, lineterminator="\n")
                w.writerow(cols)
                for r in rows:
                    w.writerow([_fmt(r[k]) for k in cols])
                p = HIST / fname
                if _write_if_changed(p, buf.getvalue().encode("utf-8")):
                    changed.append(p)
            known = {}
            for p in self._history_files():
                known[p.relative_to(HIST).as_posix()] = {"sig": _sig(p), "hash": _hash(p)}
            c.execute("INSERT INTO meta (key, value) VALUES ('history_files', ?) "
                      "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (json.dumps(known),))
        return changed

    # ------------------------------------------------------------ reads
    def df(self, sql: str, params: tuple = ()) -> pd.DataFrame:
        with self.connect() as c:
            return pd.read_sql_query(sql, c, params=params)

    def universe(self) -> pd.DataFrame:
        return self.df("SELECT * FROM universe ORDER BY symbol")

    def ingested_dates(self) -> set[str]:
        return set(self.df("SELECT trade_date FROM bhav_dates")["trade_date"])

    def prices(self, symbol: str) -> pd.DataFrame:
        return self.df("SELECT * FROM prices WHERE symbol = ? ORDER BY trade_date", (symbol,))

    def all_prices(self, since: str = "0000") -> pd.DataFrame:
        return self.df("SELECT symbol, trade_date, open, close FROM prices WHERE trade_date >= ? "
                       "ORDER BY symbol, trade_date", (since,))

    def fundamentals(self, symbol: str | None = None) -> pd.DataFrame:
        if symbol:
            return self.df("SELECT * FROM fundamentals WHERE symbol = ? ORDER BY kind, period_end", (symbol,))
        return self.df("SELECT * FROM fundamentals ORDER BY symbol, kind, period_end")

    def index_df(self, name: str) -> pd.DataFrame:
        return self.df("SELECT trade_date, close, pe, pb, div_yield FROM index_daily WHERE index_name = ? "
                       "ORDER BY trade_date", (name,))

    def gsec(self) -> pd.DataFrame:
        return self.df("SELECT obs_date, yield_pct FROM gsec_yield ORDER BY obs_date")

    def corp_actions(self, symbol: str | None = None) -> pd.DataFrame:
        if symbol:
            return self.df("SELECT * FROM corp_actions WHERE symbol = ? ORDER BY ex_date", (symbol,))
        return self.df("SELECT * FROM corp_actions ORDER BY symbol, ex_date")

    def fund_status(self) -> pd.DataFrame:
        return self.df("SELECT * FROM fund_status")
