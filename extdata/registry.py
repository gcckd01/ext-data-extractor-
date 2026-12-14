"""The 35 sources from 'MSIL External Data - Sales and Service - Detailed - 17 Nov 2026'.

Tier meaning
  A  Automatic - official / documented API, stable
  B  Automatic but fragile - community mirror, unofficial endpoint or scrape; needs the `check` command regularly
  C  Manual drop-in - no machine access (PDF / portal download / hand-curated); the tool filters and merges
     files you place in the inbox or read from your workbook, it cannot fetch them
  D  Not available - paid licence not bought

`kind` says whether a date range means anything for the source:
  dynamic  values change over time -> the date range is applied
  event    dated events / rules   -> the date range is applied
  live     only exists as a live feed -> must be snapshotted on a schedule, no backfill
  static   fixed geography / survey / census -> date range ignored, refreshed rarely
"""
from __future__ import annotations

from dataclasses import dataclass, field

TIER_LABEL = {
    "A": "A - automatic (stable API)",
    "B": "B - automatic, fragile",
    "C": "C - manual drop-in",
    "D": "D - not available (paid)",
}


@dataclass(frozen=True)
class Source:
    id: int
    name: str
    provider: str
    url: str
    kind: str          # dynamic | event | live | static
    tier: str          # A | B | C | D
    connector: str     # key in connectors.CONNECTORS, or "" when none
    terms: str         # terms of use as recorded in the sheet
    how: str           # how to get it / what the connector does
    tabs: tuple = field(default_factory=tuple)  # data tabs in the workbook this source feeds

    @property
    def tier_label(self):
        return TIER_LABEL[self.tier]

    @property
    def date_aware(self):
        return self.kind in ("dynamic", "event", "live")


FREE = "Free, with attribution"
PERM = "Permission needed for commercial use"
TBC = "Terms to be confirmed with publisher"

