#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
波段 & 當沖交易系統
NT$500,000 資本 × 月目標 NT$50,000
Signal-based: App 給訊號，手動下單
"""
import sys, os, json, warnings
from datetime import datetime, timezone, timedelta
import requests
import streamlit as st
import pandas as pd
import numpy as np

warnings.filterwarnings("ignore")

TST = timezone(timedelta(hours=8))
NOW = datetime.now(tz=TST)

# ─────────────────────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="波段/當沖交易系統",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Imports ──────────────────────────────────────────────────────────────────
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

# Streamlit Cloud 拉新程式碼時不會重啟 Python：舊模組還留在 sys.modules，
# 新的 app.py 就會 ImportError（2026-11-03 實際發生）。原始檔變了就丟掉舊模組重新載入。
def _refresh_local_modules(names=("scanner", "risk", "widget", "trade_check", "dip_watch", "tw_official")):
    for _name in names:
        _mod = sys.modules.get(_name)
        _file = getattr(_mod, "__file__", None)
        try:
            _changed = _mod is not None and getattr(_mod, "_src_mtime", None) != os.path.getmtime(_file)
        except (OSError, TypeError):
            _changed = True
        if _changed:
            sys.modules.pop(_name, None)


def _stamp_local_modules(names=("scanner", "risk", "widget", "trade_check", "dip_watch", "tw_official")):
    for _name in names:
        _mod = sys.modules.get(_name)
        if _mod is not None and getattr(_mod, "__file__", None):
            _mod._src_mtime = os.path.getmtime(_mod.__file__)


_refresh_local_modules()
try:
    from scanner import (
        scan_swing_setups, scan_daytrade_setups,
        simulate_monthly_return, SWING_SETUP_TYPES, replay_setup_history,
    )
    from risk import (
        calc_position_size, calc_target_prices,
        open_trade, close_trade, update_stop,
        get_open_trades, get_closed_trades, compute_stats, daily_risk_check,
        CAPITAL, RISK_PER_TRADE_PCT, DAILY_LOSS_LIMIT, MONTHLY_LOSS_LIMIT,
        MAX_POSITIONS, MAX_NOTIONAL_PCT, review_trades,
    )
    from widget import (
        fetch_prices_batch, fetch_taiex_prices, calc_market_direction,
        analyze_portfolio_risk, TECH_UNIVERSE,
    )
    from dip_watch import market_drop
    from trade_check import check_trade, simulate_odds, history_same_distance, render_html
    import tw_official as off
except Exception as _e:
    st.error(f"載入失敗：{_e}")
    import traceback; st.code(traceback.format_exc())
    st.stop()
_stamp_local_modules()

# ─────────────────────────────────────────────────────────────────────────────
#  CSS
# ─────────────────────────────────────────────────────────────────────────────
st.markdown("""
<style>
  .stApp { background: #060d1a; color: #e0e0e0; }
  section[data-testid="stSidebar"] { background: #080f1e !important; }
  .metric-card {
    background: #0d1928; border: 1px solid #1a2a40; border-radius: 10px;
    padding: 14px 18px; margin-bottom: 10px;
  }
  .metric-title { font-size: 11px; color: #778; margin-bottom: 4px; font-weight: 600; letter-spacing: .5px; }
  .metric-val   { font-size: 22px; font-weight: 800; }
  .setup-card {
    background: #080f1e; border: 1px solid #1a2a4088; border-radius: 10px;
    padding: 14px 18px; margin-bottom: 12px;
  }
  .signal-buy  { color: #ef5350; font-weight: 700; }
  .signal-sell { color: #00c853; font-weight: 700; }
  .badge {
    display: inline-block; font-size: 11px; font-weight: 700;
    border-radius: 4px; padding: 2px 8px; margin-right: 4px;
  }
  .warn-box {
    background: #1a1200; border: 1px solid #8a6200; border-radius: 8px;
    padding: 12px 16px; font-size: 12.5px; color: #ffd54f; margin-bottom: 16px;
  }
  .rr-good  { color: #69f0ae; }
  .rr-ok    { color: #ffd54f; }
  .rr-bad   { color: #ef5350; }
  .divider  { border-top: 1px solid #1a2a40; margin: 14px 0; }
</style>
""", unsafe_allow_html=True)

# ─────────────────────────────────────────────────────────────────────────────
#  Sidebar Nav
# ─────────────────────────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown("## 📊 波段 / 當沖")
    st.caption("NT\\$500,000 資本　目標 NT\\$50,000/月")
    st.divider()
    view = st.radio("", ["🏠 今日儀表板", "📈 波段掃描", "⚡ 當沖機會",
                          "💼 部位管理", "📋 歷史績效", "🧮 部位計算機"], label_visibility="collapsed")
    st.divider()
    _rcheck = daily_risk_check(CAPITAL)
    today_pnl = _rcheck["today_pnl"]
    pnl_col = "#ef5350" if today_pnl > 0 else ("#00c853" if today_pnl < 0 else "#aaa")
    st.markdown(
        f'<div style="font-size:12px;color:#888">今日 P&L<br>'
        f'<span style="font-size:20px;font-weight:700;color:{pnl_col}">'
        f'{"+" if today_pnl >= 0 else ""}NT${today_pnl:,}</span></div>',
        unsafe_allow_html=True
    )
    if _rcheck["daily_limit_hit"]:
        st.error("⛔ 今日虧損已達上限，停止交易")
    elif _rcheck["positions_full"]:
        st.warning(f"⚠️ 已達 {MAX_POSITIONS} 個部位上限")
    else:
        open_cnt = _rcheck["open_count"]
        st.success(f"✅ 可交易　{open_cnt}/{MAX_POSITIONS} 部位開放")
    st.caption(f"資金使用率 {_rcheck['capital_deployed_pct']:.0f}%")

# ─────────────────────────────────────────────────────────────────────────────
#  Data Loading (cached)
# ─────────────────────────────────────────────────────────────────────────────
@st.cache_data(ttl=900, show_spinner=False)
def load_prices(epoch: str):
    tickers = list(TECH_UNIVERSE.keys())
    return fetch_prices_batch(tickers, period="6mo")

@st.cache_data(ttl=1800, show_spinner=False)
def load_taiex(epoch: str):
    return fetch_taiex_prices()

LENS_URL = "https://raw.githubusercontent.com/dccwustr/Taiwan-Stock-app/main/data/master_lenses.json"

@st.cache_data(ttl=21600, show_spinner=False)
def load_lenses() -> dict:
    """大師鏡頭（台股 App 每週產出的 JSON），讀 GitHub raw，不另外打 Yahoo"""
    try:
        r = requests.get(LENS_URL, timeout=8)
        return r.json().get("tickers", {}) if r.ok else {}
    except Exception:
        return {}

@st.cache_data(ttl=1800, show_spinner=False)
def load_official() -> dict:
    """證交所 / 櫃買：處置、注意、除權息、本益比（台股 App 每天產出的 JSON，讀不到才現場抓）"""
    return off.load_flags(local_path=None)


def _official_lines(ticker: str, notional: float = 0, exclude: str = "") -> dict:
    """卡片附加：官方提醒 / 本益比同業比較 / 流動性 / 和持倉連動 / Beta。只顯示，不改設置分數。
    回傳 {"alerts": [(tone, text)], "notes": [...], "info": [(label, text, warn)]}"""
    out = {"alerts": [], "notes": [], "info": []}
    try:
        fl = load_official()
        f = off.flags_for(ticker, fl)
        out["alerts"] = off.flag_badges(f)
        out["notes"] = off.flag_notes(f)
        v = off.valuation_view(ticker, TECH_UNIVERSE.get(ticker, {}).get("sector", ""), fl, TECH_UNIVERSE)
        if v:
            out["info"].append(("估值", off.valuation_text(v), v.get("tone") == "warn"))
        df = prices.get(ticker)
        L = off.liquidity_view(df, notional) if df is not None else {}
        if L:
            out["info"].append(("流動性", off.liquidity_text(L), L["warn"]))
        held = {t["ticker"]: t["name"] for t in get_open_trades() if t["ticker"] not in (ticker, exclude)}
        co = off.comove_with(ticker, held, prices) if held else []
        if co:
            out["info"].append(("連動", f"和持倉 {co[0][0]} 高度連動（相關係數 {co[0][1]:.2f}），再開這檔等於加碼同一筆押注", True))
        beta = off.beta_vs(df, taiex) if df is not None and taiex is not None else None
        if beta is not None:
            out["info"].append(("Beta", f"{beta:.2f}（大盤跌 1%，這檔平均跌約 {beta:.1f}%）", beta >= 1.5))
    except Exception:
        pass
    return out


_ALERT_STYLE = {
    "bad":  "background:#3a1414;color:#ff8a80;border:1px solid #ff8a8066",
    "warn": "background:#33270c;color:#ffd166;border:1px solid #ffd16666",
    "info": "background:#0f2a3d;color:#8fd3ff;border:1px solid #8fd3ff55",
}


def _extras_html(ex: dict) -> tuple:
    """(header_html, body_html)：警示徽章放標題下，其他資訊一行一項（標籤 + 內容）"""
    head = ""
    if ex.get("alerts"):
        head = ('<div style="display:flex;gap:6px;flex-wrap:wrap;margin:2px 0 8px">'
                + "".join(f'<span style="{_ALERT_STYLE[t]};border-radius:6px;padding:3px 9px;font-size:12.5px;'
                          f'font-weight:600;white-space:nowrap">{x}</span>' for t, x in ex["alerts"])
                + '</div>')
        if ex.get("notes"):
            head += (f'<div style="font-size:12px;color:#e6c79c;margin:-2px 0 8px;line-height:1.55">'
                     f'{"；".join(ex["notes"])}</div>')
    rows = "".join(
        f'<div style="display:flex;gap:10px;padding:3px 0;border-top:1px solid #16203a">'
        f'<span style="flex:0 0 52px;color:#94a3b8">{lab}</span>'
        f'<span style="color:{"#ffd166" if warn else "#cfd8e3"}">{txt}</span></div>'
        for lab, txt, warn in ex.get("info", []))
    for line in ex.get("lines", []):
        rows += (f'<div style="display:flex;gap:10px;padding:3px 0;border-top:1px solid #16203a">'
                 f'<span style="flex:0 0 52px;color:#94a3b8">提醒</span><span style="color:#cfd8e3">{line}</span></div>')
    body = f'<div style="font-size:12.5px;margin:2px 0 8px">{rows}</div>' if rows else ""
    return head, body


def _trade_check_html(s: dict, df) -> str:
    """交易前檢查：預算與虧損上限沿用本 App 的資金規則。只顯示，不影響設置分數。"""
    max_loss = CAPITAL * RISK_PER_TRADE_PCT
    try:
        return render_html(
            check_trade(s["last"], s["stop"], s["target"], CAPITAL * MAX_NOTIONAL_PCT, max_loss),
            simulate_odds(df, s["last"], s["stop"], s["target"]),
            history_same_distance(df, s["last"], s["stop"], s["target"]),
            max_loss=max_loss,
        )
    except Exception:
        return '<div style="font-size:11px;color:#888;margin:6px 0">🛡 交易前檢查暫時無法計算</div>'

@st.cache_data(ttl=21600, show_spinner=False)
def _setup_history(ticker: str, setup_type: str) -> dict:
    """同訊號回放，用兩年日 K。按下按鈕才跑，避免拖慢掃描頁。"""
    df = fetch_prices_batch([ticker], period="2y").get(ticker)
    return replay_setup_history(df, ticker, setup_type) if df is not None else {"n": 0}

def _epoch() -> str:
    n = datetime.now(tz=TST)
    base = n.strftime("%Y-%m-%d")
    slot = "pm" if n.hour >= 14 else ("am" if n.hour >= 9 else "pre")
    return f"{base}_{slot}"

ep = _epoch()

with st.spinner("載入市場資料…"):
    prices  = load_prices(ep)
    taiex   = load_taiex(ep)
    mkt_dir = calc_market_direction(taiex)
    mkt_drop = market_drop(taiex)
    lenses  = load_lenses()

# Data quality check — show banner if most tickers failed to load
_loaded_count = sum(1 for df in prices.values() if df is not None and len(df) >= 30)
_total_count  = len(prices)
if _loaded_count < _total_count * 0.5:
    st.error(f"⚠️ 資料載入異常：只有 {_loaded_count}/{_total_count} 檔有效。可能是 Yahoo Finance 限流，請稍後重新整理。")
elif _loaded_count < _total_count * 0.8:
    st.warning(f"⚠️ 部分資料缺失（{_loaded_count}/{_total_count} 檔）：掃描結果可能不完整。")

# ─────────────────────────────────────────────────────────────────────────────
#  Live Price Fetcher (TWSE public API, no auth required)
# ─────────────────────────────────────────────────────────────────────────────
def fetch_live_prices(tickers: list, daily_prices: dict = None) -> dict:
    """
    Near-real-time prices via yfinance 5-min intraday bars.
    daily_prices: the 6mo daily cache — used to compute change vs. yesterday's close.
    Returns {ticker: {price, change, change_pct, open, high, low, volume, time, name}}
    """
    import yfinance as yf
    results = {}
    daily_prices = daily_prices or {}

    # 先用證交所 MIS（即時）；雲端若被擋或沒拿到才退回 Yahoo（延遲約 20 分鐘）
    try:
        from widget import _fetch_live_twse
        for _t, _q in _fetch_live_twse(tickers).items():
            results[_t] = {
                "price": _q["price"], "prev_close": _q["prev"],
                "change": round(_q["chg"], 2), "change_pct": _q["chg_pct"],
                "open": None, "high": None, "low": None,
                "volume": _q["volume"] * 1000,   # MIS 單位是張；這裡統一成股
                "time": _q["time"],
                "name": TECH_UNIVERSE.get(_t, {}).get("name", _t.replace(".TW", "")),
                "source": "mis",
            }
    except Exception:
        pass
    tickers = [t for t in tickers if t not in results]

    chunk_size = 20
    for i in range(0, len(tickers), chunk_size):
        chunk = tickers[i:i+chunk_size]
        try:
            raw = yf.download(
                chunk, period="1d", interval="5m",
                progress=False, auto_adjust=True,
                group_by="ticker", threads=True,
            )
            for ticker in chunk:
                try:
                    df_t = raw[ticker] if len(chunk) > 1 else raw
                    if df_t is None or len(df_t) == 0:
                        continue
                    price      = float(df_t["Close"].iloc[-1])
                    open_price = float(df_t["Open"].iloc[0])
                    high_day   = float(df_t["High"].max())
                    low_day    = float(df_t["Low"].min())
                    vol_day    = int(df_t["Volume"].sum())
                    bar_time   = df_t.index[-1]
                    bar_time_s = bar_time.tz_convert(TST).strftime("%H:%M") if hasattr(bar_time, "tz_convert") else str(bar_time)[-8:-3]

                    # 昨收：取日 K 中「今天以前」的最後一根。不能用 iloc[-2]：
                    # 日 K 快取若還沒有今天這根，iloc[-2] 會變成前天，漲跌幅就錯了
                    d_df = daily_prices.get(ticker)
                    prev_close = open_price
                    if d_df is not None and len(d_df) >= 2:
                        _before = d_df[d_df.index.date < datetime.now(tz=TST).date()]
                        if len(_before):
                            prev_close = float(_before["Close"].iloc[-1])

                    change     = round(price - prev_close, 2)
                    change_pct = round(change / prev_close * 100, 2) if prev_close > 0 else 0

                    results[ticker] = {
                        "price":      price,
                        "prev_close": prev_close,
                        "change":     change,
                        "change_pct": change_pct,
                        "open":       open_price,
                        "high":       high_day,
                        "low":        low_day,
                        "volume":     vol_day,
                        "time":       bar_time_s,
                        "name":       TECH_UNIVERSE.get(ticker, {}).get("name", ticker.replace(".TW", "")),
                        "source":     "yfinance",
                    }
                except Exception:
                    pass
        except Exception:
            pass

    return results


def _is_market_open() -> bool:
    n = datetime.now(tz=TST)
    if n.weekday() >= 5:
        return False
    open_t  = n.replace(hour=9,  minute=0,  second=0, microsecond=0)
    close_t = n.replace(hour=13, minute=30, second=0, microsecond=0)
    return open_t <= n <= close_t


@st.cache_data(ttl=30, show_spinner=False)
def _cached_live_prices(tickers_key: str, _tickers: list, _daily: dict) -> dict:
    """30-second cached wrapper around fetch_live_prices."""
    return fetch_live_prices(_tickers, daily_prices=_daily)


# ─────────────────────────────────────────────────────────────────────────────
#  VIEW: 今日儀表板
# ─────────────────────────────────────────────────────────────────────────────
if "儀表板" in view:
    st.markdown("## 🏠 今日儀表板")
    st.caption(f"{NOW.strftime('%Y-%m-%d %H:%M')} TST　大盤：{mkt_dir.get('label', '—')}")

    # ── 月目標進度 ───────────────────────────────────────────────────────────
    closed = get_closed_trades()
    month_key = NOW.strftime("%Y-%m")
    month_pnl = sum(t.get("pnl", 0) for t in closed
                    if t.get("closed_at", "")[:7] == month_key)
    progress_pct = min(100, max(0, month_pnl / 50_000 * 100))
    prog_col = "#69f0ae" if month_pnl >= 50_000 else ("#ffd54f" if month_pnl >= 25_000 else "#ef9a9a")

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        st.markdown(
            f'<div class="metric-card"><div class="metric-title">本月 P&L</div>'
            f'<div class="metric-val" style="color:{prog_col}">{"+" if month_pnl >= 0 else ""}NT${month_pnl:,}</div>'
            f'<div style="font-size:11px;color:#555;margin-top:4px">目標 NT$50,000 ({progress_pct:.0f}%)</div>'
            f'<div style="background:#1a2a40;border-radius:4px;height:6px;margin-top:6px">'
            f'<div style="background:{prog_col};width:{progress_pct:.0f}%;height:6px;border-radius:4px"></div>'
            f'</div></div>', unsafe_allow_html=True)
    with c2:
        open_t = get_open_trades()
        at_risk = sum(t.get("risk_nwd", 0) for t in open_t)
        st.markdown(
            f'<div class="metric-card"><div class="metric-title">開放部位</div>'
            f'<div class="metric-val">{len(open_t)}/{MAX_POSITIONS}</div>'
            f'<div style="font-size:11px;color:#888;margin-top:4px">風險敞口 NT${at_risk:,}</div>'
            f'</div>', unsafe_allow_html=True)
    with c3:
        stats = compute_stats(closed, CAPITAL)
        wr_col = "#69f0ae" if stats["win_rate"] >= 55 else ("#ffd54f" if stats["win_rate"] >= 45 else "#ef9a9a")
        st.markdown(
            f'<div class="metric-card"><div class="metric-title">歷史勝率</div>'
            f'<div class="metric-val" style="color:{wr_col}">{stats["win_rate"]:.0f}%</div>'
            f'<div style="font-size:11px;color:#888;margin-top:4px">{stats["total_trades"]} 次交易　獲利因子 {stats["profit_factor"]:.2f}</div>'
            f'</div>', unsafe_allow_html=True)
    with c4:
        dd_col = "#ef5350" if stats["max_drawdown_pct"] >= 12 else ("#ffd54f" if stats["max_drawdown_pct"] >= 6 else "#69f0ae")
        st.markdown(
            f'<div class="metric-card"><div class="metric-title">最大回撤</div>'
            f'<div class="metric-val" style="color:{dd_col}">-{stats["max_drawdown_pct"]:.1f}%</div>'
            f'<div style="font-size:11px;color:#888;margin-top:4px">日限 NT${DAILY_LOSS_LIMIT:,}　月限 NT${MONTHLY_LOSS_LIMIT:,}</div>'
            f'</div>', unsafe_allow_html=True)

    # ── 月目標真實機率（蒙地卡羅） ──────────────────────────────────────────
    st.divider()
    st.markdown("#### 📊 月目標機率模擬（蒙地卡羅 5,000次）")
    sim_col = st.columns([1, 2])
    with sim_col[0]:
        wr_input  = st.slider("你的預估勝率 %", 40, 75, 58)
        rr_input  = st.slider("平均 R:R（獲利/虧損）", 1.0, 3.0, 2.0, step=0.1)
        tr_input  = st.slider("每月交易次數", 6, 20, 12)
    with sim_col[1]:
        avg_win  = 0.04 * rr_input
        avg_loss = 0.04
        sim = simulate_monthly_return(
            capital=CAPITAL, trades_per_month=tr_input,
            win_rate=wr_input/100, avg_win_pct=avg_win,
            avg_loss_pct=avg_loss, position_pct=0.28
        )
        s1, s2, s3 = st.columns(3)
        s1.metric("悲觀 (P25)",  f"NT${sim['p25']:+,}")
        s2.metric("中位數",       f"NT${sim['p50_median']:+,}")
        s3.metric("樂觀 (P75)",  f"NT${sim['p75_bull']:+,}")
        target_prob = sim["prob_target"]
        loss_prob   = sim["prob_loss"]
        t_col = "#69f0ae" if target_prob >= 0.40 else ("#ffd54f" if target_prob >= 0.25 else "#ef9a9a")
        st.markdown(
            f'<div class="warn-box" style="background:#071a0f;border-color:#1a6030">'
            f'達成 NT$50,000 目標機率：<b style="color:{t_col};font-size:16px">{target_prob:.0%}</b>　'
            f'月虧損機率：<b style="color:#ef9a9a">{loss_prob:.0%}</b>　'
            f'最壞情境（P10）：NT${sim["p10_bear"]:+,}'
            f'</div>', unsafe_allow_html=True)

    # ── 開放部位快覽 ─────────────────────────────────────────────────────────
    open_t = get_open_trades()
    if open_t:
        st.divider()
        st.markdown("#### 💼 開放部位")
        for t in open_t:
            ticker = t["ticker"]
            df     = prices.get(ticker)
            live   = float(df["Close"].iloc[-1]) if df is not None and len(df) >= 1 else t["entry"]
            unreal = round((live - t["entry"]) * t["shares"])
            unreal_pct = round((live - t["entry"]) / t["entry"] * 100, 2)
            u_col  = "#ef5350" if unreal >= 0 else "#00c853"
            dist_stop_pct = round((live - t["stop"]) / live * 100, 1)
            st.markdown(
                f'<div class="setup-card">'
                f'<span style="font-weight:700;font-size:15px">{t["ticker"].replace(".TW","")} {t["name"]}</span>'
                f'<span class="badge" style="background:#1a2a40;color:#7eb3ff;margin-left:8px">{t.get("setup","")}</span>'
                f'<span class="badge" style="background:#1a3010;color:#69f0ae">{t["type"]}</span>'
                f'<div style="display:flex;gap:20px;margin-top:8px;font-size:12px;flex-wrap:wrap">'
                f'<span>進場 NT${t["entry"]:.1f}</span>'
                f'<span style="color:{u_col};font-weight:700">現值 NT${live:.1f}　{unreal_pct:+.2f}%　NT${unreal:+,}</span>'
                f'<span style="color:#ff7043">止損 NT${t["stop"]:.1f}（距 {dist_stop_pct:.1f}%）</span>'
                f'<span style="color:#69f0ae">目標 NT${t["target"]:.1f}</span>'
                f'<span style="color:#888">{t["shares"]:,}股　R:R {t["rr"]}</span>'
                f'</div>'
                f'</div>', unsafe_allow_html=True)
            _of = off.flags_for(ticker, load_official())
            _ob = [x[1] for x in off.flag_badges(_of)]
            _ex = _of.get("exdiv")
            if _ex and _ex.get("cash") and _ex["days_to"] <= 14 and live - _ex["cash"] <= t["stop"]:
                _ob.append(f"除息後參考價約 NT${live - _ex['cash']:.1f}，已低於止損 NT${t['stop']:.1f}："
                           "除息缺口不是跌破，決定要不要先調整止損")
            elif _ex and _ex.get("cash") and _ex["days_to"] <= 14:
                _ob.append(f"除息會讓參考價少 NT${_ex['cash']:g}，止損距離跟著縮小")
            if _ob:
                st.markdown('<div style="font-size:12px;color:#ffb74d;margin:-6px 0 10px 6px">📋 '
                            + "　".join(_ob) + '</div>', unsafe_allow_html=True)

    # ── 風險警告 ──────────────────────────────────────────────────────────────
    st.markdown(
        '<div class="warn-box">'
        '⚠️ <b>風控提醒</b>：每筆最大虧損 NT$10,000（資本2%）。'
        '日虧損達 NT$20,000 立即停手。月虧損達 NT$75,000 全面檢討策略。'
        ' 當沖需開通「當沖帳戶」，證交稅 0.15%（一般股票 0.3%；減半優惠至 2027 年底）。'
        ' 本 App 為訊號工具，不保證獲利，請自行判斷風險。'
        '</div>', unsafe_allow_html=True)


# ─────────────────────────────────────────────────────────────────────────────
#  VIEW: 波段掃描
# ─────────────────────────────────────────────────────────────────────────────
elif "波段掃描" in view:
    st.markdown("## 📈 波段交易掃描")
    st.caption("策略：Stage 2 突破 / 回測 MA20 / 布林壓縮 / KD 超賣反轉。持倉目標 3-15 日。")

    # Market filter
    mkt_status = mkt_dir.get("status", "neutral")
    if mkt_status == "bear":
        st.error(f"⛔ 大盤空頭（{mkt_dir.get('label','')}）——波段做多勝率大幅降低，建議暫停或只做半倉")
    elif mkt_status == "neutral":
        st.warning(f"{mkt_dir.get('label') or '大盤整理中 ⚠️'}——部位控制在 2 個以內")
    if mkt_drop["alert"]:
        st.warning(f"📉 大盤急跌日：加權 {mkt_drop['chg1d']:+.2f}%，距 20 日高點 {mkt_drop['drawdown']:+.2f}%。"
                   "大盤修正時突破較容易失敗，新倉建議半倉（卡片上附半倉股數）。")

    def _extra_lines(s: dict) -> dict:
        """卡片附加：官方提醒 + 估值/流動性/連動/Beta + 急跌日半倉 + 大師鏡頭（只顯示，不改設置分數）"""
        ex = _official_lines(s["ticker"], s.get("notional", 0))
        if mkt_drop["alert"]:
            ex["info"].insert(0, ("半倉", f"大盤急跌日，建議半倉 → 約 {s['shares'] // 2:,} 股", True))
        L = lenses.get(s["ticker"], {})
        b, f = L.get("buffett", {}).get("score"), L.get("piotroski", {}).get("score")
        if not L.get("na") and b is not None and f is not None:
            cat = L.get("lynch", {}).get("category") or "—"
            ex["info"].append(("大師", f"巴菲特 {b}/8　F-Score {f}/9　Lynch：{cat}"
                               + ("　財報轉弱" if f <= 3 else ""), f <= 3))
        return ex

    with st.spinner("掃描波段設置中…"):
        swings = scan_swing_setups(prices, capital=CAPITAL)

    if not swings:
        st.info("今日尚無符合條件的波段設置，等待更好的進場訊號。")
    else:
        st.success(f"找到 {len(swings)} 個波段機會")

        # Filter UI
        setup_filter = st.multiselect(
            "設置類型篩選",
            options=list(SWING_SETUP_TYPES.keys()),
            default=list(SWING_SETUP_TYPES.keys()),
            format_func=lambda k: SWING_SETUP_TYPES[k][0],
        )
        filtered = [s for s in swings if s["type"] in setup_filter]

        @st.fragment(run_every=1)
        def _card_live_block(
            ticker, name, sector, last, stop, target, rr,
            shares, notional, risk_nwd, reasons, sr,
            setup_label, setup_color, rr_cls, extras=None
        ):
            ex_head, ex_body = _extras_html(extras or {})
            now = datetime.now(tz=TST)
            ck  = f"{ticker}_{now.strftime('%Y%m%d%H%M')}{now.second // 30}"
            live_data = _cached_live_prices(ck, [ticker], prices)
            d = live_data.get(ticker, {})
            if not d:
                df = prices.get(ticker)
                if df is not None and len(df) >= 2:
                    p  = float(df["Close"].iloc[-1])
                    pc = float(df["Close"].iloc[-2])
                    d  = {"price": p, "change": round(p-pc,2),
                          "change_pct": round((p-pc)/pc*100,2) if pc else 0, "time": "收盤"}

            live_price = d.get("price", 0) or last
            chg        = d.get("change", 0)
            chg_pct    = d.get("change_pct", 0)
            bar_time   = d.get("time", "—")
            # Yahoo 5 分 K 實測落後約 20–25 分鐘；只有證交所 MIS 的報價才算即時
            if not _is_market_open():
                freshness = "🔴"
            elif d.get("source") == "mis":
                freshness = "🟢"
            else:
                freshness = "🟡 延遲約20分"
            p_col      = "#ef5350" if chg >= 0 else "#00c853"

            dist = round((live_price - last) / last * 100, 2) if last > 0 else 0
            if abs(dist) <= 0.5:
                entry_badge = '<span style="background:#ffd54f22;color:#ffd54f;padding:1px 6px;border-radius:3px;font-size:10px">● 進場區</span>'
            elif dist > 0.5:
                entry_badge = f'<span style="color:#888;font-size:10px">距進場 +{dist:.1f}%</span>'
            else:
                entry_badge = f'<span style="color:#69f0ae;font-size:10px">低於建議 {dist:.1f}%</span>'

            stop_dist   = round((stop   - live_price) / live_price * 100, 1) if live_price > 0 else round((stop   - last) / last * 100, 1)
            target_dist = round((target - live_price) / live_price * 100, 1) if live_price > 0 else round((target - last) / last * 100, 1)

            st.markdown(
                f'<div class="setup-card" style="border-left:4px solid {setup_color}">'
                # Header
                f'<div style="display:flex;justify-content:space-between;align-items:center">'
                f'<span style="font-size:17px;font-weight:800">{ticker.replace(".TW","")} {name}</span>'
                f'<span class="badge" style="background:{setup_color}22;color:{setup_color};border:1px solid {setup_color}">{setup_label}</span>'
                f'</div>'
                f'<div style="font-size:12px;color:#94a3b8;margin-bottom:8px">{sector}</div>'
                + ex_head
                + ''
                # Live price block
                f'<div style="display:flex;align-items:center;gap:16px;flex-wrap:wrap;'
                f'background:#0a1020;border-radius:6px;padding:8px 12px;margin-bottom:10px">'
                f'<div>'
                f'<span style="font-size:28px;font-weight:900;color:{p_col};line-height:1">NT${live_price:.1f}</span>'
                f'<span style="font-size:12px;color:{p_col};margin-left:8px">{chg:+.2f} ({chg_pct:+.2f}%)</span>'
                f'</div>'
                f'<div style="font-size:10px;color:#445">{freshness} {now.strftime("%H:%M:%S")}　{bar_time}</div>'
                f'<div>{entry_badge}</div>'
                f'</div>'
                # Targets row
                f'<div style="display:flex;gap:20px;flex-wrap:wrap;font-size:13px;margin-bottom:8px">'
                f'<span>進場 <span class="signal-buy">NT${last:.1f}</span></span>'
                f'<span>止損 <span class="signal-sell">NT${stop:.1f}</span>'
                f'  <span style="color:#888;font-size:11px">({stop_dist:+.1f}%)</span></span>'
                f'<span>目標 <span style="color:#69f0ae">NT${target:.1f}</span>'
                f'  <span style="color:#888;font-size:11px">({target_dist:+.1f}%)</span></span>'
                f'<span class="{rr_cls}">R:R 1:{rr}</span>'
                f'</div>'
                # Position sizing
                f'<div style="background:#0a1020;border-radius:6px;padding:8px 12px;font-size:12px;margin-bottom:8px">'
                f'🧮 建議部位：<b>{shares:,} 股</b>　'
                f'投入 NT${notional:,}　'
                f'最大風險 <span style="color:#ef9a9a">NT${risk_nwd:,}</span>'
                f'（資本 {risk_nwd/CAPITAL*100:.1f}%）'
                f'</div>'
                # Reasons
                f'<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">'
                + "".join(f'<span style="background:#13213d;color:#a9c7ff;border-radius:5px;padding:2px 8px;'
                          f'font-size:12px">{r}</span>' for r in reasons)
                + f'</div>'
                + ex_body
                # S/R
                + f'<div style="font-size:12px;color:#94a3b8">'
                f'支撐 S1={sr.get("S1","—")} S2={sr.get("S2","—")}　'
                f'壓力 R1={sr.get("R1","—")} R2={sr.get("R2","—")}　'
                f'Fib 61.8%={sr.get("fib_618","—")}'
                f'</div>'
                f'</div>',
                unsafe_allow_html=True
            )

        for s in filtered[:8]:
            setup_label, setup_color = SWING_SETUP_TYPES.get(s["type"], ("設置", "#aaa"))
            rr_cls = "rr-good" if s["rr"] >= 2.0 else ("rr-ok" if s["rr"] >= 1.5 else "rr-bad")
            sr     = s.get("sr", {})

            _card_live_block(
                s["ticker"], s["name"], s["sector"], s["last"], s["stop"], s["target"],
                s["rr"], s["shares"], s["notional"], s["risk_nwd"],
                s.get("reasons", []), sr, setup_label, setup_color, rr_cls, _extra_lines(s)
            )
            st.markdown(_trade_check_html(s, prices.get(s["ticker"])), unsafe_allow_html=True)
            with st.expander(f"📜 {s['ticker'].replace('.TW','')} 同訊號歷史（點擊展開）", expanded=False):
                if st.button("回放近兩年（需數秒）", key=f"hist_{s['ticker']}_{s['type']}"):
                    _h = _setup_history(s["ticker"], s["type"])
                    if _h["n"] > 0:
                        st.markdown(render_html(hist=_h, hist_label="同訊號歷史"), unsafe_allow_html=True)
                    else:
                        st.info("近兩年這檔沒有觸發過同一訊號，或資料抓取失敗。")
            with st.expander(f"📝 開倉 {s['ticker'].replace('.TW','')}（點擊展開）", expanded=False):
                _e = st.number_input("實際進場價", value=s["last"], step=0.1, key=f"e_{s['ticker']}")
                _s = st.number_input("止損價", value=s["stop"], step=0.1, key=f"s_{s['ticker']}")
                _t = st.number_input("目標價", value=s["target"], step=0.1, key=f"t_{s['ticker']}")
                _pos = calc_position_size(_e, _s, CAPITAL, lot_size=1)
                st.caption(f"建議 {_pos['shares']:,} 股（零股）　投入 NT${_pos['notional']:,}　風險 NT${_pos['risk_nwd']:,}")
                _note = st.text_input("備注", key=f"n_{s['ticker']}")
                if st.button(f"✅ 開倉 {s['ticker'].replace('.TW','')}", key=f"open_{s['ticker']}"):
                    if not get_open_trades().__len__() >= MAX_POSITIONS:
                        trade = open_trade(
                            s["ticker"], s["name"], _e, _s, _t,
                            _pos["shares"], "swing", s["type"], _note
                        )
                        st.success(f"已開倉 {s['name']}　NT${_e} × {_pos['shares']:,} 股")
                        st.rerun()
                    else:
                        st.error(f"已達 {MAX_POSITIONS} 個部位上限，請先平倉後再開新倉")


# ─────────────────────────────────────────────────────────────────────────────
#  VIEW: 當沖機會
# ─────────────────────────────────────────────────────────────────────────────
elif "當沖" in view:
    st.markdown("## ⚡ 當沖機會掃描")
    st.caption("基於前日收盤 + 今日開盤跳空識別。當沖需開通券商當沖帳戶；證交稅 0.15%（一般股票 0.3%；減半優惠至 2027 年底）。")

    st.markdown(
        '<div class="warn-box">'
        '📋 <b>台灣當沖規則提醒</b>：<br>'
        '① 須向券商申請開通「當日沖銷」帳戶<br>'
        '② 當沖證交稅 0.15%（是一般股票 0.3% 的一半；減半優惠至 2027 年底）<br>'
        '③ 同日買進賣出自動抵扣，若未賣出需 T+2 交割<br>'
        '④ 每筆最大風險建議 1.5%（NT$7,500）而非 2%，因當沖標的波動更大'
        '</div>', unsafe_allow_html=True)

    with st.spinner("掃描當沖機會…"):
        dayts = scan_daytrade_setups(prices, capital=CAPITAL)

    if not dayts:
        st.info("今日尚無顯著跳空或當沖訊號。可等開盤後前30分鐘再確認。")
    else:
        st.success(f"找到 {len(dayts)} 個潛在當沖標的（需開盤後確認量能）")

    for d in dayts[:6]:
        setup_label, setup_color = SWING_SETUP_TYPES.get(d["type"], ("當沖", "#ff9800"))
        gap_col = "#ef5350" if d["gap_pct"] > 0 else "#00c853"
        rr_cls  = "rr-good" if d["rr"] >= 2.0 else ("rr-ok" if d["rr"] >= 1.5 else "rr-bad")
        st.markdown(
            f'<div class="setup-card" style="border-left:4px solid {setup_color}">'
            f'<div style="display:flex;justify-content:space-between">'
            f'<span style="font-size:17px;font-weight:800">{d["ticker"].replace(".TW","")} {d["name"]}</span>'
            f'<span class="badge" style="background:{setup_color}22;color:{setup_color};border:1px solid {setup_color}">{setup_label}</span>'
            f'</div>'
            f'<div style="font-size:11px;color:#888;margin-bottom:8px">{d["sector"]}</div>'
            f'<div style="display:flex;gap:16px;flex-wrap:wrap;font-size:13px;margin-bottom:8px">'
            f'<span>昨收→今開 <b style="color:{gap_col}">{d["gap_pct"]:+.1f}%</b></span>'
            f'<span>現價 NT${d["last"]:.1f}</span>'
            f'<span style="color:#ff7043">止損 NT${d["stop"]:.1f}</span>'
            f'<span style="color:#69f0ae">目標 NT${d["target"]:.1f}</span>'
            f'<span class="{rr_cls}">R:R 1:{d["rr"]}</span>'
            f'<span style="color:#ffd54f">量比 {d["vr"]:.1f}x</span>'
            f'</div>'
            f'<div style="background:#0a1020;border-radius:6px;padding:8px 12px;font-size:12px;margin-bottom:8px">'
            f'🎯 操作指引：{d.get("strategy", "")}'
            f'</div>'
            f'<div style="background:#0a1020;border-radius:6px;padding:8px 12px;font-size:12px">'
            f'🧮 當沖部位：<b>{d["shares"]:,} 股</b>　'
            f'投入 NT${d["notional"]:,}　'
            f'最大風險 <span style="color:#ef9a9a">NT${d["risk_nwd"]:,}</span>'
            f'<br><span style="color:#888;font-size:11px">'
            f'⚠️ 當沖稅成本：NT${round(d["notional"]*0.0015)}'
            f'（含來回券商手續費約 NT${round(d["notional"]*0.00285+d["notional"]*0.0015)}）</span>'
            f'</div>'
            f'</div>',
            unsafe_allow_html=True
        )


# ─────────────────────────────────────────────────────────────────────────────
#  VIEW: 部位管理
# ─────────────────────────────────────────────────────────────────────────────
elif "部位管理" in view:
    st.markdown("## 💼 部位管理")

    open_t = get_open_trades()
    if not open_t:
        st.info("目前無開放部位。至「波段掃描」開倉。")
    else:
        # ── 投資組合風險檢查：集中度 / 隱藏連動 / 大盤 −20% 壓力測試 ──────────
        _rp = []
        for t in open_t:
            _df = prices.get(t["ticker"])
            _px = float(_df["Close"].iloc[-1]) if _df is not None and len(_df) else t["entry"]
            _rp.append({"ticker": t["ticker"], "name": t["name"], "value": _px * t["shares"]})
        _pr = analyze_portfolio_risk(_rp, prices, taiex,
                                     max_single_pct=MAX_NOTIONAL_PCT * 100, base_total=CAPITAL)
        if _pr:
            with st.expander("🩺 投資組合風險檢查", expanded=bool(_pr["issues"])):
                _c1, _c2, _c3 = st.columns(3)
                _c1.metric("持倉市值", f"NT${_pr['total']:,.0f}",
                           f"資本 {_pr['total'] / CAPITAL * 100:.0f}%", delta_color="off")
                _c2.metric("組合 Beta", f"{_pr['beta']:.2f}" if _pr["beta"] is not None else "—")
                _c3.metric("大盤跌 20% 時", f"−NT${abs(_pr['stress_amt']):,.0f}",
                           f"資本 {_pr['stress_amt'] / CAPITAL * 100:.1f}%", delta_color="off")
                if _pr["stress_amt"] < -MONTHLY_LOSS_LIMIT:
                    st.error(f"⛔ 壓力測試虧損超過月虧損上限 NT${MONTHLY_LOSS_LIMIT:,}，先降低持倉")
                if _pr["issues"]:
                    for _t in _pr["issues"]:
                        st.markdown(f"- ⚠️ {_t}")
                    for _t in _pr["actions"]:
                        st.markdown(f"- 🔁 {_t}")
                elif len(open_t) >= 2:
                    st.success("部位分散良好：沒有過度集中或高度連動")
                st.caption("避險：" + "；".join(_pr["hedges"]))

        for t in open_t:
            df   = prices.get(t["ticker"])
            live = float(df["Close"].iloc[-1]) if df is not None and len(df) else t["entry"]
            unreal = round((live - t["entry"]) * t["shares"])
            unreal_pct = round((live - t["entry"]) / t["entry"] * 100, 2)
            u_col = "#ef5350" if unreal >= 0 else "#00c853"
            dist_stop = round((live - t["stop"]) / live * 100, 1)
            dist_tgt  = round((t["target"] - live) / live * 100, 1)

            with st.expander(
                f"{t['ticker'].replace('.TW','')} {t['name']}　"
                f"{'↑' if unreal >= 0 else '↓'} NT${abs(unreal):,} ({unreal_pct:+.2f}%)",
                expanded=True
            ):
                col1, col2, col3, col4 = st.columns(4)
                col1.metric("進場價",   f"NT${t['entry']:.1f}")
                col2.metric("現值",     f"NT${live:.1f}", f"{unreal_pct:+.2f}%")
                col3.metric("止損",     f"NT${t['stop']:.1f}", f"距 {dist_stop:.1f}%")
                col4.metric("目標",     f"NT${t['target']:.1f}", f"還差 {dist_tgt:.1f}%")

                st.caption(f"持倉：{t['shares']:,} 股　投入：NT${t['notional']:,}　風險：NT${t['risk_nwd']:,}　R:R {t['rr']}")

                sc1, sc2 = st.columns(2)
                with sc1:
                    new_stop = st.number_input("上移止損（追蹤止損）", value=t["stop"],
                                               step=0.1, key=f"ts_{t['id']}")
                    if st.button("更新止損", key=f"upd_{t['id']}"):
                        if new_stop > t["stop"]:
                            update_stop(t["id"], new_stop)
                            st.success("止損已上移")
                            st.rerun()
                        else:
                            st.warning("新止損必須高於現有止損")
                with sc2:
                    exit_p = st.number_input("平倉價格", value=live, step=0.1, key=f"ex_{t['id']}")
                    exit_n = st.text_input("平倉備注（停利/停損/其他）", key=f"en_{t['id']}")
                    if st.button("✅ 平倉", key=f"close_{t['id']}", type="primary"):
                        ct = close_trade(t["id"], exit_p, exit_n)
                        if ct:
                            pnl_s = f"+NT${ct['pnl']:,}" if ct['pnl'] >= 0 else f"NT${ct['pnl']:,}"
                            st.success(f"已平倉　{pnl_s}（{ct['pnl_pct']:+.2f}%）")
                            st.rerun()


# ─────────────────────────────────────────────────────────────────────────────
#  VIEW: 歷史績效
# ─────────────────────────────────────────────────────────────────────────────
elif "歷史績效" in view:
    st.markdown("## 📋 歷史績效")

    closed = get_closed_trades()
    stats  = compute_stats(closed, CAPITAL)

    if not closed:
        st.info("尚無歷史交易紀錄。開始交易後績效會顯示在這裡。")
    else:
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("總交易次數", stats["total_trades"])
        c2.metric("勝率",       f"{stats['win_rate']:.1f}%",
                  f"{stats['wins']}勝 {stats['losses']}負")
        c3.metric("獲利因子",   stats["profit_factor"])
        c4.metric("最大回撤",   f"-{stats['max_drawdown_pct']:.1f}%")
        c5.metric("平均持倉",   f"{stats['avg_hold_days']} 天")

        st.divider()
        c1b, c2b = st.columns(2)
        c1b.metric("平均獲利",  f"NT${stats['avg_win']:,}")
        c2b.metric("平均虧損",  f"NT${stats['avg_loss']:,}")

        # ── 交易紀錄檢討：重複犯的錯 / 錯過的機會 / 行為偏誤 → 3 條規則 ──────
        _rv = review_trades(closed, prices)
        st.divider()
        st.markdown(f"#### 🔍 交易檢討（最近 {_rv['count']} 筆）")
        if _rv["count"] < 3:
            st.caption("累積 3 筆以上已平倉交易後才會產生檢討。")
        else:
            if not (_rv["mistakes"] or _rv["missed"] or _rv["biases"]):
                st.success("最近的交易沒有發現明顯的重複錯誤，維持紀律。")
            for _t in _rv["mistakes"]:
                st.markdown(f"- ❌ {_t}")
            for _t in _rv["missed"]:
                st.markdown(f"- 💸 {_t}")
            for _t in _rv["biases"]:
                st.markdown(f"- 🧠 {_t}")
            st.markdown("**📏 立即執行的 3 條規則**")
            for _i, _t in enumerate(_rv["rules"], 1):
                st.markdown(f"{_i}. {_t}")

        # Monthly P&L bar chart
        if stats["monthly_pnl"]:
            st.divider()
            st.markdown("#### 每月 P&L")
            df_m = pd.DataFrame([
                {"月份": k, "P&L": v} for k, v in stats["monthly_pnl"].items()
            ])
            st.bar_chart(df_m.set_index("月份")["P&L"])

        # Trade log table
        st.divider()
        st.markdown("#### 交易紀錄")
        rows = []
        for t in sorted(closed, key=lambda x: x.get("closed_at", ""), reverse=True):
            rows.append({
                "日期":     t.get("closed_at", "")[:10],
                "代號":     t.get("ticker", "").replace(".TW", ""),
                "名稱":     t.get("name", ""),
                "進場":     t.get("entry", 0),
                "出場":     t.get("exit_price", 0),
                "股數":     t.get("shares", 0),
                "P&L":      t.get("pnl", 0),
                "獲利%":    t.get("pnl_pct", 0),
                "結果":     "✅ 獲利" if t.get("outcome") == "win" else "❌ 虧損",
                "類型":     t.get("type", ""),
                "設置":     t.get("setup", ""),
            })
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


# ─────────────────────────────────────────────────────────────────────────────
#  VIEW: 部位計算機
# ─────────────────────────────────────────────────────────────────────────────
elif "計算機" in view:
    st.markdown("## 🧮 部位計算機")
    st.caption("輸入進場/止損/目標價，即時計算最佳部位大小與風險")

    pc1, pc2 = st.columns(2)
    with pc1:
        cap_input   = st.number_input("總資本 NT$", value=CAPITAL, step=10_000, format="%d")
        risk_pct_in = st.slider("每筆風險 %（建議 1.5-2%）", 0.5, 5.0, 2.0, step=0.1)
        entry_in    = st.number_input("進場價 NT$", value=100.0, step=0.5)
        stop_in     = st.number_input("止損價 NT$", value=96.0,  step=0.5)
        target_in   = st.number_input("目標價 NT$", value=110.0, step=0.5)

    with pc2:
        pos = calc_position_size(entry_in, stop_in, int(cap_input), risk_pct_in/100, lot_size=1)
        tgt = calc_target_prices(entry_in, stop_in)
        rr  = round((target_in - entry_in) / (entry_in - stop_in), 2) if (entry_in - stop_in) > 0 else 0
        rr_col = "#69f0ae" if rr >= 2.0 else ("#ffd54f" if rr >= 1.5 else "#ef5350")

        st.markdown(
            f'<div class="metric-card">'
            f'<div class="metric-title">建議股數</div>'
            f'<div class="metric-val">{pos["shares"]:,} 股（零股）</div>'
            f'<div style="margin-top:12px;font-size:13px">'
            f'<div>💰 投入金額：<b>NT${pos["notional"]:,}</b>'
            f'（占資本 {pos["notional"]/cap_input*100:.1f}%）</div>'
            f'<div style="color:#ef9a9a">⚠️ 最大風險：NT${pos["risk_nwd"]:,}'
            f'（{pos["risk_nwd"]/cap_input*100:.1f}%）</div>'
            f'<div style="color:{rr_col}">📊 R:R = 1:{rr}</div>'
            f'</div>'
            f'<div class="divider"></div>'
            f'<div style="font-size:12px;color:#aaa">'
            f'目標 R:R 1.5 → NT${tgt["target_rr1_5"]}&nbsp;&nbsp;'
            f'R:R 2.0 → NT${tgt["target_rr2_0"]}&nbsp;&nbsp;'
            f'R:R 3.0 → NT${tgt["target_rr3_0"]}'
            f'</div>'
            f'</div>', unsafe_allow_html=True)

        st.markdown(
            f'<div class="warn-box" style="margin-top:16px">'
            f'每筆風險原則：<br>'
            f'• NT$500,000 × 2% = <b>NT$10,000</b> 最大每筆虧損<br>'
            f'• 日虧損限 NT$20,000 → 當日停手<br>'
            f'• 月虧損限 NT$75,000 → 全面策略檢討<br>'
            f'• 同時持有最多 {MAX_POSITIONS} 個部位<br>'
            f'• 當沖每筆建議風險降至 1.5%（NT$7,500）'
            f'</div>', unsafe_allow_html=True)

        # Break-even analysis
        st.divider()
        st.markdown("#### 損益平衡分析")
        be_data = []
        for wr in [0.45, 0.50, 0.55, 0.60, 0.65]:
            for rr_v in [1.5, 2.0, 2.5, 3.0]:
                monthly = 12 * cap_input * 0.28 * (wr * rr_v * 0.04 - (1 - wr) * 0.04)
                be_data.append({"勝率": f"{wr:.0%}", f"R:R {rr_v}": int(monthly)})
        # Build pivot table
        df_be = pd.DataFrame(be_data).groupby("勝率").first().reset_index()
        st.caption("月 P&L 估算（12 次交易 × NT$140,000 部位）")
        st.dataframe(df_be, use_container_width=True, hide_index=True)
