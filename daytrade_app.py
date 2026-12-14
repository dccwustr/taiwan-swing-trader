# -*- coding: utf-8 -*-
"""當沖選股：獨立一頁，沒有側邊欄。執行：streamlit run daytrade_app.py --server.port 8510"""
import streamlit as st

st.set_page_config(page_title="當沖選股", page_icon="🎯", layout="wide", initial_sidebar_state="collapsed")

import daytrade_view
import tw_official as off

daytrade_view.render(off, "https://raw.githubusercontent.com/dccwustr/Taiwan-Stock-app/main/data/master_lenses.json")
