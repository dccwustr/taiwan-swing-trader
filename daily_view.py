# -*- coding: utf-8 -*-
"""選股建議頁：兩個按鈕（高風險高報酬／穩健股）。名單由 Mac 每天早上算好推到 daytrade-sim 分支，這裡只顯示與對照現價。"""
import json
import os
import re
import time
from datetime import datetime, timedelta
from html import escape

import requests
import streamlit as st

import daytrade_live as dt
import disposal
from cyber import CYBER
from daytrade_view import CSS, _col, _sim, _sim_panel, fp, sim_url

MODES = {"high": "高風險高報酬", "safe": "穩健股", "short": "沖賣"}
DAYS = {"high": 60, "safe": 10}
TEST = {"high": ("類似選法過去測試 440 筆：贏 33%，贏時平均 +22%，輸時平均 −11%，合計每筆 −0.2%，輸給 0050。", "「漲到」的賣出價過去只有 28% 會碰到，而且照它賣，平均比繼續抱著差，只供參考。這個選股法沒有證明有效，只用虧得起的錢。"),
        "safe": ("類似選法過去測試 1,615 筆：贏 56%，合計每筆 +0.3%，但大盤偏弱時每筆 −0.2%，也輸給 0050。", "波動比較小，不代表保證賺錢。")}
EXTRA = """<style>.dt .al{border:1px solid #f2c94c;border-radius:14px;padding:16px 20px;margin:0 0 18px;background:#1a1a14}.dt .al.red{border-color:#ff6b66;background:#1f1418}
.dt .al h3{margin:0 0 6px;font-size:17px}.dt .al .ln b{color:#fff}.dt .flag{font-size:15px;font-weight:700;margin:-8px 0 14px}.dt .flag.red{color:#ff6b66}.dt .flag.yel{color:#f2c94c}.dt .three b{white-space:nowrap}.dt .g{color:#b6c1d1}.dt .card.off{opacity:.55}
.dt .ln+.ln{margin-top:3px}.dt table.wl td.note{white-space:normal;color:#b6c1d1;min-width:150px}@media(max-width:640px){.dt .three b{font-size:18px}.dt .three div+div{padding-left:10px}}</style>"""


@st.cache_data(ttl=45, show_spinner=False)
def _list():
    local = os.environ.get("DAYTRADE_SIM_DIR")   # 本機預覽用
    if local:
        with open(os.path.join(local, "list.json"), encoding="utf-8") as f:
            return json.load(f)
    r = requests.get(sim_url() + "list.json", timeout=10)
    r.raise_for_status()
    return json.loads(r.content.decode("utf-8"))


@st.cache_data(ttl=12 * 3600, show_spinner=False)
def _next_open(day):
    d = datetime.strptime(day, "%Y-%m-%d").date()
    for _ in range(15):
        if dt.is_trading_day(d):
            return str(d)
        d += timedelta(days=1)
    return day


@st.cache_data(ttl=4, show_spinner=False)
def _quotes(codes, slot):
    try:
        return dt.fetch_quotes(list(codes))
    except Exception:
        try:
            return dt.fetch_quotes_mis(list(codes))
        except Exception:
            return {}


@st.cache_data(ttl=10, show_spinner=False)
def _trial(codes, slot):
    """開盤前的試撮價"""
    try:
        r = requests.get("https://mis.twse.com.tw/stock/api/getStockInfo.jsp", headers=dt.UA, timeout=6,
                         params={"ex_ch": "|".join(f"tse_{c}.tw" for c in codes), "json": 1, "delay": 0, "_": int(time.time() * 1000)})
        today = datetime.now(dt.TST).strftime("%Y%m%d")
        return {x["c"]: float(x["pz"]) for x in r.json()["msgArray"] if x.get("d") == today and x.get("pz") not in (None, "", "-")}
    except Exception:
        return {}


@st.cache_data(ttl=600, show_spinner=False)
def _notices(slot):
    today = datetime.now(dt.TST).date()
    return disposal.fetch(today - timedelta(days=60), today + timedelta(days=30))


