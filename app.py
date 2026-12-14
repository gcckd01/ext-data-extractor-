"""Streamlit interface:  streamlit run app.py"""
import io
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

from extdata.checks import run_checks
from extdata.core import DateRange, load_config, run_sources
from extdata.registry import SOURCES, select

st.set_page_config(page_title="MSIL external data puller", layout="wide")
st.title("MSIL external data puller")
cfg = load_config(".env")

with st.sidebar:
    st.header("Date range")
    today = date.today()
    start = st.date_input("Start", today - timedelta(days=30))
    end = st.date_input("End", today)
    st.header("Settings")
    cfg["DATA_GOV_IN_API_KEY"] = st.text_input("data.gov.in API key", cfg["DATA_GOV_IN_API_KEY"], type="password")
    cfg["DISTRICTS_FILE"] = st.text_input("Districts CSV (lgd_code,lat,lon)", cfg["DISTRICTS_FILE"])
    cfg["WORKBOOK_PATH"] = st.text_input("Workbook (.xlsx) or folder of tab CSVs", cfg["WORKBOOK_PATH"])
    cfg["INBOX_DIR"] = st.text_input("Manual inbox folder", cfg["INBOX_DIR"])
    if st.button("Test live connections"):
        with st.spinner("Probing sources from this machine..."):
            st.session_state["checks"] = pd.DataFrame(run_checks(cfg))

if "checks" in st.session_state:
    st.subheader("Connection test")
    st.dataframe(st.session_state["checks"], width="stretch", hide_index=True)

st.subheader("Sources")
cat = pd.DataFrame([{
    "run": s.tier in "ABC", "#": s.id, "source": s.name, "tier": s.tier, "kind": s.kind,
    "date range applies": s.date_aware, "terms": s.terms, "what happens": s.how} for s in SOURCES])
edited = st.data_editor(cat, hide_index=True, width="stretch", disabled=[c for c in cat.columns if c != "run"],
                        height=420)
st.caption("Tier A stable API · B fragile automatic · C manual drop-in / workbook tab · D paid, not available. "
           "'static' sources ignore the date range.")

if st.button("Run", type="primary"):
    if start > end:
        st.error("Start is after end.")
    else:
        ids = [int(r["#"]) for _, r in edited.iterrows() if r["run"]]
        log = st.empty()
        lines = []

        def prog(m):
            lines.append(m)
            log.code("\n".join(lines[-25:]))

        out, results = run_sources(select(ids), DateRange(start, end), cfg, progress=prog)
        st.session_state["out"] = str(out)
        st.session_state["results"] = pd.DataFrame([r.__dict__ for r in results])

if "results" in st.session_state:
    out = Path(st.session_state["out"])
    st.subheader("Result")
    st.write(f"Output folder: `{out}`")
    st.dataframe(st.session_state["results"], width="stretch", hide_index=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in out.iterdir():
            z.write(f, f.name)
    st.download_button("Download all as ZIP", buf.getvalue(), file_name=f"{out.name}.zip")
    pick = st.selectbox("Preview file", sorted(p.name for p in out.glob("*.csv")))
    if pick:
        st.dataframe(pd.read_csv(out / pick, nrows=200), width="stretch")
