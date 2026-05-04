#!/usr/bin/env python3
"""CLI: save raw LinkedIn people-search HTML (same as POST /search/raw)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.scraper.linkedin_scraper import dump_people_search_raw_html


def main() -> int:
    p = argparse.ArgumentParser(description="Dump raw people-search page HTML to data/debug/.")
    p.add_argument("--company", default="Google")
    p.add_argument("--role", default="Software Engineer Intern")
    p.add_argument(
        "--geo-urns",
        default="",
        help="Comma-separated LinkedIn geo facet IDs (e.g. 103644278 for United States).",
    )
    args = p.parse_args()
    gids: list[str] | None = None
    if args.geo_urns.strip():
        gids = [x.strip() for x in args.geo_urns.split(",") if x.strip()]
    try:
        meta = dump_people_search_raw_html(args.company, args.role, geo_urns=gids)
    except Exception as e:
        print("FAIL:", e, file=sys.stderr)
        return 1
    print(json.dumps(meta, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
