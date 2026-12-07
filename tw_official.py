"""
台股官方公開資料 + 流動性 / 連動計算（三個 App 共用；兩個 repo 各放一份，內容保持一致）

來源（皆免金鑰，全表一次抓回再用代號篩）：
  證交所 openapi.twse.com.tw  : BWIBBU_ALL 本益比/殖利率/淨值比、announcement/notice 注意股、
                                announcement/punish 處置股、TWT48U_ALL 除權息預告
  櫃買中心 tpex.org.tw/openapi : tpex_mainboard_peratio_analysis、tpex_trading_warning_information、
                                tpex_disposal_information、tpex_exright_prepost

做法比照 master_lenses：本機早安精選排程（run_morning_picks.sh）產生 data/official_flags.json 推上
GitHub，App 讀本機檔或 raw.githubusercontent；兩者都拿不到才現場抓（雲端主機在國外，不保證抓得到）。

全部只顯示，不改分數或排序。

  python tw_official.py --output data/official_flags.json
"""
import argparse
import json
import os
import re
import statistics
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone

TWSE = "https://openapi.twse.com.tw/v1"
TPEX = "https://www.tpex.org.tw/openapi/v1"
RAW_URL = "https://raw.githubusercontent.com/dccwustr/Taiwan-Stock-app/main/data/official_flags.json"
OUT_PATH = os.path.join("data", "official_flags.json")
TST = timezone(timedelta(hours=8))

# 處置股撮合間隔：以公告內文為準（例：第一次處置約每 2 分鐘、再次處置間隔更長）
_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
           "二十": 20, "三十": 30, "六十": 60}


# ── 解析小工具 ────────────────────────────────────────────────────────────────
# 證交所 / 櫃買官方產業別（同 flow_core.INDUSTRY；同類股估值比較用這個分組）
INDUSTRY = {
    "01": "水泥", "02": "食品", "03": "塑膠", "04": "紡織纖維", "05": "電機機械",
    "06": "電器電纜", "08": "玻璃陶瓷", "09": "造紙", "10": "鋼鐵", "11": "橡膠",
    "12": "汽車", "14": "建材營造", "15": "航運", "16": "觀光餐旅", "17": "金融保險",
    "18": "貿易百貨", "19": "綜合", "20": "其他", "21": "化學", "22": "生技醫療",
    "23": "油電燃氣", "24": "半導體", "25": "電腦週邊", "26": "光電", "27": "通信網路",
    "28": "電子零組件", "29": "電子通路", "30": "資訊服務", "31": "其他電子",
    "32": "文化創意", "33": "農業科技", "34": "電子商務", "35": "綠能環保",
    "36": "數位雲端", "37": "運動休閒", "38": "居家生活",
}


def _num(v):
    """'1,234.5' → 1234.5；空字串、'-'、'－'、'N/A' → None"""
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "-", "－", "--", "N/A", "NA"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def roc_to_date(s):
    """民國日期 → date。支援 1151204、115/12/04、115-12-04；西元 20261204 也接受。"""
    if not s:
        return None
    s = str(s).strip()
    m = re.fullmatch(r"(\d{2,3})[/\-.](\d{1,2})[/\-.](\d{1,2})", s)
    if m:
        y, mo, d = int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3))
    elif re.fullmatch(r"\d{8}", s) and s[:2] in ("19", "20"):
        y, mo, d = int(s[:4]), int(s[4:6]), int(s[6:])
    elif re.fullmatch(r"\d{7}", s):
        y, mo, d = int(s[:3]) + 1911, int(s[3:5]), int(s[5:])
    else:
        return None
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def parse_period(s):
    """'115/12/04～115/12/10' 或 '1151204~1151210' → (date, date)；解析失敗 → (None, None)"""
    if not s:
        return None, None
    parts = [p for p in re.split(r"\s*[～~〜\-－至]\s*", str(s).strip()) if p]
    if len(parts) != 2:
        return None, None
    return roc_to_date(parts[0]), roc_to_date(parts[1])


def match_interval(text):
    """從處置內文抓撮合間隔（分鐘）；找不到 → None"""
    if not text:
        return None
    m = re.search(r"每\s*([0-9０-９]+|[一二三四五六七八九十]+)\s*分鐘", text)
    if not m:
        return None
    tok = m.group(1).translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    return int(tok) if tok.isdigit() else _CN_NUM.get(tok)


