"""Live probes: run these on YOUR machine/network. Each makes one tiny request per automatic source."""
from __future__ import annotations

import time
from datetime import date, timedelta

from .core import Http


def _probe_nasa(http, cfg):
    d = date.today() - timedelta(days=20)
    j = http.get_json("https://power.larc.nasa.gov/api/temporal/daily/point", {
        "parameters": "PRECTOTCORR,T2M", "community": "AG", "longitude": 77.2, "latitude": 28.6,
        "start": (d - timedelta(days=2)).strftime("%Y%m%d"), "end": d.strftime("%Y%m%d"), "format": "JSON"})
    n = len(j["properties"]["parameter"]["T2M"])
    return f"{n} daily values returned"


def _probe_datagov(http, cfg):
    if not cfg["DATA_GOV_IN_API_KEY"]:
        raise RuntimeError("DATA_GOV_IN_API_KEY not set")
    j = http.get_json(f"https://api.data.gov.in/resource/{cfg['AGMARK_RESOURCE_ID']}",
                      {"api-key": cfg["DATA_GOV_IN_API_KEY"], "format": "json", "limit": 1})
    rec = (j.get("records") or [{}])[0]
    return f"total={j.get('total')}, fields={list(rec)[:10]}"


def _probe_mospi(http, cfg):
    j = http.get_json(cfg["MOSPI_BASE_URL"].rstrip("/") + "/api/cpi/getCPIIndex",
                      {"base_year": "2024", "series": "Current", "year": "2026", "month_code": "1",
                       "state_code": "99", "sector_code": "3", "limit": 1, "page": 1, "Format": "JSON"},
                      verify=not cfg["MOSPI_INSECURE"])
    return f"response keys: {list(j)[:6] if isinstance(j, dict) else 'list'}"


def _probe_sachet(http, cfg):
    from .connectors import SACHET_RSS, parse_rss
    txt = http.get_text(SACHET_RSS)
    items = parse_rss(txt)
    if not items:
        raise RuntimeError(f"0 items parsed; response starts: {txt[:150]!r}")
    return f"{len(items)} items in India RSS"

def _probe_vahan(http, cfg):
    r = http.s.head("https://raw.githubusercontent.com/Vonter/india-vehicle-stats/main/data/vehicle-statistics.parquet",
                    timeout=30, allow_redirects=True)
    r.raise_for_status()
    return f"mirror reachable, {int(r.headers.get('content-length', 0)) / 1e6:.0f} MB"


def _probe_nager(http, cfg):
    j = http.get_json(f"https://date.nager.at/api/v3/PublicHolidays/{date.today().year}/IN")
    return f"{len(j)} central holidays"


PROBES = [
    ("#28 NASA POWER (rain/temp)", _probe_nasa),
    ("#8  data.gov.in Agmarknet (needs key)", _probe_datagov),
    ("#25 MoSPI CPI", _probe_mospi),
    ("#18 SACHET RSS", _probe_sachet),
    ("#4  VAHAN community mirror", _probe_vahan),
    ("#6  Nager.Date holidays", _probe_nager),
]


def run_checks(cfg) -> list[dict]:
    http = Http(cfg["CACHE_DIR"], legacy_ssl_hosts=["api.mospi.gov.in"],
                insecure_hosts=["api.mospi.gov.in"] if cfg["MOSPI_INSECURE"] else [], timeout=30)
    out = []
    for name, fn in PROBES:
        t = time.time()
        try:
            out.append({"source": name, "status": "PASS", "detail": fn(http, cfg)})
        except Exception as e:  # noqa: BLE001
            out.append({"source": name, "status": "FAIL", "detail": f"{type(e).__name__}: {str(e)[:160]}"})
        out[-1]["seconds"] = round(time.time() - t, 1)
    return out
