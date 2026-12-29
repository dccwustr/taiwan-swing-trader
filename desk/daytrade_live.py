#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
當沖即時引擎（只做多、不下單）。盤中畫面與回測共用同一套規則：signal_at() / plan() / walk()。

規則「回測均價買進」：
  大盤在昨收與當日均線之上；個股漲 >1%、曾離均價 1% 以上，回到均價附近後收紅站回，量不低於平常。
  每檔每天只取第一個訊號，09:15–11:05 之間；停損＝近 3 根低點下一檔（0.8%–2.5%），目標＝2 倍風險，13:20 前出清。
均價（VWAP）與量比都從 09:05 起算：Yahoo 歷史 5 分 K 的第一根沒有成交量，盤中照同樣口徑才可以和回測比較。
"""
import json
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import requests

TST = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
YTW = "https://tw.stock.yahoo.com/_td-stock/api/resource/"

CAPITAL = 2_000_000          # Derek 2026-12-29：本金改 200 萬（只有掃描台）
RISK_PCT = 0.015            # 與「當沖機會」頁相同：每筆最多虧本金 1.5%
FEE_DISCOUNT = 0.28          # Derek 2026-12-16：券商手續費 2.8 折 → 來回成本約 0.23%（毛利要超過 0.23% 才賺）
FEE, TAX = 0.001425 * FEE_DISCOUNT, 0.0015  # 手續費（買賣各一次）、當沖證交稅
MAX_PRICE = CAPITAL / 1000   # 零股不能當沖，至少要買得起一張
TOP_N, MIN_VALUE = 40, 1e8
RR, RVOL_MIN = 2.0, 1.0
FIRST_SLOT, LAST_SLOT, EXIT_SLOT = 3, 24, 52   # 5 分 K 編號：0 = 09:00–09:05；52 = 13:20
LOCK_BUFFER = 0.985          # 離漲停 1.5% 內不進場

# 高風險高報酬模式「追強勢突破」：不看大盤；漲 >3% 的股票創今日新高、量是平常 2 倍、站在均價上收紅。
# 停損放在均價下一檔（1.5%–4%），目標 3 倍風險（漲停價封頂），每筆最多虧 2%（本金 200 萬 → NT$40,000）。
AGGR = {"risk_pct": 0.02, "rr": 3.0, "min_up": 0.03, "rvol": 2.0, "first": 0, "last": 30, "pre": 525,
        "stop_min": 0.015, "stop_max": 0.04}


# ── 價格檔位與成本 ────────────────────────────────────────────────────────────
def tick(p):
    return 0.01 if p < 10 else 0.05 if p < 50 else 0.1 if p < 100 else 0.5 if p < 500 else 1.0 if p < 1000 else 5.0


def to_tick(p, up=False):
    t = tick(p)
    n = p / t
    return round((np.ceil(n - 1e-6) if up else np.floor(n + 1e-6)) * t, 2)


def net_pct(entry, exit_):
    """扣掉手續費與當沖證交稅後的報酬率"""
    return (exit_ * (1 - FEE - TAX) - entry * (1 + FEE)) / entry


def size(entry, stop, risk_pct=RISK_PCT):
    """回傳「張」數。單筆風險（含來回成本）與總資金兩個上限取小。0 = 風險太大或買不起。"""
    risk = -net_pct(entry, stop) * entry
    return max(0, int(min(CAPITAL * risk_pct / risk, CAPITAL / entry) // 1000)) if risk > 0 else 0


# ── 規則（回測與盤中共用）─────────────────────────────────────────────────────
def vwap_of(b):
    v = b["v"].copy()
    v[b["s"] == 0] = 0
    cv = np.cumsum(v)
    with np.errstate(divide="ignore", invalid="ignore"):
        vw = np.cumsum((b["h"] + b["l"] + b["c"]) / 3 * v) / cv
    vw[cv == 0] = np.nan
    return vw, cv


def checks(b, i, vw, cv, base, prev, mkt_up):
    """每個條件分開回傳，畫面才能顯示還缺什麼"""
    s = int(b["s"][i])
    rvol = cv[i] / base[s] if base is not None and base[s] > 0 else None
    ok = not np.isnan(vw[i])
    return {
        "market": bool(mkt_up),
        "strong": bool(b["c"][i] > prev * 1.01),
        "moved": bool(ok and i > 0 and b["h"][:i].max() > vw[i] * 1.01),
        "rising": bool(ok and vw[i] >= vw[max(0, i - 3)]),
        "volume": bool(rvol is not None and rvol >= RVOL_MIN),
        "touch": bool(ok and b["l"][i] <= vw[i] * 1.002),
        "turn": bool(ok and b["c"][i] > vw[i] and b["c"][i] > b["o"][i]),
    }, rvol


def plan(entry, low3):
    """進場價 → 停損、目標（都落在合法檔位）"""
    stop = min(low3 - tick(low3), entry * 0.992)
    stop = to_tick(max(stop, entry * 0.975))
    return stop, to_tick(entry + RR * (entry - stop))


def first_signal(b, base, prev, limit_up, mkt, n_done):
    """只看已走完的 n_done 根 K 棒。mkt: {slot: bool}。回傳第一個訊號的索引或 None"""
    vw, cv = vwap_of(b)
    for i in range(1, n_done):
        s = int(b["s"][i])
        if not FIRST_SLOT <= s <= LAST_SLOT:
            continue
        c, _ = checks(b, i, vw, cv, base, prev, mkt.get(s, False))
        if all(c.values()):
            e = b["c"][i] + tick(b["c"][i])
            return None if e >= limit_up * LOCK_BUFFER else i
    return None


def checks_aggr(b, i, vw, cv, base, prev):
    """高風險模式的條件（不看大盤）"""
    s = int(b["s"][i])
    rvol = cv[i] / base[s] if base is not None and base[s] > 0 else None
    ok = not np.isnan(vw[i])
    c = b["c"][i]
    # 第一根（09:00–09:05）沒有前高也沒有歷史量可比：改成「收在這根上 1/4」，量不檢查
    first = i == 0 and s == 0
    return {
        "strong": bool(c > prev * (1 + AGGR["min_up"])),
        "high": bool(c >= b["h"][0] - 0.25 * (b["h"][0] - b["l"][0]) if first else i > 0 and c > b["h"][:i].max()),
        "above": bool(ok and c > vw[i]) if not first else True,
        "volume": True if first else bool(rvol is not None and rvol >= AGGR["rvol"]),
        "turn": bool(c > b["o"][i]),
    }, rvol


def anchor(b, i, vw):
    """停損參考：均價；第一根還沒有均價就用這根低點"""
    return b["l"][i] if np.isnan(vw[i]) else vw[i]


def plan_aggr(entry, vwap, limit_up):
    """停損：均價下一檔，夾在 1.5%–4%；目標 3 倍風險，最多到漲停價"""
    stop = min(vwap - tick(vwap), entry * (1 - AGGR["stop_min"]))
    stop = to_tick(max(stop, entry * (1 - AGGR["stop_max"])), up=True)
    return stop, to_tick(min(entry + AGGR["rr"] * (entry - stop), limit_up))


def first_signal_aggr(b, base, prev, limit_up, n_done):
    vw, cv = vwap_of(b)
    for i in range(0, n_done):
        if not AGGR["first"] <= int(b["s"][i]) <= AGGR["last"]:
            continue
        c, _ = checks_aggr(b, i, vw, cv, base, prev)
        if all(c.values()):
            e = b["c"][i] + tick(b["c"][i])
            return i if room_ok(e, anchor(b, i, vw), limit_up) else None
    return None


def room_ok(entry, vwap, limit_up):
    """離漲停太近（賺不到 1.5 倍風險）就不做"""
    if entry >= limit_up * LOCK_BUFFER:
        return False
    stop, target = plan_aggr(entry, vwap, limit_up)
    return target - entry >= 1.5 * (entry - stop)


def walk(b, i, stop, target):
    """從第 i 根（進場那根）往後走。同一根同時碰到停損與目標時算停損。未分勝負回傳 ('open', None)"""
    for k in range(i, len(b["s"])):
        if b["s"][k] >= EXIT_SLOT:
            return "time", b["o"][k] - tick(b["o"][k]), k
        if b["l"][k] <= stop:
            x = min(stop, b["o"][k]) if k > i else stop
            return "stop", x - tick(x), k
        if b["h"][k] >= target:
            return "target", target, k
    return "open", None, len(b["s"]) - 1


def market_up_map(b, prev):
    """每根 5 分 K 收盤時，大盤是否同時高於昨收與當日平均"""
    avg = np.cumsum(b["c"]) / np.arange(1, len(b["c"]) + 1)
    return {int(s): bool(c > prev and c > a) for s, c, a in zip(b["s"], b["c"], avg)}


# ── 資料 ──────────────────────────────────────────────────────────────────────
def _num(x):
    try:
        v = float(str(x["raw"] if isinstance(x, dict) else x).replace(",", ""))
        return v if np.isfinite(v) else None
    except Exception:
        return None


def fetch_quotes(codes):
    """Yahoo 奇摩即時報價，一次全部（含加權指數）。{code: {...}}"""
    syms = ",".join([c + ".TW" for c in codes] + ["%5ETWII"])
    r = requests.get(f"{YTW}StockServices.stockList;autoRefresh=1;fields=avgPrice%2Corderbook;symbols={syms}",
                     headers=UA, timeout=4)
    r.raise_for_status()
    out = {}
    for x in r.json():
        code = "TWII" if x.get("holdingType") == "INDEX" else str(x.get("systexId") or "")
        p, prev = _num(x.get("price")), _num(x.get("regularMarketPreviousClose"))
        if not code or not p or not prev:
            continue
        try:
            at = datetime.fromisoformat(str(x["regularMarketTime"]).replace("Z", "+00:00")).timestamp()
        except Exception:
            at = None
        out[code] = {"price": p, "prev": prev, "at": at, "ask": _num(x.get("ask")), "bid": _num(x.get("bid")),
                     "limit_up": _num(x.get("limitUpPrice")), "name": x.get("symbolName", ""),
                     "in": _num(x.get("inMarket")), "out": _num(x.get("outMarket")), "src": "Yahoo 即時"}
    if not out:
        raise ValueError("Yahoo 沒有回傳報價")
    return out


def fetch_quotes_mis(codes):
    """備援：證交所 MIS（約 5–25 秒更新一次）"""
    ex = "|".join([f"tse_{c}.tw" for c in codes] + ["tse_t00.tw"])
    r = requests.get("https://mis.twse.com.tw/stock/api/getStockInfo.jsp",
                     params={"ex_ch": ex, "json": 1, "delay": 0, "_": int(time.time() * 1000)}, headers=UA, timeout=10)
    r.raise_for_status()
    first = lambda v: _num(str(v or "").split("_")[0])
    out = {}
    for x in r.json().get("msgArray", []):
        ask, bid, prev = first(x.get("a")), first(x.get("b")), _num(x.get("y"))
        p = _num(x.get("z")) or _num((x.get("trade") or {}).get("z")) or bid or ask
        if not p or not prev:
            continue
        code = "TWII" if x.get("c") == "t00" else x["c"]
        out[code] = {"price": p, "prev": prev, "at": int(x.get("tlong") or 0) / 1000 or None, "ask": ask, "bid": bid,
                     "limit_up": _num(x.get("u")), "name": x.get("n", ""), "in": None, "out": None, "src": "證交所"}
    if not out:
        raise ValueError("MIS 沒有回傳報價")
    return out


def to_5m(ts, q, end_label):
    """分 K → 5 分 K 陣列。Yahoo 奇摩分 K 標的是『結束』時間（09:01 = 09:00–09:01），國際版標『開始』時間。"""
    rows = {}
    for k, t in enumerate(ts):
        o, h, l, c = (q[f][k] for f in ("open", "high", "low", "close"))
        if c is None or o is None or h is None or l is None:
            continue
        d = datetime.fromtimestamp(t, TST)
        s = (d.hour * 60 + d.minute - 540 - (1 if end_label else 0)) // 5
        s = min(max(s, 0), 53)
        v = q["volume"][k] or 0
        if s not in rows:
            rows[s] = [o, h, l, c, v]
        else:
            r = rows[s]
            rows[s] = [r[0], max(r[1], h), min(r[2], l), c, r[4] + v]
    ks = sorted(rows)
    a = np.array([rows[s] for s in ks], dtype=float).reshape(-1, 5)
    return {"s": np.array(ks, dtype=int), "o": a[:, 0], "h": a[:, 1], "l": a[:, 2], "c": a[:, 3], "v": a[:, 4]}


def fetch_today_bars(codes):
    """今天的 5 分 K（由即時 1 分 K 合成，含正在走的那一根）。量的單位：張。只收今天的資料。"""
    syms = requests.utils.quote(json.dumps([c + ".TW" for c in codes] + ["^TWII"]), safe="")
    r = requests.get(f"{YTW}FinanceChartService.ApacLibraCharts;autoRefresh=1;symbols={syms};type=tick",
                     headers=UA, timeout=10)
    r.raise_for_status()
    today, out = datetime.now(TST).date(), {}
    for x in r.json():
        ts = x["chart"].get("timestamp") or []
        if not ts or datetime.fromtimestamp(ts[-1], TST).date() != today:
            continue
        out["TWII" if x["symbol"] == "^TWII" else x["symbol"].split(".")[0]] = \
            to_5m(ts, x["chart"]["indicators"]["quote"][0], end_label=True)
    return out


def fetch_history(code):
    """過去約一個月：每個時段的平均累積量（張，近 10 日）與 20 日均價"""
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{code}.TW?range=1mo&interval=5m",
                     headers=UA, timeout=15)
    r.raise_for_status()
    x = r.json()["chart"]["result"][0]
    q, days = x["indicators"]["quote"][0], {}
    today = datetime.now(TST).date()
    for k, t in enumerate(x["timestamp"]):
        d = datetime.fromtimestamp(t, TST).date()
        if d < today:
            days.setdefault(d, []).append(k)
    cum, closes, rng = [], [], []
    for d in sorted(days):
        ks = days[d]
        b = to_5m([x["timestamp"][k] for k in ks], {f: [q[f][k] for k in ks] for f in q}, end_label=False)
        if len(b["s"]):
            closes.append(b["c"][-1])
            cum.append(cum_volume(b))
            rng.append((b["h"].max() - b["l"].min()) / b["c"][-1])
    if len(cum) < 5:
        return None
    return {"base": np.mean(cum[-10:], axis=0) / 1000, "ma20": float(np.mean(closes[-20:])),
            "range": float(np.mean(rng[-5:]))}


def cum_volume(b):
    v = np.zeros(54)
    v[b["s"]] = b["v"]
    v[0] = 0
    return np.cumsum(v)


def build_universe(is_blocked=lambda code: False):
    """前一交易日成交金額前 40 名：可現股當沖、買得起一張、非處置／注意股。
    證交所收盤後會把這張表換成今天的，所以盤中第一次抓到的名單存檔，當天固定用同一份。"""
    today = datetime.now(TST).date()
    pin = os.path.join(tempfile.gettempdir(), f"tw_daytrade_universe_{today}.json")
    try:
        with open(pin, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        pass
    get = lambda p: requests.get("https://openapi.twse.com.tw/v1/exchangeReport/" + p, headers=UA, timeout=20).json()
    eligible = {x["Code"] for x in get("TWTB4U") if x.get("Suspension") != "Y"}
    rows = get("STOCK_DAY_ALL")
    roc = rows[0]["Date"]
    day = f"{int(roc[:-4]) + 1911}-{roc[-4:-2]}-{roc[-2:]}"
    pool, blocked = [], []
    for x in rows:
        c, close, val = x["Code"], _num(x["ClosingPrice"]), _num(x["TradeValue"]) or 0
        if len(c) != 4 or c[0] == "0" or c not in eligible or not close or close > MAX_PRICE or val < MIN_VALUE:
            continue
        (blocked if is_blocked(c) else pool).append({"code": c, "name": x["Name"], "close": close, "value": val})
    pool.sort(key=lambda r: -r["value"])
    out = {"date": day, "stocks": pool[:TOP_N], "blocked": len(blocked)}
    if day < str(today) and out["stocks"]:
        with open(pin, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
    return out


def is_trading_day(d):
    """週末與證交所公告的休市日。抓不到休市表就當開市。"""
    if d.weekday() >= 5:
        return False
    try:   # 要指定年份：openapi 那份 12 月就換成明年的，會漏掉 12/25
        rows = requests.get("https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule",
                            params={"response": "json", "date": f"{d.year}0101"}, headers=UA, timeout=10).json()["data"]
    except Exception:
        return True
    # 名稱有「交易日」的（開始／最後交易日）仍有交易
    return not any(r[0] == str(d) and "交易日" not in r[1] for r in rows)


def fetch_us():
    """美股最近一個收盤：[(名稱, 漲跌 %, 日期)]"""
    names = {"^SOX": "費半", "TSM": "台積電 ADR", "^IXIC": "那斯達克", "^GSPC": "標普 500"}
    r = requests.get("https://query1.finance.yahoo.com/v8/finance/spark",
                     params={"symbols": ",".join(names), "range": "5d", "interval": "1d"}, headers=UA, timeout=10)
    r.raise_for_status()
    out, x = [], r.json()
    for s, n in names.items():
        c = [(t, v) for t, v in zip(x[s]["timestamp"], x[s]["close"]) if v] if s in x else []
        if len(c) > 1:
            out.append((n, (c[-1][1] / c[-2][1] - 1) * 100,
                        datetime.fromtimestamp(c[-1][0], timezone(timedelta(hours=-5))).strftime("%m/%d")))
    return out


def premarket(stocks, hist, mode="safe"):
    """盤前預選：依近 5 日平均振幅排序。這只代表比較容易出現買點，不代表會漲
    （2026-10 到 12 月測試：振幅前 10 名占全部訊號 36%，隨機是 25%；但沒有任何盤前排序能挑出會賺的）。"""
    out = []
    for s in stocks:
        h = hist.get(s["code"])
        if not h:
            continue
        aggr = mode == "aggr"
        go = to_tick(s["close"] * (1 + (AGGR["min_up"] if aggr else 0.01)), up=True)
        stop, _ = plan(go, go * 0.985)   # 停損距離以 1.5% 估算張數
        lots = size(go, stop, AGGR["risk_pct"] if aggr else RISK_PCT)
        if lots:
            out.append({**s, "go": go, "range": h["range"], "above": s["close"] > h["ma20"], "lots": lots})
    return sorted(out, key=lambda r: -r["range"])


# ── 盤中狀態 ──────────────────────────────────────────────────────────────────
def slot_now(now=None):
    now = now or datetime.now(TST)
    return (now.hour * 60 + now.minute - 540) // 5


def evaluate(b, hist, prev, limit_up, mkt, cur_slot, mode="safe"):
    """單檔狀態（不含每秒報價）：有訊號就給固定的買／停損／賣與後續結果；沒有就給各條件與預估買點"""
    # 下一根已經開出來，才算這根走完：進場價（下一根開盤＋一檔）一出現就不會再變
    done = min(int((b["s"] < cur_slot).sum()), len(b["s"]) - (cur_slot < 54))
    if done < 1:
        return None
    base = hist["base"] if hist else None
    vw, cv = vwap_of(b)
    aggr = mode == "aggr"
    rp = AGGR["risk_pct"] if aggr else RISK_PCT
    i = first_signal_aggr(b, base, prev, limit_up, done) if aggr else first_signal(b, base, prev, limit_up, mkt, done)
    last = done - 1
    chk, rvol = (checks_aggr(b, last, vw, cv, base, prev) if aggr
                 else checks(b, last, vw, cv, base, prev, mkt.get(int(b["s"][last]), False)))
    out = {"checks": chk, "rvol": rvol, "vwap": None if np.isnan(vw[last]) else float(vw[last]),
           "above_ma20": bool(hist and b["c"][last] > hist["ma20"]),
           "orb_high": float(b["h"][b["s"] < 3].max()) if (b["s"] < 3).any() else None, "trade": None}
    if i is not None:
        # 訊號那根收完才看得到；用下一根開盤價加一檔進場，跟回測一樣
        filled = i + 1 < len(b["s"])
        ref = b["o"][i + 1] if filled else b["c"][i]
        entry = to_tick(ref + tick(ref), up=True)
        stop, target = (plan_aggr(entry, anchor(b, i, vw), limit_up) if aggr
                        else plan(entry, b["l"][max(0, i - 2):i + 1].min()))
        why, x, k = walk(b, i + 1, stop, target) if filled else ("open", None, i)
        out["trade"] = {"slot": int(b["s"][i]) + 1, "entry": entry, "stop": stop, "target": target, "result": why,
                        "exit": x, "exit_slot": int(b["s"][k]), "fresh": cur_slot <= b["s"][i] + 1 and why == "open",
                        "max_buy": to_tick(entry + 0.3 * (entry - stop)), "lots": size(entry, stop, rp)}
    elif aggr:
        hi, a = float(b["h"][:done].max()), float(anchor(b, last, vw))
        e = to_tick(hi + tick(hi), up=True)
        if chk["strong"] and room_ok(e, a, limit_up):   # 只列已經夠強、上面還有空間的
            stop, target = plan_aggr(e, a, limit_up)
            out["wait"] = {"entry": e, "stop": stop, "target": target, "lots": size(e, stop, rp)}
    elif out["vwap"]:
        e = to_tick(out["vwap"] + tick(out["vwap"]), up=True)
        stop, target = plan(e, e * 0.992)
        out["wait"] = {"entry": e, "stop": stop, "target": target, "lots": size(e, stop)}
    return out
