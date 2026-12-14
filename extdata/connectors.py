"""One function per access method. Each takes a Ctx and returns
{"frames": {slug: DataFrame}, "status": "ok|partial", "message": str, "covered_to": str|None}.
Raise an exception to mark the source failed - the runner isolates it."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import numpy as np
import pandas as pd

from .core import Ctx, slugify

# =============================================================================== NASA POWER
POWER_URL = "https://power.larc.nasa.gov/api/temporal/daily/point"


def read_districts(path: str) -> pd.DataFrame:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(
            f"District file '{path}' not found. Provide a CSV with columns lgd_code,lat,lon "
            "(district,state optional) - e.g. exported from your workbook tab 'District weather calendar'. "
            "See districts_template.csv.")
    df = pd.read_csv(p)
    df.columns = [c.strip().lower() for c in df.columns]
    missing = {"lgd_code", "lat", "lon"} - set(df.columns)
    if missing:
        raise ValueError(f"District file is missing columns: {sorted(missing)}")
    return df


def parse_power_json(j: dict, lgd_code) -> pd.DataFrame:
    """POWER daily point JSON -> tidy frame. -999 is NASA's fill value."""
    par = j["properties"]["parameter"]
    df = pd.DataFrame(par)
    df.index = pd.to_datetime(df.index, format="%Y%m%d")
    df = df.replace(-999, np.nan)
    df.index.name = "date"
    df.insert(0, "lgd_code", lgd_code)
    return df.reset_index()


def nasa_power(ctx: Ctx):
    cfg = ctx.cfg
    dist = read_districts(cfg["DISTRICTS_FILE"])
    params = cfg["NASA_PARAMS"]
    tasks = [(r, a, b) for r in dist.itertuples() for a, b in ctx.dr.chunks(365)]

    def one(r, a, b):
        j = ctx.http.get_json(POWER_URL, {
            "parameters": params, "community": "AG", "longitude": round(float(r.lon), 4),
            "latitude": round(float(r.lat), 4), "start": a.strftime("%Y%m%d"), "end": b.strftime("%Y%m%d"),
            "format": "JSON"}, cache_hours=None if b < date.today() - timedelta(days=30) else 12)
        return parse_power_json(j, r.lgd_code)

    frames, failed = [], []
    with ThreadPoolExecutor(max_workers=cfg["NASA_WORKERS"]) as ex:
        futs = {ex.submit(one, r, a, b): (r.lgd_code, a) for r, a, b in tasks}
        for f in as_completed(futs):
            try:
                frames.append(f.result())
            except Exception as e:  # noqa: BLE001
                failed.append(f"{futs[f][0]}@{futs[f][1]}: {type(e).__name__}")
    if not frames:
        raise RuntimeError(f"All {len(tasks)} NASA POWER requests failed. First errors: {failed[:3]}")
    df = pd.concat(frames, ignore_index=True).sort_values(["lgd_code", "date"])
    keep = [c for c in df.columns if c not in ("lgd_code", "date")]
    last = df.dropna(subset=keep, how="all")["date"].max()
    msg = f"{dist.shape[0]} districts x {ctx.dr.n_days()} days; latest value present: {last.date() if pd.notna(last) else 'none'}"
    if pd.notna(last) and last.date() < ctx.dr.end:
        msg += " (NASA POWER lags real time by a few days; later dates are empty)"
    if failed:
        msg += f"; {len(failed)} requests failed (e.g. {failed[:3]})"
    return {"frames": {"nasa_power_daily_by_district": df}, "status": "partial" if failed else "ok",
            "message": msg, "covered_to": str(last.date()) if pd.notna(last) else None}


# =============================================================================== data.gov.in / Agmarknet
DATAGOV = "https://api.data.gov.in/resource/{rid}"
_DATE_CANDIDATES = [("Arrival_Date", "%d/%m/%Y"), ("arrival_date", "%d/%m/%Y"), ("arrival_date", "%Y-%m-%d"),
                    ("Arrival_Date", "%Y-%m-%d")]


