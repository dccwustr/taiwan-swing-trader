# -*- coding: utf-8 -*-
"""沖賣（先賣後買）頁：開高走弱先賣規則的即時版。規則與 daytrade_sim.py 的 fade 模式相同（每天 13:45 記進模擬紀錄）。
只給建議，不下單。

規則：上市成交金額前 40 名（排除處置、注意、暫停先賣後買）；開盤比昨收高 ≥3%、第一根 5 分 K（09:00–09:05）收黑、
離漲停 1.5% 以上、一檔跳動 ≤ 股價 0.2%。09:05 第二根開盤價下一檔先賣出；停損＝第一根高點上一檔（賣價的 1%–4%），
漲到就買回；沒停損就 13:20 買回。每筆最多虧 NT$10,000、每檔最多 NT$150,000（資本 30%）。
"""
import time
from datetime import datetime
from html import escape

import streamlit as st

BACK_CSS = """<style>.dt .back{border-left:3px solid #f2c94c;background:#151f30;padding:10px 14px;margin:0 0 12px;font-size:14.5px;color:#cfd8e3;line-height:1.6}
.dt .back b{color:#e6ebf2}.dt .back b.up{color:#ff6b66}.dt .back.now{border-color:#ff6b66;font-size:18px}.dt .back.now b{color:#ff6b66}</style>"""

import backtest_daytrade as bt
import daytrade_live as dt
import daytrade_sim as sim
import daytrade_view as dv
from daytrade_view import _col, fp

SELL_SLOT = sim.FADE_SLOT            # 09:05 那根
LAST_SELL = SELL_SLOT + 1            # 09:10 前沒賣到就放棄
RISK_NT = dt.CAPITAL * dt.AGGR["risk_pct"]
CAP_NT = dt.CAPITAL * sim.OPEN_CAP


