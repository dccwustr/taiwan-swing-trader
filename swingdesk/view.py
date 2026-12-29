# -*- coding: utf-8 -*-
"""波段操作台的雲端外殼：背景跑 server.py（只聽 127.0.0.1），每 2 秒把畫面資料送給網頁。由 tw_swing_desk/mkcloud.py 產生"""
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
PORT = int(os.environ.get("SWING_PORT", "8640"))
CSS = """<style>[data-testid="stHeader"],[data-testid="stSidebar"],[data-testid="stToolbar"],[data-testid="stStatusWidget"]{display:none!important}
.stApp{background:#0b0d0e}[data-testid="stMainBlockContainer"]{padding:0!important;max-width:none!important}[data-testid="stMain"]{overflow:hidden!important}
[data-testid="stVerticalBlock"]{gap:0!important}[data-testid="stCustomComponentV1"],iframe[title*="swing"]{display:block;width:100%!important;height:100dvh!important;border:0}
[data-stale="true"]{opacity:1!important;transition:none!important}[data-testid="stElementContainer"]:has(style){position:absolute;height:0;overflow:hidden}</style>"""
_page = components.declare_component("swing", path=os.path.join(HERE, "web"))


def _ver():
    return hashlib.md5(b"".join(open(os.path.join(HERE, f), "rb").read() for f in ("server.py",))).hexdigest()


def _stop_old():
    """換新版時，把舊版的背景程式停掉（只停自己開的 server.py）"""
    try:
        pid = int(open(os.path.join(HERE, "data", "pid")).read())
        if os.path.join(HERE, "server.py") in subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout or \
                os.path.join(HERE, "server.py").encode() in open(f"/proc/{pid}/cmdline", "rb").read():
            os.kill(pid, signal.SIGTERM)
            time.sleep(1)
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
            with open(os.path.join(HERE, "data", "server.log"), "w") as f:
                box["p"] = subprocess.Popen([sys.executable, "-W", "ignore", os.path.join(HERE, "server.py"), str(PORT)], cwd=HERE,
                                            stdout=f, stderr=subprocess.STDOUT, env=dict(os.environ, TZ="Asia/Taipei", PYTHONUNBUFFERED="1"))
                box["p"].wait()
            time.sleep(5)
    threading.Thread(target=loop, daemon=True).start()
    return box


def _get(p):
    try:
        r = requests.get(f"http://127.0.0.1:{PORT}{p}", timeout=4)
        r.raise_for_status()
        return r.json()
    except Exception:
        return None                 # 沒有新資料就不更新，15 秒後網頁會自己寫出來


@st.fragment(run_every=2)
def _live():
    k = str((st.session_state.get("swing") or {}).get("k") or "")
    _page(state=_get("/api/state"), chart=_get("/api/k/" + k) if k.isdigit() else None, key="swing", default=None)


def render():
    st.markdown(CSS, unsafe_allow_html=True)
    _runner(_ver())
    _live()
