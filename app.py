# -*- coding: utf-8 -*-
"""波段操作台（Derek 2026-12-29：取代舊的波段/當沖交易系統）。舊頁面在 ?old=1（old_app.py）"""
import os
import runpy

import streamlit as st

if st.query_params.get("old") == "1":
    runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "old_app.py"), run_name="__main__")
else:
    st.set_page_config(page_title="波段操作台", page_icon="📊", layout="wide", initial_sidebar_state="collapsed")
    from swingdesk import view
    view.render()
