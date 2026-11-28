#!/usr/bin/env python3
"""Replay recorded ESPN payloads through parse_snapshot + GameEngine.

Usage (from the repo root):
    .venv/bin/python tools/replay.py tests/fixtures/recordings/401856764.jsonl [...]

Prints one line per recorded payload: time offset, clock, score, raw and sticky
possession, red zone, light state (marked * when it changed), events, last play.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import types
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = ROOT / "custom_components" / "football_lights"


def _load_pure_modules() -> tuple[types.ModuleType, types.ModuleType]:
    """Import espn/engine without running the package __init__ (which needs HA)."""
    pkg_name = "custom_components.football_lights"
    if "custom_components" not in sys.modules:
        cc = types.ModuleType("custom_components")
        cc.__path__ = [str(ROOT / "custom_components")]
        sys.modules["custom_components"] = cc
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(PKG_DIR)]
        sys.modules[pkg_name] = pkg
    mods = []
    for name in ("const", "models", "espn", "engine"):
        full = f"{pkg_name}.{name}"
        if full not in sys.modules:
            spec = importlib.util.spec_from_file_location(full, PKG_DIR / f"{name}.py")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[full] = mod
            spec.loader.exec_module(mod)
        mods.append(sys.modules[full])
    return mods[2], mods[3]


def read_recording(path: Path) -> list[tuple[float, dict]]:
    """Read ``{"t", "event"}`` lines, skipping a partial or corrupt line."""
    rows: list[tuple[float, dict]] = []
    with path.open() as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue  # recorder may be mid-write
            if isinstance(obj, dict) and isinstance(obj.get("event"), dict):
                rows.append((float(obj.get("t", 0)), obj["event"]))
    return rows


def _side(info, side) -> str:
    return info.team(side).abbreviation if side is not None else "-"


def replay(path: Path, out=sys.stdout) -> None:
    espn, engine_mod = _load_pure_modules()
    rows = read_recording(path)
    if not rows:
        print(f"== {path.name}: no payloads", file=out)
        return
    league = "college-football"
    info = espn.parse_game_info(rows[0][1], league)
    eng = engine_mod.GameEngine(info)
    t0 = rows[0][0]
    print(f"== {path.name}: {info.name} ({info.short_name}), {len(rows)} payloads", file=out)
    print(
        f"{'+t':>7} {'clock':<14} {'score':<13} {'poss':<5} {'stick':<5} {'rz':<3} "
        f"{'state':<17} events | last play",
        file=out,
    )
    last_state = None
    for t, event in rows:
        snap = espn.parse_snapshot(event, info)
        out_ = eng.update(snap, datetime.fromtimestamp(t, UTC))
        offset = int(t - t0)
        mark = "*" if out_.state != last_state else " "
        last_state = out_.state
        score = f"{info.away.abbreviation} {snap.away_score}-{snap.home_score} {info.home.abbreviation}"
        evs = ", ".join(
            f"{e.type.value}"
            + (f"[{_side(info, e.side)}]" if e.side else "")
            + (f"{e.points:+d}" if e.points else "")
            for e in out_.events
        )
        play = (snap.last_play_type or "") + (
            f" ({snap.last_play_score_value})" if snap.last_play_score_value else ""
        )
        print(
            f"{offset // 60:>4}:{offset % 60:02d} {snap.status_detail[:14]:<14} {score:<13} "
            f"{_side(info, snap.possession):<5} {_side(info, eng.possession):<5} "
            f"{'RZ' if snap.red_zone else '':<3} {mark}{out_.state.value:<16} "
            f"{evs} | {play} | {snap.down_distance_text or ''}",
            file=out,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("recordings", nargs="+", type=Path)
    args = parser.parse_args()
    for path in args.recordings:
        replay(path)
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
