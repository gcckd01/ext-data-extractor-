"""Offline tests: connectors are exercised against fake HTTP responses shaped like the documented APIs.
These prove parsing / chunking / pagination / filtering logic - NOT that the live endpoints are up (use `check`)."""
import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from extdata import connectors as C
from extdata.core import Ctx, DateRange, load_config
from extdata.registry import BY_ID, SOURCES, select


class FakeHttp:
    def __init__(self, handler):
        self.handler, self.calls = handler, []

    def get_json(self, url, params=None, cache_hours=0, headers=None, verify=True):
        self.calls.append((url, dict(params or {})))
        return self.handler(url, params or {})

    def get_text(self, url, params=None, cache_hours=0, headers=None, verify=True):
        self.calls.append((url, dict(params or {})))
        return self.handler(url, params or {})


def ctx(tmp_path, http, start="2026-10-01", end="2026-10-03", sid=1, **cfg_over):
    cfg = load_config(None)
    cfg.update(OUT_DIR=str(tmp_path), CACHE_DIR=str(tmp_path / "c"), ARCHIVE_DIR=str(tmp_path / "arch"), **cfg_over)
    return Ctx(DateRange.parse(start, end), cfg, http, tmp_path, BY_ID[sid])


# ---------------------------------------------------------------- dates
def test_daterange_chunks_months():
    dr = DateRange.parse("2025-12-15", "2027-01-10")
    ch = dr.chunks(365)
    assert ch[0][0] == date(2025, 12, 15) and ch[-1][1] == date(2027, 1, 10)
    assert all((b - a).days + 1 <= 365 for a, b in ch)
    assert all(ch[i][1] + timedelta(days=1) == ch[i + 1][0] for i in range(len(ch) - 1))
    assert dr.months()[0] == (2025, 12) and dr.months()[-1] == (2027, 1) and len(dr.months()) == 14
    with pytest.raises(ValueError):
        DateRange.parse("2026-02-01", "2026-01-01")


# ---------------------------------------------------------------- NASA POWER
def test_nasa_power_parse_and_chunk(tmp_path):
    dist = tmp_path / "d.csv"
    dist.write_text("lgd_code,lat,lon\n1,28.6,77.2\n2,19.0,72.8\n")

    def handler(url, p):
        assert url.endswith("/daily/point") and p["community"] == "AG" and p["format"] == "JSON"
        days = pd.date_range(p["start"], p["end"])
        fmt = lambda v: {d.strftime("%Y%m%d"): v(i) for i, d in enumerate(days)}
        return {"properties": {"parameter": {
            "PRECTOTCORR": fmt(lambda i: -999 if i == 0 else 1.5), "T2M": fmt(lambda i: 25.0 + i)}}}

    c = ctx(tmp_path, FakeHttp(handler), "2025-12-01", "2026-12-31", DISTRICTS_FILE=str(dist),
            NASA_PARAMS="PRECTOTCORR,T2M")
    o = C.nasa_power(c)
    df = o["frames"]["nasa_power_daily_by_district"]
    assert len(c.http.calls) == 2 * len(c.dr.chunks(365))  # 2 districts x chunks
    assert set(df.lgd_code) == {1, 2} and df.date.min() == pd.Timestamp("2025-12-01")
    assert df.PRECTOTCORR.isna().sum() == 2 * 2  # -999 fill -> NaN once per chunk per district
    assert o["status"] == "ok"


def test_nasa_missing_district_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        C.nasa_power(ctx(tmp_path, FakeHttp(lambda u, p: {}), DISTRICTS_FILE=str(tmp_path / "none.csv")))


