"""NSE archive client: NIFTY 500 constituents, symbol changes, and daily CM bhavcopy files.

Bhavcopy formats:
  - up to 05-Jul-2024: content/historical/EQUITIES/YYYY/MON/cmDDMONYYYYbhav.csv.zip
  - from 08-Jul-2024 : content/cm/BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv.zip  (UDiFF)

(c) Dr Shantanu Samanta. For education only - not investment advice.
"""

from __future__ import annotations

import csv
import io
import re
import threading
import zipfile
from datetime import date, datetime
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ARCHIVE = "https://nsearchives.nseindia.com"
NIFTY500_LIST_URL = f"{ARCHIVE}/content/indices/ind_nifty500list.csv"
SYMBOL_CHANGE_URL = f"{ARCHIVE}/content/equities/symbolchange.csv"
CA_API = "https://www.nseindia.com/api/corporates-corporateActions"
UDIFF_START = date(2024, 7, 8)
KEEP_SERIES = {"EQ", "BE", "BZ", "RR"}  # BE/BZ: trade-for-trade; RR: REIT units (in NIFTY 500)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}


def _f(v: Any) -> float | None:
    if v is None:
        return None
    t = str(v).strip().replace(",", "")
    if t in ("", "-", "NA"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


class NSEClient:
    def __init__(self, timeout: int = 30) -> None:
        self.timeout = timeout
        self._local = threading.local()

    def _session(self) -> requests.Session:
        s = getattr(self._local, "s", None)
        if s is None:
            s = requests.Session()
            s.headers.update(HEADERS)
            retry = Retry(total=3, backoff_factor=0.8, status_forcelist=[429, 500, 502, 503, 504],
                          allowed_methods=["GET"])
            s.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=8))
            self._local.s = s
        return s

    def _get(self, url: str) -> requests.Response:
        return self._session().get(url, timeout=self.timeout)

    # ---------------------------------------------------------------- universe
    def nifty500_list(self) -> list[dict[str, str]]:
        r = self._get(NIFTY500_LIST_URL)
        r.raise_for_status()
        rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
        out = []
        for row in rows:
            sym = (row.get("Symbol") or "").strip()
            if sym:
                out.append({
                    "symbol": sym,
                    "name": (row.get("Company Name") or "").strip(),
                    "industry": (row.get("Industry") or "").strip(),
                    "isin": (row.get("ISIN Code") or "").strip(),
                })
        return out

    def symbol_changes(self) -> list[tuple[str, str, str]]:
        """[(old, new, effective ISO date)] sorted by date."""
        r = self._get(SYMBOL_CHANGE_URL)
        r.raise_for_status()
        rows = list(csv.reader(io.StringIO(r.content.decode("latin-1"))))
        out = []
        for row in rows[1:]:
            if len(row) < 4:
                continue
            old, new, eff = row[1].strip(), row[2].strip(), row[3].strip()
            try:
                d = datetime.strptime(eff, "%d-%b-%Y").date().isoformat()
            except ValueError:
                continue
            if old and new:
                out.append((old, new, d))
        return sorted(out, key=lambda x: x[2])

    # ---------------------------------------------------------------- bhavcopy
    @staticmethod
    def bhavcopy_url(d: date) -> str:
        if d >= UDIFF_START:
            return f"{ARCHIVE}/content/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
        mon = d.strftime("%b").upper()
        return f"{ARCHIVE}/content/historical/EQUITIES/{d:%Y}/{mon}/cm{d:%d}{mon}{d:%Y}bhav.csv.zip"

    def bhavcopy(self, d: date) -> list[dict[str, Any]] | None:
        """Rows for equity series on date d, or None if no file (holiday / weekend / not yet published)."""
        r = self._get(self.bhavcopy_url(d))
        if r.status_code == 404:
            return None
        r.raise_for_status()
        try:
            zf = zipfile.ZipFile(io.BytesIO(r.content))
        except zipfile.BadZipFile:
            return None
        text = zf.read(zf.namelist()[0]).decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        out: list[dict[str, Any]] = []
        iso = d.isoformat()
        if d >= UDIFF_START:
            for row in reader:
                if (row.get("SctySrs") or "").strip() not in KEEP_SERIES:
                    continue
                out.append({
                    "trade_date": iso,
                    "symbol": row["TckrSymb"].strip(),
                    "series": row["SctySrs"].strip(),
                    "isin": (row.get("ISIN") or "").strip(),
                    "open": _f(row.get("OpnPric")), "high": _f(row.get("HghPric")),
                    "low": _f(row.get("LwPric")), "close": _f(row.get("ClsPric")),
                    "prev_close": _f(row.get("PrvsClsgPric")), "volume": _f(row.get("TtlTradgVol")),
                })
        else:
            for row in reader:
                row = {k.strip(): v for k, v in row.items() if k}
                if (row.get("SERIES") or "").strip() not in KEEP_SERIES:
                    continue
                out.append({
                    "trade_date": iso,
                    "symbol": row["SYMBOL"].strip(),
                    "series": row["SERIES"].strip(),
                    "isin": (row.get("ISIN") or "").strip(),
                    "open": _f(row.get("OPEN")), "high": _f(row.get("HIGH")),
                    "low": _f(row.get("LOW")), "close": _f(row.get("CLOSE")),
                    "prev_close": _f(row.get("PREVCLOSE")), "volume": _f(row.get("TOTTRDQTY")),
                })
        return out

    # ---------------------------------------------------------------- corporate actions
    def corporate_actions(self, symbol: str | None, start: date, end: date) -> list[dict[str, Any]]:
        """NSE corporate actions (bonus, split, consolidation, demerger…) for a symbol or the whole market."""
        url = f"{CA_API}?index=equities&from_date={start:%d-%m-%Y}&to_date={end:%d-%m-%Y}"
        if symbol:
            from urllib.parse import quote
            url += f"&symbol={quote(symbol)}"
        r = self._session().get(url, timeout=self.timeout, headers={
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-actions"})
        r.raise_for_status()
        out = []
        for x in r.json() or []:
            kind, factor = parse_ca_factor(x.get("subject") or "")
            if not kind:
                continue
            try:
                ex = datetime.strptime(x["exDate"].strip(), "%d-%b-%Y").date().isoformat()
            except (KeyError, ValueError):
                continue
            out.append({"symbol": (x.get("symbol") or "").strip(), "isin": (x.get("isin") or "").strip(),
                        "ex_date": ex, "kind": kind, "factor": factor,
                        "subject": re.sub(r"\s+", " ", x.get("subject") or "").strip()[:160]})
        return out


def parse_ca_factor(subject: str) -> tuple[str | None, float | None]:
    """Price multiplier for days BEFORE the ex-date (bonus and split in one record are combined).
    Demerger factor is left None (taken from the ex-date price gap)."""
    s = subject.lower()
    kinds, factor = [], 1.0
    m = re.search(r"bonus\D{0,6}?(\d+)\s*:\s*(\d+)", s)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if a > 0 and b > 0:
            kinds.append("bonus")
            factor *= b / (a + b)
    if "split" in s or "sub-division" in s or "subdivision" in s or "consolidation" in s:
        seg = s[s.find("split") if "split" in s else 0:] if "split" in s else s
        nums = [float(n) for n in re.findall(r"(?:rs\.?|re\.?|inr)\s*/?-?\s*(\d+(?:\.\d+)?)", seg)]
        if len(nums) >= 2 and nums[0] > 0 and nums[1] > 0 and nums[0] != nums[1]:
            kinds.append("consolidation" if "consolidation" in s else "split")
            factor *= nums[1] / nums[0]
    if kinds:
        return "+".join(kinds), factor
    if "demerger" in s or "de-merger" in s:
        return "demerger", None
    return None, None
