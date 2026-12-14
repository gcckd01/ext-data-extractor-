"""Core plumbing: date ranges, HTTP (retry / cache / rate-limit), config, runner."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import ssl
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger("extdata")


# --------------------------------------------------------------------------- dates
def _to_date(x) -> date:
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    return datetime.strptime(str(x).strip(), "%Y-%m-%d").date()


@dataclass(frozen=True)
class DateRange:
    start: date
    end: date

    def __post_init__(self):
        if self.start > self.end:
            raise ValueError(f"start {self.start} is after end {self.end}")

    @classmethod
    def parse(cls, start, end) -> "DateRange":
        return cls(_to_date(start), _to_date(end))

    def days(self) -> Iterable[date]:
        d = self.start
        while d <= self.end:
            yield d
            d += timedelta(days=1)

    def n_days(self) -> int:
        return (self.end - self.start).days + 1

    def chunks(self, max_days: int = 365) -> list[tuple[date, date]]:
        """Split into consecutive windows of at most max_days days."""
        out, a = [], self.start
        while a <= self.end:
            b = min(a + timedelta(days=max_days - 1), self.end)
            out.append((a, b))
            a = b + timedelta(days=1)
        return out

    def months(self) -> list[tuple[int, int]]:
        """Every (year, month) that overlaps the range."""
        out, y, m = [], self.start.year, self.start.month
        while (y, m) <= (self.end.year, self.end.month):
            out.append((y, m))
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return out

    def years(self) -> list[int]:
        return list(range(self.start.year, self.end.year + 1))

    def __str__(self):
        return f"{self.start}..{self.end}"


# --------------------------------------------------------------------------- config
def load_config(env_file: str | None = ".env") -> dict:
    """Environment variables, optionally seeded from a simple KEY=VALUE .env file."""
    if env_file and Path(env_file).exists():
        for line in Path(env_file).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    g = os.environ.get
    return {
        "DATA_GOV_IN_API_KEY": g("DATA_GOV_IN_API_KEY", ""),
        "DISTRICTS_FILE": g("DISTRICTS_FILE", "districts.csv"),
        "WORKBOOK_PATH": g("WORKBOOK_PATH", ""),
        "INBOX_DIR": g("INBOX_DIR", "manual_inbox"),
        "CACHE_DIR": g("CACHE_DIR", ".cache"),
        "OUT_DIR": g("OUT_DIR", "output"),
        "NASA_PARAMS": g("NASA_PARAMS", "PRECTOTCORR,T2M,T2M_MAX,T2M_MIN,RH2M"),
        "NASA_WORKERS": int(g("NASA_WORKERS", "4")),
        "AGMARK_RESOURCE_ID": g("AGMARK_RESOURCE_ID", "35985678-0d79-46b4-9ed6-6f13308a1d24"),
        "AGMARK_PAGE_SIZE": int(g("AGMARK_PAGE_SIZE", "500")),
        "AGMARK_CROPS": g("AGMARK_CROPS",
                          "wheat,paddy,maize,bajra,gram,arhar,groundnut,mustard,soy,cotton,onion,potato,banana,chilli"),
        "MOSPI_BASE_URL": g("MOSPI_BASE_URL", "https://api.mospi.gov.in"),
        "MOSPI_INSECURE": g("MOSPI_INSECURE", "0") == "1",
        "CPI_NEW_BASE_FROM_YEAR": int(g("CPI_NEW_BASE_FROM_YEAR", "2026")),
        "IIP_BASE_YEAR": g("IIP_BASE_YEAR", "2011-12"),
        "VAHAN_METRICS": g("VAHAN_METRICS",
                           "Registration Fuel,Registration Category"),
        "VAHAN_REFRESH_HOURS": int(g("VAHAN_REFRESH_HOURS", "72")),
        "MSIL_MAKER_REGEX": g("MSIL_MAKER_REGEX", r"^MARUTI (?:SUZUKI INDIA|UDYOG) (?:LTD|LIMITED)"),
        "ARCHIVE_DIR": g("ARCHIVE_DIR", "archive"),
        "SACHET_FETCH_CAP": g("SACHET_FETCH_CAP", "1") == "1",
    }


# --------------------------------------------------------------------------- HTTP
class _LegacySSLAdapter(HTTPAdapter):
    """api.mospi.gov.in needs legacy TLS renegotiation on OpenSSL 3; certificate checks stay on
    unless verify=False is requested explicitly."""

    def __init__(self, *a, verify=True, **kw):
        self._verify = verify
        super().__init__(*a, **kw)

    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        if not self._verify:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        ctx.options |= 0x4  # OP_LEGACY_SERVER_CONNECT
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


class Http:
    def __init__(self, cache_dir="./.cache", min_interval=0.0, timeout=60, legacy_ssl_hosts=(), insecure_hosts=()):
        self.cache_dir = Path(cache_dir) / "http"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.min_interval = min_interval
        self.timeout = timeout
        self._last = 0.0
        self._lock = threading.Lock()
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": "Mozilla/5.0 (extdata-puller)", "Accept": "*/*"})
        retry = Retry(total=4, connect=3, read=3, status=4, backoff_factor=1.0,
                      status_forcelist=[429, 500, 502, 503, 504], allowed_methods=frozenset({"GET", "HEAD"}),
                      respect_retry_after_header=True)
        self.s.mount("https://", HTTPAdapter(max_retries=retry))
        self.s.mount("http://", HTTPAdapter(max_retries=retry))
        for h in legacy_ssl_hosts:
            self.s.mount(f"https://{h}", _LegacySSLAdapter(max_retries=retry, verify=h not in insecure_hosts))

    def _throttle(self):
        if self.min_interval:
            with self._lock:
                wait = self._last + self.min_interval - time.time()
                if wait > 0:
                    time.sleep(wait)
                self._last = time.time()

    def _key(self, url, params):
        raw = url + "?" + json.dumps(params or {}, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()

    def get_text(self, url, params=None, cache_hours: float | None = 0, headers=None, verify=True) -> str:
        """cache_hours: 0 = never cache, None = cache forever, n = cache n hours."""
        p = self.cache_dir / (self._key(url, params) + ".txt")
        if cache_hours != 0 and p.exists():
            age_h = (time.time() - p.stat().st_mtime) / 3600
            if cache_hours is None or age_h <= cache_hours:
                return p.read_text(encoding="utf-8")
        self._throttle()
        r = self.s.get(url, params=params, headers=headers, timeout=self.timeout, verify=verify)
        r.raise_for_status()
        if cache_hours != 0:
            p.write_text(r.text, encoding="utf-8")
        return r.text

    def get_json(self, url, params=None, cache_hours: float | None = 0, headers=None, verify=True):
        return json.loads(self.get_text(url, params, cache_hours, headers, verify))

    def download(self, url, dest: Path, max_age_hours=72) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() and (time.time() - dest.stat().st_mtime) / 3600 <= max_age_hours:
            return dest
        tmp = dest.with_suffix(dest.suffix + ".part")
        with self.s.get(url, stream=True, timeout=self.timeout) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        tmp.replace(dest)
        return dest


# --------------------------------------------------------------------------- run model
@dataclass
class Ctx:
    dr: DateRange
    cfg: dict
    http: Http
    outdir: Path
    source: "object" = None  # registry.Source being run


@dataclass
class Result:
    source_id: int
    name: str
    status: str  # ok | partial | skipped | failed
    message: str = ""
    rows: int = 0
    files: list[str] = field(default_factory=list)
    covered_to: str | None = None
    seconds: float = 0.0


def slugify(s: str) -> str:
    return "".join(c.lower() if c.isalnum() else "_" for c in s).strip("_").replace("__", "_")


def run_sources(sources: list, dr: DateRange, cfg: dict, outdir: str | Path | None = None,
                progress: Callable[[str], None] | None = None) -> tuple[Path, list[Result]]:
    """Run each source's connector independently; one failure never stops the others."""
    from .connectors import CONNECTORS  # late import avoids cycles

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = Path(outdir or cfg["OUT_DIR"]) / f"run_{dr.start}_{dr.end}_{stamp}"
    out.mkdir(parents=True, exist_ok=True)
    http = Http(cfg["CACHE_DIR"], min_interval=0.25, legacy_ssl_hosts=["api.mospi.gov.in"],
                insecure_hosts=["api.mospi.gov.in"] if cfg["MOSPI_INSECURE"] else [])
    results: list[Result] = []
    for src in sources:
        t0 = time.time()
        if progress:
            progress(f"[{src.id}] {src.name} ...")
        ctx = Ctx(dr, cfg, http, out, src)
        try:
            fn = CONNECTORS.get(src.connector) or (CONNECTORS["reference"] if src.tier != "D" else None)
            if fn is None:
                res = Result(src.id, src.name, "skipped", f"no automatic connector ({src.tier_label}). {src.how}")
            else:
                o = fn(ctx)
                files, rows = [], 0
                for slug, df in o.get("frames", {}).items():
                    p = out / f"{src.id:02d}_{slug}.csv"
                    df.to_csv(p, index=False)
                    files.append(p.name)
                    rows += len(df)
                res = Result(src.id, src.name, o.get("status", "ok"), o.get("message", ""), rows, files,
                             o.get("covered_to"))
        except Exception as e:  # noqa: BLE001 - isolate every source
            log.debug(traceback.format_exc())
            res = Result(src.id, src.name, "failed", f"{type(e).__name__}: {e}")
        res.seconds = round(time.time() - t0, 1)
        results.append(res)
        if progress:
            progress(f"    -> {res.status} ({res.rows} rows) {res.message[:140]}")
    pd.DataFrame([r.__dict__ for r in results]).to_csv(out / "_run_report.csv", index=False)
    (out / "_run_manifest.json").write_text(json.dumps({
        "range": str(dr), "generated": datetime.now().isoformat(timespec="seconds"),
        "results": [r.__dict__ for r in results]}, indent=2, default=str))
    return out, results