def _plan(b, prev, lu):
    """第一根走完後：合格就回傳賣價／停損／張數，不合格回傳原因"""
    o, c0, h0 = float(b["o"][0]), float(b["c"][0]), float(b["h"][0])
    if o < prev * (1 + sim.FADE_GAP):
        return None
    if c0 >= o:
        return {"skip": "第一根收紅，還在漲，不賣"}
    s0 = float(b["o"][1]) if len(b["s"]) > 1 and int(b["s"][1]) == SELL_SLOT else c0
    if s0 >= lu * dt.LOCK_BUFFER:
        return {"skip": "太接近漲停，可能買不回來"}
    if dt.tick(s0) / s0 > sim.FADE_TICK:
        return {"skip": "一檔跳動太大，成本會吃掉獲利"}
    stop = dt.to_tick(min(max(h0 + dt.tick(h0), s0 * 1.01), s0 * 1.04), up=True)
    sell = round(s0 - dt.tick(s0), 2)
    risk = -sim.short_pct(sell, stop + dt.tick(stop)) * sell
    lots = int(min(RISK_NT / risk, CAP_NT / sell) // 1000)
    why = "" if lots else ("一張超過 NT$150,000（資本 30%），不做" if sell * 1000 > CAP_NT else "停損太遠，一張的風險就超過 NT$10,000，不做")
    return {"sell": sell, "stop": stop, "lots": lots, "why": why, "gap": o / prev - 1}


def _state_of(p, b, q, lu, cur, mins):
    """現在該做什麼 → (標題, 樣式, 說明, 損益%)"""
    done = [k for k in range(1, len(b["s"])) if int(b["s"][k]) < cur]
    hit = next((k for k in done if b["h"][k] >= p["stop"] and b["l"][k] < lu * 0.999), None)
    px = q["price"]
    if hit is not None or (px >= p["stop"] and mins < 810):
        x = min(max(p["stop"], float(b["o"][hit])) + dt.tick(p["stop"]), lu) if hit is not None and hit > 1 else min(p["stop"] + dt.tick(p["stop"]), lu)
        if mins < 810 and hit is None:
            return f"漲到 {fp(p['stop'])}，馬上買回停損", "buy", "停損就是這筆最多虧的地方，不要再等它回來", sim.short_pct(p["sell"], px) * 100
        return "已停損買回", "hold", f"約 {fp(x)} 買回", sim.short_pct(p["sell"], x) * 100
    if mins >= 815:
        k = next((k for k in range(len(b["s"])) if int(b["s"][k]) >= dt.EXIT_SLOT), None)
        x = min(float(b["o"][k]) + dt.tick(float(b["o"][k])), lu) if k is not None else px   # 和模擬紀錄同一個買回價
        locked = px >= lu * 0.999
        return ("漲停買不回，要付借券費", "hold", "券商會借券交割、隔天強制買回", None) if locked else \
               ("13:20 已買回", "hold", f"約 {fp(x)} 買回", sim.short_pct(p["sell"], x) * 100)
    if mins >= 800:
        return f"13:20 了，現在買回 {p['lots']} 張" if p["lots"] else "13:20 了，今天結束", "buy" if p["lots"] else "hold", \
               "不管賺賠都要今天買回，不要留到收盤", sim.short_pct(p["sell"], px) * 100
    if cur <= SELL_SLOT:
        if not p["lots"]:
            return p["why"], "hold", "", None
        if px < p["sell"] - 3 * dt.tick(p["sell"]):
            return f"已跌到 {fp(px)}，離賣價太遠，不追賣", "hold", f"{dt_hm(LAST_SELL)} 前沒賣到就放棄", None
        return f"現在可沖賣：限價 {fp(p['sell'])} 賣出 {p['lots']} 張", "buy", f"{dt_hm(LAST_SELL)} 前沒賣到就放棄。下單時交易類別選「現沖賣」", None
    if mins >= 795 and p["lots"]:   # 13:15 起提醒
        return f"再 {800 - mins} 分鐘（13:20）要買回 {p['lots']} 張", "on", "先準備好買單，13:20 一到就買回", sim.short_pct(p["sell"], px) * 100
    return "持有中（已先賣），等跌或 13:20 買回", "on", f"漲到 {fp(p['stop'])} 就買回停損", sim.short_pct(p["sell"], px) * 100


def dt_hm(slot):
    m = 540 + slot * 5
    return f"{m // 60:02d}:{m % 60:02d}"


def _card(r):
    p, x = r["p"], r["x"]
    head, cls, line, g = x
    if not p["lots"]:   # 不做的也列出來，讓人知道規則有出訊號
        head, cls, line = "這檔不做：" + p["why"].replace("，不做", ""), "hold", f"照規則：{head}" + (f"，扣成本 {g:+.2f}%" if g is not None else "")
        g = None
    q = r["q"]
    pc = (q["price"] / q["prev"] - 1) * 100
    money = (f'{p["lots"]} 張 · 先賣約 NT${p["sell"] * p["lots"] * 1000:,.0f} · 停損最多虧 NT${-sim.short_pct(p["sell"], p["stop"] + dt.tick(p["stop"])) * p["sell"] * p["lots"] * 1000:,.0f}'
             if p["lots"] else p["why"])
    over = head.startswith(("已停損", "13:20 已", "漲停買不回"))
    if not p["lots"] or over or head.startswith("已跌到"):   # 沒賣到就沒有要買回的
        back = ""
    elif head.startswith("現在可沖賣"):
        back = f'<div class="back">賣出之後：<b>13:20</b> 買回，除非先漲到 <b class="up">{fp(p["stop"])}</b> 就提早停損買回</div>'
    elif head.startswith(("漲到", "13:20 了")):
        back = f'<div class="back now">買回：<b>現在</b></div>'
    else:
        back = (f'<div class="back">什麼時候買回：<b>13:20</b>，除非先漲到 <b class="up">{fp(p["stop"])}</b> 就提早停損買回。'
                f'中間跌再多都不用先買回（測試裡賺的大多是一路跌到下午的日子）</div>')
    gl = f' · 扣成本後目前 <b class="{_col(g)}">{g:+.2f}%</b>' if g is not None and p["lots"] else ""
    return (f'<div class="card{" on" if cls == "buy" else ""}"><div class="top"><span class="nm">{escape(r["name"])} <span class="sub">{r["code"]}</span></span>'
            f'<span class="px {_col(pc)}">{fp(q["price"])} <small>{pc:+.2f}%</small></span></div>'
            f'<div class="act {"buy" if cls == "buy" else "hold"}">{escape(head)}</div>'
            f'<div class="three"><div><span>先賣</span><b>{fp(p["sell"])}</b></div><div><span>停損買回</span><b class="up">{fp(p["stop"])}</b></div>'
            f'<div><span>最晚買回</span><b>13:20</b></div></div>{back}'
            f'<div class="ln">{line}{gl}</div><div class="ln sub">開盤高 {p["gap"] * 100:.1f}%，第一根收黑 · {money}</div></div>')


def _live(uni, phase):
    S, codes = dv._state(), [s["code"] for s in uni["stocks"]]
    now = datetime.now(dt.TST)
    if dv._phase(now) != phase:
        st.rerun()
    if S["day"] != str(now.date()):
        S.update(q={}, bars={}, q_next=0.0, b_next=0.0, b_at=0.0, fail=0, b_fail=0, day=str(now.date()))
    mins = now.hour * 60 + now.minute
    in_hours = now.weekday() < 5 and 540 <= mins < 815
    if in_hours or not S["q"]:
        dv._refresh(S, codes)
    Q, B = S["q"], S["bars"]
    asof = datetime.fromtimestamp(max(S["b_at"] - dv.GRACE, 0), dt.TST)
    cur = dt.slot_now(asof) if mins < 815 else 99
    h = [BACK_CSS + '<div class="dt">']
    if mins < 540:
        h.append(f'<div class="bar"><b class="warn">09:05 第一根 K 棒走完才知道今天能不能沖賣</b><span>{now:%H:%M:%S}</span></div>'
                 '<div class="ln">開盤前不要掛賣單。條件：開盤比昨收高 3% 以上，而且 09:00–09:05 那根收黑（開高走弱）。</div></div>')
        st.markdown("".join(h), unsafe_allow_html=True)
        return
    if not Q.get("TWII"):
        st.error("即時報價連不上，正在重試。這段時間不要依畫面操作。")
        return
    rows, gaps = [], []
    for s in uni["stocks"]:
        c = s["code"]
        q, b = Q.get(c), B.get(c)
        if not q or not b or not len(b["s"]) or int(b["s"][0]) != 0:
            continue
        lu = q["limit_up"] or bt.limit_up(q["prev"])
        if cur < 1:   # 第一根還沒走完：只列出開高的
            if b["o"][0] >= q["prev"] * (1 + sim.FADE_GAP):
                gaps.append({"code": c, "name": s["name"], "q": q, "open": float(b["o"][0])})
            continue
        p = _plan(b, q["prev"], lu)
        if not p:
            continue
        if "skip" in p:
            gaps.append({"code": c, "name": s["name"], "q": q, "open": float(b["o"][0]), "skip": p["skip"]})
            continue
        rows.append({"code": c, "name": s["name"], "q": q, "p": p, "x": _state_of(p, b, q, lu, cur, mins)})
    rows.sort(key=lambda r: (not r["p"]["lots"], -r["p"]["gap"]))
    iq = Q["TWII"]
    age = min([time.time() - r["q"]["at"] for r in rows + gaps if r["q"]["at"]] or [99])
    head = (f'{len(rows)} 檔符合沖賣條件' if rows else "第一根 K 棒還沒走完" if cur < 1 else "今天沒有股票符合沖賣條件")
    h.append(f'<div class="bar"><b class="{"up" if rows else "warn"}">{head}</b><span>加權 {iq["price"]:,.0f} '
             f'<span class="{_col(dv._pct(iq))}">{dv._pct(iq):+.2f}%</span></span><span>{now:%H:%M:%S}</span>'
             f'<span class="{"warn" if in_hours and age > 15 else "sub"}">{f"最新成交 {age:.0f} 秒前" if in_hours else "收盤資料"}</span></div>')
    for r in rows:
        h.append(_card(r))
    if gaps:
        h.append('<table class="alt"><tr><th>開高的股票</th><th>開盤</th><th class="m0">現價</th><th>漲跌</th><th class="l">狀況</th></tr>')
        for g in gaps[:10]:
            pc = dv._pct(g["q"])
            h.append(f'<tr><td>{escape(g["name"])} <span class="sub">{g["code"]}</span></td><td>{fp(g["open"])}</td><td class="m0">{fp(g["q"]["price"])}</td>'
                     f'<td class="{_col(pc)}">{pc:+.2f}%</td><td class="l sub" style="white-space:normal">{escape(g.get("skip", "等 09:05 第一根收完"))}</td></tr>')
        h.append("</table>")
    st.markdown("".join(h) + "</div>", unsafe_allow_html=True)


@st.cache_data(ttl=120, show_spinner=False)
def _pinned(day):
    """Mac 08:50 推上來的今天名單（和模擬紀錄同一份）；還沒推或抓不到就回傳 None，改成現抓"""
    import requests
    try:
        r = requests.get(dv.sim_url() + "universe.json", timeout=8)
        r.raise_for_status()
        u = r.json()
        return u if u.get("day") == day and u.get("stocks") else None
    except Exception:
        return None


def body():
    import tw_official as off
    now = datetime.now(dt.TST)
    day = str(now.date())
    st.markdown('<div class="dt"><div class="sub" style="margin-bottom:10px">當天先賣、當天買回（現股當沖先賣後買）。'
                '過去測試 799 筆：扣成本前每筆 +0.59%，扣成本後只剩 +0.07%，沒有證明能賺錢，只用虧得起的錢。</div>'
                '<div class="ln warn" style="margin-bottom:16px">要先在國泰證券 App「線上簽署」開通當沖（含先賣後買）。'
                '漲停鎖死會買不回來，券商借券，借券費最高約股價 7%。</div></div>', unsafe_allow_html=True)
    if not dv._open_today(day):
        st.info("今天休市。")
        return
    if now.hour * 60 + now.minute < dv.PRE:
        st.markdown('<div class="dt"><div class="bar"><b class="warn">08:30 準備今天的名單，09:05 才會有沖賣訊號</b></div></div>', unsafe_allow_html=True)
        return
    try:
        with st.spinner("準備今天的名單…"):
            uni = _pinned(day) or dv._universe(day, off)
    except Exception as e:
        st.error(f"名單準備失敗：{e}。請稍後重新整理。")
        return
    st.fragment(run_every=1)(_live)(uni, dv._phase(now))
