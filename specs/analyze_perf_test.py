import importlib.util
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "analyze_perf", PROJECT_ROOT / "cli" / "analyze_perf.py"
)
analyze_perf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(analyze_perf)


def test_analyze_perf_aggregates_per_action_and_sums_wall(tmp_path, capsys):
    log = tmp_path / "perf.jsonl"
    rows = [
        {"action": "move", "ts": 1, "connect_ms": 1.0, "total_ms": 100.0},
        {"action": "move", "ts": 2, "connect_ms": 1.0, "total_ms": 300.0},
        {"action": "observe_v2", "ts": 3, "connect_ms": 2.0, "total_ms": 600.0},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    rc = analyze_perf.main(str(log))
    out = capsys.readouterr().out

    assert rc == 0
    assert "move" in out and "observe_v2" in out
    # wall = 100 + 300 + 600 = 1000 ms across 3 calls
    assert "total RPC wall: 1.0s across 3 calls" in out


def test_analyze_perf_returns_1_on_empty(tmp_path):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    assert analyze_perf.main(str(empty)) == 1


def test_parse_mod_perf_line_extracts_method_and_phases():
    line = "2026-06-12 17:03:38 - PERF,17:03:38.188,observe_v2_light,wait_ms=0,exec_ms=102"
    rec = analyze_perf._parse_mod_perf_line(line)
    assert rec == {"ts": "17:03:38.188", "method": "observe_v2_light", "wait_ms": 0, "exec_ms": 102}


def test_parse_mod_perf_line_ignores_non_perf_lines():
    assert analyze_perf._parse_mod_perf_line("2026-06-12 17:03:38 - some other log line") is None


def test_resolve_path_picks_newest_rotated_mod_log(tmp_path):
    import os
    old = tmp_path / "MyModLog_20260613_100000.txt"
    new = tmp_path / "MyModLog_20260613_160000.txt"
    old.write_text("old\n")
    new.write_text("new\n")
    os.utime(old, (1000, 1000))
    os.utime(new, (2000, 2000))

    assert analyze_perf._resolve_path(str(tmp_path)) == str(new)


def test_resolve_path_passes_through_a_file(tmp_path):
    f = tmp_path / "perf.jsonl"
    f.write_text("{}\n")
    assert analyze_perf._resolve_path(str(f)) == str(f)


def test_analyze_perf_auto_detects_mod_log(tmp_path, capsys):
    log = tmp_path / "MyModLog.txt"
    log.write_text(
        "2026-06-12 17:03:38 - starting up\n"
        "2026-06-12 17:03:38 - PERF,17:03:38.1,observe_v2,wait_ms=0,exec_ms=200\n"
        "2026-06-12 17:03:39 - PERF,17:03:39.1,move_relative,wait_ms=50,exec_ms=300\n"
        "2026-06-12 17:03:40 - PERF,17:03:40.1,move_relative,wait_ms=0,exec_ms=100,busy=1\n"
    )

    rc = analyze_perf.main(str(log))
    out = capsys.readouterr().out

    assert rc == 0
    assert "StardojoMod phase log" in out
    # move_relative exec = 300 + 100 = 400 ms dominates over observe_v2's 200 ms
    assert "move_relative" in out and "observe_v2" in out
    assert "total exec: 0.6s, total wait: 0.1s across 3 commands" in out


def test_parse_move_perf_line_extracts_phases():
    line = ("2026-06-13 16:40:00 - PERF_MOVE,16:40:00.123,dist=5,"
            "setup_ms=1,pathfind_ms=3,traverse_ms=900,postcheck_ms=0")
    rec = analyze_perf._parse_move_perf_line(line)
    assert rec == {"ts": "16:40:00.123", "dist": 5, "setup_ms": 1,
                   "pathfind_ms": 3, "traverse_ms": 900, "postcheck_ms": 0}


def test_analyze_mod_log_includes_move_breakdown(tmp_path, capsys):
    log = tmp_path / "MyModLog.txt"
    log.write_text(
        "2026-06-13 16:40:00 - PERF,16:40:00.1,move_relative,wait_ms=0,exec_ms=900\n"
        "2026-06-13 16:40:00 - PERF_MOVE,16:40:00.1,dist=5,setup_ms=0,pathfind_ms=10,traverse_ms=890,postcheck_ms=0\n"
        "2026-06-13 16:40:02 - PERF_MOVE,16:40:02.1,dist=3,setup_ms=0,pathfind_ms=10,traverse_ms=510,postcheck_ms=0\n"
    )

    rc = analyze_perf.main(str(log))
    out = capsys.readouterr().out

    assert rc == 0
    assert "move_relative phase breakdown" in out
    # traverse dominates: 890 + 510 = 1400 ms of the 1420 ms total
    assert "traverse_ms" in out and "pathfind_ms" in out
    assert "2 moves" in out
