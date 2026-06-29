#!/usr/bin/env python3
"""Summarize a perf log into a per-action attribution table. Handles BOTH perf sources:

1. Python RPC log (agent/runs/<run_id>/perf.jsonl) — one JSON object per line,
   {action, ts, connect_ms, total_ms}, written by env/actions.py:_post_message. This is the
   end-to-end per-primitive round trip as seen by the agent (connect + transfer + in-game exec).

2. Mod phase log (Mods/StardojoMod/MyModLog.txt) — lines containing
   "PERF,<hh:mm:ss.fff>,<method>,wait_ms=N,exec_ms=N[,busy=1]", written by ModEntry.cs. This is
   the in-game view: wait_ms (waitForReady idle polling) vs exec_ms (the skill itself, incl. the
   observe serialize/screenshot cost). Other log lines in the file are ignored.

The format is auto-detected (first non-empty line starting with '{' => jsonl, else mod log).

Usage:
    uv run python cli/analyze_perf.py agent/runs/<run_id>/perf.jsonl
    uv run python cli/analyze_perf.py "<Stardew>/Mods/StardojoMod/MyModLog_<ts>.txt"

Passing a directory instead of a file picks the newest perf file inside it (the latest
MyModLog_<ts>.txt for the mod dir, or perf.jsonl for a run dir):
    uv run python cli/analyze_perf.py "<Stardew>/Mods/StardojoMod"
    uv run python cli/analyze_perf.py agent/runs/<run_id>
"""
import glob
import json
import os
import sys
from collections import defaultdict


def _analyze_jsonl(lines: list[str]) -> int:
    recs = [json.loads(l) for l in lines if l.strip()]
    if not recs:
        print("no records")
        return 1

    wall = sum(r["total_ms"] for r in recs)
    by_total = defaultdict(list)
    by_connect = defaultdict(list)
    for r in recs:
        by_total[r["action"]].append(r["total_ms"])
        if r.get("connect_ms") is not None:
            by_connect[r["action"]].append(r["connect_ms"])

    print("source: Python RPC log (end-to-end round trip)\n")
    print(f"{'action':24} {'n':>4} {'total_ms':>10} {'mean_ms':>9} {'connect_ms':>11} {'%wall':>7}")
    for action, xs in sorted(by_total.items(), key=lambda kv: -sum(kv[1])):
        tot = sum(xs)
        connect = sum(by_connect.get(action, [])) or 0.0
        print(f"{action:24} {len(xs):>4} {tot:>10.0f} {tot / len(xs):>9.1f} "
              f"{connect:>11.0f} {100 * tot / wall:>6.1f}%")

    connect_total = sum(c for cs in by_connect.values() for c in cs)
    print(f"\ntotal RPC wall: {wall / 1000:.1f}s across {len(recs)} calls "
          f"(connect: {connect_total / 1000:.1f}s, {100 * connect_total / wall:.1f}%)")

    print("\nslowest calls:")
    for r in sorted(recs, key=lambda r: -r["total_ms"])[:10]:
        print(f"  {r['total_ms']:>8.0f} ms  {r['action']}")
    return 0


def _num(v: str):
    """Parse a perf field value as int, then float, else leave as string."""
    try:
        return int(v)
    except ValueError:
        try:
            return float(v)
        except ValueError:
            return v


def _parse_mod_perf_line(line: str) -> dict | None:
    """Parse one 'PERF,<ts>,<method>,wait_ms=N,exec_ms=N[,busy=1]' line into a dict, or None.

    The line is prefixed with a logger timestamp ('... - PERF,...'); we slice from 'PERF,'.
    """
    idx = line.find("PERF,")
    if idx == -1:
        return None
    fields = line[idx + len("PERF,"):].strip().split(",")
    if len(fields) < 2:
        return None
    rec = {"ts": fields[0], "method": fields[1]}
    for kv in fields[2:]:
        k, _, v = kv.partition("=")
        rec[k] = _num(v)
    return rec


def _parse_move_perf_line(line: str) -> dict | None:
    """Parse one 'PERF_MOVE,<ts>,dist=N,setup_ms=N,pathfind_ms=N,traverse_ms=N,postcheck_ms=N'
    line (emitted by ActionsAPI.move_relative) into a dict, or None."""
    idx = line.find("PERF_MOVE,")
    if idx == -1:
        return None
    fields = line[idx + len("PERF_MOVE,"):].strip().split(",")
    if not fields:
        return None
    rec = {"ts": fields[0]}
    for kv in fields[1:]:
        k, _, v = kv.partition("=")
        rec[k] = _num(v)
    return rec


