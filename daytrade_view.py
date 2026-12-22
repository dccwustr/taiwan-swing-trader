# -*- coding: utf-8 -*-
"""當沖選股頁：每秒報價，排出今天最好的選擇與買點／停損／賣點。只給建議，不下單。規則在 daytrade_live.py。"""
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from html import escape

import requests
import streamlit as st

import daytrade_info as info
import daytrade_live as dt

CSS = """<style>
[data-testid="stSidebar"],[data-testid="stSidebarCollapsedControl"],[data-testid="stExpandSidebarButton"],[data-testid="stHeader"]{display:none!important}
[data-testid="stMainBlockContainer"]{padding-top:32px;max-width:760px}
.stApp{background:#0b1220}
.dt{font-variant-numeric:tabular-nums;color:#e6ebf2;font-size:15px;line-height:1.55}
[data-testid="stButtonGroup"] button{min-height:44px;padding:0 22px;font-size:16px;font-weight:600}
[data-testid="stButtonGroup"] button p{font-size:16px}
[data-testid="stCheckbox"] label p,[data-testid="stToggle"] label p{font-size:16px;font-weight:600}
[data-testid="stCheckbox"],[data-testid="stToggle"]{padding-top:8px}
.dt .kpi{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:4px 0 10px}
.dt .kpi span{display:block;font-size:13px;color:#8b98a9;margin-bottom:2px}
.dt .kpi b{font-size:26px;font-weight:600}
@media (max-width:640px){.dt .kpi{grid-template-columns:1fr 1fr;gap:14px 12px}.dt .kpi b{font-size:22px}}
.dt .ttl{font-size:26px;font-weight:700;margin:0 0 6px;padding:0;letter-spacing:.02em}
.dt .sub{color:#8b97a8;font-size:13px}
.dt .up{color:#ff6b66}.dt .dn{color:#3ccf86}.dt .warn{color:#f2c94c}
.dt .note{font-size:13px;color:#8b97a8;margin:2px 0 18px}
.dt .bar{display:flex;flex-wrap:wrap;gap:4px 18px;align-items:baseline;padding:0 0 14px;margin-bottom:16px;border-bottom:1px solid #1d2a3d;font-size:13px;color:#8b97a8}
.dt .bar b{font-size:17px;color:#e6ebf2}.dt .bar b.up{color:#ff6b66}.dt .bar b.warn{color:#f2c94c}
.dt .steps{display:flex;gap:18px;margin:0 0 10px;font-size:13px;color:#5d6b80}
.dt .steps div{padding:0}.dt .steps b{margin-right:4px;font-weight:600}
.dt .steps .now{color:#f2c94c;font-weight:700}
.dt .card{border:1px solid #22324a;border-radius:14px;padding:22px 24px;margin-bottom:18px;background:#0f1828}
.dt .card.on{border-color:#ff6b66}
.dt .top{display:flex;justify-content:space-between;align-items:baseline;gap:12px}
.dt .nm{font-size:20px;font-weight:700}
.dt .px{font-size:20px;font-weight:700}.dt .px small{font-size:13px;font-weight:600;margin-left:4px}
.dt .act{font-size:24px;font-weight:700;margin:14px 0 16px;color:#f2c94c;line-height:1.35}
.dt .act.buy{color:#ff6b66}.dt .act.hold{color:#e6ebf2}
.dt .three{display:grid;grid-template-columns:repeat(3,1fr);gap:0;margin-bottom:14px;border-top:1px solid #1d2a3d;border-bottom:1px solid #1d2a3d}
.dt .three div{padding:10px 0}.dt .three div+div{padding-left:16px;border-left:1px solid #1d2a3d}
.dt .three span{display:block;font-size:12.5px;color:#8b97a8}.dt .three b{font-size:24px;font-weight:700}
.dt .ln{font-size:14px;color:#b6c1d1}.dt .ln.sub{font-size:13px;color:#8b97a8;margin-top:2px}
.dt table{width:100%;border-collapse:collapse;font-size:14px;margin:4px 0 18px}
.dt th{font-size:12.5px;font-weight:500;color:#8b97a8;text-align:right;padding:6px 8px;border-bottom:1px solid #1d2a3d}
.dt td{text-align:right;padding:9px 8px;border-bottom:1px solid #141f30;white-space:nowrap}
.dt th:first-child,.dt td:first-child,.dt .l{text-align:left!important}
.dt tr.old td{opacity:.45}.dt h3{font-size:15px;font-weight:600;margin:8px 0 6px;padding:0}
.dt table.alt th:first-child{color:#e6ebf2;font-weight:600}
@media(max-width:640px){.dt .act{font-size:20px}.dt .three b{font-size:20px}.dt .card{padding:18px}.dt .m0{display:none}.dt td,.dt th{padding:8px 5px}.dt table{font-size:13.5px}.dt .steps{gap:12px}}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
</style>"""

NEED = {"strong": "漲幅超過 1%", "moved": "先拉離均價 1%", "rising": "均價往上", "volume": "量不低於平常",
        "touch": "拉回到均價", "turn": "收紅站回均價"}