def datagov_pages(http, rid: str, key: str, filters: dict, page: int = 500, max_pages: int = 400) -> list[dict]:
    rows, offset = [], 0
    for _ in range(max_pages):
        params = {"api-key": key, "format": "json", "limit": page, "offset": offset}
        params.update({f"filters[{k}]": v for k, v in filters.items()})
        j = http.get_json(DATAGOV.format(rid=rid), params, cache_hours=None if _is_past(filters) else 6)
        recs = j.get("records") or []
        rows.extend(recs)
        total = int(j.get("total") or 0)
        offset += len(recs)
        if len(recs) < page or (total and offset >= total):
            break
    return rows


def _is_past(filters: dict) -> bool:
    for v in filters.values():
        for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(str(v), fmt).date() < date.today() - timedelta(days=7)
            except ValueError:
                pass
    return False


def agmarknet(ctx: Ctx):
    cfg, http = ctx.cfg, ctx.http
    key = cfg["DATA_GOV_IN_API_KEY"]
    if not key:
        raise RuntimeError("DATA_GOV_IN_API_KEY is not set. Register free at data.gov.in -> My Account -> API key.")
    rid = cfg["AGMARK_RESOURCE_ID"]
    crops = [c.strip() for c in cfg["AGMARK_CROPS"].split(",") if c.strip()]
    crop_re = re.compile("|".join(re.escape(c) for c in crops), re.I) if crops else None

    # find which date field / format this resource accepts (resources differ in casing)
    field = fmt = None
    for d in list(ctx.dr.days())[:4]:
        for f, fm in _DATE_CANDIDATES:
            j = http.get_json(DATAGOV.format(rid=rid), {"api-key": key, "format": "json", "limit": 1,
                                                        f"filters[{f}]": d.strftime(fm)}, cache_hours=1)
            if int(j.get("total") or 0) > 0:
                field, fmt = f, fm
                break
        if field:
            break
    if not field:
        raise RuntimeError("Could not filter this data.gov.in resource by arrival date for the first days of the "
                           "range. The resource may hold only the latest day, or its date field is named "
                           "differently: open its API tab on data.gov.in and set AGMARK_RESOURCE_ID accordingly.")

    out, empty_days = [], 0
    for d in ctx.dr.days():
        recs = datagov_pages(http, rid, key, {field: d.strftime(fmt)}, cfg["AGMARK_PAGE_SIZE"])
        print(f"   {d}: {len(recs)} rows", flush=True)
        if not recs:x
        empty_days += 1
        out.extend(recs)
    df = pd.DataFrame(out)
    if df.empty:
        raise RuntimeError("No Agmarknet rows returned for the whole range.")
    df.columns = [c.lower() for c in df.columns]
    if crop_re is not None and "commodity" in df:
        df = df[df["commodity"].astype(str).str.contains(crop_re)]
    if "arrival_date" in df:
        df["date"] = pd.to_datetime(df["arrival_date"], format=fmt, errors="coerce")
        df = df.drop(columns=["arrival_date"])
    for c in ("min_price", "max_price", "modal_price"):
        if c in df:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    first = ["date", "state", "district", "market", "commodity", "variety", "grade"]
    df = df[[c for c in first if c in df] + [c for c in df.columns if c not in first]]
    msg = f"{ctx.dr.n_days()} days queried, {empty_days} with no rows; crop filter: {', '.join(crops) or 'none'}"
    return {"frames": {"agmarknet_daily_prices": df}, "status": "ok", "message": msg,
            "covered_to": str(df["date"].max().date()) if "date" in df and df["date"].notna().any() else None}


# =============================================================================== MoSPI (CPI / IIP)
def _extract_records(j):
    if isinstance(j, list):
        return j
    if isinstance(j, dict):
        for k in ("data", "Data", "records", "result", "results"):
            v = j.get(k)
            if isinstance(v, list):
                return v
            if isinstance(v, dict):
                for vv in v.values():
                    if isinstance(vv, list):
                        return vv
    return []


