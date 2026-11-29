#!/usr/bin/env python3
"""Measure how long each score took to reach the ESPN feed, by score type.

For every field goal and touchdown inside a recording's time window, compares
ESPN's own timestamp for the play (``wallclock`` in the core API play list)
with the moment the score changed in the recorded single-event feed.

Usage (from the repo root):
    python3 tools/score_latency.py                      # every saved recording
    python3 tools/score_latency.py tests/fixtures/recordings/401856757.jsonl

Recordings come from ``tools/record_live.py``; resolution is that recorder's
polling interval. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

PLAYS = (
    "https://sports.core.api.espn.com/v2/sports/football/leagues/{league}"
    "/events/{event_id}/competitions/{event_id}/plays?limit=400"
)
DEFAULT_DIR = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "recordings"
# A score that has not shown up this long after the play is a different event.
MAX_LATENCY = 240


def fetch_plays(league: str, event_id: str) -> list[dict]:
    url = PLAYS.format(league=league, event_id=event_id)
    req = urllib.request.Request(url, headers={"User-Agent": "ha-football-lights-recorder/0.1"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp).get("items", [])


def play_kind(play: dict) -> str | None:
    if not play.get("scoringPlay") or not play.get("wallclock"):
        return None
    text = (play.get("type") or {}).get("text", "")
    if text == "Field Goal Good":
        return "FG"
    return "TD" if "Touchdown" in text else None


def scores(event: dict) -> dict[str, int]:
    comp = (event.get("competitions") or [{}])[0]
    return {c["homeAway"]: int(c.get("score") or 0) for c in comp.get("competitors", [])}


def latency(rows: list[dict], kind: str, played_at: float) -> float | None:
    """Seconds from the play to the first sample whose score moved by that play."""
    before = None
    for row in rows:
        now = scores(row["event"])
        if row["t"] <= played_at:
            before = now
            continue
        if before is None or row["t"] - played_at > MAX_LATENCY:
            return None
        if now != before:
            gained = {now[side] - before[side] for side in now}
            expected = {3} if kind == "FG" else {6, 7}
            return row["t"] - played_at if gained & expected else None
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("recordings", nargs="*", type=Path)
    parser.add_argument("--league", default="college-football")
    args = parser.parse_args()

    paths = args.recordings or sorted(DEFAULT_DIR.glob("*.jsonl"))
    found: dict[str, list[float]] = {"FG": [], "TD": []}
    for path in paths:
        rows = [json.loads(line) for line in path.read_text().splitlines() if line]
        try:
            plays = fetch_plays(args.league, path.stem)
        except OSError as err:
            print(f"{path.stem}: could not fetch plays: {err}", file=sys.stderr)
            continue
        for play in plays:
            kind = play_kind(play)
            if kind is None:
                continue
            played_at = datetime.fromisoformat(play["wallclock"].replace("Z", "+00:00")).timestamp()
            if not rows[0]["t"] < played_at < rows[-1]["t"]:
                continue
            seconds = latency(rows, kind, played_at)
            when = datetime.fromtimestamp(played_at).strftime("%H:%M:%S")
            text = (play.get("text") or "")[:60]
            if seconds is None:
                print(f"{path.stem}  {kind}  {when}  no matching score change  | {text}")
                continue
            found[kind].append(seconds)
            print(f"{path.stem}  {kind}  {when}  {seconds:5.1f} s  | {text}")

    for kind, values in found.items():
        if values:
            ordered = ", ".join(f"{v:.0f}" for v in sorted(values))
            print(f"{kind}: n={len(values)} median {statistics.median(values):.0f} s  [{ordered}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