NEED_AGGR = {"strong": "漲幅超過 3%", "high": "突破今日高點", "above": "站在均價之上", "volume": "量是平常 2 倍", "turn": "收紅 K"}
MODES = {"safe": "穩健", "aggr": "高風險高報酬", "open": "開盤價買", "fade": "開高走弱先賣"}


def _win(mode):
    """(第一根可看的 K 棒, 最後可進場的 K 棒)"""
    return (dt.AGGR["first"], dt.AGGR["last"]) if mode == "aggr" else (dt.FIRST_SLOT, dt.LAST_SLOT)


def _pre(mode):
    return dt.AGGR["pre"] if mode == "aggr" else PRE


def _risk_nt(mode):
    return dt.CAPITAL * (dt.AGGR["risk_pct"] if mode == "aggr" else dt.RISK_PCT)
GRACE = 8   # 5 分 K 走完後等幾秒才判斷，讓最後幾筆成交進來
PRE = 510   # 08:30
HIST_VER = 2   # fetch_history 回傳欄位有變就加 1，否則更新後會讀到舊快取
RESULT = {"target": "到賣點", "stop": "停損", "time": "13:20 出清"}


def hm(slot):
    m = 540 + slot * 5
    return f"{m // 60:02d}:{m % 60:02d}"


def fp(p):
    return "—" if p is None else f"{p:,.2f}".rstrip("0").rstrip(".")


@st.cache_data(ttl=3600, show_spinner=False)
def _flags(day, _off):
    """處置／注意股要最新的，直接抓官方表"""
    return _off.fetch_official()


@st.cache_data(ttl=3600, show_spinner=False)
def _universe(day, _off):
    fl = _flags(day, _off)
    src = fl.get("sources", {})
    if any(isinstance(src.get(k), str) for k in ("twse_disposal", "twse_attention")):
        raise RuntimeError("處置／注意股名單抓不到，為了安全先不列股票")
    uni = dt.build_universe(lambda c: bool({"disposal", "attention"} & set(_off.flags_for(c + ".TW", fl))))
    for x in uni["stocks"]:
        x["ex"] = _off.flags_for(x["code"] + ".TW", fl).get("exdiv", {}).get("days_to") == 0
    return uni


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _history(day, codes, ver):
    def one(c):
        for _ in range(2):
            try:
                return dt.fetch_history(c)
            except Exception:
                time.sleep(1)
        return None
    with ThreadPoolExecutor(4) as ex:
        out = dict(zip(codes, ex.map(one, codes)))
    if sum(v is not None for v in out.values()) < len(codes) / 2:
        raise RuntimeError("歷史成交量抓不到（Yahoo 可能限流），一分鐘後再試")
    return out


@st.cache_data(ttl=12 * 3600, show_spinner=False)
def _open_today(day):
    return dt.is_trading_day(datetime.now(dt.TST).date())


@st.cache_data(ttl=600, show_spinner=False)
def _us(day):
    return dt.fetch_us()


@st.cache_data(ttl=300, show_spinner=False)
def _info(day, names, uni_day):
    """國際盤、營收、新聞：只放後台（網址加 ?check=1），不顯示在主畫面"""
    start = datetime.strptime(uni_day + " 13:30 +0800", "%Y-%m-%d %H:%M %z").timestamp()
    return info.load(dict(names), start, datetime.now(dt.TST))


@st.cache_data(ttl=21600, show_spinner=False)
def _lenses(url):
    r = requests.get(url, timeout=8)
    r.raise_for_status()
    return r.json().get("tickers", {})


@st.cache_resource(show_spinner=False)
def _state():
    """所有分頁共用一份，開幾個視窗都只抓一次"""
    return {"q": {}, "q_next": 0.0, "fail": 0, "bars": {}, "b_at": 0.0, "b_next": 0.0, "b_fail": 0, "day": ""}


