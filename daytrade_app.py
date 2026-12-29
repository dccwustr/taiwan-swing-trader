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
    view.render()