def _parse_surround_perf_line(line: str) -> dict | None:
    """Parse one 'PERF_SURROUND,<ts>,tiles=N,scan_ms=N,total_ms=N' line (emitted by
    Actions.GetSurroundings) into a dict, or None."""
    idx = line.find("PERF_SURROUND,")
    if idx == -1:
        return None
    fields = line[idx + len("PERF_SURROUND,"):].strip().split(",")
    if not fields:
        return None
    rec = {"ts": fields[0]}
    for kv in fields[1:]:
        k, _, v = kv.partition("=")
        rec[k] = _num(v)
    return rec


_SURROUND_PHASES = ("scan_ms",)


def _print_surround_breakdown(lines: list[str]) -> None:
    """If the mod log has PERF_SURROUND lines, print where GetSurroundings spends its time."""
    recs = [r for r in (_parse_surround_perf_line(l) for l in lines) if r is not None]
    if not recs:
        return
    n = len(recs)
    totals = {p: sum(r.get(p, 0) for r in recs) for p in _SURROUND_PHASES}
    total_ms = sum(r.get("total_ms", 0) for r in recs)
    tiles = sum(r.get("tiles", 0) for r in recs)

    print("\nGetSurroundings phase breakdown:\n")
    print(f"{'phase':12} {'total_ms':>10} {'mean_ms':>9} {'%total':>7}")
    for p in _SURROUND_PHASES:
        tot = totals[p]
        pct = (100 * tot / total_ms) if total_ms else 0.0
        print(f"{p:12} {tot:>10.1f} {tot / n:>9.2f} {pct:>6.1f}%")
    print(f"{'total_ms':12} {total_ms:>10.1f} {total_ms / n:>9.2f} {100.0:>6.1f}%")
    print(f"\n{n} observes, total {total_ms / 1000:.1f}s "
          f"(mean {total_ms / n:.1f} ms/observe, mean {tiles / n:.0f} tiles/observe)")

    # Sub-tile breakdown of the scan phase (props / gather / placeable), if present.
    scan_subs = ("layer_ms", "propget_ms", "propiter_ms", "gather_ms", "placeable_ms")
    sub_totals = {p: sum(r.get(p, 0) for r in recs) for p in scan_subs}
    if any(sub_totals.values()):
        scan_total = sum(r.get("scan_ms", 0) for r in recs)
        accounted = sum(sub_totals.values())
        print("\n  scan_ms sub-breakdown (per-tile work):\n")
        print(f"  {'phase':14} {'total_ms':>10} {'mean_ms':>9} {'%scan':>7}")
        for p in scan_subs:
            tot = sub_totals[p]
            pct = (100 * tot / scan_total) if scan_total else 0.0
            print(f"  {p:14} {tot:>10.1f} {tot / n:>9.2f} {pct:>6.1f}%")
        other = scan_total - accounted
        pct = (100 * other / scan_total) if scan_total else 0.0
        print(f"  {'other/alloc':14} {other:>10.1f} {other / n:>9.2f} {pct:>6.1f}%")

    # propiter drill-down: is it ToString, concat, or sheer property count?
    propiter_total = sum(r.get("propiter_ms", 0) for r in recs)
    iter_subs = ("tostring_ms", "concat_ms")
    iter_totals = {p: sum(r.get(p, 0) for r in recs) for p in iter_subs}
    propcount = sum(r.get("propcount", 0) for r in recs)
    tiles_with_props = sum(r.get("tiles_with_props", 0) for r in recs)
    if any(iter_totals.values()) or propcount:
        print("\n  propiter_ms drill-down:\n")
        print(f"  {'phase':16} {'total_ms':>10} {'mean_ms':>9} {'%propiter':>10}")
        for p in iter_subs:
            tot = iter_totals[p]
            pct = (100 * tot / propiter_total) if propiter_total else 0.0
            print(f"  {p:16} {tot:>10.1f} {tot / n:>9.2f} {pct:>9.1f}%")
        enum_other = propiter_total - sum(iter_totals.values())
        pct = (100 * enum_other / propiter_total) if propiter_total else 0.0
        print(f"  {'enum/foreach':16} {enum_other:>10.1f} {enum_other / n:>9.2f} {pct:>9.1f}%")
        per_prop_us = (1000 * propiter_total / propcount) if propcount else 0.0
        print(f"\n  {propcount} properties iterated over {tiles_with_props} tiles-with-props "
              f"({propcount / n:.0f} props/observe, "
              f"{propcount / tiles_with_props if tiles_with_props else 0:.1f} props/tile-with-props, "
              f"{per_prop_us:.2f} us/property)")


