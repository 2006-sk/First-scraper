#!/usr/bin/env python3
"""
Run the full /search pipeline in one process (FastAPI TestClient).

Use this from Terminal.app / iTerm so stdin is a TTY: after Chrome opens, log in to
LinkedIn, then press ENTER in this terminal when prompted.

    cd linkedin-scraper-custom
    python3 scripts/run_e2e_local.py --company Google --role "Software Engineer Intern"

Requires: Chrome. Full pipeline also needs Ollama. Use ``--raw`` to only dump HTML (no Ollama).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
from fastapi.testclient import TestClient

from app.api.main import app


def main() -> int:
    parser = argparse.ArgumentParser(description="E2E: scrape + SQLite + Ollama rank (same as POST /search).")
    parser.add_argument("--company", default="Google")
    parser.add_argument("--role", default="Software Engineer Intern")
    parser.add_argument(
        "--raw",
        action="store_true",
        help="Only save raw people-search HTML to data/debug/ (POST /search/raw). No DB, no Ollama.",
    )
    parser.add_argument(
        "--geo-urns",
        default="",
        metavar="IDS",
        help="Comma-separated LinkedIn geo facet IDs for this run (e.g. 103644278=USA). "
        "Empty: use LINKEDIN_GEO_URNS from .env if set.",
    )
    args = parser.parse_args()

    # Long read timeout: Selenium + Ollama can take several minutes (raw dump is shorter).
    read_s = 120.0 if args.raw else 900.0
    timeout = httpx.Timeout(connect=60.0, read=read_s, write=60.0, pool=60.0)

    path = "/search/raw" if args.raw else "/search"
    body: dict = {"company": args.company, "role": args.role}
    if args.geo_urns.strip():
        body["geo_urns"] = [x.strip() for x in args.geo_urns.split(",") if x.strip()]

    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.post(path, json=body, timeout=timeout)

    print("HTTP", r.status_code)
    try:
        body = r.json()
    except Exception:
        print(r.text)
        return 1

    if r.status_code != 200:
        print(json.dumps(body, indent=2) if isinstance(body, (dict, list)) else body)
        return 1

    print(json.dumps(body, indent=2))
    if args.raw and isinstance(body, dict):
        print("\nOpen the HTML paths above in Chrome to inspect the DOM and update the parser.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