def code_of(ticker):
    """'2330.TW' / '6488.TWO' / '2330' → '2330'"""
    return str(ticker).split(".")[0].strip()


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    if not isinstance(data, list):
        raise ValueError("回應不是陣列")
    return data


# ── 抓取 ──────────────────────────────────────────────────────────────────────
def fetch_official(today=None, getter=_get):
    """抓全部官方表，回傳 {generated_at, today, sources, stocks{code: {...}}}。
    個別來源失敗只記在 sources，不中斷其他來源。"""
    today = today or datetime.now(TST).date()
    stocks = {}
    sources = {}

    def rec(code):
        return stocks.setdefault(code, {})

    def run(name, url, fn):
        try:
            rows = getter(url)
            n = fn(rows)
            sources[name] = n
        except Exception as e:  # 單一來源失敗不影響其他
            sources[name] = f"error: {type(e).__name__}: {e}"[:160]

    # 估值（上市 / 上櫃）
    def _val_twse(rows):
        n = 0
        for r in rows:
            c = (r.get("Code") or "").strip()
            if not c:
                continue
            rec(c)["val"] = {"pe": _num(r.get("PEratio")), "dy": _num(r.get("DividendYield")),
                             "pb": _num(r.get("PBratio")), "mkt": "上市",
                             "date": str(roc_to_date(r.get("Date")) or "")}
            n += 1
        return n

    def _val_tpex(rows):
        n = 0
        for r in rows:
            c = (r.get("SecuritiesCompanyCode") or "").strip()
            if not c:
                continue
            rec(c)["val"] = {"pe": _num(r.get("PriceEarningRatio")), "dy": _num(r.get("YieldRatio")),
                             "pb": _num(r.get("PriceBookRatio")), "mkt": "上櫃",
                             "date": str(roc_to_date(r.get("Date")) or "")}
            n += 1
        return n

    # 處置股：只留還沒結束的
    def _disp(code, period, reason, measure, detail):
        s, e = parse_period(period)
        if not code or e is None or e < today:
            return False
        rec(code)["disposal"] = {"start": str(s) if s else "", "end": str(e), "reason": (reason or "").strip(),
                                 "measure": (measure or "").strip(), "interval_min": match_interval(detail)}
        return True

    def _punish(rows):
        return sum(_disp((r.get("Code") or "").strip(), r.get("DispositionPeriod"),
                         r.get("ReasonsOfDisposition"), r.get("DispositionMeasures"), r.get("Detail"))
                   for r in rows)

    def _tpex_disp(rows):
        return sum(_disp((r.get("SecuritiesCompanyCode") or "").strip(), r.get("DispositionPeriod"),
                         r.get("DispositionReasons"), "", r.get("DisposalCondition")) for r in rows)

    # 注意股：空清單時證交所會回一筆 Code='' 的佔位列
    def _notice(rows):
        n = 0
        for r in rows:
            c = (r.get("Code") or "").strip()
            if not c:
                continue
            rec(c)["attention"] = {"date": str(roc_to_date(r.get("Date")) or ""),
                                   "info": (r.get("TradingInfoForAttention") or "").strip()[:120]}
            n += 1
        return n

    def _tpex_warn(rows):
        n = 0
        for r in rows:
            c = (r.get("SecuritiesCompanyCode") or "").strip()
            if not c:
                continue
            rec(c)["attention"] = {"date": str(roc_to_date(r.get("Date")) or ""),
                                   "info": (r.get("TradingInformation") or "").strip()[:120]}
            n += 1
        return n

    # 除權息預告：只留今天以後
    def _exdiv(code, d, kind, cash):
        if not code or d is None or d < today:
            return False
        kind = (kind or "").replace("除", "").strip() or "息"
        cur = stocks.get(code, {}).get("exdiv")
        if cur and cur["date"] <= str(d):   # 保留最近的一次
            return False
        rec(code)["exdiv"] = {"date": str(d), "kind": kind, "cash": _num(cash)}
        return True

    def _twt48u(rows):
        return sum(_exdiv((r.get("Code") or "").strip(), roc_to_date(r.get("Date")),
                          r.get("Exdividend"), r.get("CashDividend")) for r in rows)

    def _tpex_ex(rows):
        return sum(_exdiv((r.get("SecuritiesCompanyCode") or "").strip(), roc_to_date(r.get("ExRrightsExDividendDate")),
                          r.get("ExRrightsExDividend"), r.get("CashDividend")) for r in rows)

    # 官方產業別（上市 t187ap03_L / 上櫃 mopsfin_t187ap03_O）
    def _ind(rows, code_key, ind_key):
        n = 0
        for r in rows:
            c = (r.get(code_key) or "").strip()
            name = INDUSTRY.get(str(r.get(ind_key, "")).strip().zfill(2))
            if c and name:
                rec(c)["ind"] = name
                n += 1
        return n

    run("twse_industry", f"{TWSE}/opendata/t187ap03_L", lambda rows: _ind(rows, "公司代號", "產業別"))
    run("tpex_industry", f"{TPEX}/mopsfin_t187ap03_O",
        lambda rows: _ind(rows, "SecuritiesCompanyCode", "SecuritiesIndustryCode"))
    run("twse_valuation", f"{TWSE}/exchangeReport/BWIBBU_ALL", _val_twse)
    run("tpex_valuation", f"{TPEX}/tpex_mainboard_peratio_analysis", _val_tpex)
    run("twse_disposal", f"{TWSE}/announcement/punish", _punish)
    run("tpex_disposal", f"{TPEX}/tpex_disposal_information", _tpex_disp)
    run("twse_attention", f"{TWSE}/announcement/notice", _notice)
    run("tpex_attention", f"{TPEX}/tpex_trading_warning_information", _tpex_warn)
    run("twse_exdiv", f"{TWSE}/exchangeReport/TWT48U_ALL", _twt48u)
    run("tpex_exdiv", f"{TPEX}/tpex_exright_prepost", _tpex_ex)

    pes = [v["val"]["pe"] for v in stocks.values() if v.get("val", {}).get("pe") and v["val"]["pe"] > 0]
    return {
        "generated_at": datetime.now(TST).isoformat(timespec="seconds"),
        "today": str(today),
        "market_pe_median": round(statistics.median(pes), 1) if pes else None,
        "sources": sources,
        "stocks": stocks,
    }