SOURCES: list[Source] = [
    Source(1, "Climate calendar", "NASA POWER", "https://power.larc.nasa.gov", "static", "C", "",
           FREE, "Climate normals 2001-2020, derived offline (POWER has a climatology endpoint if you want to "
                 "recompute; not wired). Use the workbook tab. Daily series are in #28.",
           ("District weather calendar",)),
    Source(2, "Air quality", "CPCB daily AQI bulletins", "https://airquality.cpcb.gov.in", "dynamic", "C", "",
           PERM, "No open historical API: the CAAQMS portal download is interactive; data.gov.in only has a live feed. "
                 "Download the daily bulletin / station files and drop them in the inbox.",
           ("District air quality (CPCB)",)),
    Source(3, "CNG stations", "PNGRB; CNG share from VAHAN", "https://www.pngrb.gov.in", "dynamic", "C", "",
           PERM, "Station counts come from PNGRB PDF/Excel reports (manual). The CNG share of registrations is "
                 "produced by #4 (Registration Fuel metric).",
           ("District CNG availability", "CNG stations by state, Jul 2026", "CNG stations by area, Aug 2026")),
    Source(4, "Vehicle registrations", "VAHAN (MoRTH)", "https://vahan.parivahan.gov.in/vahan4dashboard",
           "dynamic", "B", "vahan_community",
           PERM, "Monthly, by RTO: community mirror of Vahan Sewa (Vonter/india-vehicle-stats on GitHub). Not official; "
                 "no maker x fuel x class cross-tab. Your sheet already plans to move to MSIL-provided data.",
           ("VAHAN registrations", "VAHAN monthly by district", "Service demand by district")),
    Source(5, "PIN directory and distance to MSIL outlets", "India Post (data.gov.in); MSIL outlet list",
           "https://data.gov.in", "static", "C", "",
           FREE, "PIN directory: data.gov.in resource (needs free API key; set the resource id yourself, "
                 "see README). Outlet list is MSIL's own. Distances are computed offline.",
           ("Distance to workshop by PIN",)),
    Source(6, "Holiday lists", "india.gov.in / state lists / RBI", "https://www.india.gov.in/calendar", "event", "C",
           "calendar_rules", FREE,
           "Central gazetted holidays via Nager.Date (best effort). State lists are curated by hand: keep them in "
           "the workbook tab and the tool filters them to the range.",
           ("Festival and holiday calendar", "Long weekends 2026", "Long weekends ahead", "Long weekends 2022-2025")),
    Source(7, "Dated events and rules", "Panchang, RBI schedule, Income-tax Act, CMV Rules", "https://www.rbi.org.in",
           "event", "C", "calendar_rules", FREE,
           "Advance-tax dates are computed from the Income-tax Act rule. Navratri / Dhanteras / Pitru Paksha / "
           "Sabarimala / RBI policy dates are curated by hand (workbook tab).",
           ("Dated events - sales", "Dated events - service")),
    Source(8, "Mandi crop prices", "Agmarknet via data.gov.in", "https://agmarknet.gov.in", "dynamic", "A", "agmarknet",
           FREE, "data.gov.in OGD API (free key required). Daily market prices filtered to the date range and crops.",
           ("Mandi price signal", "Mandi prices monthly 2022-25", "Harvest value by district")),
    Source(9, "District farm profile", "DES / UPAg", "https://desagri.gov.in", "static", "C", "",
           PERM, "Portal downloads (annual). Drop files in the inbox.",
           ("District farm profile", "District crop output 2022-25")),
    Source(10, "District affluence", "NFHS-6", "http://rchiips.org/nfhs", "static", "C", "",
           PERM, "One survey; refresh only when a new round is published. (MoSPI's API also lists an NFHS dataset.)",
           ("District affluence (NFHS-6)",)),
    Source(11, "District population", "Census of India 2011", "https://censusindia.gov.in", "static", "C", "",
           PERM, "Static until the next census.", ("District population (Census)",)),
    Source(12, "State employment", "PLFS (MoSPI)", "https://www.mospi.gov.in", "dynamic", "C", "",
           PERM, "MoSPI has an official API (PLFS dataset, needs indicator/frequency codes) - not wired in v1; "
                 "annual/quarterly so manual refresh is fine.",
           ("State employment (PLFS 2025)", "State employment 2021-24 (PLFS)")),
    Source(13, "State fuel prices and tax", "PPAC", "https://www.ppac.gov.in", "dynamic", "C", "",
           PERM, "Prices are published as HTML/Excel tables and PDF editions; no API. Download and drop in inbox.",
           ("State fuel prices and tax", "State fuel prices 2021-2026", "Fuel prices monthly (4 metros)")),
    Source(14, "EV state incentives", "State EV policies / BEE e-Yatra / PIB", "https://evyatra.beeindia.gov.in",
           "event", "C", "", PERM, "Policy documents; read by hand.", ("EV state incentives",)),
    Source(15, "Public EV charging", "BEE public charging register", "https://evyatra.beeindia.gov.in",
           "dynamic", "C", "", PERM, "Register download; latest published edition.",
           ("Public EV charging", "State EV charging 2023-25")),
    Source(16, "Search interest", "Google Trends", "https://trends.google.com", "dynamic", "B", "",
           TBC, "No stable access: pytrends is archived (Apr 2025) and Google's official API is alpha-by-application. "
                "Not implemented on purpose - apply for the alpha, or use a paid SERP/Trends vendor.",
           ("Search interest (Google Trends)", "Search seasonality (Trends)", "Search term benchmark (Trends)")),
    Source(17, "Drive destinations", "State tourism sites; Open-Meteo geocoding", "https://open-meteo.com",
           "static", "C", "", TBC, "Static list; Open-Meteo's free tier is non-commercial only.",
           ("Drive destinations", "Tourism destinations")),
    Source(18, "Weather warnings", "IMD alerts via NDMA SACHET", "https://sachet.ndma.gov.in", "live", "A", "sachet",
           FREE, "Public CAP/RSS feed. LIVE ONLY: no history. The tool appends each run to an archive; "
                 "schedule it (e.g. hourly) to build the history T14 needs.", ()),
    Source(19, "Mountain terrain", "Copernicus DEM GLO-90 + GMBA rule", "https://dataspace.copernicus.eu", "static", "C",
           "", TBC, "Built once per PIN offline (needs a free Copernicus account).", ()),
    Source(20, "Coast and humidity", "INCOIS; Natural Earth; NASA POWER", "https://www.incois.gov.in", "static", "C",
           "", TBC, "Built once offline.", ()),
    Source(21, "City congestion", "HERE / TomTom Traffic Analytics", "-", "dynamic", "D", "",
           "Paid licence (quote awaited)", "Not bought. Nothing to fetch until a licence exists.", ()),
    Source(22, "Minimum support prices", "CACP / PIB", "https://cacp.dacnet.nic.in", "event", "C", "",
           FREE, "Announced a few times a year; enter manually.", ("MSP (support prices)",)),
    Source(23, "Crop procurement", "DFPD / FCI", "https://dfpd.gov.in", "dynamic", "C", "",
           FREE, "Parliament answers / PIB; manual.", ("Crop procurement",)),
    Source(24, "Rural wages", "Labour Bureau; RBI Handbook", "https://labourbureau.gov.in", "dynamic", "C", "",
           TBC, "Monthly PDF/Excel report; manual.", ("Rural wages (state)", "Rural wages monthly, Aug 2026")),
    Source(25, "Economy", "MoSPI (CPI, IIP, HCES); RBI (GSDP)", "https://www.mospi.gov.in", "dynamic", "A", "mospi",
           PERM, "CPI (state x sector, monthly) and IIP (monthly) via the official MoSPI API. GSDP/NSDP and HCES "
                 "are not wired (annual; MoSPI API has HCES, RBI Handbook is manual).",
           ("CPI by state", "IIP monthly", "GSDP by state", "Household consumption (HCES)")),
    Source(26, "Interest rates and vehicle credit", "RBI", "https://www.rbi.org.in", "dynamic", "C", "",
           TBC, "RBI has no documented public API; DBIE (data.rbi.org.in) exports are interactive. Repo-rate "
                "changes are few: keep them in the workbook tab. Download WALR / vehicle-loan series from DBIE.",
           ("RBI repo rate", "Lending rates (WALR)", "Vehicle loan rates", "Vehicle loan credit")),
    Source(27, "Crops: calendar, sowing and production", "DA&FW / DES / ICAR-CRIDA", "https://desagri.gov.in",
           "dynamic", "C", "", PERM, "Weekly sowing press releases and UPAg tables; manual.",
           ("Crop calendar", "Crop sowing progress", "Crop production estimates", "Crop production by state",
            "Sowing windows by district")),
    Source(28, "Rainfall", "IMD; NASA POWER", "https://mausam.imd.gov.in", "dynamic", "A", "nasa_power",
           TBC, "Daily rain/temperature/humidity per district point from NASA POWER (~50 km, a few days' lag). "
                "IMD gridded data (0.25 deg) is better for history but is a bulk download (imdlib).",
           ("Rainfall by district, Oct 2026", "Monsoon 2026 by subdivision", "Rainfall by district monthly")),
    Source(29, "Drought declarations", "State government orders", "-", "event", "C", "",
           FREE, "Reported by hand.", ("Drought declarations 2026",)),
    Source(30, "Car launches", "Maker announcements / auto press", "-", "event", "C", "",
           FREE, "Maintained by hand.", ("Car launches",)),
    Source(31, "PM-KISAN payments", "Ministry of Agriculture / PIB", "https://pmkisan.gov.in", "event", "C", "",
           FREE, "Instalment releases are announced; state amounts come from Parliament answers. Manual.",
           ("PM-KISAN by state", "PM-KISAN state estimate")),
    Source(32, "Flood exposure", "NRSC flood atlas", "https://bhuvan.nrsc.gov.in", "static", "C", "",
           PERM, "Static atlas (1998-2022).", ("District flood exposure (NRSC)",)),
    Source(33, "Heatwave days", "IMD Pune gridded Tmax", "https://imdpune.gov.in", "static", "C", "",
           PERM, "Recompute once a year from IMD gridded data.", ("District heatwave days (IMD)",)),
    Source(34, "Sub-district (taluka) list", "LGD", "https://lgdirectory.gov.in", "static", "C", "",
           TBC, "Download from LGD when boundaries change.", ("Sub-districts (LGD)",)),
    Source(35, "Competitor price cuts", "Carmakers' price lists / press releases", "-", "live", "C", "",
           FREE, "Maintained by hand; read live once the engine runs.", ()),
]

BY_ID = {s.id: s for s in SOURCES}


def select(ids: list[int] | None = None, tiers: str | None = None) -> list[Source]:
    out = SOURCES
    if ids:
        out = [s for s in out if s.id in ids]
    if tiers:
        out = [s for s in out if s.tier in tiers]
    return list(out)
