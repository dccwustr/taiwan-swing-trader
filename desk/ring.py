# -*- coding: utf-8 -*-
"""圈圈：剛起漲買，先掛 +2% 停利、-2% 停損，一檔可以做很多次（Derek 2026-12-31）。掃描台和全年測試共用這一份。
買：09:05–12:30，已漲 3% 以上、在均價上、今天成交 3,000 萬以上，而且
    flat  前 15 分鐘震幅 1% 以內，這根 1 分 K 收盤突破；或
    surge 連兩根紅 K 共漲 0.5% 以上，量是前 15 分鐘平均的 3 倍。
    下一分鐘開盤買。賣掉以後才會再買同一檔。
賣：漲過買價 +2%（先掛好的停利價，最高到漲停價）、跌到買價 -2%、或 13:20。同一分鐘兩邊都碰到，算停損。"""
import numpy as np
import daytrade_live as dt

FIRST, LAST, END, STOP, GAIN, UP, VAL = 5, 210, 260, .02, .02, .03, 3e7
POS, MAXN, HALT = 600_000, 3, 20_000      # 每筆最多 60 萬、最多同時 3 檔、當天虧 2 萬就停


def signals(m, o, h, l, c, v, prev):
    vw, _ = dt.vwap_of({"s": m + 1, "o": o, "h": h, "l": l, "c": c, "v": v})
    cv, S = np.cumsum(c * v) * 1000, []
    for i in range(3, len(m)):
        if not FIRST <= m[i] <= LAST or not c[i] > vw[i] or c[i] < prev * (1 + UP) or cv[i] < VAL:
            continue
        a = np.searchsorted(m, m[i] - 15); ok = False
        if i - a >= 9 and m[i] >= 15:
            hi = h[a:i].max()
            ok = c[i] > hi and hi / l[a:i].min() - 1 <= .01
        if not ok and c[i] > o[i] and c[i - 1] > o[i - 1] and c[i] / o[i - 1] - 1 >= .005:
            a = np.searchsorted(m, m[i] - 16)
            ok = i - 1 - a >= 3 and v[i - 1:i + 1].mean() >= 3 * v[a:i - 1].mean()
        if ok:
            S.append(i)
    return S


def plan(e, lu):
    """(停損價, 停利價)"""
    return float(dt.to_tick(e * (1 - STOP))), float(min(dt.to_tick(e * (1 + GAIN), True), lu))


def rings(rows, prev, lu, done=False):
    """rows = [分鐘, 開, 高, 低, 收, 量(張)]，只能放已經走完的分鐘。done=True 表示當天已結束。
    回傳每一圈：at 買進分鐘、entry、stop、target、exit / end / why（還沒賣是 None）、new（剛出現、還沒有下一根）"""
    if len(rows) < 4:
        return []
    a = np.array(rows, float); m = a[:, 0].astype(int); o, h, l, c, v = a[:, 1:6].T; N, R, last = len(m), [], -1
    for i in signals(m, o, h, l, c, v, prev):
        if i < last:
            continue
        if i == N - 1:
            if not done and c[i] < lu * .9999:
                R.append(dict(at=int(m[i]) + 1, entry=float(c[i]), stop=plan(c[i], lu)[0], target=plan(c[i], lu)[1], exit=None, end=None, why="", new=True))
            break
        e = o[i + 1]
        if e >= lu * .9999:
            continue
        (st, tg), x, why, k = plan(e, lu), None, "", i + 1
        while k < N:
            if m[k] >= END:
                x, why = o[k] if k > i + 1 else c[k], "13:20 出場"; break
            if l[k] <= st:
                x, why = min(st, o[k]) if k > i + 1 else st, "停損賣出"; break
            if h[k] > tg or tg >= lu * .9999 and h[k] >= lu * .9999:
                x, why = tg, "停利賣出"; break
            k += 1
        if x is None and done:
            x, why, k = c[-1], "13:20 出場", N - 1
        R.append(dict(at=int(m[i + 1]), entry=float(e), stop=st, target=tg, exit=None if x is None else float(x), end=None if x is None else int(m[k]), why=why, new=False))
        if x is None:
            break
        last = k
    return R


def near(rows, prev):
    """快要突破盤整：回傳預計買點（前 15 分鐘高點上面一檔），沒有就 None"""
    if len(rows) < 12 or not 15 <= rows[-1][0] < LAST:
        return None
    k = rows[-1][0]; w = [r for r in rows if r[0] > k - 15]
    if len(w) < 9:
        return None
    hi, lo, c = max(r[2] for r in w), min(r[3] for r in w), rows[-1][4]
    vol = sum(r[5] for r in rows if r[0] >= 5); vw = sum((r[2] + r[3] + r[4]) / 3 * r[5] for r in rows if r[0] >= 5) / vol if vol else 9e9
    if hi / lo - 1 > .01 or c < hi * .997 or c < prev * (1 + UP) or c <= vw or sum(r[4] * r[5] for r in rows) * 1000 < VAL:
        return None
    return round(hi + dt.tick(hi), 2)


def lots(p):
    return int(POS // (p * 1000))