def problems(flags):
    """估值兩個來源都失敗 = 不發布；其他來源失敗只警告"""
    src = flags.get("sources", {})
    bad = [k for k, v in src.items() if isinstance(v, str)]
    fatal = all(isinstance(src.get(k), str) for k in ("twse_valuation", "tpex_valuation"))
    return bad, fatal


def _fresh(d, max_age_days):
    t = roc_to_date(str(d.get("today", "")).replace("-", ""))
    return bool(d.get("stocks")) and t is not None and (datetime.now(TST).date() - t).days <= max_age_days


def load_flags(local_path=None, url=RAW_URL, live=True, timeout=8, max_age_days=4):
    """依序：本機 JSON → GitHub raw → 現場抓。超過 max_age_days 的檔案跳過（排程停了就改抓別的來源）。
    回傳 dict（多一個 _from 欄位），全失敗回 {}；只剩舊檔時仍回舊檔（處置/除息日期在顯示時會再比對今天）。"""
    stale = None
    if local_path and os.path.exists(local_path):
        try:
            with open(local_path, encoding="utf-8") as f:
                d = json.load(f)
            if _fresh(d, max_age_days):
                d["_from"] = "file"
                return d
            stale = stale or (d if d.get("stocks") else None)
        except Exception:
            pass
    if url:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.load(r)
            if _fresh(d, max_age_days):
                d["_from"] = "github"
                return d
            stale = stale or (d if d.get("stocks") else None)
        except Exception:
            pass
    if live:
        try:
            d = fetch_official()
            if d.get("stocks"):
                d["_from"] = "live"
                return d
        except Exception:
            pass
    if stale:
        stale["_from"] = "stale"
        return stale
    return {}


# ── 單檔判讀 ──────────────────────────────────────────────────────────────────
def flags_for(ticker, flags, today=None):
    """回傳這檔股票目前有效的提醒：disposal / attention / exdiv（含 days_to），沒有就是 {}"""
    today = today or datetime.now(TST).date()
    rec = (flags or {}).get("stocks", {}).get(code_of(ticker), {})
    out = {}
    d = rec.get("disposal")
    if d:
        end = roc_to_date(d["end"].replace("-", "")) if d.get("end") else None
        start = roc_to_date(d["start"].replace("-", "")) if d.get("start") else None
        if end and end >= today:
            out["disposal"] = dict(d, active=(start is None or start <= today))
    a = rec.get("attention")
    if a:
        ad = roc_to_date(a.get("date", "").replace("-", ""))
        if ad is None or (today - ad).days <= 3:   # 注意股只看最近幾天公布的
            out["attention"] = a
    e = rec.get("exdiv")
    if e:
        ed = roc_to_date(e["date"].replace("-", ""))
        if ed and ed >= today:
            out["exdiv"] = dict(e, days_to=(ed - today).days)
    return out


