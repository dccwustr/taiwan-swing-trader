#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""當沖掃描台（電腦版，只在本機，只給建議、不下單）
執行：~/.stock_picks/venv/bin/python desk.py            → http://127.0.0.1:8530（盤中即時）
      ~/.stock_picks/venv/bin/python desk.py --replay [YYYY-MM-DD] [--at 09:05] [--speed 1]   → 回放存檔的那一天

全市場上市＋上櫃普通股：每 80 檔一批，同一次請求拿現價、成交量和 1 分 K，約 50 秒一輪；緊盯的 46 檔約 3 秒看一次。
所有 Yahoo 請求共用一個閘門（每秒約 0.9 次），被限制就自動休息。
買賣點＝凍結的 daytrade_live「追強勢突破」規則（AGGR），門檻沒有改；內外盤與爆量只用來提醒，不是買進理由。
"""
import argparse, gzip, json, os, re, subprocess, sys, threading, time, traceback
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

import numpy as np
import requests

import daytrade_live as dt
import disposal
import ring

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
PORT = 8530
num = dt._num
SAFE_VAL = 500         # 穩健：今天成交 5 億以上
MIN_VAL = 100          # 今天成交金額至少 1 億（百萬元）才列入候選
RULE = {"aggr": "當沖：過去 3.5 年測試平均每筆虧約 0.8%。最近 49 個交易日照做，用 200 萬算，平均一天虧約 23,000 元，最差一天虧 11 萬。",
        "ring": "圈圈：2026 全年模擬 46,066 筆，勝率 38%，每筆平均虧 0.68%。用 200 萬做，平均一天虧約 27,000 元，238 天只有 35 天賺錢。",
        "safe": "過去 3.5 年測試平均每筆虧約 0.8%。最近 49 個交易日照做，沒有一天賺到 3,000，5 天虧到約 3,000。"}
SHORT_RULE = "過去 799 筆測試扣成本後平均每筆約 +0.07%，等於沒賺。要先跟券商簽「當沖券差借券」。漲停會買不回來。"
PIN = "https://raw.githubusercontent.com/dccwustr/taiwan-swing-trader/{}/sim/universe.json"      # Mac 每天 08:50 推上來的 40 檔
PINNED = [0.0]
FADE = {}                                        # 沖賣可以看的股票；規則只在這個範圍測過，不能放大到全市場
CHK = [("strong", "漲逾3%"), ("high", "創新高"), ("above", "均價上"), ("volume", "量2倍"), ("turn", "收紅K")]

U, ORDER, IDX = {}, [], {}                       # 股票基本資料、掃描順序
Q, M, B, BAT, HIST, EV, KV = {}, {}, {}, {}, {}, {}, {}
TAPE = defaultdict(lambda: deque(maxlen=400))
HOT, LOG, LIVE_EXIT, SAID = [], deque(maxlen=80), {}, {}
SOC = {"rank": {}, "at": "", "news": {}, "err": ""}
WILD = {}
SCAN = dict(round=0, done=0, n=0, err=0, beam=[0, 0], kround=0, kdone=0, kbatch=[], kat=0, rate=0, last=0, hot_at=0, stage="準備名單")
META = dict(day="", elig_tw="", elig_otc="", notice="", replay=False, speed=1, bar=1)
LOCK = threading.RLock()
CLOCK = [None]                                   # 回放時的模擬時間
STATE = {}
ARGS = None
LAST = {"aggr": ([], [], []), "safe": ([], [], []), "ring": ([], [], [])}
MK = {}                                          # 大盤每根 5 分 K 是否偏強（穩健模式用）


def now():
    """雲端版：不是今天的盤（休市、半夜、08:30 前）就固定在那一天收盤後，不會誤以為在盤中"""
    if CLOCK[0]:
        return CLOCK[0]
    t = datetime.now(dt.TST)
    if META["day"] and str(t.date()) != META["day"]:
        d = date.fromisoformat(META["day"])
        return datetime(d.year, d.month, d.day, 14, 10, tzinfo=dt.TST)
    return t


OFF = {}


def session():
    """現在該看哪一個交易日：開盤日 08:30 起看今天，其他時間看上一個交易日"""
    t = datetime.now(dt.TST)
    d = t.date() if t.hour * 60 + t.minute >= 510 else t.date() - timedelta(days=1)
    for _ in range(20):
        if d.year not in OFF:
            OFF[d.year] = closed_days(d.year)
        if d.weekday() < 5 and str(d) not in OFF[d.year]:
            return str(d)
        d -= timedelta(days=1)
    raise RuntimeError("找不到交易日")


def mins(t=None):
    t = t or now()
    return t.hour * 60 + t.minute


def log(kind, text, sym=None):
    LOG.append(dict(t=now().strftime("%H:%M:%S"), k=kind, x=text, s=sym))


def hm(slot):
    m = 540 + int(slot) * 5
    return f"{m // 60:02d}:{m % 60:02d}"


def get(url, **k):
    r = requests.get(url, headers=dt.UA, timeout=k.pop("timeout", 20), **k)
    r.raise_for_status()
    return r


def iso(s):
    s = str(s)
    return f"{int(s[:-4]) + 1911}-{s[-4:-2]}-{s[-2:]}"


# ── 名單：全部上市櫃普通股＋能不能當沖＋處置風險 ─────────────────────────────────
def closed_days(y):
    try:
        rows = get("https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule", params={"response": "json", "date": f"{y}0101"}).json()["data"]
        return {r[0] for r in rows if "交易日" not in r[1]}
    except Exception:
        with open(os.path.join(HERE, f"holidays_{y}.json")) as f:
            return set(json.load(f))


def tpex_notices(a, b):
    """上櫃的注意股與處置股，整理成和 disposal.fetch 一樣的格式"""
    def rows(kind, y):
        j = get(f"https://www.tpex.org.tw/www/zh-tw/bulletin/{kind}", params=dict(startDate=f"{a:%Y/%m/%d}", endDate=f"{y:%Y/%m/%d}", response="json")).json()
        if str(j.get("stat")).lower() != "ok":
            raise RuntimeError(f"上櫃 {kind} 抓不到")
        return j["tables"][0]["data"]
    N, P = {}, {}
    for r in rows("attention", b):
        N.setdefault(str(r[1]).strip(), {}).setdefault(disposal.roc(r[5]), set()).update(re.findall(r"第([一二三四五六七八九十]+)款", r[4]))
    for r in rows("disposal", b):
        if not str(r[2]).strip() and "無處置" in "".join(map(str, r)):       # 沒有處置股的日子也會放一列空白
            continue
        s, e = re.split("[～~]", r[5])
        P.setdefault(str(r[2]).strip(), []).append((disposal.roc(r[1]), disposal.roc(s), disposal.roc(e)))
    if not N:
        raise RuntimeError("上櫃注意股名單是空的")
    return N, P


def build(today):
    T, O = "https://openapi.twse.com.tw/v1/exchangeReport/", "https://www.tpex.org.tw/openapi/v1/"
    with ThreadPoolExecutor(6) as ex:
        f = {k: ex.submit(lambda u=u: get(u).json()) for k, u in dict(tw=T + "STOCK_DAY_ALL", otc=O + "tpex_mainboard_quotes", e1=T + "TWTB4U", e2=O + "tpex_securities").items()}
        f["n1"] = ex.submit(disposal.fetch, today - timedelta(days=60), today + timedelta(days=30))
        f["n2"] = ex.submit(tpex_notices, today - timedelta(days=60), today)
        R = {k: v.result() for k, v in f.items()}          # 任何一份抓不到就失敗，不能當成沒事
    e1 = {x["Code"] for x in R["e1"]}
    e2 = {str(x["證券代號"]).strip() for x in R["e2"]}
    META.update(elig_tw=iso(R["e1"][0]["Date"]), elig_otc=iso(R["e2"][0]["資料日期"]))
    off = closed_days(today.year)
    out = {}
    for rows, sfx, el, (N, P), kc, kn in ((R["tw"], ".TW", e1, R["n1"], "Code", "Name"), (R["otc"], ".TWO", e2, R["n2"], "SecuritiesCompanyCode", "CompanyName")):
        last = max(d for v in N.values() for d in v if d < today)
        N = {c: {d: k for d, k in v.items() if d <= last} for c, v in N.items()}
        days = [d for d in (last - timedelta(days=i) for i in range(50, -1, -1)) if d.weekday() < 5 and str(d) not in off]
        META["notice"] = str(last)
        for x in rows:
            c = x[kc].strip()
            if not re.fullmatch(r"[1-9]\d{3}", c):
                continue
            s, blk, tag = disposal.state(c, N, P, days), "", ""
            if any(a <= today <= b for _, a, b in P.get(c, [])):
                blk = "處置中"
            elif s and s["kind"] == "in":
                blk = "處置中"
            elif s and s["need"] == 1:
                blk = "快處置"              # Derek 2026-12-26：快要處置就不建議買
            elif last in N.get(c, {}):
                tag = "注意股"
            out[c + sfx] = dict(c=c, n=x[kn].strip().replace("*", ""), sfx=sfx, el=c in el, blk=blk, tag=tag)
    return out


def why_not(s):
    u = U[s]
    return u["blk"] or ("" if u["el"] else "不能當沖")


# ── Yahoo 閘門（2026-12-29 每秒 6 次被擋過）：所有 Yahoo 台股請求共用，每秒最多約 0.9 次；被擋就整個休息 ──
class Blocked(Exception):
    pass


GATE = dict(next=0.0, until=0.0, rest=180, lock=threading.Lock())


def yget(path, timeout=10):
    with GATE["lock"]:
        if time.time() < GATE["until"]:
            raise Blocked()
        w = GATE["next"] - time.time()
        if w > 0:
            time.sleep(w)
        GATE["next"] = time.time() + 1.1
    r = requests.get(dt.YTW + path, headers=dt.UA, timeout=timeout)
    if r.status_code in (429, 999) or r.text[:14] == "Request denied":
        with GATE["lock"]:
            if time.time() >= GATE["until"]:
                GATE["until"] = time.time() + GATE["rest"]
                log("err", f"K 線來源暫時限制連線，休息 {GATE['rest'] // 60} 分鐘，這段時間不給新買點")
                GATE["rest"] = min(900, GATE["rest"] * 2)
        raise Blocked()
    r.raise_for_status()
    GATE["rest"] = 180
    return r.json()


MIS = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?json=1&delay=0&ex_ch="


def pull_mis(syms):
    """證交所即時報價，一次最多 100 檔（含大盤）。沒有內外盤"""
    r = requests.get(MIS + "|".join(["tse_t00.tw"] + [("tse_" if s.endswith(".TW") else "otc_") + U[s]["c"] + ".tw" for s in syms]), headers=dt.UA, timeout=8)
    r.raise_for_status()
    rows, t = r.json().get("msgArray"), time.time()
    if not rows:
        raise RuntimeError("證交所沒有回資料")
    for x in rows:
        g = lambda k: (float(x[k]) if x.get(k) not in (None, "", "-") else None)
        s = "^TWII" if x["c"] == "t00" else x["c"] + (".TW" if x["ex"] == "tse" else ".TWO")
        p, prev = g("z") or num((x.get("trade") or {}).get("z")), g("y")
        if not prev or (s not in U and s != "^TWII"):
            continue
        old = Q.get(s)
        p = p or (old["p"] if old and old["today"] else None)
        if not p:
            continue
        v, hi, lo = g("v") or 0, g("h") or p, g("l") or p
        today = f"{x['d'][:4]}-{x['d'][4:6]}-{x['d'][6:]}" == META["day"]
        keep = old if old and old.get("i") is not None else {}
        store(s, dict(p=p, prev=prev, at=float(x["tlong"]) / 1000, seen=t, today=today, vol=v, i=keep.get("i"), o=keep.get("o"), lu=g("u") or dt.to_tick(prev * 1.1),
                      val=max(keep.get("val") or 0, v * (hi + lo + p) / 3000), ask=None, bid=None, sa=None, sb=None, hi=hi, op=g("o") or p), t, "mis")


# ── 報價 ─────────────────────────────────────────────────────────────────────
def pull_quotes(syms):
    j = yget("StockServices.stockList;autoRefresh=1;fields=avgPrice%2Corderbook;symbols=" + ",".join(quote(s) for s in syms), 6)
    t = time.time()
    for x in j:
        put_quote(x, t)


def put_quote(x, t):
    s = x.get("symbol")
    p, prev = num(x.get("price")), num(x.get("regularMarketPreviousClose"))
    if not p or not prev or (s not in U and s != "^TWII"):
        return
    try:
        at = datetime.fromisoformat(str(x["regularMarketTime"]).replace("Z", "+00:00")).timestamp()
    except Exception:
        at = 0
    today = str(datetime.fromtimestamp(at, dt.TST).date()) == META["day"]
    q = dict(p=p, prev=prev, at=at, seen=t, today=today, vol=(num(x.get("volume")) or 0) / 1000, i=num(x.get("inMarket")), o=num(x.get("outMarket")),
             lu=num(x.get("limitUpPrice")) or dt.to_tick(prev * 1.1), val=num(x.get("turnoverM")) or 0, ask=num(x.get("ask")), bid=num(x.get("bid")),
             sa=num(x.get("sumAskVolK")), sb=num(x.get("sumBidVolK")), hi=num(x.get("regularMarketDayHigh")) or p, op=num(x.get("regularMarketOpen")) or p)
    store(s, q, t, "yahoo")


def store(s, q, t, src):
    old = Q.get(s)
    # 新舊用當天累積成交量判斷：K 線的時間標的是該分鐘結束（比現在晚），不能拿來比
    if old and (q["today"] < old["today"] or q["today"] == old["today"] and q["vol"] < old["vol"]):
        old["seen"] = t                                     # 兩個來源同時抓，晚到的舊報價不能蓋掉新的
        return
    q["src"], q["ys"] = src, t if src == "yahoo" else (old or {}).get("ys", 0)
    Q[s] = q
    if q["today"] and s in U and (src == "yahoo" or t - q["ys"] > 15):   # 緊盯的股票只用有內外盤的那個來源算量能
        T, p = TAPE[s], q["p"]
        if not T or T[-1][0] < t:
            T.append((t, p, q["vol"], q["i"], q["o"]))


def tape_of(s, t):
    """最近 60 秒：量是今天平均的幾倍、主動買占比、價格變化。資料不到 45 秒就回傳還在蒐集"""
    T, q = TAPE.get(s), Q.get(s)
    if not T or not q:
        return None
    base = next((x for x in reversed(T) if x[0] <= t - 60), T[0])
    span = t - base[0]
    if span < 45 or span > 150:
        return dict(warm=int(min(span, 60)))
    el = max(1, min(mins(), 805) - 540)
    dv, a, b = T[-1][2] - base[2], None, None
    if None not in (T[-1][3], base[3], T[-1][4], base[4]):
        a, b = T[-1][4] - base[4], T[-1][3] - base[3]        # 外盤＝主動買、內盤＝主動賣
    pace = q["vol"] / el
    return dict(v=round(dv), x=round(dv / (span / 60) / pace, 1) if pace > 0 else 0, buy=round(a / (a + b) * 100) if a is not None and min(a, b) >= 0 and a + b > 0 else None,
                d=round((T[-1][1] / base[1] - 1) * 100, 2))


def hot_loop():
    """緊盯名單：約 3 秒看一次（有內外盤）。Yahoo 休息時改用證交所，每 5 秒一次"""
    while True:
        a, gap = time.time(), 3
        if 540 <= mins() < 815 or not SCAN["hot_at"]:
            try:
                pull_quotes(HOT[:49] + ["^TWII"]); SCAN["hot_at"] = time.time()
            except Exception:
                gap = 5
                try:
                    if HOT:
                        pull_mis(HOT[:40]); SCAN["hot_at"] = time.time()
                except Exception:
                    gap = 10
        time.sleep(max(0, gap - (time.time() - a)))


# ── K 線 ─────────────────────────────────────────────────────────────────────
def put_chart_quote(s, c, t):
    m, z = c["meta"], c.get("quote") or {}
    p, prev = num(m.get("regularMarketPrice")), num(m.get("previousClose"))
    if not p or not prev:
        return
    hi, lo, v = num(z.get("dayHighPrice")) or p, num(z.get("dayLowPrice")) or p, (num(z.get("volume")) or 0) / 1000
    old = Q.get(s) or {}
    store(s, dict(p=p, prev=prev, at=float(m.get("regularMarketTime") or 0), seen=t, today=True, vol=v, i=old.get("i"), o=old.get("o"), lu=num(m.get("limitUpPrice")) or dt.to_tick(prev * 1.1),
                  val=max(old.get("val") or 0, v * (hi + lo + p) / 3000), ask=None, bid=None, sa=None, sb=None, hi=hi, op=num(z.get("openPrice")) or p), t, "chart")


def pull_bars(syms):
    j = yget(f"FinanceChartService.ApacLibraCharts;autoRefresh=1;symbols={quote(json.dumps(syms), safe='')};type=tick", 12)
    t = time.time()
    for x in j:
        ts = x["chart"].get("timestamp") or []
        if not ts or str(datetime.fromtimestamp(ts[-1], dt.TST).date()) != META["day"]:
            continue
        q, s = x["chart"]["indicators"]["quote"][0], x["symbol"]
        put_chart_quote(s, x["chart"], t)
        m = []
        for k, z in enumerate(ts):
            v = [q[f][k] for f in ("open", "high", "low", "close", "volume")]
            if None in v[:4]:
                continue
            d = datetime.fromtimestamp(z, dt.TST)
            m.append([d.hour * 60 + d.minute - 541] + v[:4] + [v[4] or 0])      # Yahoo 標的是分鐘結束時間
        M[s] = m
        put_bars(s, m, t)


def five(m):
    R = {}
    for k, o, h, l, c, v in m:
        s = min(max(k, 0) // 5, 53)
        r = R.get(s)
        R[s] = [o, h, l, c, v] if r is None else [r[0], max(r[1], h), min(r[2], l), c, r[4] + v]
    ks = sorted(R)
    a = np.array([R[s] for s in ks], dtype=float).reshape(-1, 5)
    return dict(s=np.array(ks, dtype=int), o=a[:, 0], h=a[:, 1], l=a[:, 2], c=a[:, 3], v=a[:, 4])


def put_bars(s, m, t):
    B[s], BAT[s] = five(m), t
    if s == "^TWII" and s in Q:
        MK.clear()
        MK.update(dt.market_up_map(B[s], Q[s]["prev"]))
    if s in U:
        KV[s] = verdict(B[s])
        judge(s)


def verdict(b):
    """看最後一根走完的 5 分 K：代碼與白話"""
    n = len(b["s"]) - (1 if mins() < 810 else 0)
    if n < 3:
        return ("wait", "K 棒太少")
    o, h, l, c, v = (float(b[f][n - 1]) for f in "ohlcv")
    vw, _ = dt.vwap_of(b)
    ph, av = b["h"][:n - 1].max(), b["v"][1:n - 1].mean() if n > 2 else 0
    big, body, rng = av > 0 and v >= 3 * av, abs(c - o), h - l
    if c > ph and c > o:
        return ("brk", "放量創新高") if big else ("new", "創新高")
    if big and c < o:
        return ("dump", "爆量收黑")
    if rng > 0 and h - max(o, c) > max(2 * body, .5 * rng):
        return ("wick", "長上影線")
    if big and c > o:
        return ("pump", "爆量收紅")
    return ("up", "均價上") if not np.isnan(vw[n - 1]) and c >= vw[n - 1] else ("dn", "均價下")


# ── 沖賣（先賣後買）：開高走弱先賣。照抄 daytrade_sim.py 的 fade 規則，數字不可改 ─────────────
def mac_list(f):
    """櫃買中心擋雲端主機：先拿 Mac 08:50 推到 desk-state 分支的名單，日期不同就不用"""
    try:
        t = get("https://github.com/dccwustr/taiwan-swing-trader.git/info/refs?service=git-upload-pack", timeout=8).text
        x = re.search(r"([0-9a-f]{40}) refs/heads/desk-state\n", t).group(1)
        j = get(f"https://raw.githubusercontent.com/dccwustr/taiwan-swing-trader/{x}/universe.json", timeout=15).json()
        if j["day"] == META["day"]:
            json.dump(j, open(f, "w"), ensure_ascii=False)
    except Exception:
        traceback.print_exc()


def fade_load():
    if time.time() < PINNED[0]:
        return
    PINNED[0] = time.time() + 60
    try:
        t = get("https://github.com/dccwustr/taiwan-swing-trader.git/info/refs?service=git-upload-pack", timeout=6).text
        j = get(PIN.format(re.search(r"([0-9a-f]{40}) refs/heads/daytrade-sim\n", t).group(1)), timeout=8).json()
        if j["day"] == META["day"]:                     # 不是同一天的名單就不給沖賣
            FADE.update({x["code"] + ".TW": i for i, x in enumerate(j["stocks"])})
    except Exception:
        pass                                            # 還沒存好就不給沖賣，畫面會寫出來


def short_pct(sell, cover):
    return (sell * (1 - dt.FEE - dt.TAX) - cover * (1 + dt.FEE)) / sell


def walk_short(b, stop, lu, closed=False):
    """(結果, 買回價, K 棒索引)。整根鎖漲停買不回來；還沒走到 13:20 就是 open"""
    n = len(b["s"])
    for k in range(1, n):
        o, locked = float(b["o"][k]), b["l"][k] >= lu * .999
        if b["s"][k] >= dt.EXIT_SLOT:
            return ("locked", lu, k) if locked else ("time", min(o + dt.tick(o), lu), k)
        if b["h"][k] >= stop and not locked:
            x = max(stop, o) if k > 1 else stop
            return "stop", min(x + dt.tick(x), lu), k
    if closed:
        return ("locked", lu, n - 1) if b["l"][n - 1] >= lu * .999 else ("time", float(b["c"][n - 1]), n - 1)
    return "open", None, None


def fade(b, prev, lu, closed=False):
    """None＝沒有開高 3%；wait＝第一根還沒走完；no＝不賣的原因；trade＝賣價、停損、張數（09:05 那根的開盤一出來就固定）"""
    if not len(b["s"]) or int(b["s"][0]) != 0 or b["o"][0] < prev * 1.03:
        return None
    o, c0, h0 = (float(b[f][0]) for f in "och")
    r = dict(gap=o / prev - 1)
    if len(b["s"]) < 2:
        return {**r, "wait": True}
    if int(b["s"][1]) != 1:
        return None
    s0 = float(b["o"][1])
    if c0 >= o:
        return {**r, "no": "第一根沒收黑，不賣"}
    if s0 >= lu * dt.LOCK_BUFFER:
        return {**r, "no": "太接近漲停，可能買不回來"}
    if dt.tick(s0) / s0 > .002:
        return {**r, "no": "跳一檔就太貴，成本吃掉獲利"}
    stop = dt.to_tick(min(max(h0 + dt.tick(h0), s0 * 1.01), s0 * 1.04), up=True)
    sell = round(s0 - dt.tick(s0), 2)
    risk = -short_pct(sell, stop + dt.tick(stop)) * sell
    lots = int(min(dt.CAPITAL * dt.AGGR["risk_pct"] / risk, dt.CAPITAL * .30 / sell) // 1000)
    why, x, k = walk_short(b, stop, lu, closed)
    return {**r, "trade": dict(side="short", slot=1, entry=sell, stop=stop, target=None, lots=lots, result=why, exit=x, exit_slot=int(b["s"][k]) if k is not None else None,
                               low=round(sell - 3 * dt.tick(sell), 2), no=f"一張超過 {dt.CAPITAL * .30 / 1e4:.0f} 萬" if sell * 1000 > dt.CAPITAL * .30 else "一張的風險就超過上限")}


def judge(s):
    q, h = Q.get(s), HIST.get(s)
    if q and s in FADE and s in B:
        e = fade(B[s], q["prev"], q["lu"], mins() >= 815) if q["today"] and not why_not(s) else None
        if e:
            EV[("fade", s)] = e
        elif not (EV.get(("fade", s)) or {}).get("trade"):
            EV.pop(("fade", s), None)
    if not q or not h:
        return
    cur = 99
    if mins() < 815:
        cur = dt.slot_now(now() if META["replay"] else datetime.fromtimestamp(max(BAT.get(s, 0) - 8, 0), dt.TST))
    for mode in ("aggr", "safe"):
        fit = pool_ok(s, q) if mode == "aggr" else pool_safe(s, q) and h["range"] <= .045
        k = (mode, s)
        if not fit and not (EV.get(k) or {}).get("trade"):          # 已有部位的，不會因為條件變了就消失
            EV.pop(k, None)
            continue
        e = dt.evaluate(B[s], h, q["prev"], q["lu"], MK, cur, mode)
        if e:
            EV[k] = e


def pool_ok(s, q):
    return q["today"] and not why_not(s) and q["val"] >= MIN_VAL and q["p"] <= dt.MAX_PRICE and q["hi"] >= q["prev"] * (1 + dt.AGGR["min_up"])


def pool_safe(s, q):
    """穩健：成交夠大（5 億以上）、不是妖股、沒有被注意。平常一天震幅 4.5% 以內在 judge 再看"""
    return q["today"] and not why_not(s) and not U[s]["tag"] and q["val"] >= SAFE_VAL and q["p"] <= dt.MAX_PRICE and not (s in WILD and wild(WILD[s]))


def bars_loop():
    G = [ORDER[i:i + 80] for i in range(0, len(ORDER), 80)]
    k, hot_next, t0 = 0, 0, time.time()
    while True:
        if mins() < 541 or mins() >= 817 and SCAN["kround"] > 0:
            time.sleep(5); continue
        a = time.time()
        try:
            if a >= hot_next and (HOT or WARM["on"]):              # 重開時名單還是空的，也要先抓大盤
                pull_bars(HOT[:60] + ["^TWII"]); hot_next = a + 13
            else:
                pull_bars(G[k]); SCAN.update(kbatch=G[k], kat=time.time(), last=time.time(), done=min((k + 1) * 80, len(ORDER)), beam=[k * 80, min(k * 80 + 79, len(ORDER) - 1)])
                k += 1
                if k == len(G):
                    k = 0; SCAN["kround"] += 1; SCAN["took"] = round(time.time() - t0); t0 = time.time()
        except Blocked:
            time.sleep(5)
        except Exception as e:
            SCAN["err"] += 1; log("err", f"K 線有一批沒抓到，稍後再試（{type(e).__name__}）"); time.sleep(4)
        time.sleep(max(0, 1.6 - (time.time() - a)))


def hist_one(s):
    """每個時段的平常累積量（近 10 日）。候選股才需要"""
    for _ in range(3):
        try:
            x = get(f"https://query1.finance.yahoo.com/v8/finance/chart/{s}?range=1mo&interval=5m", timeout=15).json()["chart"]["result"][0]
            q, days = x["indicators"]["quote"][0], {}
            for k, t in enumerate(x["timestamp"]):
                d = str(datetime.fromtimestamp(t, dt.TST).date())
                if d < META["day"]:
                    days.setdefault(d, []).append(k)
            cum, cl, rg = [], [], []
            for d in sorted(days):
                b = dt.to_5m([x["timestamp"][k] for k in days[d]], {f: [q[f][k] for k in days[d]] for f in q}, end_label=False)
                if len(b["s"]):
                    cl.append(b["c"][-1]); cum.append(dt.cum_volume(b)); rg.append((b["h"].max() - b["l"].min()) / b["c"][-1])
            return dict(base=np.mean(cum[-10:], axis=0) / 1000, ma20=float(np.mean(cl[-20:])), range=float(np.mean(rg[-5:]))) if len(cum) >= 5 else None
        except Exception:
            time.sleep(1.5)
    return None


def hist_loop():
    with ThreadPoolExecutor(2) as ex:
        while True:
            need = [s for s, q in list(Q.items()) if s in U and s not in HIST and (pool_ok(s, q) or pool_safe(s, q))][:8]
            for s, h in zip(need, ex.map(hist_one, need)):
                HIST[s] = h
                if s in B:
                    judge(s)
            time.sleep(1.5 if need else 4)


# ── 妖股雷達：近 20 日漲幅、漲停次數（日線）＋社群熱度 ─────────────────────────────
def wild_load():
    f = os.path.join(DATA, f"wild_{META['day']}.json")
    if os.path.exists(f):
        WILD.update(json.load(open(f))); return
    import warnings; warnings.filterwarnings("ignore")
    import yfinance as yf
    while sum(q["val"] >= 50 for q in list(Q.values())) < 50 or SCAN["kround"] < 1:
        time.sleep(2)
    C = [s for s, q in list(Q.items()) if s in U and q["val"] >= 50]
    h = yf.download(C, period="3mo", auto_adjust=False, progress=False, group_by="ticker", threads=8)
    out = {}
    for s in C:
        try:
            x = h[s].dropna(subset=["Close"]); k = x.Close[x.index.strftime("%Y-%m-%d") < META["day"]]
        except KeyError:
            continue
        if len(k) > 21:
            r = k.pct_change().tail(20)
            out[s] = [round((k.iloc[-1] / k.iloc[-21] - 1) * 100), int((r >= .094).sum()), int((r <= -.094).sum())]
    if len(out) > 50:
        json.dump(out, open(f, "w")); WILD.update(out)
        log("sys", f"妖股雷達：{len(out)} 檔日線算完，{sum(wild(v) for v in out.values())} 檔算妖股")


def wild(v):
    return v[0] >= 40 or v[1] >= 3


def social_loop():
    """股市爆料同學會的熱門股排行＋Google 新聞「妖股」。只記排名與次數，不存文章"""
    while True:
        try:
            c = get("https://www.cmoney.tw/forum/popular/stock", timeout=15).text
            c = re.sub(r"<script.*?</script>|<style.*?</style>", "", c, flags=re.S)
            seen = list(dict.fromkeys(re.findall(r'href="(?:https://www\.cmoney\.tw)?/forum/stock/(\d{4})[^"]*"', c[c.rfind("009816"):] or c)))
            seen = [x for x in seen if x + ".TW" in U or x + ".TWO" in U]
            n = {}
            t = get("https://news.google.com/rss/search?q=%E5%A6%96%E8%82%A1%20when:2d&hl=zh-TW&gl=TW&ceid=TW:zh-Hant", timeout=15).text
            for a in re.findall(r"<title>(.*?)</title>", t)[1:]:
                for s, u in U.items():
                    if len(u["n"]) >= 2 and u["n"] in a and u["n"] not in ("大量", "中天", "聯合", "三星", "統一", "數字", "世界", "亞洲"):
                        n[s] = n.get(s, 0) + 1
            if not seen:
                raise RuntimeError("排行是空的")
            SOC.update(rank={x: i + 1 for i, x in enumerate(seen)}, news=n, at=datetime.now(dt.TST).strftime("%H:%M"), err="")
            log("soc", "社群熱門：" + "、".join(next(U[s]["n"] for s in (x + ".TW", x + ".TWO") if s in U) for x in seen[:5]))
        except Exception as e:
            SOC["err"] = f"社群抓不到（{type(e).__name__}）"
        time.sleep(600)


# ── 交易狀態：兩個模式都是當沖、先買後賣、只做整張 ───────────────────────────────
GOAL = 3000                                      # 穩健：一天賺到約 3,000 就收工；虧到 3,000 也停手（Derek 2026-12-29）
MODES = ("aggr", "safe", "ring")
SCHK = [("market", "大盤強"), ("strong", "漲逾1%"), ("moved", "拉過均價"), ("rising", "均價向上"), ("volume", "量夠"), ("touch", "回到均價"), ("turn", "收紅站回")]
CHECKS = {"aggr": CHK, "safe": SCHK, "ring": []}
LASTS = {"aggr": dt.AGGR["last"], "safe": dt.LAST_SLOT, "ring": ring.LAST // 5 - 2}
NAME = {"aggr": "積極", "safe": "穩健", "ring": "圈圈", "fade": "沖賣"}


def fp(p):
    return "—" if p is None else f"{p:,.2f}".rstrip("0").rstrip(".")


MIN_FEE = 20                                     # 券商每筆最低手續費（買、賣各算一次）


def cost(t, x):
    """這筆要付的錢：買進手續費＋賣出手續費（2.8 折，最低 20 元）＋當沖證交稅 0.15%（只算賣出金額）；漲停買不回再加 7% 借券費"""
    n = t["lots"] * 1000
    if not n:
        return 0
    short = t.get("side") == "short"
    fee = sum(max(MIN_FEE, p * n * dt.FEE) for p in (t["entry"], x))
    return fee + (t["entry"] if short else x) * n * dt.TAX + (t["entry"] * n * .07 if short and t.get("result") == "locked" else 0)


def pnl(t, x):
    """實際賺賠：價差扣掉手續費和稅。沖賣是先賣後買，方向相反"""
    return (t["entry"] - x if t.get("side") == "short" else x - t["entry"]) * t["lots"] * 1000 - cost(t, x)


def safe_lots(entry, stop, target):
    """張數：碰到停利約賺 3,000；碰到停損最多虧 3,000；總額不超過本金。一張就超過 → 0"""
    one = dict(entry=entry, lots=1)
    g, l = pnl(one, target), -pnl(one, stop)
    if g <= 0 or l <= 0:
        return 0
    return max(0, min(max(1, round(GOAL / g)), int(dt.CAPITAL // (entry * 1000)), int(GOAL // l)))


def allocate(T, mode="aggr"):
    """積極：本金照時間先後用。穩健：一次只做一檔，當天賺或虧到約 3,000 就停。同一時間先給成交金額大的"""
    live, got = [], 0
    for t in sorted(T, key=lambda t: (t["slot"], 0, -t["gap"]) if t.get("side") == "short" else (t["slot"], 1, -t["val"])):
        for x in [x for x in live if x["result"] != "open" and x["exit_slot"] < t["slot"]]:
            live.remove(x)
            got += pnl(x, x["exit"])
        t["take"], t["skip"], t["halt"] = False, "", False
        if not t["lots"]:
            t["skip"] = t.get("no") or "一張的風險就超過上限"
        elif mode == "safe" and abs(got) >= GOAL * .9:
            t["skip"], t["halt"] = ("今天已達標，不再做" if got > 0 else "今天已停手，不再做"), True
        elif mode == "safe" and live:
            t["skip"] = "一次只做一檔"
        elif any(t.get("s") and x.get("s") == t["s"] and x.get("side") != t.get("side") for x in live):
            t["skip"] = "同一檔已有反方向的部位"
        elif sum(x["entry"] * x["lots"] * 1000 for x in live) + t["entry"] * t["lots"] * 1000 > dt.CAPITAL:
            t["skip"] = f"{dt.CAPITAL / 1e4:.0f} 萬已用完"
        else:
            t["take"] = True
            live.append(t)


def notify(title, text):
    if not META["replay"] and not ARGS.quiet:
        subprocess.Popen(["osascript", "-e", f"display notification {json.dumps(text, ensure_ascii=False)} with title {json.dumps(title, ensure_ascii=False)} sound name \"Glass\""])


def say(key, st, title, text, sym, loud=False):
    if SAID.get(key) != st:
        SAID[key] = st
        title = f"【{NAME[key[0]]}】{title}"
        log("act" if loud else "sig", f"{title}：{text}", sym)
        if not META["replay"] and not ARGS.quiet:              # 收盤檢查（audit.py）要對照盤中真的跳了什麼
            try:
                with open(os.path.join(DATA, f"signals_{META['day']}.jsonl"), "a", encoding="utf-8") as f:
                    f.write(json.dumps(dict(t=now().strftime("%H:%M:%S"), mode=key[0], s=sym, st=st, x=text), ensure_ascii=False) + "\n")
            except OSError:
                traceback.print_exc()
        if loud:
            notify(title, text)


RANK = dict(buy=0, sell=1, warn=2, extra=3, high=3, hold=4, watch=5, ready=5, stale=6, wait=7, off=8, done=9, skip=10)


def fades(t, m):
    """沖賣：合格的賣單，和 09:10 前還在看／不賣的股票"""
    S, N = [], []
    for (md, s), e in list(EV.items()):
        q = Q.get(s)
        if md != "fade" or not q:
            continue
        r = dict(s=s, c=U[s]["c"], n=U[s]["n"], p=q["p"], pct=round((q["p"] / q["prev"] - 1) * 100, 2), val=q["val"], tag=U[s]["tag"], gap=e["gap"], side="short", lu=q["lu"], chk=[],
                 wild=bool(s in WILD and wild(WILD[s])), old=not META["replay"] and 540 <= m < 805 and (t - q["seen"] > 60 or t - BAT.get(s, 0) > 150))
        if e.get("trade"):
            S.append({**e["trade"], **r})
        elif m < 555:
            N.append({**r, "st": "wait" if e.get("wait") else "off", "do": "等 09:05，第一根收黑才賣" if e.get("wait") else e["no"], "lots": 0})
    return S, sorted(N, key=lambda x: (x["st"] == "off", -x["gap"]))


def fade_states(S, t, m):
    cur = (m - 540) // 5
    for x in S:
        k, p = ("fade", x["s"], 1), x["p"]
        tp = x["tape"] = tape_of(x["s"], t)
        locked, live = p >= x["lu"], 545 <= m < 815
        if x["result"] == "open" and x["take"] and k not in LIVE_EXIT and not x["old"] and live and not locked:
            hit = "stop" if p >= x["stop"] else "time" if m >= 800 else None
            if hit:
                LIVE_EXIT[k] = (hit, min(round(p + dt.tick(p), 2), x["lu"]), now().strftime("%H:%M:%S"))
        ex, fresh = LIVE_EXIT.get(k), m < 550 and x["result"] == "open"
        why = {"stop": "停損買回", "time": "13:20 買回", "locked": "漲停，買不回來"}
        if not x["take"]:
            ok = fresh and x["lots"] and not x["old"] and x["low"] <= p < x["stop"]
            x["st"], x["do"] = ("extra", f"手上沒部位才賣，最低 {fp(x['low'])}") if ok else ("skip", x["skip"])
        elif x["result"] != "open" and (x["exit_slot"] < cur or m >= 815):
            x["st"], x["do"] = "done", why[x["result"]]
        elif locked:
            x["st"], x["do"] = "sell", "漲停鎖住，馬上問券商"
        elif x["result"] != "open" or ex:
            w = x["result"] if x["result"] != "open" else ex[0]
            x["exit"] = x["exit"] if x["exit"] is not None else ex[1]
            x["st"], x["do"] = ("done", why[w]) if m >= 815 else ("sell", {"stop": "碰到停損", "time": "時間到", "locked": "漲停鎖住，馬上問券商"}[w])
        elif x["old"]:
            x["st"], x["do"] = "stale", "資料過期，先看券商"
        elif fresh:
            x["st"], x["do"] = ("buy", f"最低賣到 {fp(x['low'])}，09:10 前") if p >= x["low"] else ("high", f"低於 {fp(x['low'])}，不追賣")
        elif m >= 795:
            x["st"], x["do"] = "warn", "13:20 前要買回"
        elif p >= x["stop"] * .996:
            x["st"], x["do"] = "warn", "接近停損"
        elif tp and "x" in tp and tp["x"] >= 3 and tp["buy"] is not None and tp["buy"] >= 65 and tp["d"] > 0:
            x["st"], x["do"] = "warn", "買盤變大"
        else:
            x["st"], x["do"] = "hold", "等 13:20 買回，或停損"
        x["net"] = round(pnl(x, x["exit"] if x["st"] in ("done", "sell") and x["exit"] else p)) if x["take"] else 0
        x["fee"] = round(cost(x, x["exit"] if x["st"] in ("done", "sell") and x["exit"] else p)) if x["take"] else 0
        x["at"], nm = "09:05", f"{x['n']} {x['c']}"
        if x["st"] == "buy":
            say(k, "buy", "現在可先賣", f"{nm} {fp(x['entry'])} 先賣 {x['lots']} 張，漲到 {fp(x['stop'])} 停損買回", x["s"], True)
        elif x["st"] == "extra":
            say(k, "extra", "另一個賣點", f"{nm} {fp(x['entry'])} 先賣 {x['lots']} 張（模擬資金已用完）", x["s"])
        elif x["st"] == "warn":
            say(k, "warn", "準備買回", f"{nm} {x['do']}，現價 {fp(p)}", x["s"], True)
        elif x["st"] == "sell":
            say(k, "sell", "現在買回", f"{nm} {x['do']}，現價 {fp(p)}，{x['lots']} 張", x["s"], True)
        elif x["st"] == "done" and SAID.get(k) in ("buy", "warn", "sell"):
            say(k, "done", "已結束", f"{nm} {x['do']} {fp(x['exit'])}，模擬 {x['net']:+,} 元", x["s"])
    S.sort(key=lambda x: (RANK[x["st"]], -x["gap"]))


def step(mode):
    t, m, safe = time.time() if not META["replay"] else now().timestamp(), mins(), mode == "safe"
    T, W, X, C = [], [], [], CHECKS[mode]
    for (md, s), e in list(EV.items()):
        q = Q.get(s)
        if md != mode or not e or not q:
            continue
        old = not META["replay"] and 540 <= m < 805 and (t - q["seen"] > 60 or t - BAT.get(s, 0) > 150)
        r = dict(s=s, c=U[s]["c"], n=U[s]["n"], p=q["p"], pct=round((q["p"] / q["prev"] - 1) * 100, 2), val=q["val"], tag=U[s]["tag"], old=bool(old),
                 wild=bool(s in WILD and wild(WILD[s])), soc=SOC["rank"].get(U[s]["c"]), chk=[bool(e["checks"].get(k)) for k, _ in C], rv=e["rvol"])
        x = {**(e["trade"] or e.get("wait") or {}), **r}
        if "entry" not in x:
            continue
        if safe:
            x["lots"] = safe_lots(x["entry"], x["stop"], x["target"])
        if e["trade"]:
            T.append(x)
        elif not old and x["lots"]:
            x["gap"] = round((x["entry"] / q["p"] - 1) * 100, 1)
            strong = q["p"] > q["prev"] * 1.01 if safe else q["prev"] * (1 + dt.AGGR["min_up"]) < q["p"] < q["lu"] * dt.LOCK_BUFFER
            if strong:
                W.append(x)
    S, N = ([], []) if safe else fades(t, m)
    allocate(T + S, mode)                                # 當沖和沖賣共用同一筆本金
    fade_states(S, t, m)
    can = m < 540 + (LASTS[mode] + 1) * 5 + 5
    for x in T:
        tp = x["tape"] = tape_of(x["s"], t)
        k = (mode, x["s"], x["slot"])
        if x["result"] == "open" and x["take"] and k not in LIVE_EXIT and not x["old"] and 540 <= m < 815:   # 每次報價都看，不等 5 分 K 收完
            hit = "stop" if x["p"] <= x["stop"] else "target" if x["p"] >= x["target"] else "time" if m >= 800 else None
            if hit:
                LIVE_EXIT[k] = (hit, x["p"], now().strftime("%H:%M:%S"))
        ex = LIVE_EXIT.get(k)
        if not x["take"]:
            ok = x["fresh"] and x["lots"] and not x["old"] and not x["halt"] and x["p"] <= x["max_buy"]
            x["st"], x["do"] = ("extra", f"手上沒部位才買，最高 {fp(x['max_buy'])}") if ok else ("skip", x["skip"])
        elif x["result"] != "open" or (ex and m >= 815):
            w = x["result"] if x["result"] != "open" else ex[0]
            x["st"], x["do"] = "done", {"stop": "停損出場", "target": "停利出場", "time": "13:20 出場"}[w]
            x["exit"] = x["exit"] if x["exit"] is not None else ex[1]
        elif ex:
            x["st"], x["do"], x["exit"] = "sell", {"stop": "碰到停損", "target": "碰到停利", "time": "時間到"}[ex[0]], ex[1]
        elif x["old"]:
            x["st"], x["do"] = "stale", "資料過期，先看券商"
        elif x["fresh"] and x["p"] <= x["max_buy"]:
            x["st"], x["do"] = "buy", f"最高買到 {fp(x['max_buy'])}"
        elif x["fresh"]:
            x["st"], x["do"] = "high", f"超過 {fp(x['max_buy'])}，不追"
        elif m >= 795:
            x["st"], x["do"] = "warn", "13:20 前要賣掉"
        elif x["p"] <= x["stop"] * 1.004:
            x["st"], x["do"] = "warn", "接近停損"
        elif tp and "x" in tp and tp["x"] >= 3 and tp["buy"] is not None and tp["buy"] <= 35 and tp["d"] < 0:
            x["st"], x["do"] = "warn", "賣壓變大"
        else:
            x["st"], x["do"] = "hold", "續抱，等停利或停損"
        x["net"] = round(pnl(x, x["exit"] if x["st"] in ("done", "sell") and x["exit"] else x["p"])) if x["take"] else 0
        x["fee"] = round(cost(x, x["exit"] if x["st"] in ("done", "sell") and x["exit"] else x["p"])) if x["take"] else 0
        x["at"], x["until"] = hm(x["slot"]), hm(x["slot"] + 1)   # 買點只在這 5 分鐘有效
        nm = f"{x['n']} {x['c']}"
        if x["st"] == "buy":
            say(k, "buy", "現在買入", f"{nm}，{x['until']} 前、{fp(x['max_buy'])} 以下買 {x['lots']} 張，停損 {fp(x['stop'])}、停利 {fp(x['target'])}", x["s"], True)
        elif x["st"] == "extra":
            X.append(x)
        elif x["st"] == "warn":
            say(k, "warn", "準備賣出", f"{nm} {x['do']}，現價 {fp(x['p'])}", x["s"], True)
        elif x["st"] == "sell":
            say(k, "sell", "現在賣出", f"{nm} {x['do']}，現價 {fp(x['p'])}，{x['lots']} 張", x["s"], True)
        elif x["st"] == "done" and SAID.get(k) in ("buy", "warn", "sell"):
            say(k, "done", "已結束", f"{nm} {x['do']} {fp(x['exit'])}，模擬 {x['net']:+,} 元", x["s"])
    for x in sorted(X, key=lambda x: -x["val"]):           # 模擬沒錢買的也要講清楚；同一個 5 分鐘只跳一次通知
        first = (mode, "x", x["slot"]) not in SAID
        SAID.setdefault((mode, "x", x["slot"]), x["s"])
        say((mode, x["s"], x["slot"]), "extra", "現在買入", f"{x['n']} {x['c']}，{x['until']} 前、{fp(x['max_buy'])} 以下買 {x['lots']} 張，停損 {fp(x['stop'])}（模擬沒有買）", x["s"], first)
    take = [x for x in T if x["take"]]
    got = sum(x["net"] for x in take if x["st"] in ("done", "sell"))
    halt = ("win" if got > 0 else "loss") if safe and abs(got) >= GOAL * .9 else ""
    for x in W:
        x["tape"] = tape_of(x["s"], t)
        miss = [n for ok, (k, n) in zip(x["chk"], C) if not ok and (safe or k not in ("strong", "high"))]
        near = abs(x["gap"]) <= .6 if safe else 0 <= x["gap"] <= .6
        lack = "缺 " + "、".join(miss) if miss else "條件到齊"
        if halt or not can:
            x["st"], x["do"] = "off", "今天已收工" if halt else f"{hm(LASTS[mode] + 2)} 後不進場"
        else:
            x["st"] = "ready" if near and len(miss) <= 1 else "wait"
            x["do"] = lack if safe else ("快到了，" if near else f"還差 {x['gap']:.1f}%，" if x["gap"] > 0 else "已碰到，等 5 分 K 收完，") + lack
        if x["st"] == "ready":
            say((mode, x["s"], "w"), "ready", "先不要買，快到了", f"{x['n']} {x['c']}，預計買點 {fp(x['entry'])}，現價 {fp(x['p'])}", x["s"])
    W.sort(key=lambda x: (RANK[x["st"]], -sum(x["chk"]), abs(x["gap"])))
    T.sort(key=lambda x: (RANK[x["st"]], -x["slot"], -x["val"]))
    act = [x for x in T if x["st"] not in ("done", "skip")]
    if not act and all(x["st"] == "off" for x in W):
        return T, W[:3], act, W, halt, got, S, N          # 收工後名單縮短，讓模擬買賣看得到
    return T, (act + W)[:10], act, W, halt, got, S, N


RC = {}                                          # 圈圈：每檔算好的結果，走完新的一分鐘才重算


def ring_of(s, q, kn):
    if not META["replay"]:                       # 盤中：抓資料那一刻還沒走完的那分鐘不能用，不然會出現假的買點
        t = datetime.fromtimestamp(BAT.get(s, 0) - 8, dt.TST); kn = min(kn, t.hour * 60 + t.minute - 540)
    m = [r for r in M.get(s) or [] if r[0] < kn]
    key = (len(m), m[-1][0] if m else 0, kn >= 265)
    if RC.get(s, (0,))[0] != key:
        RC[s] = (key, ring.rings(m, q["prev"], q["lu"], kn >= 265), ring.near(m, q["prev"]) if m else None)
    return RC[s][1:]


def clk(k):
    return f"{9 + k // 60:02d}:{k % 60:02d}"


def step_ring():
    """圈圈：起漲買，+2% 停利、-2% 停損；一檔可以做很多次。同時最多 3 檔、每筆最多 60 萬、當天虧 2 萬就停"""
    t, m = time.time() if not META["replay"] else now().timestamp(), mins()
    kn, T, W = m - 540, [], []
    for s, q in list(Q.items()):
        if s not in U or not q.get("today") or q["hi"] < q["prev"] * (1 + ring.UP) or why_not(s) or not ring.lots(q["p"]):
            continue
        old = not META["replay"] and 540 <= m < 805 and (t - q["seen"] > 75 or t - BAT.get(s, 0) > 150)
        r = dict(s=s, c=U[s]["c"], n=U[s]["n"], p=q["p"], pct=round((q["p"] / q["prev"] - 1) * 100, 2), val=q["val"], tag=U[s]["tag"], old=bool(old), wild=bool(s in WILD and wild(WILD[s])), soc=None, chk=[], tape=None)
        R, nr = ring_of(s, q, kn)
        for i, x in enumerate(R):
            T.append({**r, **x, "slot": x["at"] / 5, "exit_slot": x["end"] / 5 if x["end"] is not None else None, "min": x["at"], "lots": ring.lots(x["entry"]), "nth": i + 1, "max_buy": dt.to_tick(x["entry"] * 1.003), "result": "open" if x["exit"] is None else "done"})
        if nr and not old and not (R and R[-1]["exit"] is None) and q["p"] < q["lu"] * .995:
            W.append({**r, "entry": nr, "stop": ring.plan(nr, q["lu"])[0], "target": ring.plan(nr, q["lu"])[1], "lots": ring.lots(nr), "slot": kn / 5, "st": "ready", "do": "突破才買，還沒到先不要買"})
    live, got, halt = [], 0, ""
    for x in sorted(T, key=lambda x: (x["min"], -x["val"])):
        for y in [y for y in live if y["result"] != "open" and y["end"] < x["min"]]:
            live.remove(y); got += pnl(y, y["exit"])
        x["take"] = bool(x["lots"]) and got > -ring.HALT and len(live) < ring.MAXN
        x["skip"] = "" if x["take"] else "今天已停手" if got <= -ring.HALT else "同時已有 3 檔"
        if x["take"]:
            live.append(x)
    if sum(pnl(x, x["exit"]) for x in T if x["take"] and x["result"] != "open") <= -ring.HALT:
        halt = "loss"
    for x in T:
        k, nm = ("ring", x["s"], x["min"]), f"{x['n']} {x['c']}"
        fresh = x["result"] == "open" and kn - x["min"] < 2 and not x["old"]
        x["at"], x["until"] = clk(x["min"]), clk(x["min"] + 2)
        if x["result"] != "open":
            x["st"], x["do"] = ("sell" if x["take"] and kn - x["end"] < 2 else "done" if x["take"] else "skip"), x["why"]
        elif not x["take"]:
            x["st"], x["do"] = ("extra", "手上沒部位才買") if fresh and x["p"] <= x["max_buy"] and not halt else ("watch", "剛起漲，但今天已停手") if fresh and halt else ("skip", x["skip"])
        elif x["old"]:
            x["st"], x["do"] = "stale", "資料過期，先看券商"
        elif x["p"] <= x["stop"]:
            x["st"], x["do"] = "sell", "碰到停損"
        elif x["p"] >= x["target"]:
            x["st"], x["do"] = "sell", "碰到停利"
        elif fresh:
            x["st"], x["do"] = ("buy", "剛起漲") if x["p"] <= x["max_buy"] else ("high", f"超過 {fp(x['max_buy'])}，不追")
        elif m >= 795:
            x["st"], x["do"] = "warn", "13:20 前要賣掉"
        elif x["p"] <= x["stop"] * 1.003:
            x["st"], x["do"] = "warn", f"接近停損 {fp(x['stop'])}"
        else:
            x["st"], x["do"] = "hold", f"第 {x['nth']} 圈，等停利或停損"
        z = x["exit"] if x["exit"] is not None else x["p"]
        x["net"], x["fee"] = (round(pnl(x, z)), round(cost(x, z))) if x["take"] else (0, 0)
        if x["st"] == "buy":
            say(k, "buy", "現在買入", f"{nm}，{x['until']} 前、{fp(x['max_buy'])} 以下買 {x['lots']} 張。買到就掛 {fp(x['target'])} 停利，跌到 {fp(x['stop'])} 停損", x["s"], True)
        elif x["st"] == "sell":
            say(k, "sell", "現在賣出", f"{nm} {x['do']}，現價 {fp(x['p'])}，{x['lots']} 張", x["s"], True)
        elif x["st"] == "done" and SAID.get(k) in ("buy", "sell"):
            say(k, "done", "已結束", f"{nm} {x['do']} {fp(x['exit'])}，模擬 {x['net']:+,} 元", x["s"])
    if m >= 540 + ring.LAST + 2 or halt:
        W = []
    W.sort(key=lambda x: -x["val"]); T.sort(key=lambda x: (RANK[x["st"]], -x["min"], -x["val"]))
    act = [x for x in T if x["st"] not in ("done", "skip")]
    return T, (act + W)[:14], act, W, halt, sum(x["net"] for x in T if x["take"] and x["st"] in ("done", "sell")), [], []


def chart(s, T, P, S=()):
    m, q = M.get(s) or [], Q.get(s)
    x = next((x for x in S if x["s"] == s and x["take"] and x["st"] != "done"), None) or next((x for x in T if x["s"] == s and x["take"]), None) or next((x for x in S if x["s"] == s), None) or next((x for x in P if x["s"] == s), None) or next((x for x in T if x["s"] == s), None)
    cum, vol, vw = 0, 0, []
    for k, o, h, l, c, v in m:
        if k >= 5:
            cum += (h + l + c) / 3 * v
            vol += v
        vw.append(round(cum / vol, 2) if vol else None)
    n = 110 if META["bar"] == 1 else 54
    r = dict(s=s, c=U[s]["c"], n=U[s]["n"], p=q["p"], pct=round((q["p"] / q["prev"] - 1) * 100, 2), k=m[-n:], vw=vw[-n:], v=KV.get(s, ("", ""))[1])
    for f in ("entry", "stop", "target", "lots", "st", "slot", "exit", "exit_slot", "take", "side"):
        r[f] = x.get(f) if x else None
    if x and "min" in x:
        r["rings"] = [[y["min"], y["entry"], y["end"], y["exit"], bool(y["take"])] for y in sorted(T, key=lambda y: y["min"]) if y["s"] == s]
    return r


def wild_rows():
    R = []
    for s, v in WILD.items():
        q = Q.get(s)
        if not q or not wild(v) or q["val"] < MIN_VAL:
            continue
        no = why_not(s) or ("一張太貴" if q["p"] > dt.MAX_PRICE else "鎖漲停" if q["p"] >= q["lu"] else "今天跌停" if q["p"] <= q["prev"] * .905 else "")
        R.append(dict(s=s, c=U[s]["c"], n=U[s]["n"], p=q["p"], pct=round((q["p"] / q["prev"] - 1) * 100, 1), r20=v[0], lu=v[1], soc=SOC["rank"].get(U[s]["c"]), no=no))
    R.sort(key=lambda r: (r["soc"] is None, r["soc"] or 0, -abs(r["pct"])))
    return R[:12]


# 族群只標 2026-12-29 新聞確認過的，沒標到不代表不是
GROUP = {**dict.fromkeys(("3037", "8046", "3189"), "載板"), **dict.fromkeys(("2383", "6274", "6213"), "銅箔基板"),
         **dict.fromkeys(("1802", "1815", "5340", "5475"), "玻纖布"), **dict.fromkeys(("6488", "5483", "6182", "3532", "3016"), "矽晶圓")}


def hot_rows():
    """今天最強：漲 7% 以上、成交夠大的全部列出來，不能做的也列，寫原因"""
    R = []
    for s, q in list(Q.items()):
        if s not in U or not q["today"] or q["val"] < MIN_VAL or q["p"] < q["prev"] * 1.07:
            continue
        lock = q["p"] >= q["lu"]
        no = "漲停" if lock else why_not(s) or ("一張太貴" if q["p"] > dt.MAX_PRICE else "快漲停" if q["p"] >= q["lu"] * dt.LOCK_BUFFER else "")
        R.append(dict(s=s, c=U[s]["c"], n=U[s]["n"], p=q["p"], pct=round((q["p"] / q["prev"] - 1) * 100, 1), lock=lock, no=no, g=GROUP.get(U[s]["c"], ""), val=q["val"]))
    G = {}
    for r in R:
        if r["g"]:
            G[r["g"]] = G.get(r["g"], 0) + 1
    R.sort(key=lambda r: (-G.get(r["g"], 0) if G.get(r["g"], 0) > 1 else 0, -r["val"]))
    return dict(rows=R[:10], n=len(R), g=sorted(([k, v] for k, v in G.items() if v > 1), key=lambda x: -x[1]))


def banner(mode, P, halt, got, S=()):
    m, safe = mins(), mode == "safe"
    P = sorted([x for x in S if x["st"] not in ("done", "skip", "off")] + list(P), key=lambda x: RANK[x["st"]])
    top = next((x for x in P if x["st"] in ("buy", "sell", "warn")), None)
    if halt and not top:
        return dict(st="goal" if halt == "win" else "halt", a="今天達標，收工" if halt == "win" else "今天停手", b=f"模擬 {got:+,} 元，不要再做")
    top = top or next((x for x in P if x["st"] in ("extra", "ready", "hold")), None)
    if top:
        st = top["st"]
        if top.get("side") == "short":
            a = dict(buy="沖賣：現在可先賣", sell="沖賣：現在買回", warn="沖賣：準備買回", hold="沖賣持有", extra="沖賣：另一個賣點")[st] + " " + top["n"]
            return dict(st=st, a=a, b=f"{fp(top['entry'])} 先賣 {top['lots']} 張，漲到 {fp(top['stop'])} 停損買回" if st in ("buy", "extra") else f"{top['do']}，現價 {fp(top['p'])}")
        a = dict(buy="現在可買", sell="現在賣出", warn="準備賣出", hold="持有", ready="準備進場", extra="另一個買點")[st] + " " + top["n"]
        if st in ("buy", "extra"):
            b = f"{fp(top['entry'])} 買 {top['lots']} 張，停損 {fp(top['stop'])}，停利 {fp(top['target'])}"
        elif st == "ready":
            b = f"{'回到' if safe else '突破'} {fp(top['entry'])} 附近才買"
        else:
            b = f"{top['do']}，現價 {fp(top['p'])}"
        return dict(st=st, a=a, b=b)
    if m < 540:
        return dict(st="idle", a="等開盤", b=f"{'09:20' if safe else '09:05'} 最早出現買點")
    end = hm(LASTS[mode] + 2)
    if m >= 540 + (LASTS[mode] + 2) * 5:
        return dict(st="idle", a="今天不再進場", b=f"{end} 後不開新單")
    return dict(st="idle", a="沒有買點", b="繼續掃描，不要硬做")


KEYS = ("s", "c", "n", "p", "pct", "entry", "stop", "target", "lots", "st", "do", "tag", "wild", "soc", "chk", "tape", "net", "at", "exit", "take", "side", "gap", "fee", "until", "max_buy", "low")


def slim(x):
    r = {k: x.get(k) for k in KEYS}
    if x.get("side") == "short":
        r["risk"], r["gain"] = round(-pnl({**x, "result": ""}, x["stop"] + dt.tick(x["stop"]))) if x["lots"] else None, None
        return r
    r["risk"], r["gain"] = (round(-pnl(x, x["stop"])), round(pnl(x, x["target"])) if x["target"] else None) if x["lots"] else (None, None)
    return r


def compose():
    R, m = {k: step_ring() if k == "ring" else step(k) for k in MODES}, mins()
    # 緊盯的名單：兩個模式的持有與候選優先，其餘給今天最強的
    strong = sorted((s for s, q in list(Q.items()) if s in U and pool_ok(s, q) and q["p"] < q["lu"]), key=lambda s: -Q[s]["p"] / Q[s]["prev"])
    HOT[:] = list(dict.fromkeys([x["s"] for x in R["aggr"][6] + R["aggr"][7] if x["st"] not in ("done", "skip", "off")] + [x["s"] for k in MODES for x in R[k][2]] + [x["s"] for k in MODES for x in R[k][3][:14]] + strong))[:46]
    modes = {}
    for k, (T, P, act, W, halt, got, S, N) in R.items():
        LAST[k] = (T, P, S)
        take = [x for x in T + S if x["take"]]
        fin = [x for x in take if x["st"] in ("done", "sell")]
        foc = next((x["s"] for x in [x for x in S if x["take"] and x["st"] != "done"] + P + take if x["s"] in M), None) or next((s for s in HOT if s in M), None)
        modes[k] = dict(ban=banner(k, P, halt, got, S), can=bool(540 <= m < 540 + (LASTS[k] + 2) * 5 and not halt), shorts=[slim(x) for x in S + N][:8], picks=[slim(x) for x in P], trades=[slim(x) for x in sorted(take, key=lambda x: -x["slot"])][:12], skipped=len(T + S) - len(take),
                        pool=len({x["s"] for x in T + W}) if k == "ring" else sum(md == k for md, _ in list(EV)), pnl=dict(fee=sum(x["fee"] for x in take), short=sum(x["net"] for x in S if x["take"]), ns=sum(x["take"] for x in S), total=sum(x["net"] for x in take), n=len(take), fin=len(fin), win=sum(x["net"] > 0 for x in fin)),
                        chart=chart(foc, T, P, S) if foc else None, chk=[n for _, n in CHECKS[k]])
    iq, qs, live = Q.get("^TWII"), [Q[s] for s in ORDER if s in Q], None if META["replay"] else time.time()
    kv = [v[0] for v in list(KV.values())]
    seen = lambda S: [dict(c=U[s]["c"], n=U[s]["n"], s=s, pct=round((Q[s]["p"] / Q[s]["prev"] - 1) * 100, 1), v=KV.get(s, ("wait", "—"))) for s in S if s in Q and s in U]
    hitk = sorted((s for s in list(KV) if KV[s][0] in ("brk", "pump", "dump", "new") and s in Q and Q[s]["val"] >= MIN_VAL), key=lambda s: (("brk", "pump", "dump", "new").index(KV[s][0]), -Q[s]["val"]))
    return dict(clock=now().strftime("%H:%M:%S") if str(datetime.now(dt.TST).date()) == META["day"] else f"{int(META['day'][5:7])}/{int(META['day'][8:])} 收盤", day=META["day"], replay=META["replay"], meta=META, rule=RULE, srule=SHORT_RULE, nfade=len(FADE), min=mins(), goal=GOAL, modes=modes, open=540 <= m < 810,
                idx=dict(p=iq["p"], pct=round((iq["p"] / iq["prev"] - 1) * 100, 2)) if iq else None,
                scan=dict(round=SCAN["kround"], done=SCAN["done"], took=SCAN.get("took"), total=len(ORDER), hot=len(HOT), up=sum(q["p"] > q["prev"] for q in qs), dn=sum(q["p"] < q["prev"] for q in qs),
                          lu=sum(q["p"] >= q["lu"] for q in qs), rest=max(0, round(GATE["until"] - time.time())), kage=round(live - SCAN["kat"]) if live and SCAN["kat"] else None,
                          age=round(live - SCAN["last"]) if live and SCAN["last"] else None, hage=round(live - SCAN["hot_at"]) if live and SCAN["hot_at"] else None),
                now=seen(ORDER[SCAN["beam"][0]:SCAN["beam"][1] + 1]), khit=seen(hitk[:12]), kstat={k: kv.count(k) for k in ("brk", "new", "pump", "up", "dn", "wick", "dump")},
                wild=wild_rows(), hot=hot_rows(), nwild=sum(wild(v) for v in WILD.values()), soc=dict(at=SOC["at"], err=SOC["err"]), log=list(LOG)[-24:][::-1])


WARM = dict(on=False, t0=0.0, ok=0.0)                     # 盤中重開：資料還沒齊就算，賺賠和買賣點會是錯的（2026-12-29）


def warming():
    """第一輪 K 線和候選股的歷史量都到齊才開始算；最多等 4 分鐘，不能一直不顯示"""
    t = time.time()
    ready = bool(WARM["on"] and SCAN["kround"] >= 1 and MK and not any(s in U and s not in HIST and (pool_ok(s, q) or pool_safe(s, q)) for s, q in list(Q.items())))
    WARM["ok"] = (WARM["ok"] or t) if ready else 0.0          # 要連續齊全 20 秒，等大盤和最後幾檔算完
    if t - WARM["t0"] > 240 or WARM["ok"] and t - WARM["ok"] >= 20:
        WARM["on"] = False
    return WARM["on"]


def compute_loop():
    while not META["day"]:
        time.sleep(.5)
    WARM.update(on=not META["replay"] and mins() >= 541, t0=time.time())
    while warming():
        SCAN["stage"] = "整理今天的資料，約 1 分鐘，先不要進出場"
        time.sleep(.5)
    while True:
        a = time.time()
        try:
            s = compose()
            with LOCK:
                STATE.clear()
                STATE.update(s, made=time.time())
        except Exception:
            traceback.print_exc()
        time.sleep(max(.05, 1 - (time.time() - a)))


# ── 存檔與回放 ────────────────────────────────────────────────────────────────
def save_day():
    f = os.path.join(DATA, f"day_{META['day']}.json.gz")
    j = dict(meta=META, U=U, order=ORDER, M=M, Q=Q, hist={s: {**h, "base": [float(v) for v in h["base"]]} if h else None for s, h in HIST.items()}, wild=WILD, soc=SOC)
    with gzip.open(f + ".tmp", "wt", encoding="utf-8") as z:
        json.dump(j, z, ensure_ascii=False)
    os.replace(f + ".tmp", f)
    log("sys", f"今天的資料已存檔（{len(M)} 檔 K 線），可以回放")


def saver_loop():
    saved = 0
    while True:
        m = mins()
        if not FADE:
            fade_load()
        if session() != META["day"]:            # 換日：08:30 後重開，重新抓名單
            os.execv(sys.executable, [sys.executable, "-W", "ignore"] + sys.argv)
        if SCAN["kround"] > saved and (m >= 818 or SCAN["kround"] - saved >= 2):   # 盤中每幾輪存一次，收盤後存最後一份
            try:
                save_day(); saved = SCAN["kround"] if m < 818 else 10 ** 6
            except Exception:
                traceback.print_exc()
        time.sleep(5)


def replay(day, at, speed):
    fs = sorted(f for f in os.listdir(DATA) if f.startswith("day_") and f.endswith(".gz"))
    f = f"day_{day}.json.gz" if day else fs[-1]
    J = json.load(gzip.open(os.path.join(DATA, f), "rt", encoding="utf-8"))
    META.update(J["meta"], replay=True, speed=speed, bar=J.get("bar", 1)); U.update(J["U"]); ORDER.extend(J["order"]); IDX.update({s: i for i, s in enumerate(ORDER)})
    HIST.update({s: {**h, "base": np.array(h["base"])} if h else None for s, h in J["hist"].items()}); WILD.update(J["wild"]); SOC.update(J["soc"])
    fade_load()
    d = date.fromisoformat(META["day"])
    h, mi = map(int, at.split(":"))
    CLOCK[0] = datetime(d.year, d.month, d.day, h, mi, 0, tzinfo=dt.TST)
    full, QF = J["M"], J["Q"]
    SCAN.update(stage="回放", round=1)

    def run():
        last = -99
        while True:
            t = CLOCK[0]; k = mins(t) - 540
            if k != last:
                last = k
                order = [s for s in full if s in QF]
                for n, s in enumerate(order):
                    m = [r for r in full[s] if r[0] < k]            # 只給已經走完的分鐘，不偷看後面
                    if not m:
                        continue
                    q, c = QF[s], m[-1][4]
                    v, val = sum(r[5] for r in m), sum(r[4] * r[5] for r in m) / 1000
                    old = Q.get(s)
                    Q[s] = {**q, "p": c, "vol": v, "val": val, "hi": max(r[2] for r in m), "op": m[0][1], "today": True, "at": t.timestamp(), "seen": t.timestamp(), "i": None, "o": None}
                    if s in U:
                        TAPE[s].append((t.timestamp(), c, v, None, None))
                    M[s] = m
                    nx = [r for r in full[s] if r[0] >= k and r[0] // 5 == k // 5][:1]
                    put_bars(s, m + ([[k, nx[0][1], nx[0][1], nx[0][1], nx[0][1], 0]] if nx else []), t.timestamp())   # 正在走的那分鐘只知道開盤價
                SCAN["kround"] += 1
            i = int(time.time() / 1.6) % ((len(ORDER) - 1) // 80 + 1)
            SCAN.update(beam=[i * 80, min(i * 80 + 79, len(ORDER) - 1)], done=min((i + 1) * 80, len(ORDER)))
            time.sleep(.3)
            if mins(CLOCK[0]) < 816:
                CLOCK[0] += timedelta(seconds=.3 * META["speed"])
    threading.Thread(target=run, daemon=True).start()


def live():
    while not META["day"]:
        try:
            META["day"] = session()
        except Exception as e:
            traceback.print_exc(); time.sleep(20)
    t = now()
    f = os.path.join(DATA, f"universe_{META['day']}.json")
    while not U:
        try:
            if not os.path.exists(f):
                mac_list(f)
            if os.path.exists(f):
                j = json.load(open(f)); META.update(j["meta"]); U.update(j["U"])
            else:
                U.update(build(t.date()))
                json.dump(dict(meta={k: META[k] for k in ("elig_tw", "elig_otc", "notice")}, U=U), open(f, "w"), ensure_ascii=False)
        except Exception as e:
            traceback.print_exc(); SCAN["stage"] = "今天的名單還沒送到，電腦 08:50 開機後約 2 分鐘會好"; log("err", SCAN["stage"]); time.sleep(20)
    ORDER.extend(sorted(U)); IDX.update({s: i for i, s in enumerate(ORDER)})
    fade_load()
    log("sys", f"名單好了：{len(ORDER)} 檔，{sum(u['el'] for u in U.values())} 檔可當沖，{sum(bool(u['blk']) for u in U.values())} 檔處置或快處置")
    f = os.path.join(DATA, f"day_{META['day']}.json.gz")
    if os.path.exists(f):
        J = json.load(gzip.open(f, "rt", encoding="utf-8"))
        M.update(J["M"]); HIST.update({s: {**h, "base": np.array(h["base"])} for s, h in J["hist"].items() if h})
        for s, m in J["M"].items():
            B[s] = five(m)
            if s in U:                                          # 大盤不是股票
                KV[s] = verdict(B[s])
    SCAN["stage"] = "掃描中"
    for g in (hot_loop, bars_loop, hist_loop, wild_load, social_loop, saver_loop):
        threading.Thread(target=g, daemon=True).start()


class App(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def out(self, body, kind="application/json"):
        b = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=lambda o: o.item() if isinstance(o, np.generic) else str(o)).encode()
        self.send_response(200)
        for k, v in (("Content-Type", kind + "; charset=utf-8"), ("Cache-Control", "no-store"), ("Content-Length", str(len(b)))):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/":
                return self.out(open(os.path.join(HERE, "web", "index.html"), "rb").read(), "text/html")
            if u.path == "/api/state":
                with LOCK:
                    s = dict(STATE)
                if not s:
                    return self.out(dict(boot=SCAN["stage"], log=list(LOG)[::-1]))
                f, md = q.get("focus"), q.get("mode") if q.get("mode") in MODES else "aggr"
                if f in U and f in Q and f in M:                    # 使用者點了哪一檔，K 線就換成那一檔
                    s["modes"] = {**s["modes"], md: {**s["modes"][md], "chart": chart(f, *LAST[md])}}
                s["late"] = round(time.time() - s["made"], 1)
                return self.out(s)
            self.send_error(404)
        except BrokenPipeError:
            pass
        except Exception as e:
            traceback.print_exc(); self.out({"error": str(e)})


if __name__ == "__main__":
    A = argparse.ArgumentParser(); A.add_argument("--replay", nargs="?", const="", default=None); A.add_argument("--at", default="09:00"); A.add_argument("--speed", type=float, default=1)
    A.add_argument("--port", type=int, default=PORT); A.add_argument("--quiet", action="store_true", help="不跳 Mac 通知"); A.add_argument("--phone", type=int, default=0, help="手機版的埠號，0 是不開")
    ARGS = A.parse_args()
    os.makedirs(DATA, exist_ok=True)
    if ARGS.replay is not None:
        replay(ARGS.replay, ARGS.at, ARGS.speed)
    else:
        threading.Thread(target=live, daemon=True).start()
    threading.Thread(target=compute_loop, daemon=True).start()
    open(os.path.join(DATA, "pid"), "w").write(str(os.getpid()))
    print(f"http://127.0.0.1:{ARGS.port}", "回放" if META["replay"] else "盤中", flush=True)
    if ARGS.phone:
        import phone
        phone.serve(App, ARGS.phone)
    ThreadingHTTPServer(("127.0.0.1", ARGS.port), App).serve_forever()

# cloud build 2026-12-31 ring