@st.cache_data(ttl=600, show_spinner=False)
def _risk_calc(codes, slot):
    N, P = _notices(int(time.time() // 600))
    last = max(d for v in N.values() for d in v)
    days = [d for d in (last - timedelta(days=i) for i in range(50, -1, -1)) if dt.is_trading_day(d)]
    out = {}
    for c in codes:
        x = disposal.state(c, N, P, days)
        if not x or (x["kind"] == "risk" and x["need"] > 2):
            continue
        nx = _next_open(str(last + timedelta(days=1)))
        x["next"], x["start"], x["price"] = nx, _next_open(str(datetime.strptime(nx, "%Y-%m-%d").date() + timedelta(days=1))), None
        if x["kind"] == "risk" and x["need"] == 1:
            try:
                x["price"] = disposal.trigger_price([v for d, v in _closes(c) if d <= str(last)])
            except Exception:
                pass
        out[c] = x
    return out


@st.cache_data(ttl=60, show_spinner=False)
def _risk(codes):
    """→ ({code: 狀態}, 錯誤?)。抓不到要在畫面上說，不能讓人以為沒事；成功記 10 分鐘，失敗 1 分鐘後重試"""
    try:
        return _risk_calc(codes, int(time.time() // 600)), False
    except Exception:
        return {}, True


@st.cache_data(ttl=600, show_spinner=False)
def _uncounted(codes, slot):
    """最近一次列注意股的原因不計入處置的股票（只有第一到第八款算）→ {code: 日期}"""
    N, _ = _notices(slot)
    out = {}
    for c in codes:
        if N.get(c):
            d = max(N[c])
            if not N[c][d] & set("一二三四五六七八"):
                out[c] = str(d)
    return out


def _clean(p, un):
    """卡片文字：拿掉只看標題的新聞多空；注意股的原因不計入處置就照實說"""
    keep = lambda L: [x for x in L if not x.startswith("近兩天新聞")]
    bad = [f"{_md(un[p['code']])} 被列注意股，但這次的原因不計入處置" if "被列注意股" in b and p["code"] in un else b for b in keep(p["bad"])]
    news = [n for n in p["news"] if not re.search("漲停股|買超|賣超|融資動態|盤前", n[2])]   # 排行與回顧文不是這家公司的新聞
    return dict(p, good=keep(p["good"]), bad=bad, news=news)


def _md(d):
    d = str(d)
    return f"{int(d[5:7])}/{int(d[8:10])}"


def _flag(x):
    """一句話 → (文字, 顏色)"""
    if x["kind"] == "in":
        return f"處置中，到 {_md(x['until'])}", "red"
    run = f"（已連續 {x['streak']} 天）" if x["streak"] > 1 else ""
    return f"再列 {x['need']} 次注意股就會處置{run}", "red" if x["need"] == 1 else "yel"


def _alerts(K, names, bad):
    if bad:
        return '<div class="al"><h3 class="warn">處置名單抓不到</h3><div class="ln">現在無法確認有沒有處置風險，買賣前請先到證交所網站查。</div></div>'
    if not K:
        return ""
    h = [f'<div class="al{" red" if any(_flag(x)[1] == "red" for x in K.values()) else ""}"><h3>處置警示</h3>']
    for c, x in sorted(K.items(), key=lambda t: (t[1]["kind"] != "in", t[1].get("need", 0))):
        t = f'<b>{escape(names.get(c, c))} {c}</b>：{_flag(x)[0]}。'
        if x["kind"] == "risk" and x["need"] == 1:
            t += (f'{_md(x["next"])} 收在約 {fp(dt.to_tick(x["price"]))} 以上、成交量又大，就可能觸發，' if x["price"] else f'最快 {_md(x["next"])} 收盤後公布，') + f'{_md(x["start"])} 起處置。'
        h.append(f'<div class="ln">{t}</div>')
    return "".join(h) + '<div class="ln sub">處置期間約每 2 分鐘才撮合一次，也不能當沖，想賣的時候可能賣不到想要的價格。</div></div>'


def _act(rule, p, live, px, mins):
    """一句話：現在該做什麼 → (文字, 樣式)"""
    plan = f"開盤買，超過 {fp(p['buy'])} 就不買" if rule == "high" else f"限價 {fp(p['buy'])} 買，沒買到就取消"
    if p["status"] == "cancel":
        return p["note"], "hold"
    if not live or not px:
        return plan, ""
    if px <= p["stop"]:
        return "已跌到停損價以下，今天不要買", "hold"
    if mins < 540:
        if rule == "high" and px > p["buy"]:
            return f"試撮 {fp(px)}，太貴，先不要買", "hold"
        return plan, ""
    if mins >= 805:
        return "今天的買進時間過了", "hold"
    if rule == "high":
        if px > p["buy"]:
            return f"超過 {fp(p['buy'])}，太貴，不要追", "hold"
        return (f"現在可買，最高 {fp(p['buy'])}", "buy") if mins < 570 else ("已過開盤半小時，今天不再買", "hold")
    return (f"到買價了，限價 {fp(p['buy'])} 買", "buy") if px <= p["buy"] else (f"限價 {fp(p['buy'])} 掛著等", "")


def _size(n):
    n = int(n)
    return " ".join(x for x in (f"{n // 1000} 張" if n >= 1000 else "", f"{n % 1000} 股" if n % 1000 else "") if x)


def _target(entry, atr):
    """高風險股的獲利賣出價：買價加 4 倍一天波動＝停損距離的兩倍"""
    return dt.to_tick(entry + 4 * atr)


def _card(rule, p, live, px, prev, mins, day, risk=None, own=None, unknown=False, old=False):
    act, cls = _act(rule, p, live, px, mins)
    stop_buy = False
    if risk and p["status"] != "cancel" and (risk["kind"] == "in" or risk["need"] == 1):   # Derek 2026-12-26：快要處置就不建議買
        act, cls = ("處置中" if risk["kind"] == "in" else "快要處置") + "，先不要買", "hold"
        stop_buy = True
    elif p["status"] != "cancel" and old:
        act, cls = "舊名單，不要照著買", "hold"
    elif p["status"] != "cancel" and unknown:   # 處置名單抓不到時不能當成沒事
        act, cls = "無法確認處置風險，先不要買", "hold"
        stop_buy = True
    elif p["status"] != "cancel" and live and mins >= 540 and not px:
        gone = mins >= 805 or (rule == "high" and mins >= 570)
        act, cls = "現價抓不到，今天的買進時間也過了" if gone else f"現價抓不到，先看券商報價，超過 {fp(p['buy'])} 不要買", "hold"
    pc = (px / prev - 1) * 100 if px and prev else None
    top = (f'<span class="px {_col(pc)}">{fp(px)} <small>{"試撮 " if mins < 540 else ""}{pc:+.2f}%</small></span>' if live and pc is not None
           else f'<span class="px">{fp(p["close"])} <small class="sub">{day} 收盤</small></span>')
    if rule == "high":
        tg = _target(p["buy"], p["atr"])
        gain = (tg * (1 - .0034) - p["buy"] * 1.0004) * p["shares"]
        bx = (("最高買價", fp(p["buy"]), ""), ("賣出價：跌到", fp(p["stop"]), "dn"), ("賣出價：漲到", fp(tg), "up"))
        money = f"漲到約賺 NT${gain:,.0f} · 跌到約虧 NT${p['loss']:,}"
    else:
        bx = (("買", fp(p["buy"]), ""), ("賣出價：跌到", fp(p["stop"]), "dn"), ("賣出價：漲到", fp(p["target"]), "up"))
        money = f"漲到約賺 NT${p['gain']:,} · 跌到約虧 NT${p['loss']:,}"
    cells = "".join(f'<div><span>{a}</span><b class="{k}">{v}</b></div>' for a, v, k in bx)
    ln = ""
    if own is not None:
        ln += (f'<div class="ln warn">App {_md(own["entry_date"])} 已模擬買進，買價 {fp(own["entry"])}，賣出價看下面的表。'
               + ("" if stop_buy else "上面是今天才買的價格，有買的不用再買。") + "</div>")
    elif p["held"]:
        ln += '<div class="ln warn">之前已經建議過，有買的不用再買。</div>'
    if p["good"]:
        ln += f'<div class="ln">{escape("；".join(p["good"]))}</div>'
    if risk:
        p = dict(p, bad=[b for b in p["bad"] if "注意股" not in b])
    if p["bad"]:
        ln += f'<div class="ln"><span class="warn">注意：</span>{escape("；".join(p["bad"]))}</div>'
    if p["news"]:
        t, src, title = p["news"][0]
        ln += f'<div class="ln sub">新聞 {t[:5].replace("-", "/")}：{escape(title[:45])}（{escape(src)}）</div>'
    fl = '<div class="flag {1}">{0}</div>'.format(*_flag(risk)) if risk else ""
    return (f'<div class="card{" on" if cls == "buy" else " off" if p["status"] == "cancel" else ""}"><div class="top"><span class="nm">{escape(p["name"])} <span class="sub">{p["code"]}</span></span>{top}</div>'
            f'<div class="act {cls}">{escape(act)}</div>{fl}' + ("" if stop_buy else f'<div class="three">{cells}</div>') + ln
            + ("" if stop_buy else f'<div class="ln sub">{_size(p["shares"])} · 約 NT${p["amount"]:,} · {money} · 最久抱 {DAYS[rule]} 個交易日</div>') + "</div>")


def _watch(WL, Q):
    """觀察名單：排名接下來的股票與沒入選的原因，不給買點"""
    live = bool(Q)
    h = [f'<h3>觀察名單（{len(WL)} 檔，現在還不建議買）</h3><table class="wl"><tr><th>股票</th><th>{"現價" if live else "收盤"}</th>'
         '<th class="m0">60 日漲跌</th><th class="m0">一天波動</th><th class="l">為什麼還沒列入</th></tr>']
    for w in WL:
        q = Q.get(w["code"]) or {}
        px, pc = q.get("price") or w["close"], (q["price"] / q["prev"] - 1) * 100 if q.get("price") and q.get("prev") else None
        h.append(f'<tr><td>{escape(w["name"])} <span class="sub">{w["code"]}</span></td>'
                 f'<td class="{_col(pc)}">{fp(px)}{f" <small>{pc:+.1f}%</small>" if pc is not None else ""}</td>'
                 f'<td class="m0 {_col(w["r60"])}">{w["r60"]:+d}%</td><td class="m0">{w["atrp"]:.1f}%</td>'
                 f'<td class="l note">{escape(w["note"])}</td></tr>')
    return "".join(h) + '</table><div class="ln sub" style="margin:-10px 0 18px">條件到了，之後的早上就會出現在上面的建議裡。</div>'


def _records():
    try:
        R = _sim("list_records.csv")
        return R if len(R) else None
    except Exception:
        return None


def _open_table(R, rule, Q):
    O = R[(R["rule"] == rule) & (R["status"] == "open")]
    if O.empty:
        return ""
    h = ['<h3>App 之前建議、還沒賣的</h3><div class="ln warn" style="margin:-4px 0 10px">賣出價是照 App 的買價算的。你的買價不同，就不要照這裡賣。</div><table><tr><th>股票</th><th class="m0">買進日</th><th>App 買價</th><th>現價</th><th>賣：跌到</th><th>賣：漲到</th></tr>']
    for _, r in O.iterrows():
        px = (Q.get(r["code"]) or {}).get("price") or r["last"]
        g = dt_net(r["entry"], px)
        tg = r["target"] if rule == "safe" else _target(r["entry"], float(r["atr"]))
        h.append(f'<tr><td>{escape(r["name"])} <span class="sub">{r["code"]}</span></td><td class="m0">{r["entry_date"][5:].replace("-", "/")}</td>'
                 f'<td>{fp(r["entry"])}</td><td>{fp(px)} <small class="{_col(g)}">{g:+.1f}%</small></td><td class="dn">{fp(dt.to_tick(r["now_stop"]))}</td><td class="up">{fp(tg)}</td></tr>')
    return "".join(h) + "</table>"


def dt_net(e, x):
    return ((x * (1 - .0034) - e * 1.0004) / e) * 100


@st.cache_data(ttl=600, show_spinner=False)
def _closes(code):
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{code}.TW", params={"range": "6mo", "interval": "1d"}, headers=dt.UA, timeout=10)
    x = r.json()["chart"]["result"][0]
    return [(str(datetime.fromtimestamp(t, dt.TST).date()), c) for t, c in zip(x["timestamp"], x["indicators"]["quote"][0]["close"]) if c]


def _top(rule):
    """處置警示放最上面：今天建議的＋之前建議還沒賣的"""
    try:
        names = {p["code"]: p["name"] for p in _list()["lists"][rule]}
    except Exception:
        return
    R = _records()
    if R is not None:
        names.update({r["code"]: r["name"] for _, r in R[(R["rule"] == rule) & (R["status"] == "open")].iterrows()})
    h = _alerts(*(lambda k: (k[0], names, k[1]))(_risk(tuple(sorted(names)))))
    if h:
        st.markdown(f'<div class="dt">{h}</div>', unsafe_allow_html=True)


def _body(rule):
    now = datetime.now(dt.TST)
    today, mins = str(now.date()), now.hour * 60 + now.minute
    try:
        J = _list()
    except Exception:
        st.error("今天的名單抓不到，請稍後重新整理。")
        return
    M, P = J["market"], J["lists"][rule]
    want = _next_open(today if mins < 815 else str(now.date() + timedelta(days=1)))
    current, live = J["date"] >= want, J["date"] == today and 510 <= mins < 815
    R = _records()
    held = list(R[(R["rule"] == rule) & (R["status"] == "open")]["code"]) if R is not None else []
    WL = J.get("watch", {}).get(rule, [])
    codes = tuple(sorted({p["code"] for L in J["lists"].values() for p in L} | set(held) | {w["code"] for w in WL}))
    Q = _quotes(codes, int(time.time() // 5)) if 540 <= mins < 815 and now.weekday() < 5 and codes else {}
    tr = _trial(codes, int(time.time() // 10)) if live and mins < 540 and codes else {}
    d0, dd = datetime.strptime(J["date"], "%Y-%m-%d"), J["data_date"][5:].replace("-", "/")
    ready = {"prelim": "初步名單，08:50 前會再確認一次", "final": "已確認"}[J["stage"]]
    h = [f'<div class="dt"><div class="sub" style="margin-bottom:14px">{d0.month}/{d0.day}（{"一二三四五六日"[d0.weekday()]}）用 · 資料到 {dd} 收盤 · {ready} · 抱幾天到幾週，不是當沖</div>']
    if not current:
        msg = (f"今天（{now.month}/{now.day}）的名單還沒好" if want == today else "下個交易日的名單早上 08:30 左右更新")
        h.append(f'<div class="bar"><b class="warn">{msg}</b><span>下面是 {d0.month}/{d0.day} 的舊名單，不要照著買</span></div>')
    us = "".join(f'<span>{n} <span class="{_col(v)}">{v:+.1f}%</span></span>' for n, v, _ in M["us"][:3])
    night = f'<span>台指夜盤 <span class="{_col(M["night"])}">{M["night"]:+.1f}%</span></span>' if M.get("night") is not None else ""
    h.append(f'<div class="bar"><b class="{"warn" if M["weak"] else ""}">{"大盤偏弱：股數已減半" if M["weak"] else "大盤正常"}</b>'
             f'<span>加權 {M["taiex"]:,}，{"低於" if M["weak"] else "高於"} 60 日均線 {M["ma60"]:,}</span>{us}{night}</div>')
    if M["tip"] and current:
        h.append(f'<div class="ln" style="margin:-6px 0 16px">{escape(M["tip"])}</div>')
    K, unknown = _risk(tuple(sorted(p["code"] for p in P)))
    try:
        un = _uncounted(tuple(sorted({p["code"] for p in P} | {w["code"] for w in WL})), int(time.time() // 600))
    except Exception:
        un = {}
    own = {r["code"]: r for _, r in R[(R["rule"] == rule) & (R["status"] == "open")].iterrows()} if R is not None else {}
    for p in P:
        q = Q.get(p["code"]) or {}
        px = q.get("price") if mins >= 540 else tr.get(p["code"]) or p.get("pre")
        h.append(_card(rule, _clean(p, un), live, px, q.get("prev") or p["close"], mins, dd, K.get(p["code"]), own.get(p["code"]), unknown, not current))
    if not P:
        h.append('<div class="bar"><b>今天沒有合格的股票，不用買</b></div>')
    elif len(P) < 5:
        why = "其他股票不是還在跌勢，就是一天波動超過 4.5%，不算穩健" if rule == "safe" else "其他的是虧損公司、同產業重複，或有其他風險"
        h.append(f'<div class="ln" style="margin:-4px 0 18px">今天只有 {len(P)} 檔符合條件，不硬湊到 5 檔：{why}。</div>')
    if WL:
        fix = lambda w: re.sub(r"[\d/]+ 被列注意股，再漲太快可能被處置", f"{_md(un[w['code']])} 被列注意股，但這次的原因不計入處置", w["note"]) if w["code"] in un else w["note"]
        h.append(_watch([dict(w, note=fix(w)) for w in WL], Q))
    if R is not None:
        h.append(_open_table(R, rule, Q))
    a, b = TEST[rule]
    h.append(f'<div class="ln">{a}</div><div class="ln sub">{b}</div></div>')
    st.markdown("".join(h), unsafe_allow_html=True)


def _panel(rule):
    R = _records()
    D = R[(R["rule"] == rule) & (R["status"].isin(["closed", "open"]))] if R is not None else []
    if not len(D):
        st.info("還沒有紀錄。買進後的下一個交易日早上開始記。")
    else:
        C = D[D["status"] == "closed"]
        tot = int(D["pnl"].sum())
        win = f"{(C['pnl'] > 0).mean() * 100:.0f}%" if len(C) else "—"
        st.markdown('<div class="dt"><div class="kpi">' + "".join(f'<div><span>{k}</span><b class="{c}">{v}</b></div>' for k, v, c in (
            ("已賣出", f"{len(C)} 筆", ""), ("勝率", win, ""), ("還沒賣", f"{len(D) - len(C)} 筆", ""), ("累計損益 NT$", f"{tot:+,}", _col(tot)))) + "</div></div>", unsafe_allow_html=True)
        st.dataframe([{"股票": f'{r["name"]} {r["code"]}', "買進日": r["entry_date"], "買": r["entry"], "股數": int(r["shares"]),
                       "賣出日": r["exit_date"] if r["status"] == "closed" else "還沒賣", "賣": r["exit"], "原因": r["how"] if r["status"] == "closed" else "",
                       "損益 NT$": f'{int(r["pnl"]):+,}', "淨 %": r["pct"]} for _, r in D.sort_values("entry_date", ascending=False).iterrows()], hide_index=True, use_container_width=True)
    st.caption("每天早上用前一個交易日的收盤資料更新，照頁面上的價格與股數自動算，含手續費（2.8 折）與證交稅。虧的也會記，不會刪。")
    with st.expander("舊的當沖模擬紀錄"):
        _sim_panel("safe")


def render():
    st.markdown(CSS + EXTRA, unsafe_allow_html=True)
    st.markdown(CYBER, unsafe_allow_html=True)
    st.markdown('<div class="dt"><h1 class="ttl">選股建議</h1></div>', unsafe_allow_html=True)
    rule = st.segmented_control("選法", list(MODES), format_func=MODES.get, default="high", key="rule", label_visibility="collapsed") or "high"
    if rule == "short":   # Derek 2026-12-21：當沖先賣後買，即時頁（規則＝模擬紀錄的開高走弱先賣）
        import chongmai_view
        chongmai_view.body()
        if st.toggle("買賣紀錄", key="rec_on"):
            with st.container(border=True):
                _sim_panel("fade", fixed=True)
        return
    st.fragment(run_every=60)(_top)(rule)
    st.fragment(run_every=5)(_body)(rule)
    if st.toggle("買賣紀錄", key="rec_on"):
        with st.container(border=True):
            _panel(rule)
    with st.expander("名單怎麼選的"):
        st.markdown("""
**每天早上 08:30 左右**：初步名單。**08:50 前**：再查一次處置股和公司公告，有問題就取消。

**先挑**：上市成交金額前 100 名，股價站上 60 日均線，而且 20 日均線也在 60 日均線上面。

**再避開**：處置股、變更交易、重大風險公告、要辦現金增資、近四季虧損、5 天內開股東會、快要除權息。穩健股還會避開注意股、營收衰退和新聞偏空的。

**高風險高報酬**：漲勢最強的前 5 檔。**穩健股**：波動最小的前 5 檔（一天波動 4.5% 以內，不夠就少給）。同產業只留一檔。

**美股和夜盤**：用來估今天開高或開低。美股的影響大多在開盤那一刻就反映完了，所以不用來選股。

**股數**：停損時最多虧 NT\\$10,000，大盤偏弱時減半。每檔最多 NT\\$1,000,000。不滿一張要用「盤中零股」下單。

新聞、股東會和公告能不能提高勝率，還沒有歷史資料可以證明，要看之後的買賣紀錄。
""")