def valuation_view(ticker, sector, flags, universe):
    """估值要比較（tw-stock-analysis 鐵律）：和同類股中位數、全市場中位數比，不單看一個數字。
    同類股 = 官方產業別（全市場同產業）；沒有產業別資料才退回 App 自己的 sector 分類。
    universe: {ticker: {"sector": ...}}"""
    stocks = (flags or {}).get("stocks", {})
    me = stocks.get(code_of(ticker), {})
    v = me.get("val")
    if not v:
        return {}
    ind = me.get("ind")
    if ind and ind not in ("其他", "綜合"):
        group = ind
        peers = [r.get("val", {}).get("pe") for c, r in stocks.items()
                 if r.get("ind") == ind and c != code_of(ticker) and len(c) == 4]
    else:
        group = sector
        peers = [stocks.get(code_of(t), {}).get("val", {}).get("pe") for t, m in universe.items()
                 if m.get("sector") == sector and code_of(t) != code_of(ticker)]
    peers = [p for p in peers if p and 0 < p < 300]
    med = round(statistics.median(peers), 1) if len(peers) >= 3 else None
    pe = v.get("pe")
    if not pe or pe <= 0:
        label, tone = "無本益比（虧損或剛上市）", "warn"
    elif med is None:
        label, tone = "同類股樣本不足", "neutral"
    elif pe < med * 0.8:
        label, tone = "低於同類股", "good"
    elif pe > med * 1.25:
        label, tone = "高於同類股", "warn"
    else:
        label, tone = "與同類股相近", "neutral"
    return {"pe": pe, "dy": v.get("dy"), "pb": v.get("pb"), "mkt": v.get("mkt"),
            "sector_med": med, "sector_n": len(peers), "group": group, "market_med": (flags or {}).get("market_pe_median"),
            "label": label, "tone": tone, "date": v.get("date", "")}


# ── 流動性（stock-liquidity：日均成交值 + Amihud + 平方根衝擊模型）────────────────
# 等級用新台幣日均成交值重訂（原 skill 為美元級距）
_LIQ_BANDS = [(5e9, "很高"), (1e9, "高"), (2e8, "中"), (3e7, "低"), (0, "很低")]


def liquidity_view(df, position_cost=0.0, window=20):
    """df: 日 K（Close/Volume，股數）。position_cost: 這筆預計買多少錢。
    回傳 adtv（NT$）、amihud（×1e9）、占日均成交值 %、預估衝擊（bps）、等級。"""
    try:
        d = df[["Close", "Volume"]].dropna().tail(window + 1)
    except Exception:
        return {}
    if len(d) < 10:
        return {}
    val = (d["Close"] * d["Volume"]).iloc[1:]
    ret = d["Close"].pct_change().iloc[1:]
    adtv = float(val.mean())
    if adtv <= 0:
        return {}
    am = (ret.abs() / val.where(val > 0)).dropna()
    amihud = float(am.mean() * 1e9) if len(am) else None
    sigma = float(ret.std()) if len(ret) > 2 else 0.0
    part = position_cost / adtv if position_cost > 0 else 0.0
    impact_bps = sigma * (part ** 0.5) * 1e4 if part > 0 else 0.0
    grade = next(g for th, g in _LIQ_BANDS if adtv >= th)
    return {"adtv": adtv, "amihud": amihud, "participation_pct": part * 100,
            "impact_bps": impact_bps, "grade": grade,
            "warn": grade in ("低", "很低") or part > 0.01}


# ── 連動（stock-correlation：60 日報酬相關係數 + Beta）──────────────────────────
def comove_with(ticker, others, price_data, window=60, threshold=0.75):
    """ticker 和 others（{ticker: name}）的近 window 日報酬相關係數；回傳 ≥ threshold 的 [(name, corr)]"""
    base = price_data.get(ticker)
    if base is None or len(base) < 30:
        return []
    r0 = base["Close"].pct_change().tail(window)
    out = []
    for t, name in others.items():
        if t == ticker:
            continue
        df = price_data.get(t)
        if df is None or len(df) < 30:
            continue
        r1 = df["Close"].pct_change().tail(window)
        j = r0.to_frame("a").join(r1.to_frame("b"), how="inner").dropna()
        if len(j) < 20:
            continue
        c = j["a"].corr(j["b"])
        if c == c and c >= threshold:   # c == c 排除 NaN
            out.append((name, round(float(c), 2)))
    return sorted(out, key=lambda x: -x[1])


