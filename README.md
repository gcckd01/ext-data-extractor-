# MSIL external data puller

Pulls the external sources listed in *MSIL External Data - Sales and Service - Detailed* for a date range, into one
folder of CSVs plus a run report saying exactly what worked, what was skipped and why.

## Setup
```bash
pip install -r requirements.txt
cp .env.example .env            # add DATA_GOV_IN_API_KEY (free) and point DISTRICTS_FILE / WORKBOOK_PATH
python -m extdata check         # FIRST: probes every automatic source from your network
python -m extdata catalog       # the 35 sources, tier, kind, terms
python -m extdata run --start 2026-10-01 --end 2026-10-31 --workbook "MSIL External Data.xlsx"
streamlit run app.py            # same thing with a UI
python -m pytest -q tests       # offline logic tests
```
Options: `--sources 4,8,25` for specific sources, `--tiers A` for the stable ones only.

## What "covers everything" means here
| Tier | Meaning | Sources |
|---|---|---|
| A | stable official API, fetched automatically | 8 Mandi, 18 IMD alerts (live only), 25 CPI/IIP, 28 Rainfall/temperature |
| B | automatic but fragile (community mirror / unofficial) | 4 VAHAN. 16 Google Trends is deliberately NOT implemented |
| C | no machine access: the tool filters the date range and merges what you put in the workbook tab or `manual_inbox/NN_*.csv` | the rest, incl. 6/7 where rule-based dates (advance tax) and central holidays are added automatically |
| D | paid, not bought | 21 City congestion |

`static` sources (Census, NFHS, flood atlas, LGD, terrain...) ignore the date range; they are copied from the workbook.
Every run writes `_run_report.csv`: status per source = ok / partial / skipped / failed, with the reason.

## Things you must know
* **IMD alerts (18) have no history.** Run `extdata run --sources 18` on a schedule (hourly cron); each run appends to
  `archive/sachet_alerts.csv`. Nothing before the first run can be recovered.
* **VAHAN (4)** is monthly by RTO from a community mirror, not an official feed, and has no maker x fuel x class
  cross-tab. `all_makers_all_classes_registrations` includes two-wheelers: it is not a car-share denominator. Your sheet
  already plans to replace this with MSIL-provided data; do that for production.
* **CPI** base-2012 and base-2024 are returned unlinked; apply MoSPI's linking factors (in your sheet) downstream.
* **NASA POWER** lags real time by a few days and is ~50 km resolution; `districts.csv` needs lgd_code,lat,lon (export
  from your "District weather calendar" tab). Rain/heat tests may prefer IMD gridded data (bulk download, not wired).
* **Licences:** your sheet marks most sources "permission needed for commercial use" - get that before production.
  Open-Meteo's free tier is non-commercial; Google Trends terms are unconfirmed.
* Date filters on workbook tabs are heuristic (first column named date/start/month/period). The report says which
  column was used or "NO date column found - full tab".
