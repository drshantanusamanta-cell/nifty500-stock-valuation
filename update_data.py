"""
Update the permanent NIFTY 500 stock history in data/history/.

    python update_data.py                  # daily: new trading days + ~100 fundamentals refreshes
    python update_data.py --rotate 500     # refresh fundamentals of every stock
    python update_data.py --skip-fundamentals

First run backfills everything from 2010 (prices) and all fundamentals once.
Afterwards only new trading days are downloaded; newly added NIFTY 500 members are backfilled once.

(c) Dr Shantanu Samanta. For education only - not investment advice.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.nifty_indices_client import NiftyIndicesClient  # noqa: E402
from core.nse_client import NSEClient  # noqa: E402
from core.screener_client import ScreenerClient  # noqa: E402
from core.storage import Storage  # noqa: E402
from core import updater  # noqa: E402
from core.universe import write_precomputed, write_scan  # noqa: E402


def log(msg: str) -> None:
    print(msg, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rotate", type=int, default=100, help="fundamentals to refresh per run (oldest first)")
    ap.add_argument("--workers", type=int, default=4, help="parallel bhavcopy downloads")
    ap.add_argument("--skip-fundamentals", action="store_true")
    ap.add_argument("--skip-prices", action="store_true")
    args = ap.parse_args()

    t0 = time.time()
    st = Storage()
    nse, ni = NSEClient(), NiftyIndicesClient()

    new = []
    try:
        new = updater.refresh_universe(nse, st, log)
    except Exception as exc:
        log(f"! NIFTY 500 list refresh failed, using stored list: {exc}")

    try:
        updater.update_corp_actions(nse, st, log=log)
    except Exception as exc:
        log(f"! corporate actions failed: {exc}")

    months: set[str] = set()
    if not args.skip_prices:
        months = updater.update_prices(nse, st, new, workers=args.workers, log=log)
    try:
        updater.update_indices(ni, st, log)
    except Exception as exc:
        log(f"! index refresh failed: {exc}")
    updater.update_gsec(ni, st, log)
    if not args.skip_fundamentals:
        updater.update_fundamentals(ScreenerClient(), st, rotate=args.rotate, log=log)

    changed = st.export_history(months)
    try:
        t1 = time.time()
        if write_precomputed(st):
            log(f"Precomputed default scores for all stocks ({time.time() - t1:.0f}s)")
    except Exception as exc:
        log(f"! precompute failed: {exc}")
    try:
        t1 = time.time()
        n = write_scan(st, log=log)
        log(f"Scan snapshot: {n} rows ({time.time() - t1:.0f}s)")
    except Exception as exc:
        log(f"! scan snapshot failed: {exc}")
    log(f"Done in {time.time() - t0:.0f}s: {len(months)} price months touched, {len(changed)} history files changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
