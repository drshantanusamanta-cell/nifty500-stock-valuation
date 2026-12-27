"""Screener.in company-page parser for per-share fundamentals.

Screener restates past EPS to today's share count (bonus/split adjusted), so these figures pair
with split/bonus-adjusted prices. Book value per share = (Equity Capital + Reserves) / shares, where shares
come from today's count (market cap / price) carried back with Equity Capital (see features._shares).
Dividend per share = EPS x Dividend Payout %.

(c) Dr Shantanu Samanta. For education only - not investment advice.
"""

from __future__ import annotations

import html
import re
import time
from datetime import date
from typing import Any

import requests

BASE = "https://www.screener.in/company"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
# Results are public some weeks after the period ends; use these lags so nothing is "known" early.
LAG_DAYS = {"Q": 45, "A": 60, "B": 60}


def _num(t: str | None) -> float | None:
    if t is None:
        return None
    t = t.replace(",", "").replace("%", "").strip()
    if t in ("", "-", "--"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _period_end(label: str) -> date | None:
    m = re.match(r"([A-Za-z]{3})\s+(\d{4})", label.strip())
    if not m or m.group(1) not in MONTHS:
        return None
    y, mo = int(m.group(2)), MONTHS[m.group(1)]
    nxt = date(y + (mo == 12), mo % 12 + 1, 1)
    return date.fromordinal(nxt.toordinal() - 1)


def _table(page: str, section: str) -> tuple[list[str], dict[str, list[str]]]:
    i = page.find(f'id="{section}"')
    if i < 0:
        return [], {}
    seg = page[i:]
    end = seg.find("</table>")
    if end < 0:
        return [], {}
    t = seg[:end]
    heads = [re.sub(r"<[^>]+>", "", html.unescape(h)).strip() for h in re.findall(r"<th[^>]*>(.*?)</th>", t, re.S)]
    rows: dict[str, list[str]] = {}
    for r in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
        cells = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", c))).strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)]
        if cells:
            key = cells[0].replace("\xa0", " ").rstrip(" +").strip()
            rows[key] = cells[1:]
    return heads[1:], rows


def _row(rows: dict[str, list[str]], *prefixes: str) -> list[str] | None:
    for p in prefixes:
        for k, v in rows.items():
            if k.lower().startswith(p.lower()):
                return v
    return None


def top_ratio(page: str, label: str) -> float | None:
    m = re.search(re.escape(label) + r'.*?<span class="number">([\d,.\-]+)</span>', page, re.S)
    return _num(m.group(1)) if m else None


def parse_company(page: str) -> list[dict[str, Any]]:
    """Return fundamentals rows: kind Q (quarter), A (annual), B (balance sheet), S (shares now, crore)."""
    out: list[dict[str, Any]] = []
    mcap, price = top_ratio(page, "Market Cap"), top_ratio(page, "Current Price")
    if mcap and price and price > 0:
        out.append({"kind": "S", "period_end": date.today().isoformat(), "eps": None,
                    "net_profit": None, "equity": mcap / price})  # equity field carries share count (crore)

    heads, rows = _table(page, "quarters")
    eps = _row(rows, "EPS in Rs", "EPS")
    np_ = _row(rows, "Net Profit", "Profit after tax")
    for i, h in enumerate(heads):
        pe = _period_end(h)
        if pe is None:
            continue
        out.append({"kind": "Q", "period_end": pe.isoformat(),
                    "eps": _num(eps[i]) if eps and i < len(eps) else None,
                    "net_profit": _num(np_[i]) if np_ and i < len(np_) else None})

    heads, rows = _table(page, "profit-loss")
    eps = _row(rows, "EPS in Rs", "EPS")
    np_ = _row(rows, "Net Profit", "Profit after tax")
    pay = _row(rows, "Dividend Payout")
    for i, h in enumerate(heads):
        pe = _period_end(h)
        if pe is None:  # skips "TTM"
            continue
        out.append({"kind": "A", "period_end": pe.isoformat(),
                    "eps": _num(eps[i]) if eps and i < len(eps) else None,
                    "net_profit": _num(np_[i]) if np_ and i < len(np_) else None,
                    "payout_pct": _num(pay[i]) if pay and i < len(pay) else None})

    heads, rows = _table(page, "balance-sheet")
    eqc = _row(rows, "Equity Capital", "Share Capital")
    res = _row(rows, "Reserves")
    for i, h in enumerate(heads):
        pe = _period_end(h)
        if pe is None:
            continue
        e = _num(eqc[i]) if eqc and i < len(eqc) else None
        r = _num(res[i]) if res and i < len(res) else None
        out.append({"kind": "B", "period_end": pe.isoformat(),
                    "equity": (e or 0.0) + (r or 0.0) if (e is not None or r is not None) else None,
                    "share_cap": e})
    return out


# Oldest acceptable latest figure, in days: a quarter plus its filing time; a year plus the next year's filing time.
MAX_AGE_DAYS = {"Q": 230, "A": 500, "B": 500}


def _n_eps(rows: list[dict[str, Any]]) -> int:
    return sum(1 for x in rows if x["kind"] in ("Q", "A") and x.get("eps") is not None)


def latest_periods(rows: list[dict[str, Any]]) -> dict[str, str]:
    """Latest period end that has a figure, for quarterly EPS (Q), annual EPS (A) and book equity (B); "" if none."""
    out = {"Q": "", "A": "", "B": ""}
    for x in rows:
        k = x["kind"]
        if k in out and x.get("equity" if k == "B" else "eps") is not None:
            out[k] = max(out[k], x["period_end"])
    return out


def is_outdated(rows: list[dict[str, Any]], today: date | None = None) -> bool:
    """True if the annual EPS or book equity is missing or old, or the quarterly EPS (when present) is old."""
    today = today or date.today()
    last = latest_periods(rows)
    if not last["A"] or not last["B"]:
        return True
    return any(v and (today - date.fromisoformat(v)).days > MAX_AGE_DAYS[k] for k, v in last.items())


class ScreenerClient:
    def __init__(self, timeout: int = 30, pause: float = 1.0) -> None:
        self.s = requests.Session()
        self.s.headers.update(HEADERS)
        self.timeout = timeout
        self.pause = pause

    def _page_rows(self, path: str) -> list[dict[str, Any]]:
        for attempt in range(3):
            r = self.s.get(path, timeout=self.timeout)
            if r.status_code == 429:
                time.sleep(10 * (attempt + 1))
                continue
            break
        time.sleep(self.pause)
        return parse_company(r.text) if r.status_code == 200 else []

    def fetch(self, symbol: str) -> tuple[list[dict[str, Any]], str]:
        """Fundamentals for `symbol`: consolidated while it is up to date, else standalone.

        Some companies stopped publishing consolidated accounts (e.g. COLPAL in 2010, TATAELXSI in 2015) but
        Screener keeps the old page, so a page is only trusted if its latest figures are recent.
        """
        con = self._page_rows(f"{BASE}/{symbol}/consolidated/")
        if _n_eps(con) >= 4 and not is_outdated(con):
            if not any(x["kind"] == "S" for x in con):  # some consolidated pages leave the price box blank
                con += [x for x in self._page_rows(f"{BASE}/{symbol}/") if x["kind"] == "S"]
            return con, "consolidated"
        std = self._page_rows(f"{BASE}/{symbol}/")
        if not _n_eps(std):
            return (con, "consolidated") if _n_eps(con) else ([], "")
        if not _n_eps(con):
            return std, "standalone"
        # Up-to-date page first, then the one with enough history, then the newer one; consolidated wins ties.
        def rank(rows: list[dict[str, Any]]) -> tuple:
            return not is_outdated(rows), _n_eps(rows) >= 4, sorted(latest_periods(rows).values())
        return (std, "standalone") if rank(std) > rank(con) else (con, "consolidated")
