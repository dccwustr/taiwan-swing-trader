# -*- coding: utf-8 -*-
"""當沖頁的參考資訊：國際盤、台指期夜盤、公司營收／EPS／重大訊息、新聞標題。只給人看，不影響選股與買賣點。
測試（2021-01 到 2026-12，1,442 天）：美股、日韓開盤和台股『開盤跳空』相關 0.5–0.7，和『開盤後到收盤』只有 0–0.1。"""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests

import daytrade_live as dt

MACRO = re.compile(r"聯準會|Fed|FOMC|CPI|PCE|非農|關稅|出口管制|升息|降息|日銀|央行|美股|費半|輝達|台積電|美光|海力士|三星|日經|韓股")


def _json(url, **kw):
    r = requests.get(url, headers=dt.UA, timeout=12, **kw)
    r.raise_for_status()
    return r.json()


def asia(now):
    """日韓盤中（Yahoo 約延遲 15 分鐘）：[(名稱, 漲跌 %, 'HH:MM')]；今天沒開盤就不列"""
    out = []
    for s, n in (("%5EN225", "日經"), ("%5EKS11", "韓股"), ("005930.KS", "三星"), ("000660.KS", "海力士")):
        try:
            x = _json(f"https://query1.finance.yahoo.com/v8/finance/chart/{s}?range=1d&interval=5m")["chart"]["result"][0]
            c = [(t, v) for t, v in zip(x.get("timestamp") or [], x["indicators"]["quote"][0].get("close") or [])
                 if v and t <= now.timestamp()]
            d = datetime.fromtimestamp(c[-1][0], dt.TST)
            if d.date() == now.date():
                out.append((n, (c[-1][1] / x["meta"]["chartPreviousClose"] - 1) * 100, d.strftime("%H:%M")))
        except Exception:
            continue
    return out


def night_futures():
    """台指期夜盤近月：相對前一個日盤結算價的漲跌 %"""
    r = requests.post("https://mis.taifex.com.tw/futures/api/getQuoteList", headers=dt.UA, timeout=12,
                      json={"MarketType": "1", "SymbolType": "F", "KindID": "1", "CID": "TXF", "ExpireMonth": "",
                            "RowSize": "全部", "PageNo": "", "SortColumn": "", "AscDesc": "A"})
    r.raise_for_status()
    f = next(x for x in r.json()["RtData"]["QuoteList"] if re.match(r"TXF..-[FM]$", x["SymbolID"]))
    last, ref = dt._num(f["CLastPrice"]), dt._num(f["CRefPrice"])
    return (last / ref - 1) * 100 if last and ref else None


def company(codes):
    """{code: {'rev': 年增 %, 'rev_m': 月份, 'eps': 累計 EPS, 'q': 季, 'ann': [重大訊息]}}"""
    o, out = "https://openapi.twse.com.tw/v1/opendata/", {c: {"ann": []} for c in codes}
    for x in _json(o + "t187ap05_L"):
        if x["公司代號"] in out:
            out[x["公司代號"]].update(rev=dt._num(x["營業收入-去年同月增減(%)"]), rev_m=int(x["資料年月"][-2:]))
    for x in _json(o + "t187ap14_L"):
        if x["公司代號"] in out:
            out[x["公司代號"]].update(eps=dt._num(x["基本每股盈餘(元)"]), q=int(x["季別"]))
    for x in _json(o + "t187ap04_L"):
        if x["公司代號"] in out:
            d, t = x["發言日期"], x["發言時間"].zfill(6)
            out[x["公司代號"]]["ann"].append((f"{d[-4:-2]}/{d[-2:]} {t[:2]}:{t[2:4]}", "公告：" + re.sub(r"\s+", "", x["主旨 "])[:60], None))
    return out


def _news(cat, start, end, pages):
    def one(p):
        return _json(f"https://api.cnyes.com/media/api/v1/newslist/category/{cat}",
                     params={"limit": 30, "page": p, "startAt": int(start), "endAt": int(end)})["items"]
    first = one(1)
    rows = list(first["data"])
    with ThreadPoolExecutor(3) as ex:
        for x in ex.map(one, range(2, min(pages, first["last_page"]) + 1)):
            rows += x["data"]
    return [(datetime.fromtimestamp(x["publishAt"], dt.TST).strftime("%m/%d %H:%M"), x["title"].strip(),
             f"https://news.cnyes.com/news/id/{int(x['newsId'])}", [m["code"] for m in x.get("market") or []])
            for x in rows if start <= x["publishAt"] <= end]   # 來源只照「日」篩，時間要自己再濾


def about(title, name, others=()):
    """標題真的在講這家公司嗎？避開「資通」對到「資通安全」、「長榮」對到「長榮航」"""
    m = re.match(r"([^\s:：]{2,14}):", title)   # 「公司名:公告內容」是公告，只看冒號前面
    if m:
        return re.sub(r"-KY|\*|-創", "", m.group(1)) == name
    for o in others:
        if name in o and name != o:
            title = title.replace(o, "")
    return name in re.sub("資通安全|資通訊", "", title)


def _by_name(name, start, end, others):
    """用公司名查標題：補上沒有標股票代號的新聞，以及週五晚上到週末的公告"""
    x = _json("https://ess.api.cnyes.com/ess/api/v1/news/keyword", params={"q": name, "limit": 20, "page": 1})
    rows = [(n["publishAt"], re.sub(r"</?mark>", "", n["title"]).strip(), int(n["newsId"])) for n in x["data"]["items"]]
    return [(datetime.fromtimestamp(t, dt.TST).strftime("%m/%d %H:%M"), s, f"https://news.cnyes.com/news/id/{i}")
            for t, s, i in rows if start <= t <= end and about(s, name, others)]


def news(names, start, now):
    """前一交易日收盤後到現在的標題。{'world': [...], code: [...]}"""
    out, codes, end = {"world": []}, set(names), now.timestamp()
    for t, title, url, _ in _news("wd_stock", start, end, 12):
        if MACRO.search(title) and len(out["world"]) < 5:
            out["world"].append((t, title, url))
    for t, title, url, ms in _news("tw_stock", start, end, 12):
        if len(ms) <= 4:   # 標了一大串股票的是盤勢整理，不算公司消息
            for c in codes & set(ms):
                out.setdefault(c, []).append((t, title, url))
    with ThreadPoolExecutor(6) as ex:
        short = [re.sub(r"-KY|\*|-創", "", n) for n in names.values()]
        found = ex.map(lambda n: _by_name(n, start, end, short + ["長榮航", "長榮航太", "南亞科", "台塑化"]), short)
        for c, rows in zip(names, found):
            have = {x[2] for x in out.get(c, [])}
            rows = out.get(c, []) + [x for x in rows if x[2] not in have]
            if rows:
                out[c] = sorted(rows, reverse=True)
    return out


def load(names, start, now):
    """每一塊各自抓，失敗的那塊是 None，畫面要標示抓不到"""
    jobs = {"us": dt.fetch_us, "asia": lambda: asia(now), "night": night_futures,
            "co": lambda: company(list(names)), "news": lambda: news(names, start, now)}

    def run(f):
        try:
            return f()
        except Exception:
            return None
    with ThreadPoolExecutor(5) as ex:
        return dict(zip(jobs, ex.map(run, jobs.values())))
