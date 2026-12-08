#!/usr/bin/env python3
"""
What is normal rain for a given week here: docs/data/rain_normals.json.

    python analysis/rain_normals.py

The house's own station starts in September 2025, too short for a normal. The
NOAA co-op gauge at Kentfield (GHCN USC00044500) is two miles away, has daily
rain back past 1990, and matched the station within 1 % over water year 2026
(36.1 in against 35.7). From its record since October 1990 this writes, for
every calendar day:

  mean_in   the average rain on that date, smoothed over the 15 days around it,
            so the normal for any stretch of dates is the sum of its days
  wk_ge1    how often the 7 days starting on that date brought 1 in or more (%)

The planner shows these next to the ensemble odds, because raw model amounts
only mean something against what is usual for the dates. Re-run it once a year.

Host needed: www.ncei.noaa.gov
"""
import csv
import io
import json
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import fetchers as F          # noqa: E402

OUT = ROOT / "docs" / "data" / "rain_normals.json"
STATION, NAME, FIRST = "USC00044500", "Kentfield", date(1990, 10, 1)


def main():
    r = requests.get("https://www.ncei.noaa.gov/access/services/data/v1", headers=F.UA, timeout=120, params={
        "dataset": "daily-summaries", "stations": STATION, "dataTypes": "PRCP", "units": "standard",
        "format": "csv", "startDate": FIRST.isoformat(), "endDate": date.today().isoformat()})
    r.raise_for_status()
    rain = {}
    for row in csv.DictReader(io.StringIO(r.text)):
        v = (row.get("PRCP") or "").strip()
        if v:
            rain[date.fromisoformat(row["DATE"])] = float(v)
    if len(rain) < 5000:
        raise SystemExit(f"only {len(rain)} daily readings came back")
    last = max(rain)

    by_md = defaultdict(list)                      # every reading within 7 days of each calendar date
    for d, v in rain.items():
        for k in range(-7, 8):
            by_md[(d + timedelta(days=k)).strftime("%m-%d")].append(v)
    weeks = defaultdict(list)                      # 7-day totals by starting date, complete weeks only
    for d in rain:
        vals = [rain.get(d + timedelta(days=k)) for k in range(7)]
        if all(v is not None for v in vals):
            weeks[d.strftime("%m-%d")].append(sum(vals))
    days = {}
    for md in sorted(by_md):
        if md == "02-29":
            continue
        w = weeks.get(md, [])
        days[md] = {"mean_in": round(sum(by_md[md]) / len(by_md[md]), 3),
                    "wk_ge1": round(100 * sum(x >= 1 for x in w) / len(w)) if w else None}
    out = {
        "_how": "Written by analysis/rain_normals.py from NOAA daily rain at the Kentfield co-op gauge.",
        "station": STATION, "name": NAME, "from": FIRST.isoformat(), "through": last.isoformat(),
        "years": round((last - FIRST).days / 365.25, 1),
        "annual_mean_in": round(sum(v["mean_in"] for v in days.values()), 1),
        "days": days,
    }
    OUT.write_text(json.dumps(out, indent=0) + "\n", encoding="utf-8")
    dec = sum(days[f"12-{d:02d}"]["mean_in"] for d in range(15, 28))
    print(f"{NAME}: {len(rain)} daily readings {FIRST} -> {last}; annual mean {out['annual_mean_in']} in; "
          f"Dec 15-27 normal {dec:.2f} in; wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