# ---------------------------------------------------------------- Agmarknet / data.gov.in
def test_agmarknet_probe_pagination_filter(tmp_path):
    data = {
        "01/10/2026": [{"State": "UP", "District": "A", "Market": "m", "Commodity": "Wheat", "Variety": "x",
                        "Grade": "FAQ", "Arrival_Date": "01/10/2026", "Min_Price": "2000", "Max_Price": "2400",
                        "Modal_Price": "2200"}] * 7 + [dict(State="UP", District="A", Market="m", Commodity="Brinjal",
                                                          Variety="x", Grade="FAQ", Arrival_Date="01/10/2026",
                                                          Min_Price="10", Max_Price="20", Modal_Price="15")],
        "02/10/2026": [],
    }

    def handler(url, p):
        val = p.get("filters[arrival_date]")  # resource only accepts lowercase field name
        if val is None:
            return {"total": 0, "records": []}
        recs = data.get(val, [])
        off, lim = int(p.get("offset", 0)), int(p["limit"])
        return {"total": len(recs), "records": recs[off:off + lim]}

    c = ctx(tmp_path, FakeHttp(handler), "2026-10-01", "2026-10-02", sid=8, DATA_GOV_IN_API_KEY="k",
            AGMARK_PAGE_SIZE=3)
    o = C.agmarknet(c)
    df = o["frames"]["agmarknet_daily_prices"]
    assert len(df) == 7 and set(df.commodity) == {"Wheat"}  # Brinjal removed by crop filter
    assert df.modal_price.dtype.kind in "if" and df.date.iloc[0] == pd.Timestamp("2026-10-01")
    assert "2 days queried, 1 with no rows" in o["message"]


def test_agmarknet_needs_key(tmp_path):
    with pytest.raises(RuntimeError, match="DATA_GOV_IN_API_KEY"):
        C.agmarknet(ctx(tmp_path, FakeHttp(lambda u, p: {}), sid=8, DATA_GOV_IN_API_KEY=""))


# ---------------------------------------------------------------- MoSPI
def test_mospi_cpi_iip_bases_and_month_filter(tmp_path):
    def handler(url, p):
        assert p["Format"] == "JSON"
        if "getCPIIndex" in url:
            rows = [{"year": y, "month": m, "state": "All India", "index": 100, "base": p["base_year"]}
                    for y in map(int, p["year"].split(",")) for m in ("December", "January", "February", "March")]
            return {"data": rows} if p["page"] == 1 else {"data": []}
        return {"data": [{"year": 2025, "month_code": m, "index": 150} for m in (1, 2, 3, 4)]}

    c = ctx(tmp_path, FakeHttp(handler), "2025-12-01", "2026-02-28", sid=25)
    o = C.mospi(c)
    cpi = o["frames"]["mospi_cpi_state_monthly"]
    bases = {(r.cpi_base_year) for r in cpi.itertuples()}
    assert bases == {"2012", "2024"}  # 2025 -> base 2012, 2026 -> base 2024
    keep = {(r.year, r.month) for r in cpi.itertuples()}
    assert (2025, "January") not in keep and (2026, "March") not in keep
    assert (2026, "February") in keep and (2025, "December") in keep
    assert "mospi_iip_monthly" in o["frames"] and o["status"] == "ok"


def test_mospi_pagination(tmp_path):
    def handler(url, p):
        return {"data": [{"year": 2026, "month_code": 1}] * (2 if p["page"] < 3 else 1)}

    c = ctx(tmp_path, FakeHttp(handler), "2026-01-01", "2026-01-31", sid=25)
    rows = C.mospi_pages(c, "/api/x", {}, limit=2)
    assert len(rows) == 5 and len(c.http.calls) == 3


