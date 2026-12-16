#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用盤中同一套規則回測近 60 個交易日的 5 分 K，結果寫到 data/daytrade_backtest.json（畫面直接讀）。
用法：python backtest_daytrade.py  （約 3 分鐘；資料只放暫存）"""
import json
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import requests

import daytrade_live as dt

POOL = 150


def get(sym, include_today=False):
    for k in range(3):
        try:
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=60d&interval=5m",
                             headers=dt.UA, timeout=20)
            r.raise_for_status()
            x = r.json()["chart"]["result"][0]
            break
        except Exception:
            time.sleep(2 + 2 * k)
    else:
        return {}
    q, days = x["indicators"]["quote"][0], {}
    today = str(dt.datetime.now(dt.TST).date())
    for k, t in enumerate(x["timestamp"]):
        d = str(dt.datetime.fromtimestamp(t, dt.TST).date())
        if d < today or include_today:
            days.setdefault(d, []).append(k)
    return {d: dt.to_5m([x["timestamp"][k] for k in ks], {f: [q[f][k] for k in ks] for f in q}, False)
            for d, ks in days.items()}


def limit_up(prev):
    return dt.to_tick(prev * 1.1)


def simulate(rule, D, days, mkts):
    rows = []
    for n in range(11, len(days)):
        d, hist = days[n], days[n - 10:n]
        p = days[n - 1]
        cand = [c for c in D if d in D[c] and all(h in D[c] and len(D[c][h]["s"]) for h in hist)
                and D[c][p]["c"][-1] <= dt.MAX_PRICE]
        cand.sort(key=lambda c: -(D[c][p]["c"] * D[c][p]["v"]).sum())
        for c in cand[:dt.TOP_N]:
            b, prev = D[c][d], D[c][p]["c"][-1]
            if len(b["s"]) < 30:
                continue
            base = np.mean([dt.cum_volume(D[c][h]) for h in hist], axis=0)
            lu, mk = limit_up(prev), mkts.get(d, {})
            if rule == "vwap":
                i = dt.first_signal(b, base, prev, lu, mk, len(b["s"]) - 1)
            elif rule == "aggr":
                i = dt.first_signal_aggr(b, base, prev, lu, len(b["s"]) - 1)
            else:
                i = None
                oh = b["h"][b["s"] < 3].max() if (b["s"] < 3).any() else 1e9
                for k in range(1, len(b["s"]) - 1):
                    s = int(b["s"][k])
                    if not dt.FIRST_SLOT <= s <= dt.LAST_SLOT or not mk.get(s):
                        continue
                    if (random.random() < 0.06) if rule == "random" else (b["c"][k] > oh >= b["c"][k - 1]):
                        i = k if b["c"][k] < lu * dt.LOCK_BUFFER else None
                        break
            if i is None:
                continue
            e = dt.to_tick(b["o"][i + 1] + dt.tick(b["o"][i + 1]), up=True)
            if rule == "aggr":
                stop, target = dt.plan_aggr(e, dt.anchor(b, i, dt.vwap_of(b)[0]), lu)
                rp = dt.AGGR["risk_pct"]
            else:
                stop, target = dt.plan(e, b["l"][max(0, i - 2):i + 1].min())
                rp = dt.RISK_PCT
            why, x, _ = dt.walk(b, i + 1, stop, target)
            if x is None:
                x, why = b["c"][-1], "time"
            rows.append((d, c, dt.net_pct(e, x), x / e - 1, why, dt.size(e, stop, rp), e, int(b["s"][i])))
    return rows


def summary(rows):
    net = np.array([r[2] for r in rows])
    by = {}
    for r in rows:
        by.setdefault(r[0], []).append(r[2])
    m = np.array([np.mean(v) for v in by.values()])
    ds = sorted(by)
    mid = ds[len(ds) // 2]
    pnl = [r[2] * r[5] * 1000 * r[6] for r in rows if r[5] > 0]
    return {"n": len(rows), "days": len(by), "win": round(100 * float((net > 0).mean()), 1),
            "net": round(100 * float(net.mean()), 2), "gross": round(100 * float(np.mean([r[3] for r in rows])), 2),
            "t": round(float(m.mean() / (m.std(ddof=1) / len(m) ** 0.5)), 1),
            "first_half": round(100 * float(np.mean([r[2] for r in rows if r[0] < mid])), 2),
            "second_half": round(100 * float(np.mean([r[2] for r in rows if r[0] >= mid])), 2),
            "avg_pnl": round(float(np.mean(pnl))) if pnl else 0, "tradable": len(pnl),
            "exits": {w: sum(r[4] == w for r in rows) for w in ("target", "stop", "time")}}


def main():
    rows = requests.get("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", headers=dt.UA, timeout=30).json()
    ok = {x["Code"] for x in requests.get("https://openapi.twse.com.tw/v1/exchangeReport/TWTB4U", headers=dt.UA, timeout=30).json()}
    pool = [(x["Code"], dt._num(x["TradeValue"]) or 0) for x in rows if len(x["Code"]) == 4 and x["Code"][0] != "0"
            and x["Code"] in ok and (dt._num(x["ClosingPrice"]) or 1e9) <= dt.MAX_PRICE * 1.4]
    codes = [c for c, _ in sorted(pool, key=lambda r: -r[1])[:POOL]]
    with ThreadPoolExecutor(3) as ex:
        D = dict(zip(codes, ex.map(lambda c: get(c + ".TW"), codes)))
    D = {c: v for c, v in D.items() if v}
    idx = get("%5ETWII")
    days = sorted(idx)
    mkts = {b: dt.market_up_map(idx[b], idx[a]["c"][-1]) for a, b in zip(days, days[1:]) if len(idx[a]["s"])}
    random.seed(1)
    res = {"generated": str(dt.datetime.now(dt.TST).date()), "from": days[11], "to": days[-1], "stocks": len(D),
           "rules": {r: summary(simulate(r, D, days, mkts)) for r in ("vwap", "aggr", "breakout", "random")}}
    print(json.dumps(res, ensure_ascii=False, indent=1))
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "daytrade_backtest.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