_MOVE_PHASES = ("setup_ms", "pathfind_ms", "traverse_ms", "postcheck_ms")


def _print_move_breakdown(lines: list[str]) -> None:
    """If the mod log has PERF_MOVE lines, print where move_relative spends its time."""
    recs = [r for r in (_parse_move_perf_line(l) for l in lines) if r is not None]
    if not recs:
        return
    totals = {p: sum(r.get(p, 0) for r in recs) for p in _MOVE_PHASES}
    grand = sum(totals.values())

    print("\nmove_relative phase breakdown:\n")
    print(f"{'phase':14} {'total_ms':>10} {'mean_ms':>9} {'%move':>7}")
    for p in _MOVE_PHASES:
        tot = totals[p]
        pct = (100 * tot / grand) if grand else 0.0
        print(f"{p:14} {tot:>10.0f} {tot / len(recs):>9.1f} {pct:>6.1f}%")
    print(f"\n{len(recs)} moves, total {grand / 1000:.1f}s "
          f"(mean dist {sum(r.get('dist', 0) for r in recs) / len(recs):.1f} tiles)")


def _analyze_mod_log(lines: list[str]) -> int:
    recs = [r for r in (_parse_mod_perf_line(l) for l in lines) if r is not None]
    if not recs:
        print("no PERF lines found in mod log")
        return 1

    exec_wall = sum(r.get("exec_ms", 0) for r in recs)
    wait_wall = sum(r.get("wait_ms", 0) for r in recs)
    by_exec = defaultdict(list)
    by_wait = defaultdict(list)
    for r in recs:
        by_exec[r["method"]].append(r.get("exec_ms", 0))
        by_wait[r["method"]].append(r.get("wait_ms", 0))

    print("source: StardojoMod phase log (in-game wait vs exec)\n")
    print(f"{'method':28} {'n':>4} {'exec_ms':>9} {'mean':>8} {'wait_ms':>9} {'%exec':>7}")
    for method, xs in sorted(by_exec.items(), key=lambda kv: -sum(kv[1])):
        tot = sum(xs)
        wait = sum(by_wait.get(method, []))
        pct = (100 * tot / exec_wall) if exec_wall else 0.0
        print(f"{method:28} {len(xs):>4} {tot:>9.0f} {tot / len(xs):>8.1f} "
              f"{wait:>9.0f} {pct:>6.1f}%")

    print(f"\ntotal exec: {exec_wall / 1000:.1f}s, total wait: {wait_wall / 1000:.1f}s "
          f"across {len(recs)} commands")

    print("\nslowest commands (exec_ms):")
    for r in sorted(recs, key=lambda r: -r.get("exec_ms", 0))[:10]:
        print(f"  {r.get('exec_ms', 0):>8} ms  {r['method']}")

    _print_move_breakdown(lines)
    _print_surround_breakdown(lines)
    return 0


def _resolve_path(path: str) -> str:
    """If ``path`` is a directory, pick the newest perf file inside it. Mod-log rotation now
    names files MyModLog_<ts>.txt, so pointing at the mod dir (or a run dir holding perf.jsonl)
    and letting this grab the latest is far less error-prone than typing the timestamped name."""
    if not os.path.isdir(path):
        return path
    candidates = glob.glob(os.path.join(path, "MyModLog_*.txt"))
    perf_jsonl = os.path.join(path, "perf.jsonl")
    if os.path.isfile(perf_jsonl):
        candidates.append(perf_jsonl)
    if not candidates:
        raise SystemExit(f"no MyModLog_*.txt or perf.jsonl found in {path}")
    latest = max(candidates, key=os.path.getmtime)
    print(f"(latest: {latest})\n")
    return latest


def main(path: str) -> int:
    path = _resolve_path(path)
    lines = open(path, encoding="utf-8", errors="replace").readlines()
    first = next((l for l in lines if l.strip()), "")
    if first.lstrip().startswith("{"):
        return _analyze_jsonl(lines)
    return _analyze_mod_log(lines)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: analyze_perf.py <perf.jsonl | MyModLog.txt>")
    raise SystemExit(main(sys.argv[1]))