# ---------------------------------------------------------------- SACHET
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Heavy Rain Warning - Kerala</title><link>https://example.org/cap/1.xml</link>
<guid>g1</guid><pubDate>Sun, 11 Oct 2026 06:30:00 +0000</pubDate><description>orange</description></item>
<item><title>Heatwave - Rajasthan</title><link>https://example.org/cap/2.xml</link>
<guid>g2</guid><pubDate>Mon, 12 Oct 2026 06:30:00 +0000</pubDate><description>red</description></item>
</channel></rss>"""
CAP = """<?xml version="1.0"?><alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">
<identifier>X1</identifier><sender>imd</sender><sent>2026-10-11T12:00:00+05:30</sent><status>Actual</status>
<info><event>Heavy Rain</event><urgency>Expected</urgency><severity>Severe</severity><certainty>Likely</certainty>
<effective>2026-10-11T12:00:00+05:30</effective><expires>2026-10-12T12:00:00+05:30</expires>
<area><areaDesc>Ernakulam</areaDesc></area><area><areaDesc>Thrissur</areaDesc></area></info></alert>"""


def test_sachet_parse_archive_and_filter(tmp_path):
    items = C.parse_rss(RSS)
    assert [i["guid"] for i in items] == ["g1", "g2"] and items[0]["published_utc"].startswith("2026-10-11T06:30")
    cap = C.parse_cap(CAP)
    assert cap["cap_severity"] == "Severe" and cap["cap_areaDesc"] == "Ernakulam | Thrissur"

    def handler(url, p):
        if "rss_india" in url:
            return RSS
        return CAP if url.endswith("/1.xml") else CAP.replace("2026-10-11T12:00:00+05:30</sent>", "2026-10-12T12:00:00+05:30</sent>")

    c = ctx(tmp_path, FakeHttp(handler), "2026-10-10", "2026-10-11", sid=18)
    o = C.sachet(c)
    sel = o["frames"]["sachet_alerts"]
    assert len(sel) == 1 and sel.iloc[0]["guid"] == "g1"  # g2 is on the 12th
    assert o["status"] == "partial"  # archive starts after the range start -> flagged, history is not recoverable
    o2 = C.sachet(c)  # second run: no duplicates in archive
    assert len(pd.read_csv(tmp_path / "arch" / "sachet_alerts.csv")) == 2 and "0 new" in o2["message"]


# ---------------------------------------------------------------- calendar rules + reference
def test_advance_tax_dates():
    d = C.advance_tax_dates(DateRange.parse("2026-01-01", "2026-12-31"))
    assert list(d.date) == [date(2026, 3, 15), date(2026, 6, 15), date(2026, 9, 15), date(2026, 12, 15)]
    assert list(d.cumulative_percent) == [100, 15, 45, 75]


def test_reference_workbook_titles_and_date_filter(tmp_path):
    xlsx = tmp_path / "wb.xlsx"
    hol = pd.DataFrame([["Festival and holiday calendar", None, None], [None, None, None],
                        ["Date", "State", "Holiday"], ["2026-10-02", "All", "Gandhi Jayanti"],
                        ["2026-11-08", "All", "Diwali"], ["2027-01-26", "All", "Republic Day"]])
    with pd.ExcelWriter(xlsx) as w:
        hol.to_excel(w, sheet_name="Festival and holiday calendar", header=False, index=False)
        pd.DataFrame([["Month", "Launch"], ["Oct 2026", "A"], ["Dec 2026", "B"]]).to_excel(
            w, sheet_name="Car launches", header=False, index=False)
    c = ctx(tmp_path, FakeHttp(lambda u, p: (_ for _ in ()).throw(RuntimeError("offline"))), "2026-10-01",
            "2026-10-31", sid=6, WORKBOOK_PATH=str(xlsx), INBOX_DIR=str(tmp_path / "inbox"))
    o = C.calendar_rules(c)  # Nager fails offline -> noted, curated tab still returned
    h = o["frames"]["festival_and_holiday_calendar"]
    assert list(h["Holiday"]) == ["Gandhi Jayanti"] and "Nager.Date unavailable" in o["message"]
    c30 = ctx(tmp_path, FakeHttp(lambda u, p: {}), "2026-10-01", "2026-10-31", sid=30, WORKBOOK_PATH=str(xlsx),
              INBOX_DIR=str(tmp_path / "inbox"))
    r = C.reference(c30)["frames"]["car_launches"]
    assert list(r["Launch"]) == ["A"]  # month grain: Oct kept, Dec dropped


def test_reference_inbox_and_missing(tmp_path):
    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "02_cpcb_bulletin.csv").write_text("Date,City,AQI\n2026-10-01,Delhi,150\n2026-11-05,Delhi,300\n")
    c = ctx(tmp_path, FakeHttp(lambda u, p: {}), "2026-10-01", "2026-10-31", sid=2, INBOX_DIR=str(inbox))
    df = C.reference(c)["frames"]["inbox_air_quality"]
    assert len(df) == 1 and df.iloc[0]["City"] == "Delhi"
    c2 = ctx(tmp_path, FakeHttp(lambda u, p: {}), sid=13, INBOX_DIR=str(inbox))
    assert C.reference(c2)["status"] == "skipped"


def test_registry_consistency():
    assert len(SOURCES) == 35 and [s.id for s in SOURCES] == list(range(1, 36))
    assert {s.tier for s in SOURCES} <= set("ABCD")
    assert all(s.connector in C.CONNECTORS or s.connector == "" for s in SOURCES)
    assert [s.id for s in select(tiers="A")] == [8, 18, 25, 28]
    # every Tier A/B source with a date range has a real connector
    assert all(s.connector for s in SOURCES if s.tier in "AB" and s.date_aware and s.id != 16)
