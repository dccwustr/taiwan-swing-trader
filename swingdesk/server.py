"""波段操作台：只看、只算模擬，不下單。python server.py [port]；資料由 build.py 產生，報價每 10 秒向證交所抓一次。"""
import os, sys, json, time, threading, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8540
REPO = "dccwustr/taiwan-swing-trader"
F = HERE + "/data/state.json"


def pull():
    """Mac 算好的帳本（swing-state 分支）。先問最新版本，才不會讀到 GitHub 的快取"""
    import re
    g = lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=10).read()
    sha = re.search(rb"([0-9a-f]{40}) refs/heads/swing-state\n", g(f"https://github.com/{REPO}.git/info/refs?service=git-upload-pack")).group(1).decode()
    b = g(f"https://raw.githubusercontent.com/{REPO}/{sha}/state.json")
    json.loads(b)
    if not os.path.exists(F) or open(F, "rb").read() != b:
        open(F + ".tmp", "wb").write(b)
        os.replace(F + ".tmp", F)


def puller():
    while True:
        time.sleep(300)
        try:
            pull()
        except Exception as e:
            print(time.strftime("%F %T"), "state", repr(e)[:120], flush=True)


os.makedirs(HERE + "/data", exist_ok=True)
while True:
    try:
        pull()
        break
    except Exception as e:
        print("state", repr(e)[:120], flush=True)
        if os.path.exists(F):
            break
        time.sleep(10)
D, MT = json.load(open(F)), os.path.getmtime(F)
Q, META = {}, dict(at=None, err=0)


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def poll():
    U = lambda: "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?json=1&delay=0&ex_ch=" + "%7C".join(f"tse_{c}.tw" for c in list(D["S"]))
    while True:
        try:
            r = json.load(urllib.request.urlopen(urllib.request.Request(U(), headers={"User-Agent": "Mozilla/5.0"}), timeout=8))
            for x in r["msgArray"]:
                if x["c"] not in D["S"]:
                    continue
                y, z = num(x.get("y")), num(x.get("z"))
                p = z or Q.get(x["c"], {}).get("p") or num((x.get("b") or "").split("_")[0]) or D["S"][x["c"]]["prev"]
                Q[x["c"]] = dict(p=p, y=y, o=num(x.get("o")), h=num(x.get("h")), l=num(x.get("l")), v=num(x.get("v")), d=x.get("d"), t=x.get("t"))
            META.update(at=time.time(), err=0)
        except Exception as e:
            META["err"] += 1
            print(time.strftime("%F %T"), "quote", repr(e)[:120], flush=True)
            time.sleep(10)
            continue
        time.sleep(10 if time.localtime().tm_wday < 5 and "0855" <= time.strftime("%H%M") <= "1335" else 300)


def fee(v):
    return max(20, v * D["fee"])


def reload():
    """engine.py 每天更新後，不用重開就會讀到新資料"""
    global D, MT
    m = os.path.getmtime(HERE + "/data/state.json")
    if m != MT:
        D, MT = json.load(open(HERE + "/data/state.json")), m


def state():
    reload()
    out = {k: v for k, v in D.items() if k not in ("S", "cash", "bench")}
    out["S"] = {}
    val = D["cash"]
    for c, s in D["S"].items():
        q = Q.get(c, {})
        p = q.get("p") or s["prev"]
        t = {k: v for k, v in s.items() if k not in ("k", "rev")}
        t.update(p=p, day=round((p / q["y"] - 1) * 100, 2) if q.get("y") else None)
        if s.get("sh"):
            v = s["sh"] * p
            v -= fee(v) + v * D["tax"]
            t.update(net=round(v - s["cost"]), pct=round((v / s["cost"] - 1) * 100, 1))
            val += v
        out["S"][c] = t
    v = D["bench"] * out["S"]["0050"]["p"]
    out["S"]["0050"]["net"] = round(v - fee(v) - v * D["etf"] - D["invested"]) if D["invested"] else 0
    qd = Q.get("0050", {})
    out.update(net=round(val - D["invested"]), clock=time.strftime("%H:%M:%S"), today=time.strftime("%Y-%m-%d"), qday=qd.get("d"),
               age=round(time.time() - META["at"]) if META["at"] else None, err=META["err"], stale=time.time() - time.mktime(time.strptime(D["made"], "%Y-%m-%d %H:%M")) > 4 * 86400,
               open=bool(qd.get("d") == time.strftime("%Y%m%d") and "0900" <= time.strftime("%H%M") <= "1330"))
    return out


def chart(c):
    s = D["S"].get(c) or D["S"]["0050"]
    k, q = [r[:] for r in s["k"]], Q.get(s["c"], {})
    if q.get("d") and q.get("o") and q.get("p"):
        d = q["d"][4:6] + "-" + q["d"][6:]
        b = [d, q["o"], q["h"], q["l"], q["p"], int(q["v"] or 0)]
        if k[-1][0] == d:
            k[-1] = b
        else:
            k.append(b)
    return dict(c=s["c"], k=k[-120:], rev=s.get("rev"))


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/api/state":
            b, t = json.dumps(state(), ensure_ascii=False).encode(), "application/json"
        elif p.startswith("/api/k/"):
            b, t = json.dumps(chart(p[7:]), ensure_ascii=False).encode(), "application/json"
        elif p == "/":
            b, t = open(HERE + "/web/index.html", "rb").read(), "text/html"
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", t + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    open(HERE + "/data/pid", "w").write(str(os.getpid()))
    threading.Thread(target=puller, daemon=True).start()
    threading.Thread(target=poll, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
