#!/usr/bin/env python3
"""Record live ESPN single-event payloads as test fixtures.

Polls the lightweight single-event scoreboard endpoint for each event id and
appends the raw payload to ``<out>/<event_id>.jsonl`` whenever the parts we care
about (status, scores, situation) change. One JSON object per line:

    {"t": <unix seconds>, "event": <raw ESPN event payload>}

Usage:
    python3 tools/record_live.py --out tests/fixtures/recordings \
        --minutes 30 401856764 401856760

Standard library only, so it runs anywhere without a venv.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

BASE = "https://site.api.espn.com/apis/site/v2/sports/football/{league}/scoreboard/{event_id}"


def fetch(league: str, event_id: str) -> dict:
    url = BASE.format(league=league, event_id=event_id)
    req = urllib.request.Request(url, headers={"User-Agent": "ha-football-lights-recorder/0.1"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.load(resp)


def fingerprint(event: dict) -> str:
    """The subset of the payload whose change is worth a new line."""
    comp = (event.get("competitions") or [{}])[0]
    status = event.get("status") or comp.get("status") or {}
    situation = dict(comp.get("situation") or {})
    last_play = situation.pop("lastPlay", None) or {}
    return json.dumps(
        {
            "status": (status.get("type") or {}).get("name"),
            "period": status.get("period"),
            "scores": [(c.get("id"), c.get("score")) for c in comp.get("competitors", [])],
            "situation": situation,
            "last_play_id": last_play.get("id"),
        },
        sort_keys=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("event_ids", nargs="+")
    parser.add_argument("--league", default="college-football")
    parser.add_argument("--out", default="tests/fixtures/recordings")
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--minutes", type=float, default=30.0)
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    last: dict[str, str] = {}
    done: set[str] = set()
    deadline = time.time() + args.minutes * 60

    while time.time() < deadline and len(done) < len(args.event_ids):
        for event_id in args.event_ids:
            if event_id in done:
                continue
            try:
                event = fetch(args.league, event_id)
            except Exception as err:  # noqa: BLE001 - a recorder should keep going
                print(f"{event_id}: fetch failed: {err}", file=sys.stderr)
                continue
            fp = fingerprint(event)
            if fp != last.get(event_id):
                last[event_id] = fp
                with (out / f"{event_id}.jsonl").open("a") as fh:
                    fh.write(json.dumps({"t": round(time.time(), 1), "event": event}) + "\n")
            state = ((event.get("status") or {}).get("type") or {}).get("state")
            if state == "post":
                done.add(event_id)
                print(f"{event_id}: final, stopping")
        time.sleep(args.interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