def _refresh(S, codes):
    now = time.time()
    if now >= S["q_next"]:
        S["q_next"] = now + 0.9
        try:
            S["q"], S["fail"] = dt.fetch_quotes(codes), 0
        except Exception:
            S["fail"] += 1
            S["q_next"] = now + min(30, 2 ** S["fail"])   # 被限流就放慢，不硬打
            try:
                S["q"] = dt.fetch_quotes_mis(codes)
            except Exception:
                pass
    if now >= S["b_next"]:
        # 平常 10 秒抓一次；每根 5 分 K 走完後 GRACE 秒多抓一次，訊號不會拖太久
        edge = (now // 300 + 1) * 300 + GRACE + 0.5
        S["b_next"] = min(now + 10, edge) if edge > now + 1 else now + 10
        try:
            S["bars"], S["b_at"], S["b_fail"] = dt.fetch_today_bars(codes), now, 0
        except Exception:
            S["b_next"], S["b_fail"] = now + 15, S["b_fail"] + 1


def _pct(q):
    return (q["price"] / q["prev"] - 1) * 100 if q else None


def _col(v):
    return "up" if v and v > 0 else "dn" if v and v < 0 else ""


def _lens_text(lens):
    b = (lens or {}).get("buffett", {})
    if b.get("score") is None or not b.get("checks"):
        return "巴菲特體質：無資料"
    known = sum(v is not None for v in b["checks"].values())
    return f"巴菲特體質：{b['score']}／{known} 項通過"


def _todo(r, q, mode="safe"):
    """一檔股票現在該做什麼：標題（動作）、說明、張數"""
    e = r["ev"]
    aggr = mode == "aggr"
    t, w = e["trade"], e.get("wait")
    p, act = t or w, ""
    if t and t["fresh"] and not t["lots"]:
        tag, cls, line = "風險太大，不做", "", "條件到了，但停損太遠"
    elif t and t["fresh"]:
        if q["price"] <= t["max_buy"]:
            tag, cls = "現在可買", "buy"
            act = f"限價 {fp(t['entry'])} 買進，最高追到 {fp(t['max_buy'])}"
            line = f"{hm(t['slot'] + 1)} 前沒買到就放棄"
        else:
            tag, cls, line = "已漲過頭，不追", "", f"超過 {fp(t['max_buy'])} 就划不來"
    elif t:
        tag, cls = "持有中", "hold"
        line = f"{hm(t['slot'])} 進場，扣成本後目前 <b class='{_col(dt.net_pct(t['entry'], q['price']))}'>{dt.net_pct(t['entry'], q['price']) * 100:+.2f}%</b>"
    else:
        need = NEED_AGGR if aggr else NEED
        miss = [need[k] for k in need if not e["checks"][k]] + ([] if e["checks"].get("market", True) else ["大盤轉強"])
        tag, cls = "還不能買", ""
        if aggr:
            gap = (w["entry"] / q["price"] - 1) * 100
            if gap > 0:
                act = f"突破 {fp(w['entry'])} 才買（還差 {gap:.1f}%）"
                miss = [m for m in miss if m not in (NEED_AGGR["high"], NEED_AGGR["strong"])]   # 漲幅已用現價確認
                line = "現價低於買點，現在不要買。" + ("還缺：" + "、".join(miss) if miss else "")
            else:
                act = f"已突破 {fp(w['entry'])}，等這根 K 棒收完確認"
                miss = [m for m in miss if m not in (NEED_AGGR["high"], NEED_AGGR["strong"])]
                line = "還缺：" + "、".join(miss) if miss else "條件到齊，等這根 K 棒收完"
        else:
            act = f"等{'站回' if q['price'] < w['entry'] else '拉回到'} {fp(w['entry'])} 再買"
            line = "還缺：" + "、".join(miss) if miss else "條件到齊，等這根 K 棒收完"
    lots, risk = p["lots"], -dt.net_pct(p["entry"], p["stop"]) * p["entry"] * p["lots"] * 1000
    sz = f"{lots} 張 · 約 NT${p['entry'] * lots * 1000:,.0f} · 停損最多虧 NT${risk:,.0f}" if lots else f"一張的風險就超過 NT${_risk_nt(mode):,.0f}，不做"
    return {"tag": tag, "cls": cls, "head": act or tag, "line": line, "sz": sz, "p": p, "t": t, "aggr": aggr}


def _card(r, q, mode="safe"):
    """首選：一個大標題告訴你現在做什麼，下面三個價格，一行張數"""
    x, pc = _todo(r, q, mode), _pct(q)
    p = x["p"]
    return (f'<div class="card{" on" if x["cls"] == "buy" else ""}">'
            f'<div class="top"><span class="nm">{escape(r["name"])} <span class="sub">{r["code"]}</span></span>'
            f'<span class="px {_col(pc)}">{fp(q["price"])} <small>{pc:+.2f}%</small></span></div>'
            f'<div class="act {x["cls"]}">{x["head"]}</div>'
            f'<div class="three"><div><span>{"突破才買" if x["aggr"] and not x["t"] else "買"}</span><b>{fp(p["entry"])}</b></div>'
            f'<div><span>停損</span><b class="dn">{fp(p["stop"])}</b></div>'
            f'<div><span>賣</span><b class="up">{fp(p["target"])}</b></div></div>'
            f'<div class="ln">{x["line"]}</div><div class="ln sub">{x["sz"]}</div></div>')


def _rows(rs, mode="safe"):
    """其他候選：一檔一行"""
    h = ['<table class="alt"><tr><th>其他候選</th><th>現價</th><th>買</th><th class="m0">停損</th><th>賣</th><th>現在</th></tr>']
    for r in rs:
        x, q = _todo(r, r["q"], mode), r["q"]
        p = x["p"]
        h.append(f'<tr><td>{escape(r["name"])} <span class="sub">{r["code"]}</span></td>'
                 f'<td class="{_col(_pct(q))}">{fp(q["price"])}</td><td>{fp(p["entry"])}</td>'
                 f'<td class="m0 dn">{fp(p["stop"])}</td><td class="up">{fp(p["target"])}</td>'
                 f'<td class="{"up" if x["cls"] == "buy" else "sub"}">{x["tag"]}</td></tr>')
    return "".join(h) + "</table>"


def _phase(now, mode="safe"):
    """跨日或過了盤前時間就要重新準備名單"""
    return f"{now.date()} {now.hour * 60 + now.minute >= _pre(mode)}"


def _wait_page(mode="safe"):
    now = datetime.now(dt.TST)
    if now.hour * 60 + now.minute >= _pre(mode):
        st.rerun()
    st.markdown(f'<div class="dt">{_steps(-1, mode)}<div class="bar"><b class="warn">{hm((_pre(mode) - 540) // 5)} 公布今天的預選名單</b>'
                f'<span>{now:%H:%M:%S}</span></div></div>', unsafe_allow_html=True)


def _steps(k, mode="safe"):
    st_ = (("08:45", "盤前預選"), ("09:00", "開盤找突破"), ("09:05", "最早買點")) if mode == "aggr" else \
          (("08:30", "盤前預選"), ("09:00", "開盤更新"), ("09:15", "首選與買點"))
    return '<div class="steps">' + "".join(
        f'<div class="{"now" if i == k else ""}"><b>{t}</b>{n}</div>' for i, (t, n) in enumerate(st_)) + "</div>"


def _prep(uni, hist, Q, B, now, opened, mode="safe"):
    """08:30 預選；09:00 後同一份名單補上開盤狀況，已經過門檻的排前面"""
    h = [f'<div class="dt">{_steps(1 if opened else 0, mode)}']
    try:
        us = _us(str(now.date()))
    except Exception:
        us = []
    usx = "".join(f'<span>{n} <span class="{_col(v)}">{v:+.2f}%</span></span>' for n, v, _ in us)
    usx = f'<span class="sub">美股 {us[0][2]} 收盤</span>{usx}' if us else '<span class="sub">美股資料抓不到</span>'
    rows, iq = dt.premarket(uni["stocks"], hist, mode), Q.get("TWII")
    up_need = 1 + (dt.AGGR["min_up"] if mode == "aggr" else 0.01)
    first_buy = hm(_win(mode)[0] + 1)
    if not opened:
        h.append(f'<div class="bar"><b>今天先看這 10 檔</b><span>{now:%H:%M:%S}</span>{usx}</div>'
                 f'<div class="ln">先挑 2 到 3 檔放進券商自選。<b>還不要掛單</b>：開盤後漲過「門檻價」才合格，最快 {first_buy} 才會出現買點。</div>'
                 '<table><tr><th>股票</th><th>昨收</th><th>門檻價</th><th class="m0">平均一天振幅</th><th class="m0">月線</th><th>約可買</th><th class="m0">約需資金</th></tr>')
        for r in rows[:10]:
            h.append(f'<tr><td>{escape(r["name"])} <span class="sub">{r["code"]}</span>{" <span class=warn>今日除權息，門檻價開盤後更新</span>" if r.get("ex") else ""}</td><td>{fp(r["close"])}</td><td><b>{fp(r["go"])}</b></td>'
                     f'<td class="m0">{r["range"] * 100:.1f}%</td><td class="m0">{"站上" if r["above"] else "低於"}</td><td>{r["lots"]} 張</td>'
                     f'<td class="m0">NT${r["go"] * r["lots"] * 1000:,.0f}</td></tr>')
        h.append(f'</table><div class="ln sub">依近 5 日振幅排序：振幅大的比較容易出現買點，但不代表會漲，買點也可能出現在這 10 檔以外。張數以停損 1.5% 估算。資料到 {uni["date"][5:].replace("-", "/")} 收盤。</div></div>')
        return "".join(h)
    live = []
    for r in rows:
        q, b = Q.get(r["code"]), B.get(r["code"])
        if q and b and len(b["s"]):
            go = dt.to_tick(q["prev"] * up_need, up=True)
            live.append({**r, "q": q, "open": b["o"][0], "go": go, "ok": q["price"] > q["prev"] * up_need,
                         "lock": q["price"] >= (q["limit_up"] or q["prev"] * 1.1) * dt.LOCK_BUFFER})
    live.sort(key=lambda r: (r["lock"], not r["ok"], -r["range"]))
    if not iq or not live:
        return "".join(h) + '<div class="bar"><b class="warn">等開盤第一筆成交</b></div></div>'
    n = sum(r["ok"] and not r["lock"] for r in live)
    up = iq["price"] > iq["prev"]
    age = max(0, min([time.time() - r["q"]["at"] for r in live if r["q"]["at"]] or [99]))
    h.append(f'<div class="bar"><b class="{"up" if n and up else "warn"}">{f"{n} 檔已漲過門檻" if n else "還沒有股票漲過門檻"}</b>'
             f'<span>加權 {iq["price"]:,.0f} <span class="{_col(_pct(iq))}">{_pct(iq):+.2f}%</span></span><span>{now:%H:%M:%S}</span>'
             f'<span class="{"warn" if age > 30 else "sub"}">最新成交 {age:.0f} 秒前，{iq["src"]}</span></div>'
             f'<div class="ln">{"" if up or mode == "aggr" else "大盤目前下跌，下跌時不進場。"}<b>先不要買</b>：{hm(_win(mode)[0])} 列出首選，最快 {first_buy} 才會出現買點。</div>'
             '<table><tr><th>股票</th><th class="m0">開盤</th><th>現價</th><th>漲跌</th><th>門檻價</th><th>狀況</th></tr>')
    for r in live[:10]:
        s = '<span class="sub">太接近漲停</span>' if r["lock"] else '<span class="up">已過門檻</span>' if r["ok"] else '<span class="sub">還沒過</span>'
        pc = _pct(r["q"])
        h.append(f'<tr><td>{escape(r["name"])} <span class="sub">{r["code"]}</span></td><td class="m0">{fp(r["open"])}</td><td>{fp(r["q"]["price"])}</td>'
                 f'<td class="{_col(pc)}">{pc:+.2f}%</td><td>{fp(r["go"])}</td><td>{s}</td></tr>')
    return "".join(h) + "</table></div>"


def _live(uni, hist, lenses, phase, mode="safe"):
    S, codes = _state(), [s["code"] for s in uni["stocks"]]
    now = datetime.now(dt.TST)
    if _phase(now, mode) != phase:
        st.rerun()   # 頁面開著過夜也會換成新的一天
    if S["day"] != str(now.date()):
        S.update(q={}, bars={}, q_next=0.0, b_next=0.0, b_at=0.0, fail=0, b_fail=0, day=str(now.date()))
    mins = now.hour * 60 + now.minute
    if mins < 540:
        st.markdown(_prep(uni, hist, {}, {}, now, False, mode), unsafe_allow_html=True)
        return
    in_hours = now.weekday() < 5 and 540 <= mins < 815
    if in_hours or not S["q"]:
        _refresh(S, codes)
    # 用「K 棒抓取時間」而不是現在時間判斷哪幾根走完，舊資料才不會被當成已收盤
    asof = datetime.fromtimestamp(max(S["b_at"] - GRACE, 0), dt.TST)
    Q, B, cur = S["q"], S["bars"], dt.slot_now(asof) if mins < 815 else 99
    iq, ib = Q.get("TWII"), B.get("TWII")
    first, last = _win(mode)
    if (mins < 540 + first * 5 and iq) or (mins < 542 and not iq):   # 開盤頭兩分鐘還沒有成交是正常的
        st.markdown(_prep(uni, hist, Q, B, now, True, mode), unsafe_allow_html=True)
        return
    if not iq:
        st.error("即時報價連不上（Yahoo 與證交所都失敗），正在重試。這段時間不要依畫面操作。")
        return
    if not ib and S["b_fail"]:
        st.error("今天的 K 棒抓不到，買賣點無法計算，正在重試。")
        return
    if not ib:
        st.info("今天還沒有盤中資料，正在等 K 棒。")
        return
    mkt = dt.market_up_map(ib, iq["prev"])
    done = [int(s) for s in ib["s"] if s < cur]
    up = bool(done) and mkt[done[-1]]

    pre = {r["code"] for r in dt.premarket(uni["stocks"], hist, mode)[:10]}
    rows = []
    for s in uni["stocks"]:
        c = s["code"]
        q, b = Q.get(c), B.get(c)
        if not q or not b:
            continue
        ev = dt.evaluate(b, hist.get(c), q["prev"], q["limit_up"] or q["prev"] * 1.1, mkt, cur, mode)
        if ev:
            rows.append({"code": c, "name": s["name"], "q": q, "ev": ev, "lens": lenses.get(c + ".TW"), "pre": c in pre})

    act = [r for r in rows if r["ev"]["trade"] and r["ev"]["trade"]["result"] == "open"]
    act = [r for r in act if r["ev"]["trade"]["lots"]]
    act.sort(key=lambda r: (not r["ev"]["trade"]["fresh"], -r["ev"]["trade"]["slot"]))
    closed = [r for r in rows if r["ev"]["trade"] and r["ev"]["trade"]["result"] != "open"]
    can_enter = first < cur <= last + 1
    can_look = first <= cur <= last + 1   # 09:15 就列候選；第一根 K 棒 09:20 走完才會有買點
    wait = [r for r in rows if not r["ev"]["trade"] and r["ev"].get("wait")]
    if mode == "aggr":   # 每秒用現價重看：跌回 3% 以下或貼近漲停就拿掉，不等 5 分 K 收完
        wait = [r for r in wait if r["q"]["price"] > r["q"]["prev"] * (1 + dt.AGGR["min_up"])
                and r["q"]["price"] < (r["q"]["limit_up"] or r["q"]["prev"] * 1.1) * dt.LOCK_BUFFER]
    wait.sort(key=lambda r: (not r["ev"]["checks"]["strong"], -sum(r["ev"]["checks"].values()), abs(r["q"]["price"] / (r["ev"]["vwap"] or r["q"]["price"]) - 1)))

    ages = [time.time() - r["q"]["at"] for r in rows if r["q"]["at"]]
    age = min(ages) if ages else None
    bar_old = time.time() - S["b_at"] > 60
    light = ('<b class="up">大盤轉強，可以找買點</b>' if up else
             f'<b class="warn">高風險模式不看大盤（加權{"上漲" if iq["price"] > iq["prev"] else "下跌"}中），只看個股突破</b>' if mode == "aggr" else f'<b class="warn">{"大盤在漲但低於今日均線，先等" if iq["price"] > iq["prev"] else "大盤下跌，先不進場"}</b>')
    if not can_enter:
        light = f'<b class="warn">{f"候選已列出，最快 {hm(first + 1)} 出現買點" if cur <= first else f"已過 {hm(last + 1)}，今天不再進場"}</b>'
    fresh = f"最新成交 {age:.0f} 秒前" if in_hours and age is not None else "收盤資料"
    src = rows[0]["q"]["src"] if rows else ""
    h = [f'<div class="dt">{_steps(2, mode) if mins < 815 else ""}<div class="bar">{light}<span>加權 {iq["price"]:,.0f} '
         f'<span class="{_col(_pct(iq))}">{_pct(iq):+.2f}%</span></span>'
         f'<span>{now:%H:%M:%S}</span><span class="{"warn" if in_hours and (age or 99) > 15 else "sub"}">{fresh}，{src}</span></div>']
    if in_hours and bar_old:
        h.append('<div class="bar warn">K 棒資料超過一分鐘沒更新，買賣點可能過期。</div>')

    show = (act + ([r for r in wait if r["ev"]["wait"]["lots"]] if can_look else []))[:5 if len(act) > 3 else 3]
    if show:
        h.append(_card(show[0], show[0]["q"], mode))
        if len(show) > 1:
            h.append(_rows(show[1:], mode))
    elif cur > last + 1 and not closed:
        h.append('<div class="bar">今天沒有股票符合全部條件，所以沒有推薦。下個交易日 08:30 公布新的預選。</div>')
    if closed:
        pn = [dt.net_pct(r["ev"]["trade"]["entry"], r["ev"]["trade"]["exit"]) * 100 for r in closed]
        h.append(f'<h3>今天已結束的建議：{len(pn)} 筆，{sum(x > 0 for x in pn)} 筆賺，平均 '
                 f'<span class="{_col(sum(pn))}">{sum(pn) / len(pn):+.2f}%</span></h3>'
                 '<table><tr><th>股票</th><th>進場</th><th>買</th><th>出場</th><th>賣</th><th class="m0">原因</th><th>淨損益</th></tr>')
        for r, x in zip(closed, pn):
            t = r["ev"]["trade"]
            h.append(f'<tr><td>{escape(r["name"])}</td><td>{hm(t["slot"])}</td><td>{fp(t["entry"])}</td><td>{hm(t["exit_slot"])}</td>'
                     f'<td>{fp(t["exit"])}</td><td class="m0">{RESULT[t["result"]]}</td><td class="{_col(x)}">{x:+.2f}%</td></tr>')
        h.append("</table>")

    st.markdown("".join(h) + "</div>", unsafe_allow_html=True)
    h = ['<div class="dt">']
    rest = [r for r in wait if r not in show][:12]
    if rest:
        h.append('<table><tr><th>股票</th><th>現價</th><th>漲跌</th><th>均價</th><th class="m0">量比</th>'
                 '<th class="m0">條件</th></tr>')
        for r in rest:
            q, e = r["q"], r["ev"]
            old = in_hours and q["at"] and time.time() - q["at"] > 60
            rv = "—" if e["rvol"] is None else f'{e["rvol"]:.1f}'
            h.append(f'<tr class="{"old" if old else ""}"><td>{escape(r["name"])} <span class="sub">{r["code"]}</span></td>'
                     f'<td>{fp(q["price"])}</td><td class="{_col(_pct(q))}">{_pct(q):+.2f}%</td><td>{fp(e["vwap"])}</td>'
                     f'<td class="m0">{rv}</td><td class="m0">{sum(e["checks"].values())}／{len(e["checks"])}</td></tr>')
        h.append('</table>')
        with st.expander(f"觀察名單（{len(rest)} 檔，條件還沒到齊）"):
            st.markdown("".join(h) + "</div>", unsafe_allow_html=True)


SIM_URL = "https://raw.githubusercontent.com/dccwustr/taiwan-swing-trader/daytrade-sim/sim/"


@st.cache_data(ttl=30, show_spinner=False)
def sim_url():
    """分支網址會被 GitHub 快取 5 分鐘；先問分支最新的 commit，再讀那一版，新名單才會馬上出現。問不到就用原本的網址"""
    try:
        r = requests.get("https://github.com/dccwustr/taiwan-swing-trader.git/info/refs?service=git-upload-pack", timeout=5)
        r.raise_for_status()
        sha = re.search(r"([0-9a-f]{40}) refs/heads/daytrade-sim\n", r.text).group(1)
        return SIM_URL.replace("/daytrade-sim/", f"/{sha}/")
    except Exception:
        return SIM_URL


@st.cache_data(ttl=600, show_spinner=False)
def _sim(name):
    import io
    import pandas as pd
    local = os.environ.get("DAYTRADE_SIM_DIR")   # 本機預覽用
    if local:
        return pd.read_csv(os.path.join(local, name), dtype={"code": str})
    r = requests.get(sim_url() + name, timeout=10)
    r.raise_for_status()
    return pd.read_csv(io.StringIO(r.text), dtype={"code": str})


def _sim_panel(mode, fixed=False):
    """每天收盤後的模擬紀錄（Mac 上的 daytrade_sim.py 產生）。只在打開按鈕時才載入"""
    try:
        days, trades = _sim("days.csv"), _sim("trades.csv")
    except Exception as e:
        st.warning(f"模擬紀錄抓不到：{e}")
        return
    kinds = {"穩健": "safe", "開高走弱先賣（只模擬）": "fade"}   # 🔥 突破才買、開盤價買：2026-12-19 Derek 決定停用
    if not fixed:
        mode = kinds[st.radio("紀錄", list(kinds), horizontal=True, label_visibility="collapsed", key="sim_kind")]
    d = days[days["mode"] == mode].sort_values("date", ascending=False)
    t = trades[trades["mode"] == mode]
    if d.empty:
        st.info("還沒有紀錄。")
        return
    got = t[t["note"].isna()]
    win = (got["pnl"] > 0).mean() * 100 if len(got) else 0
    tot = int(d["pnl"].sum())
    st.markdown('<div class="dt"><div class="kpi">' + "".join(
        f'<div><span>{k}</span><b class="{c}">{v}</b></div>' for k, v, c in (
            ("紀錄天數", f"{len(d)} 天", ""), ("成交筆數", f"{len(got)} 筆", ""), ("勝率", f"{win:.0f}%", ""),
            ("累計損益 NT$", f"{tot:+,}", _col(tot)))) + "</div></div>", unsafe_allow_html=True)
    if mode == "open":
        st.caption("開盤價買：開盤比昨收高 3% 以上、離漲停 1.5% 以上，就用 09:00 開盤價買（假設全部買到，實際開盤搶單可能買不到或買得更貴）；"
                   "停損開盤價下 1.5%、賣點 3 倍風險（漲停封頂）、13:20 出清。每檔最多用資本 30%，成交金額大的先分配。"
                   "這個方式不會出現在選股頁，只記在這裡。")
    if mode == "fade":
        st.caption("開高走弱先賣：開盤比昨收高 3% 以上、第一根 5 分 K 收黑，09:05 先賣出；漲過第一根高點就停損買回，否則 13:20 買回。"
                   "每檔最多用資本 30%，每筆最多虧 2%。漲停鎖死會買不回來，要付借券費。"
                   "3.5 年測試平均每筆 +0.29%，但還不能排除是運氣，所以只記在這裡，不會出現在選股頁。")
    only = mode in ("open", "fade")
    st.caption(f"{'' if only else MODES[mode] + '模式。'}每天收盤後{'' if only else '照頁面規則'}自動模擬，資本 NT\\$50 萬，同時持有不超過 NT\\$50 萬；"
               "已記錄的日子不會改寫。「當日」＝收盤後用頁面同一份資料算的，應與頁面一致；"
               "「回補」＝事後用歷史 5 分 K 補算，價格可能差一檔。")
    nt = lambda v: f"{int(v):+,}"
    src = trades.groupby(["date", "mode"])["source"].first() if "source" in trades else None
    show = d.assign(來源=[src.get((x, mode), "回補") if src is not None else "" for x in d["date"]],
                    當日損益=d["pnl"].map(nt), 累計=d["cum_pnl"].map(nt))
    show["來源"] = show["來源"].fillna("回補")
    st.dataframe(show.rename(columns={"date": "日期", "signals": "訊號", "trades": "成交", "wins": "賺",
                                      "當日損益": "當日損益 NT$", "累計": "累計 NT$"})[
                     ["日期", "訊號", "成交", "賺", "當日損益 NT$", "累計 NT$", "來源"]],
                 hide_index=True, use_container_width=True)
    day = st.selectbox("看某一天的交易", d["date"].tolist(), key="sim_day")
    x = t[t["date"] == day]
    if x.empty:
        st.caption("這天沒有訊號。")
        return
    if mode == "fade":
        st.dataframe(x.assign(股票=x["name"] + " " + x["code"], 備註=x["note"].fillna(""), pnl=x["pnl"].map(nt),
                              cost=x["cost"].map(lambda v: f"{int(v):,}")).rename(columns={
            "sell_time": "先賣出", "sell": "賣價", "stop": "停損", "buy_time": "買回", "buy": "買回價", "result": "原因",
            "lots": "張", "cost": "金額 NT$", "pnl": "損益 NT$", "pnl_pct": "淨 %"})[
            ["股票", "先賣出", "賣價", "停損", "買回", "買回價", "原因", "張", "金額 NT$", "損益 NT$", "淨 %", "備註"]],
            hide_index=True, use_container_width=True)
        return
    st.dataframe(x.assign(股票=x["name"] + " " + x["code"], 備註=x["note"].fillna(""),
                          pnl=x["pnl"].map(nt), cost=x["cost"].map(lambda v: f"{int(v):,}")).rename(columns={
        "buy_time": "買進", "buy": "買價", "stop": "停損", "target": "賣點", "sell_time": "出場", "sell": "賣價",
        "result": "原因", "lots": "張", "cost": "金額 NT$", "pnl": "損益 NT$", "pnl_pct": "淨 %"})[
        ["股票", "買進", "買價", "停損", "賣點", "出場", "賣價", "原因", "張", "金額 NT$", "損益 NT$", "淨 %", "備註"]],
        hide_index=True, use_container_width=True)


def _verdict():
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "daytrade_backtest.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _check(day, off, lens_url):
    """後台：每個資料來源的狀態與內容"""
    uni = _universe(day, off)
    hist = _history(day, tuple(x["code"] for x in uni["stocks"]), HIST_VER)
    I = _info(day, tuple((x["code"], x["name"]) for x in uni["stocks"]), uni["date"])
    try:
        lens = _lenses(lens_url)
    except Exception:
        lens = {}
    co, nw = I["co"] or {}, I["news"] or {}
    st.caption(f"後台資料，不影響選股。{datetime.now(dt.TST):%m/%d %H:%M} 更新，名單依 {uni['date']} 收盤")
    bad = [n for k, n in (("night", "夜盤"), ("us", "美股"), ("asia", "日韓"), ("co", "營收與 EPS"), ("news", "新聞")) if not I[k]]
    if bad:
        st.warning("抓不到：" + "、".join(bad))
    mk = ([("台指期夜盤", I["night"], "")] if I["night"] is not None else []) + (I["us"] or []) + (I["asia"] or [])
    st.dataframe([{"市場": n, "漲跌 %": round(v, 2), "資料時間": t} for n, v, t in mk], hide_index=True)
    num = lambda v: None if v is None else round(v, 2)
    st.dataframe([{"股票": f'{x["name"]} {x["code"]}', "營收年增 %": num(co.get(x["code"], {}).get("rev")), "累計 EPS": num(co.get(x["code"], {}).get("eps")),
                   "日均振幅 %": num(h["range"] * 100) if h else None, "站上月線": bool(h and x["close"] > h["ma20"]),
                   "巴菲特體質": ((lens.get(x["code"] + ".TW") or {}).get("buffett") or {}).get("score"),
                   "消息": "；".join(t[1] for t in (co.get(x["code"], {}).get("ann", []) + nw.get(x["code"], []))[:3])}
                  for x in uni["stocks"] for h in [hist.get(x["code"])]], hide_index=True, height=600)
    st.dataframe([{"時間": t, "國際新聞": n, "連結": u} for t, n, u in nw.get("world", [])], hide_index=True,
                 column_config={"連結": st.column_config.LinkColumn()})


def render(off, lens_url):
    st.markdown(CSS, unsafe_allow_html=True)
    st.markdown('<div class="dt"><h1 class="ttl">當沖選股</h1></div>', unsafe_allow_html=True)
    sim_on = st.toggle("模擬紀錄", key="sim_on", help="每天收盤後自動模擬的交易紀錄，打開才載入")
    mode = "safe"
    if "mode" in st.query_params:   # 舊書籤 ?mode=aggr
        del st.query_params["mode"]
    bt = _verdict()
    if bt and (mode == "safe" or "aggr" in bt["rules"]):
        v = bt["rules"]["vwap" if mode == "safe" else "aggr"]
        tail = " · 目前會賠錢，先別用真錢" if v["net"] <= 0 else ""
        st.markdown(f'<div class="dt"><div class="note">回測 {v["n"]} 筆，勝率 {v["win"]:.0f}%，扣成本平均每筆 {v["net"]:+.2f}%{tail}</div></div>',
                    unsafe_allow_html=True)
    if sim_on:
        with st.container(border=True):
            _sim_panel(mode)
    now = datetime.now(dt.TST)
    day, phase = str(now.date()), _phase(now, mode)
    if not _open_today(day):
        st.info("今天休市。下個交易日 08:30 公布預選名單。")
        return
    if st.query_params.get("check"):   # 網址加 ?check=1：從雲端主機測試每個資料來源
        _check(day, off, lens_url)
        return
    if now.hour * 60 + now.minute < _pre(mode):
        st.fragment(run_every=1)(_wait_page)(mode)
        return
    try:
        with st.spinner("準備今天的名單，第一次約 20 秒…"):
            uni = _universe(day, off)
            hist = _history(day, tuple(s["code"] for s in uni["stocks"]), HIST_VER)
    except Exception as e:
        st.error(f"名單準備失敗：{e}。請稍後重新整理。")
        return
    try:
        lenses = _lenses(lens_url)
    except Exception:
        lenses = {}

    st.fragment(run_every=1)(_live)(uni, hist, lenses, phase, mode)

    with st.expander("規則與大師想法"):
        st.markdown(f"""
**名單**：{uni['date']} 上市成交金額前 {dt.TOP_N} 名，排除處置股、注意股、不能當沖的，以及一張超過 NT\\$50 萬的（零股不能當沖）。

**買**：大盤高於昨收和當日平均；個股漲超過 1%、先拉開再回到均價附近，5 分 K 收紅站回，量不低於平常。從 09:15 的 K 棒開始看，最快 09:20 出現買點，11:05 後不進場，每檔一天一次。

**賣**：先碰到哪個就出：停損（近三根低點下一檔，0.8% 到 2.5%）、賣點（風險的 2 倍）、或 13:20 全部出清。

**張數**：一筆最多虧 NT\\$7,500，含手續費與當沖稅。資本以 NT\\$50 萬計。

| 大師 | 用在哪裡 |
|---|---|
| 李佛摩、歐尼爾 | 大盤轉強才進場，而且要有量 |
| 都鐸・瓊斯 | 先定停損，賣點至少是風險的 2 倍 |
| 米奈爾維尼 | 標示是否站上月線，不影響訊號 |
| 巴菲特 | 標示公司體質，不影響訊號。他本人不做當沖 |

**均價和量比**從 09:05 起算，和回測一致，所以會和券商 App 略有差異。
""")