def mospi_pages(ctx: Ctx, path: str, params: dict, limit: int = 1000) -> list[dict]:
    url = ctx.cfg["MOSPI_BASE_URL"].rstrip("/") + path
    rows, page = [], 1
    while page <= 300:
        p = dict(params, limit=limit, page=page, Format="JSON")
        j = ctx.http.get_json(url, p, cache_hours=6, verify=not ctx.cfg["MOSPI_INSECURE"])
        recs = _extract_records(j)
        rows.extend(recs)
        if len(recs) < limit:
            break
        page += 1
    return rows


_MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
     "November", "December"], 1)}


def _month_num(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        s = str(v).strip().lower()
        if len(s) >= 3:
            for k, i in _MONTHS.items():
                if k.startswith(s[:3]):
                    return i
    return np.nan


def filter_year_month(df: pd.DataFrame, dr) -> tuple[pd.DataFrame, bool]:
    """Keep rows whose (year, month) overlaps the range. Returns (df, applied?)."""
    cols = {c.lower(): c for c in df.columns}
    ycol = cols.get("year")
    mcol = cols.get("month_code") or cols.get("month")
    if not ycol or not mcol:
        return df, False
    y = pd.to_numeric(df[ycol].astype(str).str[:4], errors="coerce")
    m = df[mcol].map(_month_num)
    ym = y * 100 + m
    lo, hi = dr.start.year * 100 + dr.start.month, dr.end.year * 100 + dr.end.month
    return df[(ym >= lo) & (ym <= hi)], True


def mospi(ctx: Ctx):
    cfg = ctx.cfg
    frames, notes, empty = {}, [], []
    # --- CPI: base 2012 up to 2025, base 2024 from cfg year (as in your sheet)
    by_base: dict[str, list[int]] = {}
    for y in ctx.dr.years():
        by_base.setdefault("2024" if y >= cfg["CPI_NEW_BASE_FROM_YEAR"] else "2012", []).append(y)
    cpi = []
    for base, years in by_base.items():
        recs = mospi_pages(ctx, "/api/cpi/getCPIIndex", {
            "base_year": base, "series": "Current", "year": ",".join(map(str, years)),
            "state_code": ",".join(str(i) for i in list(range(1, 37)) + [99]), "sector_code": "1,2,3"})
        d = pd.json_normalize(recs)
        if not d.empty:
            d.insert(0, "cpi_base_year", base)
            cpi.append(d)
    if cpi:
        d = pd.concat(cpi, ignore_index=True)
        d, applied = filter_year_month(d, ctx.dr)
        notes.append(f"CPI {len(d)} rows" + ("" if applied else " (month filter not applied: year/month columns not recognised)"))
        notes.append("CPI base-2012 and base-2024 series are NOT linked here; apply MoSPI's linking factors yourself")
        frames["mospi_cpi_state_monthly"] = d
    else:
        empty.append("CPI")
    # --- IIP monthly
    recs = mospi_pages(ctx, "/api/iip/getIipData", {
        "base_year": cfg["IIP_BASE_YEAR"], "frequency": "Monthly", "type": "All",
        "year": ",".join(map(str, ctx.dr.years()))})
    d = pd.json_normalize(recs)
    if not d.empty:
        d, applied = filter_year_month(d, ctx.dr)
        notes.append(f"IIP {len(d)} rows ({cfg['IIP_BASE_YEAR']} base)")
        frames["mospi_iip_monthly"] = d
    else:
        empty.append("IIP")
    if not frames:
        raise RuntimeError("MoSPI returned no rows for CPI or IIP in this range (data is published with a lag).")
    status = "partial" if empty else "ok"
    if empty:
        notes.append("no rows for: " + ", ".join(empty))
    return {"frames": frames, "status": status, "message": "; ".join(notes)}


# =============================================================================== SACHET (IMD alerts, live only)
SACHET_RSS = "https://sachet.ndma.gov.in/cap_public_website/rss/rss_india.xml"


def _txt(el, tag):
    e = el.find(tag)
    return (e.text or "").strip() if e is not None and e.text else ""


def parse_rss(xml_text: str) -> list[dict]:
    import html
    tags = ("guid", "title", "link", "description", "pubDate")
    blocks = []
    try:
        root = ET.fromstring(xml_text)
        blocks = [{t: _txt(it, t) for t in tags} for it in root.iter("item")]
    except ET.ParseError:  # malformed feed: pull fields out with regex instead
        for m in re.finditer(r"<item\b.*?</item>", xml_text, re.S | re.I):
            b = m.group(0)

            def g(tag):
                x = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", b, re.S | re.I)
                if not x:
                    return ""
                v = re.sub(r"^<!\[CDATA\[(.*)\]\]>$", r"\1", x.group(1).strip(), flags=re.S)
                return html.unescape(v)

            blocks.append({t: g(t) for t in tags})
    items = []
    for b in blocks:
        try:
            pub_dt = parsedate_to_datetime(b["pubDate"]).astimezone(timezone.utc).replace(tzinfo=None).isoformat()
        except Exception:  # noqa: BLE001
            pub_dt = ""
        items.append({"guid": b["guid"] or b["link"], "title": b["title"], "link": b["link"],
                      "description": b["description"], "published_utc": pub_dt})
    return items


def parse_cap(xml_text: str) -> dict:
    """CAP 1.2 alert -> flat dict (first <info> block). Namespace-agnostic."""
    root = ET.fromstring(xml_text)
    if not root.tag.lower().endswith("alert"):
        return {}

    def find(el, name):
        for e in el.iter():
            if e.tag.split("}")[-1] == name and e.text:
                return e.text.strip()
        return ""

    info = next((e for e in root if e.tag.split("}")[-1] == "info"), None)
    out = {"cap_identifier": find(root, "identifier"), "cap_sender": find(root, "sender"),
           "cap_sent": find(root, "sent"), "cap_status": find(root, "status")}
    if info is not None:
        for k in ("event", "urgency", "severity", "certainty", "effective", "onset", "expires", "headline",
                  "areaDesc"):
            out["cap_" + k] = find(info, k)
        areas = [e.text.strip() for e in info.iter() if e.tag.split("}")[-1] == "areaDesc" and e.text]
        out["cap_areaDesc"] = " | ".join(areas)
    return out


def sachet(ctx: Ctx):
    cfg, http = ctx.cfg, ctx.http
    items = parse_rss(http.get_text(SACHET_RSS, cache_hours=0))
    arch_dir = Path(cfg.get("ARCHIVE_DIR", "archive"))
    arch_dir.mkdir(parents=True, exist_ok=True)
    arch = arch_dir / "sachet_alerts.csv"
    old = pd.read_csv(arch, dtype=str).fillna("") if arch.exists() else pd.DataFrame()
    known = set(old["guid"]) if not old.empty else set()
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    new_rows = []
    for it in items:
        if it["guid"] in known:
            continue
        row = dict(it, first_seen_utc=now)
        if cfg["SACHET_FETCH_CAP"] and it["link"].startswith("http"):
            try:
                row.update(parse_cap(http.get_text(it["link"], cache_hours=None)))
            except Exception:  # noqa: BLE001  link may be an HTML page, keep RSS fields only
                pass
        new_rows.append(row)
    allr = pd.concat([old, pd.DataFrame(new_rows)], ignore_index=True) if new_rows else old
    if allr.empty:
        return {"frames": {"sachet_alerts": pd.DataFrame()}, "status": "partial",
                "message": "feed returned no items and archive is empty"}
    allr = allr.drop_duplicates("guid")
    allr.to_csv(arch, index=False)
    sent = allr["cap_sent"] if "cap_sent" in allr else pd.Series("", index=allr.index)
    ts = pd.to_datetime(sent.replace("", np.nan), errors="coerce", utc=True).dt.tz_localize(None)
    pub = pd.to_datetime(allr["published_utc"].replace("", np.nan), errors="coerce")
    when = ts.fillna(pub)
    mask = (when.dt.date >= ctx.dr.start) & (when.dt.date <= ctx.dr.end)
    sel = allr[mask.fillna(False).astype(bool)]
    first, last = when.min(), when.max()
    msg = (f"{len(new_rows)} new alerts added; archive holds {len(allr)} (earliest "
           f"{first.date() if pd.notna(first) else 'n/a'}). LIVE FEED ONLY - nothing before the archive start can "
           "be recovered; run this on a schedule.")
    status = "ok" if pd.notna(first) and first.date() <= ctx.dr.start else "partial"
    return {"frames": {"sachet_alerts": sel}, "status": status, "message": msg,
            "covered_to": str(last.date()) if pd.notna(last) else None}


# =============================================================================== VAHAN (community mirror)
VAHAN_RAW = "https://raw.githubusercontent.com/Vonter/india-vehicle-stats/main/data/{name}"


def vahan_file_for_year(y: int) -> str:
    dec = y // 10 * 10
    return "vehicle-statistics.parquet" if dec == 2020 else f"vehicle-statistics-{dec}.parquet"


def vahan_community(ctx: Ctx):
    import pyarrow.dataset as ds

    cfg = ctx.cfg
    months = ctx.dr.months()
    lo, hi = months[0][0] * 100 + months[0][1], months[-1][0] * 100 + months[-1][1]
    want = [m.strip() for m in cfg["VAHAN_METRICS"].split(",") if m.strip()]
    metrics = sorted(set(want) | {"Registration Manufacturer"})
    cols = ["State", "RTO", "RTO Name", "Year", "Month", "Metric", "Name", "Count"]
    parts = []
    for name in sorted({vahan_file_for_year(y) for y in ctx.dr.years()}):
        path = ctx.http.download(VAHAN_RAW.format(name=name), Path(cfg["CACHE_DIR"]) / "vahan" / name,
                                 cfg["VAHAN_REFRESH_HOURS"])
        years = [y for y in ctx.dr.years() if vahan_file_for_year(y) == name]
        flt = ds.field("Metric").isin(metrics) & ds.field("Year").isin(years)
        parts.append(ds.dataset(str(path)).to_table(filter=flt, columns=cols).to_pandas())
    df = pd.concat(parts, ignore_index=True)
    df = df[(df.Year * 100 + df.Month >= lo) & (df.Month.between(1, 12)) & (df.Year * 100 + df.Month <= hi)]
    if df.empty:
        raise RuntimeError("No Vahan rows in the community mirror for these months.")
    key = ["State", "RTO", "RTO Name", "Year", "Month"]
    maker = df[df.Metric == "Registration Manufacturer"]
    msil = maker[maker.Name.str.contains(cfg["MSIL_MAKER_REGEX"], case=False, regex=True, na=False)]
    msil_g = msil.groupby(key, as_index=False)["Count"].sum().rename(columns={"Count": "msil_registrations"})
    tot_g = maker.groupby(key, as_index=False)["Count"].sum().rename(
        columns={"Count": "all_makers_all_classes_registrations"})
    summary = tot_g.merge(msil_g, on=key, how="left").fillna({"msil_registrations": 0})
    raw = df[df.Metric.isin(want)]
    last = df.Year.max() * 100 + df[df.Year == df.Year.max()].Month.max()
    msg = (f"months {lo}-{hi}; mirror has data up to {last}. Grain is MONTHLY by RTO (whole months returned). "
           "Latest month is provisional. 'all_makers_all_classes' includes 2-wheelers/tractors: it is NOT a car "
           "market-share denominator - use the official dashboard (maker x category) for share.")
    status = "ok" if last >= hi else "partial"
    frames = {"vahan_msil_registrations_by_rto_month": summary}
    if not raw.empty:
        frames["vahan_registrations_by_metric"] = raw
    return {"frames": frames, "status": status, "message": msg, "covered_to": str(last)}


# =============================================================================== calendar rules (#6, #7)
NAGER = "https://date.nager.at/api/v3/PublicHolidays/{y}/IN"


def advance_tax_dates(dr) -> pd.DataFrame:
    """Income-tax Act s.211: 15 Jun 15%, 15 Sep 45%, 15 Dec 75%, 15 Mar 100% (cumulative)."""
    rows = []
    for y in range(dr.start.year - 1, dr.end.year + 2):
        for (yy, m, pct, fy) in [(y, 6, 15, f"{y}-{str(y + 1)[2:]}"), (y, 9, 45, f"{y}-{str(y + 1)[2:]}"),
                                 (y, 12, 75, f"{y}-{str(y + 1)[2:]}"), (y + 1, 3, 100, f"{y}-{str(y + 1)[2:]}")]:
            d = date(yy, m, 15)
            if dr.start <= d <= dr.end:
                rows.append({"date": d, "event": "Advance tax instalment due", "cumulative_percent": pct,
                             "financial_year": fy, "basis": "Income-tax Act s.211 (rule-based)"})
    return pd.DataFrame(rows, columns=["date", "event", "cumulative_percent", "financial_year", "basis"])


def calendar_rules(ctx: Ctx):
    frames, notes = {}, []
    sid = ctx.source.id
    if sid == 7:
        at = advance_tax_dates(ctx.dr)
        frames["advance_tax_dates"] = at
        notes.append(f"{len(at)} advance-tax dates computed from the Act")
    if sid == 6:
        rows = []
        try:
            for y in ctx.dr.years():
                for h in ctx.http.get_json(NAGER.format(y=y), cache_hours=None if y < date.today().year else 24):
                    rows.append({"date": h["date"], "name": h.get("name"), "local_name": h.get("localName"),
                                 "national": h.get("global"), "counties": ",".join(h.get("counties") or []),
                                 "types": ",".join(h.get("types") or [])})
            d = pd.DataFrame(rows)
            d["date"] = pd.to_datetime(d["date"])
            d = d[(d.date.dt.date >= ctx.dr.start) & (d.date.dt.date <= ctx.dr.end)]
            frames["central_holidays_nager"] = d
            notes.append(f"{len(d)} central holidays from Nager.Date (not the full state lists)")
        except Exception as e:  # noqa: BLE001
            notes.append(f"Nager.Date unavailable ({type(e).__name__}); central list skipped")
    ref = reference(ctx)  # curated tabs from workbook / inbox
    frames.update(ref["frames"])
    notes.append(ref["message"] if ref["status"] != "skipped" else "no curated tab / inbox file found for the manual part")
    if not frames:
        raise RuntimeError("; ".join(notes))
    return {"frames": frames, "status": "ok", "message": "; ".join(n for n in notes if n)}


# =============================================================================== reference tabs + manual inbox
_DATE_NAME_PATTERNS = [r"^date$", r"\bdate\b", r"start", r"^month", r"month$", r"period", r"as on", r"^year$"]


def smart_read(raw: pd.DataFrame) -> pd.DataFrame:
    """Sheets exported from Google Sheets often have title rows above the header: pick the densest early row."""
    raw = raw.dropna(how="all").dropna(axis=1, how="all")
    if raw.empty:
        return raw
    head = raw.head(10)
    hdr = int(head.notna().sum(axis=1).reset_index(drop=True).idxmax())
    cols = [str(c).strip() if pd.notna(c) else f"col{i}" for i, c in enumerate(raw.iloc[hdr])]
    seen, uniq = {}, []
    for c in cols:
        seen[c] = seen.get(c, 0) + 1
        uniq.append(c if seen[c] == 1 else f"{c}_{seen[c]}")
    out = raw.iloc[hdr + 1:].copy()
    out.columns = uniq
    return out.reset_index(drop=True)


def _read_any(path: Path, sheet=None) -> pd.DataFrame:
    if path.suffix.lower() in (".xlsx", ".xlsm", ".xls"):
        raw = pd.read_excel(path, sheet_name=sheet or 0, header=None, dtype=object)
    else:
        raw = pd.read_csv(path, header=None, dtype=object, encoding="utf-8", on_bad_lines="skip", engine="python")
    return smart_read(raw)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def find_tab(workbook: str, tab: str):
    """Return DataFrame for `tab` from an .xlsx workbook or a folder of per-tab CSV exports, else None."""
    if not workbook:
        return None
    p = Path(workbook)
    if p.is_file() and p.suffix.lower() in (".xlsx", ".xlsm"):
        xl = pd.ExcelFile(p)
        names = {_norm(n): n for n in xl.sheet_names}
        hit = names.get(_norm(tab)) or next((n for k, n in names.items() if _norm(tab) in k), None)
        return _read_any(p, hit) if hit else None
    if p.is_dir():
        files = sorted(list(p.glob("*.csv")) + list(p.glob("*.xlsx")))
        t = _norm(tab)
        cands = [f for f in files if _norm(f.stem).endswith(t)] or [f for f in files if t in _norm(f.stem)]
        return _read_any(cands[0]) if cands else None
    return None


def parse_dates_col(col: pd.Series) -> tuple[pd.Series, float, bool]:
    """Parse a column as dates (ISO first, then day-first). Returns (parsed, share_parsed, month_grain)."""
    s = col.astype(str).str.strip()
    s = s.where(~s.str.lower().isin(["", "nan", "none", "nat"]))
    n = int(s.notna().sum())
    if n == 0:
        return pd.to_datetime(s, errors="coerce"), 0.0, False
    p = pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")
    if p.notna().sum() < 0.6 * n:
        p = pd.to_datetime(s, errors="coerce", dayfirst=True, format="mixed")
    share = float(p.notna().sum()) / n
    grain = bool(p.notna().any() and (p.dropna().dt.day == 1).all())
    return p, share, grain


def filter_by_date(df: pd.DataFrame, dr) -> tuple[pd.DataFrame, str | None]:
    for pat in _DATE_NAME_PATTERNS:
        for c in df.columns:
            if re.search(pat, str(c), re.I):
                p, share, month_grain = parse_dates_col(df[c])
                if share >= 0.6:
                    d0, d1 = pd.Timestamp(dr.start), pd.Timestamp(dr.end)
                    mask = ((p + pd.offsets.MonthEnd(0)) >= d0) & (p <= d1) if month_grain else (p >= d0) & (p <= d1)
                    return df[mask.fillna(False).astype(bool)], str(c)
    return df, None


def reference(ctx: Ctx):
    cfg, src = ctx.cfg, ctx.source
    frames, notes = {}, []
    found = 0
    for tab in src.tabs:
        df = find_tab(cfg["WORKBOOK_PATH"], tab)
        if df is None:
            notes.append(f"tab '{tab}' not found in workbook")
            continue
        found += 1
        if src.date_aware:
            n0 = len(df)
            df, col = filter_by_date(df, ctx.dr)
            notes.append(f"'{tab}': {len(df)}/{n0} rows" + (f" (filtered on '{col}')" if col else " (NO date column found - full tab)"))
        else:
            notes.append(f"'{tab}': {len(df)} rows (static snapshot, date range not applied)")
        frames[slugify(tab)] = df
    inbox = Path(cfg["INBOX_DIR"])
    pats = [f"{src.id:02d}_*", f"{src.id}_*"]
    files = sorted({f for pt in pats for f in list(inbox.glob(pt + ".csv")) + list(inbox.glob(pt + ".xlsx"))}
                   | {f for d in (inbox / f"{src.id:02d}", inbox / str(src.id)) if d.is_dir()
                      for f in list(d.glob("*.csv")) + list(d.glob("*.xlsx"))})
    parts = []
    for f in files:
        d = _read_any(f)
        d["_inbox_file"] = f.name
        parts.append(d)
    if parts:
        d = pd.concat(parts, ignore_index=True)
        n0 = len(d)
        if src.date_aware:
            d, col = filter_by_date(d, ctx.dr)
            notes.append(f"inbox: {len(d)}/{n0} rows from {len(files)} file(s)" + (f" (filtered on '{col}')" if col else " (NO date column found)"))
        else:
            notes.append(f"inbox: {n0} rows from {len(files)} file(s)")
        frames["inbox_" + slugify(src.name)] = d
        found += 1
    if not found:
        return {"frames": {}, "status": "skipped",
                "message": f"nothing to merge. {src.how} Put the file in {inbox}/{src.id:02d}_<anything>.csv "
                           f"or set WORKBOOK_PATH to your workbook (tabs: {', '.join(src.tabs) or 'n/a'})."}
    return {"frames": frames, "status": "ok", "message": "; ".join(notes)}


CONNECTORS = {
    "nasa_power": nasa_power,
    "agmarknet": agmarknet,
    "mospi": mospi,
    "sachet": sachet,
    "vahan_community": vahan_community,
    "calendar_rules": calendar_rules,
    "reference": reference,
}
