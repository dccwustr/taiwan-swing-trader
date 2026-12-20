# -*- coding: utf-8 -*-
"""選股建議：獨立一頁，沒有側邊欄。執行：streamlit run daytrade_app.py --server.port 8510"""
import streamlit as st

st.set_page_config(page_title="選股建議", page_icon="🎯", layout="wide", initial_sidebar_state="collapsed")

import daily_view

daily_view.render()
