# -*- coding: utf-8 -*-
"""當沖掃描台的雲端外殼：背景跑 desk.py（只聽 127.0.0.1），每 2 秒把畫面資料送給網頁。由 tw_daytrade_desk/mkcloud.py 產生"""
import hashlib
import os
import signal
import subprocess
import sys
import threading
import time

import requests
import streamlit as st
import streamlit.components.v1 as components

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("DESK_PORT", "8630"))
CSS = """<style>[data-testid="stHeader"],[data-testid="stSidebar"],[data-testid="stToolbar"],[data-testid="stStatusWidget"]{display:none!important}
.stApp{background:#0b0d0e}[data-testid="stMainBlockContainer"]{padding:0!important;max-width:none!important}[data-testid="stMain"]{overflow:hidden!important}
[data-testid="stVerticalBlock"]{gap:0!important}[data-testid="stCustomComponentV1"],iframe[title*="desk"]{display:block;width:100%!important;height:100dvh!important;border:0}
[data-stale="true"]{opacity:1!important;transition:none!important}[data-testid="stElementContainer"]:has(style){position:absolute;height:0;overflow:hidden}</style>"""
_page = components.declare_component("desk", path=os.path.join(HERE, "web"))


def _ver():
    return hashlib.md5(b"".join(open(os.path.join(HERE, f), "rb").read() for f in ("desk.py", "daytrade_live.py", "disposal.py", "ring.py"))).hexdigest()


def _stop_old():
    """換新版時，把舊版的背景程式停掉（只停自己開的 desk.py）。雲端沒有 ps 指令，直接看 /proc"""
    me, pids = os.path.join(HERE, "desk.py"), []
    try:
        if os.path.isdir("/proc"):
            for d in filter(str.isdigit, os.listdir("/proc")):
                try:
                    if me.encode() in open(f"/proc/{d}/cmdline", "rb").read().split(b"\0"):
                        pids.append(int(d))
                except OSError:
                    pass
        else:
            pid = int(open(os.path.join(HERE, "data", "pid")).read())
            if me in subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout:
                pids.append(pid)
        for pid in pids:
            os.kill(pid, signal.SIGTERM)
        time.sleep(1 if pids else 0)
    except Exception:
        pass


@st.cache_resource(show_spinner=False)
def _runner(ver):
    """整個網站只開一份；中斷了自動重開"""
    os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
    _stop_old()
    box = {"p": None, "stop": False}

    def loop():
        while _ver() == ver:
            with open(os.path.join(HERE, "data", "desk.log"), "w") as f:
                box["p"] = subprocess.Popen([sys.executable, "-W", "ignore", os.path.join(HERE, "desk.py"), "--port", str(PORT), "--quiet"], cwd=HERE,
                                            stdout=f, stderr=subprocess.STDOUT, env=dict(os.environ, TZ="Asia/Taipei", PYTHONUNBUFFERED="1"))
                box["p"].wait()
            time.sleep(5)
    threading.Thread(target=loop, daemon=True).start()
    return box


def _state(v):
    try:
        r = requests.get(f"http://127.0.0.1:{PORT}/api/state", params=v, timeout=4)
        r.raise_for_status()
        return r.json()
    except Exception:
        return None                 # 沒有新資料就不更新，15 秒後網頁會自己寫「沒有回應」


@st.fragment(run_every=2)
def _live():
    v = st.session_state.get("desk") or {}
    _page(state=_state({"mode": v.get("mode") if v.get("mode") in ("ring", "aggr", "safe") else "ring", "focus": str(v.get("focus") or "")[:12]}), key="desk", default=None)


def render():
    st.markdown(CSS, unsafe_allow_html=True)
    _runner(_ver())
    _live()
