# -*- coding: utf-8 -*-
"""當沖掃描台（Derek 2026-12-29：取代選股建議）。舊的選股名單在 ?old=1。執行：streamlit run daytrade_app.py --server.port 8510"""
import os
import sys

import streamlit as st

old = st.query_params.get("old") == "1"
st.set_page_config(page_title="選股建議" if old else "當沖掃描台", page_icon="🎯", layout="wide", initial_sidebar_state="collapsed")

if old:
    import daily_view
    daily_view.render()
else:
    from desk import view
    t = os.path.getmtime(view.__file__)
    if getattr(view, "LOADED", None) != t:          # 網站換新版時不會自己重讀這個檔
        import importlib
        view = importlib.reload(view)
        view.LOADED = t
    view.render()
