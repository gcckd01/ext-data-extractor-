from __future__ import annotations

import argparse
import sys

import pandas as pd

from .checks import run_checks
from .core import DateRange, load_config, run_sources
from .registry import SOURCES, select


def _ids(s):
    return [int(x) for x in s.split(",")] if s else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="extdata", description="Pull MSIL external data for a date range")
    ap.add_argument("--env", default=".env")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("catalog", help="list all 35 sources with tier / kind / how")
    sub.add_parser("check", help="live-probe every automatic source from this machine")
    r = sub.add_parser("run", help="pull data for a date range")
    r.add_argument("--start", required=True, help="YYYY-MM-DD")
    r.add_argument("--end", required=True, help="YYYY-MM-DD")
    r.add_argument("--sources", help="comma-separated source numbers, e.g. 4,8,25")
    r.add_argument("--tiers", default="ABC", help="tiers to run (default ABC; D is never fetchable)")
    r.add_argument("--workbook", help="path to your .xlsx workbook or folder of per-tab CSVs")
    r.add_argument("--out", help="output folder")
    a = ap.parse_args(argv)
    cfg = load_config(a.env)

    if a.cmd == "catalog":
        df = pd.DataFrame([{"#": s.id, "source": s.name, "tier": s.tier, "kind": s.kind,
                            "connector": s.connector or ("reference" if s.tier != "D" else "-"),
                            "terms": s.terms, "how": s.how} for s in SOURCES])
        with pd.option_context("display.max_colwidth", 70, "display.width", 250):
            print(df.drop(columns=["how"]).to_string(index=False))
        print("\nTier A = stable API | B = fragile automatic | C = manual drop-in | D = paid, not available")
        return 0
    if a.cmd == "check":
        res = run_checks(cfg)
        for x in res:
            print(f"{x['status']:5} {x['source']:42} {x['seconds']:>5}s  {x['detail']}")
        return 0 if all(x["status"] == "PASS" for x in res) else 1
    if a.workbook:
        cfg["WORKBOOK_PATH"] = a.workbook
    dr = DateRange.parse(a.start, a.end)
    srcs = select(_ids(a.sources), None if a.sources else a.tiers)
    out, results = run_sources(srcs, dr, cfg, a.out, progress=print)
    print(f"\nOutput: {out}")
    summ = pd.Series([x.status for x in results]).value_counts().to_dict()
    print("Summary:", summ)
    return 0 if not any(x.status == "failed" for x in results) else 2


if __name__ == "__main__":
    sys.exit(main())
