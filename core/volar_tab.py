"""The "Volar Rank" tab: decision matrix, ranked list, holdings check and back-test evidence.

Self-contained: reads the stored prices, changes nothing used by the other tabs.

(c) Dr Shantanu Samanta. For education only - not investment advice.
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from . import volar as V

ACTION_STYLE = {"BUY": ("🟢", "#bbf7d0"), "BUY HALF SIZE": ("🟢", "#dcfce7"), "WAIT (market weak)": ("🟡", "#fef3c7"),
                "HOLD if owned": ("🔵", "#dbeafe"), "AVOID / EXIT": ("🔴", "#fee2e2")}
CELL_TEXT = {"Strong": {"Steady": "BUY candidate, calmest", "Average": "BUY candidate, balanced",
                        "Jumpy": "BUY candidate, smaller size"},
             "Middle": {"Steady": "HOLD, no new buy", "Average": "HOLD, no new buy", "Jumpy": "HOLD, no new buy"},
             "Weak": {"Steady": "AVOID / EXIT", "Average": "AVOID / EXIT", "Jumpy": "AVOID / EXIT"}}
CELL_BG = {"Strong": {"Steady": "#86efac", "Average": "#bbf7d0", "Jumpy": "#fde68a"},
           "Middle": dict.fromkeys(V.STEADINESS, "#dbeafe"), "Weak": dict.fromkeys(V.STEADINESS, "#fecaca")}
LINES = ["#257de0", "#f47230", "#00b894", "#6b7280"]


@st.cache_data(ttl=3600, show_spinner="Ranking the stocks…")
def _scores(asof: str, symbols: tuple[str, ...], nonce: int, _storage: Any) -> tuple[dict, dict]:
    del asof, nonce
    panel = V.load_panel(_storage, list(symbols))
    out = {}
    for name in V.FORMULAS:
        now, old = V.score_day(panel, name), V.score_day(panel, name, back=21)
        now["rank_1m_ago"] = old["rank"].reindex(now.index)
        out[name] = now
    return out, V.market_state(panel, list(now.index))


@st.cache_data(show_spinner=False)
def _evidence(version: float) -> dict[str, Any] | None:
    del version
    return V.load_backtest()


@st.cache_data(show_spinner=False)
def _all_formulas(version: float) -> pd.DataFrame:
    del version
    return pd.read_csv(V.VOLAR_DIR / "all_formulas.csv.gz", keep_default_na=False)


def _mtime(name: str) -> float:
    p = V.VOLAR_DIR / name
    return p.stat().st_mtime if p.exists() else 0.0


def _matrix_html(d: pd.DataFrame, bt: dict[str, Any] | None) -> str:
    h = ["<div style='overflow-x:auto'><table style='width:100%;border-collapse:separate;border-spacing:6px;"
         "color:#1e1b4b;font-size:0.85rem'><tr><th></th>"]
    for c, note in zip(V.STEADINESS, ("calmest 30 %", "middle 40 %", "jumpiest 30 %")):
        h.append(f"<th style='text-align:center'>{c}<br><span style='font-weight:400'>{note}</span></th>")
    h.append("</tr>")
    for s, note in zip(V.STRENGTH, ("top 30 %", "middle 40 %", "bottom 30 %")):
        h.append(f"<tr><th style='text-align:left'>{s}<br><span style='font-weight:400'>{note}</span></th>")
        for c in V.STEADINESS:
            cell = d[(d["strength"] == s) & (d["steadiness"] == c)]
            n, top = len(cell), int((cell["rank"] <= V.BUY_RANK).sum())
            t = (bt or {}).get("cells", {}).get(f"{s}|{c}")
            ev = (f"<div>3M vs average stock: <b>{t['excess3m']:+.1f}%</b></div>"
                  f"<div>Fell 10%+ in 2M: <b>{t['fall10']:.0f}%</b></div>") if t else ""
            h.append(f"<td style='background:{CELL_BG[s][c]};border-radius:12px;padding:10px;vertical-align:top;"
                     f"min-width:92px'><div style='font-weight:800'>{CELL_TEXT[s][c]}</div>"
                     f"<div>{n} stocks, <b>{top} in top {V.BUY_RANK}</b></div>{ev}</td>")
        h.append("</tr>")
    return "".join(h) + "</table></div>"


def render(storage: Any, catalog_map: dict[str, dict[str, Any]], selected: str, nonce: int) -> None:
    asof = storage.df("SELECT MAX(trade_date) AS d FROM prices")["d"].iloc[0]
    bt = _evidence(_mtime("backtest.json"))
    st.caption("Ranks stocks by how much they gained for the falls along the way, so a steady climber beats a jumpy one "
               "with the same gain. An independent score, not the original Volar formula, which is unpublished.")
    c1, c2 = st.columns([2, 1.4])
    with c1:
        formula = st.selectbox("Ranking formula", list(V.FORMULAS), key="volar_formula")
    with c2:
        use_mkt = st.toggle("Slow down buying in weak markets", value=True, key="volar_market",
                            help="Half-size buys when only one market check passes, no new buys when neither does.")
    scores, mkt = _scores(asof, tuple(sorted(catalog_map)), nonce, storage)
    d = scores[formula].copy()
    exposure = mkt["exposure"] if use_mkt else 1.0
    d["action"] = [V.action(r, exposure) for r in d["rank"]]
    d["industry"] = [catalog_map[s]["category"] for s in d.index]
    d["company"] = [catalog_map[s]["name"] for s in d.index]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Market", mkt["label"])
    m2.metric("NIFTY 500 vs 200-day average", f"{mkt['index_gap']:+.1f}%")
    m3.metric("Stocks above 200-day average", f"{mkt['breadth']:.0f}%")
    if selected in d.index:
        r = d.loc[selected]
        m4.metric(selected, f"#{int(r['rank'])}", f"of {len(d)} · {r['action']}", delta_color="off", delta_arrow="off")
    else:
        m4.metric(selected, "Not ranked", "short history or thin trading", delta_color="off", delta_arrow="off")

    st.markdown("### Decision matrix")
    st.markdown(_matrix_html(d, bt), unsafe_allow_html=True)
    st.caption(f"**Buy** only ranks 1–{V.BUY_RANK}, even inside the green cells. **Hold** while the rank stays within {V.EXIT_RANK}. **Exit** beyond that. "
               "Act once a month: weekly changes did worse in the test. The matrix shows how rough the ride may be. "
               "Figures in the cells are past averages (2011–2026), not forecasts.")

    st.markdown("### Check my holdings")
    txt = st.text_input("Symbols you own, separated by commas", key="volar_holdings", placeholder="e.g. TCS, DIVISLAB, ITC")
    own = list(dict.fromkeys(x for x in re.split(r"[,\s;]+", txt.upper()) if x))
    if own:
        rows = []
        for s in own:
            if s in d.index:
                k = int(d.loc[s, "rank"])
                rows.append({"Stock": s, "Rank": k, "Decision": "🔵 KEEP" if k <= V.EXIT_RANK else "🔴 EXIT",
                             "Strength": d.loc[s, "strength"], "Ride": d.loc[s, "steadiness"]})
            else:
                rows.append({"Stock": s, "Rank": None, "Decision": "⚪ Not ranked", "Strength": "", "Ride": ""})
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

    st.markdown("### Ranked list")
    f1, f2, f3, f4 = st.columns(4)
    acts = [a for a in ACTION_STYLE if a in set(d["action"])]
    fa = f1.multiselect("Action", acts, default=acts[:1], key=f"volar_f_action_{exposure}")
    fs = f2.multiselect("Strength", V.STRENGTH, key="volar_f_strength")
    fr = f3.multiselect("Ride", V.STEADINESS, key="volar_f_ride")
    fi = f4.multiselect("Industry", sorted(d["industry"].unique()), key="volar_f_industry")
    v = d
    for col, pick in (("action", fa), ("strength", fs), ("steadiness", fr), ("industry", fi)):
        if pick:
            v = v[v[col].isin(pick)]
    show = pd.DataFrame({
        "Rank": v["rank"], "Stock": v.index, "Action": [f"{ACTION_STYLE[a][0]} {a}" for a in v["action"]],
        "Strength": v["strength"], "Ride": v["steadiness"], "Score": v["score"].round(2),
        "Rank 1M ago": v["rank_1m_ago"], "6M %": v["ret_6m"].round(1), "12M %": v["ret_12m"].round(1),
        "Worst fall 12M %": v["worst_fall"].round(1), "Downside volatility %": v["downside_ann"].round(1),
        "Close": v["close"].round(2), "Industry": v["industry"], "Company": v["company"]})
    if show.empty:
        st.info("No stock matches these filters.")
    else:
        st.dataframe(show.style.apply(lambda r: [f"background-color:{ACTION_STYLE[r['Action'].split(' ', 1)[1]][1]}"
                                                 if c == "Action" else "" for c in r.index], axis=1)
                     .format(precision=2, subset=["Score", "Close"]).format(precision=1, subset=[
                         "6M %", "12M %", "Worst fall 12M %", "Downside volatility %"])
                     .format("{:.0f}", na_rep="new", subset=["Rank 1M ago"]),
                     width="stretch", hide_index=True, height=min(560, 40 + 35 * len(show)))
        st.download_button("Download this list (CSV)", show.to_csv(index=False).encode("utf-8"),
                           file_name=f"volar_rank_{asof}.csv", mime="text/csv", key="volar_dl")
        top = v["industry"].value_counts()
        if fa == acts[:1] and not (fs or fr or fi) and top.iloc[0] >= 8:
            st.warning(f"{top.iloc[0]} of these {len(v)} stocks are in {top.index[0]}. Consider a limit per industry.")

    st.markdown("### How well has it worked?")
    if not bt:
        st.info("The stored back-test results are not available.")
        return
    plain = "Plain 12-month return (comparison)"
    st.markdown(
        f"All **{bt['n_formulas']:,} formula combinations** were run on data to {bt['asof']}: top 30 stocks, equal weight, "
        f"changed monthly, 0.25% cost each way.\n\n"
        "- The recommended formula stayed in the **top 1% in both** 2011–2019 and 2020–2026. It was chosen after seeing "
        "both periods, so expect less in real use.\n"
        f"- The best 1% of formulas in 2011–2019 were only average afterwards (**{bt['top1pct_later_percentile']:.0f}th "
        "percentile**). Tiny differences between formulas are mostly luck.\n"
        "- Plain 12-month return earned about as much. Steadiness mainly reduced the falls.")
    st.warning("**Returns below are inflated.** Only today's NIFTY 500 members are in the data, so companies that failed or "
               "dropped out are missing. Compare the rows with each other, especially with the equal-weight row, and do not "
               "read any of them as an expected return. Tax and dividends are left out.")
    tab = pd.DataFrame(bt["formulas"]).T
    st.dataframe(pd.DataFrame({"Strategy": tab.index, "CAGR %": tab["cagr"].round(1), "Sharpe": tab["sharpe"],
                               "Worst fall %": tab["maxdd"], "Worst month %": tab["worst_month"],
                               "Losing months %": tab["losing_months"], "Sharpe 2011–19": tab["sharpe_1"],
                               "Sharpe 2020–26": tab["sharpe_2"]}).round(2), width="stretch", hide_index=True)
    ew, nif = "All eligible stocks, equal weight", "NIFTY 500 (price)"
    names = [formula] + [x for x in (plain, ew, nif) if x != formula]
    colour = {plain: LINES[1], ew: LINES[2], nif: LINES[3]}
    fig = go.Figure()
    for nme in names:
        fig.add_trace(go.Scatter(x=bt["months"], y=bt["curves"][nme], name=nme.split(" (")[0], mode="lines",
                                 line=dict(width=2, color=colour.get(nme, LINES[0])), hovertemplate="%{y:.1f}×"))
    fig.update_layout(title="Growth of ₹1 (log scale)", template="plotly_white", height=430, hovermode="x unified",
                      paper_bgcolor="rgba(255,255,255,0)", legend=dict(orientation="h", y=-0.15),
                      margin=dict(l=10, r=10, t=50, b=10),
                      yaxis=dict(type="log", tickvals=[1, 2, 5, 10, 20, 50, 100, 200], ticksuffix="×", gridcolor="#e7e3f5"))
    st.plotly_chart(fig, width="stretch", key="volar_curve")

    with st.expander("Year by year, and the effect of slowing down in weak markets"):
        st.dataframe(pd.DataFrame({n.split(" (")[0]: bt["years"][n] for n in names}).rename_axis("Year").reset_index(),
                     width="stretch", hide_index=True)
        fl = pd.DataFrame(bt["filters"]).T
        st.dataframe(pd.DataFrame({"Recommended formula": fl.index, "CAGR %": fl["cagr"], "Sharpe": fl["sharpe"],
                                   "Worst fall %": fl["maxdd"]}), width="stretch", hide_index=True)
        st.caption("Slowing down gave a gentler ride but a lower return and a slightly lower Sharpe. "
                   "Turn the switch at the top off to follow the always-invested version.")
    with st.expander(f"All {bt['n_formulas']:,} formulas tested"):
        al = _all_formulas(_mtime("all_formulas.csv.gz"))
        a1, a2 = st.columns(2)
        rk = a1.multiselect("Risk measure", sorted(al["Risk measure"].unique()), key="volar_g_risk")
        so = a2.selectbox("Sort by", ["Sharpe 2011-26", "Weaker-half percentile", "CAGR % 2011-26", "Worst fall %"],
                          key="volar_g_sort")
        g = al[al["Risk measure"].isin(rk)] if rk else al
        st.dataframe(g.sort_values(so, ascending=False).head(200), width="stretch", hide_index=True, height=380)
        st.caption("Top 200 shown; the download has every one. Weaker-half percentile is the formula's standing in "
                   "whichever of the two periods it did worse.")
        st.download_button("Download all formulas (CSV)", al.to_csv(index=False).encode("utf-8"),
                           file_name="volar_all_formulas.csv", mime="text/csv", key="volar_dl_all")