def beta_vs(df, market_close, window=60):
    """個股對大盤的 Beta（近 window 日）；資料不足 → None"""
    try:
        r = df["Close"].pct_change().tail(window)
        m = market_close.pct_change().tail(window)
        j = r.to_frame("a").join(m.to_frame("m"), how="inner").dropna()
        if len(j) < 20 or j["m"].var() <= 0:
            return None
        return round(float(j["a"].cov(j["m"]) / j["m"].var()), 2)
    except Exception:
        return None


# ── 顯示用文字（三個 App 共用措辭）────────────────────────────────────────────
def _yi(v):
    return f"{v / 1e8:,.1f} 億" if v >= 1e8 else f"{v / 1e4:,.0f} 萬"


def flag_badges(f):
    """回傳 [(css_tone, text)]；tone: 'bad' / 'warn' / 'info'"""
    out = []
    d = f.get("disposal")
    if d:
        iv = f"・約每 {d['interval_min']} 分鐘撮合一次" if d.get("interval_min") else ""
        when = "處置中" if d.get("active") else "即將處置"
        out.append(("bad", f"⛔ {when}至 {d['end'][5:].replace('-', '/')}{iv}"))
    a = f.get("attention")
    if a:
        out.append(("warn", "⚠️ 注意股"))
    e = f.get("exdiv")
    if e and e["days_to"] <= 14:
        when = "今天" if e["days_to"] == 0 else f"{e['days_to']} 天後"
        cash = f" 現金 {round(e['cash'], 2):g} 元" if e.get("cash") else ""
        out.append(("info", f"💰 除{e['kind']} {e['date'][5:].replace('-', '/')}（{when}）{cash}"))
    return out


def flag_notes(f):
    """處置 / 除息的白話提醒，給卡片下方或持股頁"""
    notes = []
    if f.get("disposal"):
        notes.append("處置期間採人工撮合、成交慢，單筆或累計達 10 張以上要先付全額款；零股掛單成交更難，宜等處置結束")
    e = f.get("exdiv")
    if e and e["days_to"] <= 14:
        notes.append("除息日股價會扣掉股息，看起來的跌幅不是虧損；波段停損請把除息缺口算進去")
    return notes


def valuation_text(v):
    if not v:
        return ""
    pe = f"本益比 {v['pe']:.1f}x" if v.get("pe") else "本益比 —"
    if v.get("sector_med"):
        peer = f"（{v.get('group') or '同類股'}中位數 {v['sector_med']:.1f}x，{v['label']}）"
    elif v.get("market_med"):
        peer = f"（{v['label']}；全市場中位數 {v['market_med']:.1f}x）"
    else:
        peer = f"（{v['label']}）"
    dy = f"　殖利率 {v['dy']:.2f}%" if v.get("dy") else ""
    pb = f"　淨值比 {v['pb']:.2f}" if v.get("pb") else ""
    return f"{pe}{peer}{dy}{pb}"


def liquidity_text(L):
    if not L:
        return ""
    s = f"日均成交值 {_yi(L['adtv'])}（流動性{L['grade']}）"
    pp = L.get("participation_pct")
    if pp:
        s += "　建議部位占不到 0.01%" if pp < 0.01 else f"　建議部位占 {pp:.2f}%"
        if L.get("impact_bps", 0) >= 5:
            s += f"，預估滑價約 {L['impact_bps'] / 100:.2f}%"
    return s


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default=OUT_PATH)
    a = ap.parse_args(argv)
    flags = fetch_official()
    bad, fatal = problems(flags)
    for k, v in flags["sources"].items():
        print(f"  {k}: {v}")
    if fatal:
        print("FAIL: 估值來源全部失敗，不寫檔", file=sys.stderr)
        return 2
    os.makedirs(os.path.dirname(a.output) or ".", exist_ok=True)
    tmp = a.output + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(flags, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, a.output)
    print(f"wrote {a.output}: {len(flags['stocks'])} stocks" + (f"; WARN failed: {','.join(bad)}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
