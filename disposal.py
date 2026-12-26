# -*- coding: utf-8 -*-
"""處置股預警：數證交所每天公布的注意股紀錄，算出「再列幾次就會處置」。規則＝證交所作業要點第六條（只有第一到第八款算）。"""
import re
from datetime import date, timedelta

import requests

UA = {"User-Agent": "Mozilla/5.0"}
URL = "https://www.twse.com.tw/rwd/zh/announcement/"


def roc(s):
    y, m, d = re.findall(r"\d+", s)[:3]
    return date(int(y) + 1911, int(m), int(d))


def fetch(a, b):
    """→ ({code: {日期: {款}}}, {code: [(公布日, 起, 迄)]})。抓不到就丟錯誤，畫面要說抓不到，不能當成沒事"""
    def get(kind, x, y):
        r = requests.get(URL + kind, params={"response": "json", "startDate": f"{x:%Y%m%d}", "endDate": f"{y:%Y%m%d}"}, headers=UA, timeout=15)
        r.raise_for_status()
        j = r.json()
        if str(j.get("stat", "OK")).upper() != "OK" or not isinstance(j.get("data"), list):
            raise RuntimeError(f"{kind} 沒有資料：{j.get('stat')}")
        return j["data"]
    N, P = {}, {}
    for r in get("notice", a, b):
        N.setdefault(r[1].strip(), {}).setdefault(roc(r[5]), set()).update(re.findall(r"第([一二三四五六七八九十]+)款", r[4]))
    if not N:
        raise RuntimeError("注意股名單是空的")
    for r in get("punish", a, b):
        s, e = re.split("[～~]", r[6])
        P.setdefault(r[2].strip(), []).append((roc(r[1]), roc(s), roc(e)))
    return N, P


def state(code, N, P, days):
    """days＝已公布注意股的交易日，舊到新。回傳 None 或 dict(kind, need, streak, until, long)"""
    last, p = days[-1], sorted(P.get(code, []))
    if p and p[-1][2] > last:
        return dict(kind="in", since=p[-1][1], until=p[-1][2])
    cut = p[-1][2] if p else date(2000, 1, 1)          # 處置前與處置期間的注意紀錄不再計算
    n = {d: k for d, k in N.get(code, {}).items() if cut < d <= last}
    one = [bool({"一"} & n.get(d, set())) for d in days]
    any_ = [bool(set("一二三四五六七八") & n.get(d, set())) for d in days]

    def run(v):
        k = 0
        while k < len(v) and v[-1 - k]:
            k += 1
        return k
    def window(size, hit):
        return next((k for k in range(1, hit + 1) if sum(any_[-(size - k):]) + k >= hit), hit)
    if not any(any_[-9:]):
        return None
    s = run(any_)
    need = min(3 - run(one), 5 - s, window(10, 6), window(30, 12))
    return dict(kind="risk", need=max(need, 1), streak=s, last=max(d for d, v in zip(days, any_) if v),
                long=any("十三" in n.get(d, set()) for d in days[-4:]))


def trigger_price(closes):
    """再列注意股大概要收在多少以上：最近六日漲幅合計超過 25%（第一到第四款共同的門檻）。漲幅不夠大就回傳 None"""
    c = closes[-6:]
    if len(c) < 6:
        return None
    five = sum(b / a - 1 for a, b in zip(c, c[1:])) * 100
    return c[-1] * (1 + (25 - five) / 100) if five > 15 else None
