#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
當沖每日模擬：收盤後用和頁面、回測完全相同的規則（daytrade_live.py）跑「穩健」與「開高走弱先賣」兩種模式，
把每一筆交易和每天的結果記下來，推到 GitHub 的 daytrade-sim 分支（App 的「模擬紀錄」按鈕讀這裡）。

- 已經記過的日子不會重算或改寫；漏跑的日子（Mac 睡著）下次執行時自動補上。
- 張數照頁面規則；同時持有的部位合計不超過 NT$50 萬，超過的訊號記為「資金不足」不成交。
- 名單＝前一交易日成交金額前 40 名。
- 當天收盤後執行：用和頁面相同的即時 1 分 K（合成 5 分 K）並排除處置／注意股，結果應與頁面一致（來源「當日」）。
  漏跑要回補的日子只能用 Yahoo 5 分 K 歷史，處置／注意股無法回查，價格可能差一檔（來源「回補」）。

用法：python3 daytrade_sim.py [--no-push] [--since YYYY-MM-DD]
"""
import argparse
import csv
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import requests

import backtest_daytrade as bt
import daytrade_live as dt

HERE = os.path.dirname(os.path.abspath(__file__))
PUB = os.path.expanduser("~/.stock_picks/daytrade-sim-pub")   # daytrade-sim 分支的工作目錄
BRANCH = "daytrade-sim"
STATE = os.path.expanduser("~/.stock_picks/daytrade_sim_state")   # 每天早上存下頁面用的名單
FIRST_DAY = "2026-12-17"   # 紀錄從這天開始（Derek 2026-12-16：之前的回補紀錄全部清掉）
TRADE_COLS = ["date", "mode", "code", "name", "buy_time", "buy", "stop", "target", "sell_time", "sell",
              "result", "lots", "cost", "pnl", "pnl_pct", "note", "source"]
DAY_COLS = ["date", "mode", "signals", "trades", "wins", "pnl", "cum_pnl"]
RESULT = {"target": "到賣點", "stop": "停損", "time": "13:20 出清", "cover": "13:20 買回", "locked": "漲停買不回"}
# 開盤價買（Derek 2026-12-17，只記模擬、不上選股頁）：開盤價比昨收高 ≥3%、離漲停 1.5% 以上，
# 09:00 用開盤價買（假設全部成交）；停損 / 目標照高風險規則（停損以開盤價計 1.5%，目標 3 倍風險、漲停封頂），13:20 出清。
# 單檔最多用資本 30%（CLAUDE.md 規則 3），依名單順序（成交金額大的先）分配資金。
OPEN_GAP, OPEN_CAP = 0.03, 0.30
RUN_MODES = ("safe", "fade")   # Derek 2026-12-20：停用 aggr、open（舊紀錄保留），加入 fade


# 開高走弱先賣（2026-12-19，只記模擬）：開盤比昨收高 ≥3%、第一根 5 分 K 收黑，09:05 先賣出、之後買回。
# 只做一檔跳動 ≤0.2% 的股票（跳動太貴會吃掉獲利）；停損＝第一根高點上一檔（1%–4%），沒停損就 13:20 買回。
# 每檔最多資本 30%、每筆最多虧 2%，開高最多的先分配。3.5 年測試 614 筆平均 +0.29%，t 1.4：證據不足，先累積紀錄。
FADE_GAP, FADE_TICK, FADE_SLOT = 0.03, 0.002, 1
FADE_FIRST = "2026-12-21"   # 正式紀錄從這天開始，不回補更早的日子（只有一天的好成績會誤導）


def hm(slot):
    m = 540 + int(slot) * 5
    return f"{m // 60:02d}:{m % 60:02d}"


def git(*a, cwd=PUB):
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, timeout=120)


def ensure_pub():
    if os.path.isdir(os.path.join(PUB, ".git")) or os.path.isfile(os.path.join(PUB, ".git")):
        git("pull", "-q", "--ff-only", "origin", BRANCH)
        return
    git("fetch", "-q", "origin", cwd=HERE)
    if git("ls-remote", "--exit-code", "--heads", "origin", BRANCH, cwd=HERE).returncode == 0:
        r = git("worktree", "add", PUB, BRANCH, cwd=HERE)
    else:
        r = git("worktree", "add", "--orphan", "-b", BRANCH, PUB, cwd=HERE)
    if r.returncode:
        raise RuntimeError("worktree: " + r.stderr)
    os.makedirs(os.path.join(PUB, "sim"), exist_ok=True)


def read(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write(path, cols, rows):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def load_data():
    rows = requests.get("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", headers=dt.UA, timeout=30).json()
    ok = {x["Code"] for x in requests.get("https://openapi.twse.com.tw/v1/exchangeReport/TWTB4U", headers=dt.UA, timeout=30).json()}
    names = {x["Code"]: x["Name"] for x in rows}
    pool = [(x["Code"], dt._num(x["TradeValue"]) or 0) for x in rows if len(x["Code"]) == 4 and x["Code"][0] != "0"
            and x["Code"] in ok and (dt._num(x["ClosingPrice"]) or 1e9) <= dt.MAX_PRICE * 1.4]
    codes = [c for c, _ in sorted(pool, key=lambda r: -r[1])[:bt.POOL]]
    with ThreadPoolExecutor(3) as ex:
        D = dict(zip(codes, ex.map(lambda c: bt.get(c + ".TW", True), codes)))
    D = {c: v for c, v in D.items() if v}
    idx = bt.get("%5ETWII", True)
    if len(D) < bt.POOL * 0.8 or not idx:
        raise RuntimeError(f"Yahoo 資料不足（{len(D)} 檔），稍後再跑")
    return D, idx, names


def blocked_today():
    """今天的處置／注意股（和頁面同一份官方表）"""
    import tw_official as off
    fl = off.fetch_official()
    src = fl.get("sources", {})
    if any(isinstance(src.get(k), str) for k in ("twse_disposal", "twse_attention")):
        raise RuntimeError("處置／注意股名單抓不到")
    return lambda c: bool({"disposal", "attention"} & set(off.flags_for(c + ".TW", fl)))


def pinned(d):
    try:
        with open(os.path.join(STATE, f"universe_{d}.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def publish_universe(d, uni):
    """把今天的名單推到 daytrade-sim 分支（sim/universe.json），沖賣頁直接讀，不用在雲端主機逐一抓證交所（會卡好幾分鐘）"""
    ensure_pub()
    path = os.path.join(PUB, "sim", "universe.json")
    try:
        with open(path, encoding="utf-8") as f:
            if json.load(f).get("day") == d:
                return
    except Exception:
        pass
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"day": d, **uni}, f, ensure_ascii=False)
    git("add", "sim/universe.json")
    git("commit", "-q", "-m", f"universe {d}")
    r = git("push", "-q", "origin", BRANCH)
    if r.returncode:
        raise RuntimeError("universe push failed: " + r.stderr)
    print(f"published universe for {d}")


def pin_universe():
    """08:50 執行：存下頁面今天用的名單（收盤後證交所會換成今天的表，就查不到了），並推上 GitHub 給沖賣頁用"""
    d = str(dt.datetime.now(dt.TST).date())
    if pinned(d):
        print("already pinned")
        return publish_universe(d, pinned(d))
    uni = dt.build_universe(blocked_today())
    if uni["date"] >= d:
        raise RuntimeError("證交所的表已經換成今天的，太晚了")
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, f"universe_{d}.json"), "w", encoding="utf-8") as f:
        json.dump(uni, f, ensure_ascii=False)
    print(f"pinned {len(uni['stocks'])} stocks for {d}")
    publish_universe(d, uni)


def signals_for_day(mode, d, D, days, mkts, idx, live=False):
    """與 backtest_daytrade.simulate 相同，但只算一天、回傳完整明細。
    live=True：今天的 K 棒改用頁面同一個即時來源，並排除處置／注意股"""
    n = days.index(d)
    hist, p = days[n - 10:n], days[n - 1]
    cand = [c for c in D if d in D[c] and all(h in D[c] and len(D[c][h]["s"]) for h in hist)
            and D[c][p]["c"][-1] <= dt.MAX_PRICE]
    cand.sort(key=lambda c: -(D[c][p]["c"] * D[c][p]["v"]).sum())
    if live:
        pin = pinned(d)
        if pin:
            cand = [x["code"] for x in pin["stocks"]]
            for c in [c for c in cand if c not in D]:
                D[c] = bt.get(c + ".TW", True)
            cand = [c for c in cand if D.get(c) and all(h in D[c] and len(D[c][h]["s"]) for h in hist)]
        else:
            bad = blocked_today()
            cand = [c for c in cand if not bad(c)]
        cand = cand[:dt.TOP_N]
        B, Q = dt.fetch_today_bars(cand), dt.fetch_quotes(cand)
        mkts = {**mkts, d: dt.market_up_map(B["TWII"], Q["TWII"]["prev"])}
    cand = cand[:dt.TOP_N]
    if mode == "open":
        return open_signals(cand, D, d, p, B if live else None, Q if live else None)
    if mode == "fade":
        # 早上存的名單已排除暫停先賣後買的股票；沒有名單或回補時才查證交所每日表
        bad = (lambda c: False) if live and pinned(d) else no_short(d)
        return fade_signals([c for c in cand if not bad(c)], D, d, p, B if live else None, Q if live else None)
    out = []
    for c in cand:
        if live:
            b, q = B.get(c), Q.get(c)
            if not q:
                continue
            prev, lu = q["prev"], q["limit_up"] or bt.limit_up(q["prev"])
        else:
            b, prev = D[c][d], D[c][p]["c"][-1]
            lu = bt.limit_up(prev)
        if b is None or len(b["s"]) < 30:
            continue
        base = np.mean([dt.cum_volume(D[c][h]) for h in hist], axis=0) / (1000 if live else 1)   # 即時 K 棒的量是「張」
        if mode == "aggr":
            i = dt.first_signal_aggr(b, base, prev, lu, len(b["s"]) - 1)
        else:
            i = dt.first_signal(b, base, prev, lu, mkts.get(d, {}), len(b["s"]) - 1)
        if i is None:
            continue
        e = dt.to_tick(b["o"][i + 1] + dt.tick(b["o"][i + 1]), up=True)
        if mode == "aggr":
            stop, target = dt.plan_aggr(e, dt.anchor(b, i, dt.vwap_of(b)[0]), lu)
            rp = dt.AGGR["risk_pct"]
        else:
            stop, target = dt.plan(e, b["l"][max(0, i - 2):i + 1].min())
            rp = dt.RISK_PCT
        why, x, k = dt.walk(b, i + 1, stop, target)
        if x is None:
            why, x, k = "time", b["c"][-1], len(b["s"]) - 1
        out.append({"code": c, "buy_slot": int(b["s"][i]) + 1, "sell_slot": int(b["s"][k]),
                    "buy": e, "stop": stop, "target": target, "sell": float(x), "result": why, "lots": dt.size(e, stop, rp)})
    return sorted(out, key=lambda r: (r["buy_slot"], r["code"]))


def open_signals(cand, D, d, p, B=None, Q=None):
    """開盤價買：名單順序不重排，book() 依序分配資金"""
    out = []
    for c in cand:
        if B is not None:
            b, q = B.get(c), Q.get(c)
            if not q:
                continue
            prev, lu = q["prev"], q["limit_up"] or bt.limit_up(q["prev"])
        else:
            b, prev = D[c][d], D[c][p]["c"][-1]
            lu = bt.limit_up(prev)
        if b is None or len(b["s"]) < 30 or int(b["s"][0]) != 0:
            continue
        o = float(b["o"][0])
        if o < prev * (1 + OPEN_GAP) or o >= lu * dt.LOCK_BUFFER:
            continue
        e = dt.to_tick(o, up=True)
        stop, target = dt.plan_aggr(e, e, lu)
        why, x, k = dt.walk(b, 0, stop, target)
        if x is None:
            why, x, k = "time", b["c"][-1], len(b["s"]) - 1
        lots = min(dt.size(e, stop, dt.AGGR["risk_pct"]), int(dt.CAPITAL * OPEN_CAP / e // 1000))
        out.append({"code": c, "buy_slot": 0, "sell_slot": int(b["s"][k]), "buy": e, "stop": stop,
                    "target": target, "sell": float(x), "result": why, "lots": lots,
                    "why0": "一張超過資本 30%" if e * 1000 > dt.CAPITAL * OPEN_CAP else ""})
    return out


def short_pct(sell, cover):
    """先賣後買的淨報酬率（占賣出金額），稅和賣方手續費算在賣出那邊"""
    return (sell * (1 - dt.FEE - dt.TAX) - cover * (1 + dt.FEE)) / sell


def walk_short(b, i, stop, lu):
    """從第 i 根往後走，回傳 (原因, 買回價, K 棒索引)。整根鎖在漲停就買不回來"""
    for k in range(i, len(b["s"])):
        locked = b["l"][k] >= lu * 0.999
        if b["s"][k] >= dt.EXIT_SLOT:
            return ("locked", lu, k) if locked else ("cover", min(b["o"][k] + dt.tick(b["o"][k]), lu), k)
        if b["h"][k] >= stop and not locked:
            x = max(stop, b["o"][k]) if k > i else stop
            return "stop", min(x + dt.tick(x), lu), k
    k = len(b["s"]) - 1
    return ("locked", lu, k) if b["l"][k] >= lu * 0.999 else ("cover", b["c"][k], k)


def no_short(d):
    """那天不能當沖、或暫停先賣後買的股票：回傳判斷函式（證交所每日表，可查歷史）"""
    r = requests.get("https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U", headers=dt.UA, timeout=30,
                     params={"date": d.replace("-", ""), "selectType": "All", "response": "json"}).json()
    if r.get("date") != d.replace("-", ""):
        raise RuntimeError(f"證交所還沒有 {d} 的當沖標的表")
    rows = next(t for t in r["tables"] if t.get("fields") and t["fields"][0] == "證券代號")["data"]
    ok = {x[0].strip() for x in rows if not x[2].strip()}
    if len(ok) < 500:
        raise RuntimeError("當沖標的表不完整")
    return lambda c: c not in ok


def fade_signals(cand, D, d, p, B=None, Q=None):
    out = []
    for c in cand:
        if B is not None:
            b, q = B.get(c), Q.get(c)
            if not q:
                continue
            prev, lu = q["prev"], q["limit_up"] or bt.limit_up(q["prev"])
        else:
            b, prev = D[c][d], D[c][p]["c"][-1]
            lu = bt.limit_up(prev)
        if b is None or len(b["s"]) < 30 or int(b["s"][0]) != 0 or int(b["s"][1]) != FADE_SLOT:
            continue
        o, s0 = float(b["o"][0]), float(b["o"][1])
        if o < prev * (1 + FADE_GAP) or b["c"][0] >= o or s0 >= lu * dt.LOCK_BUFFER or dt.tick(s0) / s0 > FADE_TICK:
            continue
        stop = dt.to_tick(min(max(b["h"][0] + dt.tick(b["h"][0]), s0 * 1.01), s0 * 1.04), up=True)
        sell = round(s0 - dt.tick(s0), 2)
        why, x, k = walk_short(b, 1, stop, lu)
        risk = -short_pct(sell, stop + dt.tick(stop)) * sell
        lots = int(min(dt.CAPITAL * dt.AGGR["risk_pct"] / risk, dt.CAPITAL * OPEN_CAP / sell) // 1000)
        out.append({"code": c, "gap": o / prev - 1, "cover_slot": int(b["s"][k]), "sell": sell, "stop": stop,
                    "cover": float(x), "result": why, "lots": lots,
                    "why0": "一張超過資本 30%" if sell * 1000 > dt.CAPITAL * OPEN_CAP else "風險太大，不做"})
    return sorted(out, key=lambda r: -r["gap"])


def book_short(d, sigs, names, source):
    """09:05 同時賣出，資金一天只用一次。欄位沿用 CSV：sell＝先賣出，buy＝之後買回"""
    trades, left = [], dt.CAPITAL
    for s in sigs:
        cost = s["sell"] * s["lots"] * 1000
        note = s["why0"] if not s["lots"] else "資金不足" if cost > left else ""
        filled = not note
        left -= cost if filled else 0
        pct = short_pct(s["sell"], s["cover"]) - (0.07 if s["result"] == "locked" else 0)   # 買不回：借券費最高 7%
        trades.append({"date": d, "mode": "fade", "code": s["code"], "name": names.get(s["code"], ""),
                       "buy_time": hm(s["cover_slot"]), "buy": round(s["cover"], 2), "stop": s["stop"], "target": "",
                       "sell_time": hm(FADE_SLOT), "sell": s["sell"], "result": RESULT[s["result"]],
                       "lots": s["lots"] if filled else 0, "cost": round(cost) if filled else 0,
                       "pnl": round(pct * cost) if filled else 0, "pnl_pct": round(pct * 100, 2), "note": note,
                       "source": source})
    return trades


def book(mode, d, sigs, names, source):
    """依時間順序成交；同時持有的資金合計不超過 CAPITAL"""
    if mode == "fade":
        return book_short(d, sigs, names, source)
    trades, open_pos = [], []
    for s in sigs:
        # 開盤價買是 09:00 同時下單，同一根 K 棒賣掉的錢不能拿來買別檔
        open_pos = [(end, amt) for end, amt in open_pos if end > s["buy_slot"] or (mode == "open" and end == s["buy_slot"])]
        cost = s["buy"] * s["lots"] * 1000
        note = ""
        if not s["lots"]:
            note = s.get("why0") or "風險太大，不做"
        elif sum(a for _, a in open_pos) + cost > dt.CAPITAL:
            note = "資金不足"
        filled = not note
        if filled:
            open_pos.append((s["sell_slot"], cost))
        pct = dt.net_pct(s["buy"], s["sell"])
        trades.append({"date": d, "mode": mode, "code": s["code"], "name": names.get(s["code"], ""),
                       "buy_time": hm(s["buy_slot"]), "buy": s["buy"], "stop": s["stop"], "target": s["target"],
                       "sell_time": hm(s["sell_slot"]), "sell": round(s["sell"], 2), "result": RESULT[s["result"]],
                       "lots": s["lots"] if filled else 0, "cost": round(cost) if filled else 0,
                       "pnl": round(pct * cost) if filled else 0, "pnl_pct": round(pct * 100, 2), "note": note,
                       "source": source})
    return trades


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--since", default=FIRST_DAY)
    ap.add_argument("--pin", action="store_true", help="早上存下今天的名單")
    ap.add_argument("--modes", default=",".join(RUN_MODES), help="例如 safe,aggr,open")
    ap.add_argument("--out", help="寫到別的資料夾（mockup 用，不推送）")
    a = ap.parse_args()
    if not dt.is_trading_day(dt.datetime.now(dt.TST).date()) and (a.pin or dt.datetime.now(dt.TST).hour < 18):
        print("休市"); return
    if a.pin:
        return pin_universe()
    today = str(dt.datetime.now(dt.TST).date())
    now = dt.datetime.now(dt.TST)
    if a.out:
        a.no_push = True
        os.makedirs(a.out, exist_ok=True)
        tp, dp = os.path.join(a.out, "trades.csv"), os.path.join(a.out, "days.csv")
    else:
        ensure_pub()
        tp, dp = os.path.join(PUB, "sim", "trades.csv"), os.path.join(PUB, "sim", "days.csv")
    T, S = read(tp), read(dp)
    done = {(r["date"], r["mode"]) for r in S}

    D, idx, names = load_data()
    days = sorted(idx)
    if now.hour * 60 + now.minute < 13 * 60 + 35:      # 今天還沒收完盤，不算今天
        days = [x for x in days if x < today]
    mkts = {b: dt.market_up_map(idx[b], idx[a_]["c"][-1]) for a_, b in zip(days, days[1:]) if len(idx[a_]["s"])}
    todo = [x for x in days[10:] if x >= a.since]
    added, failed = 0, []
    for d in todo:
        for mode in a.modes.split(","):
            if (d, mode) in done or (mode == "fade" and d < FADE_FIRST and not a.out):
                continue
            live = d == today
            try:   # 一個模式失敗不影響另一個；最後仍以錯誤結束，外層會重試並通知
                tr = book(mode, d, signals_for_day(mode, d, D, days, mkts, idx, live), names, "當日" if live else "回補")
            except Exception as e:
                failed.append(f"{d} {mode}: {e!r}")
                continue
            T += tr
            got = [t for t in tr if not t["note"]]
            prev_cum = sum(int(r["pnl"]) for r in S if r["mode"] == mode)
            pnl = sum(t["pnl"] for t in got)
            S.append({"date": d, "mode": mode, "signals": len(tr), "trades": len(got),
                      "wins": sum(t["pnl"] > 0 for t in got), "pnl": pnl, "cum_pnl": prev_cum + pnl})
            added += 1
            print(f"{d} {mode}: {len(got)} trades, NT${pnl:+,}")
    if failed:
        print("FAILED", failed, file=sys.stderr)
    if not added:
        print("nothing new")
        sys.exit(1 if failed else 0)
    T.sort(key=lambda r: (r["date"], r["mode"], r["buy_time"]))
    S.sort(key=lambda r: (r["date"], r["mode"]))
    write(tp, TRADE_COLS, T)
    write(dp, DAY_COLS, S)
    if a.no_push:
        sys.exit(1 if failed else 0)
    git("add", "sim")
    git("commit", "-q", "-m", f"sim {todo[-1]}")
    r = git("push", "-q", "origin", BRANCH)
    if r.returncode:
        print("push failed:", r.stderr, file=sys.stderr)
        sys.exit(1)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
