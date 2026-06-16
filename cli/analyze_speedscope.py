#!/usr/bin/env python3
"""Summarize a speedscope CPU trace: rank threads by sampled weight, and for the busiest thread
print the hottest functions by self time (where the CPU actually was) and by inclusive time.

Usage: python cli/analyze_speedscope.py <file.speedscope.json> [thread_substring]
"""
import collections
import json
import sys


def profile_weight(p):
    """Total wall time covered by the profile (works for sampled and evented)."""
    if p.get("type") == "sampled":
        return sum(p.get("weights", []))
    return (p.get("endValue", 0) or 0) - (p.get("startValue", 0) or 0)


def analyze_profile(p):
    self_t = collections.Counter()
    total_t = collections.Counter()
    if p.get("type") == "sampled":
        for s, w in zip(p["samples"], p["weights"]):
            if not s:
                continue
            self_t[s[-1]] += w
            for f in set(s):
                total_t[f] += w
        return self_t, total_t

    # evented: open/close (O/C) events with a timestamp `at`; self time is the interval during
    # which a frame is top-of-stack, inclusive time is open->close per frame.
    stack = []          # list of frame indices
    open_at = []        # parallel stack of open timestamps
    last = None
    for e in p["events"]:
        at = e["at"]
        if last is not None and stack:
            self_t[stack[-1]] += at - last
        last = at
        if e["type"] == "O":
            stack.append(e["frame"])
            open_at.append(at)
        else:  # "C"
            if stack:
                fr = stack.pop()
                ot = open_at.pop()
                total_t[fr] += at - ot
    return self_t, total_t


def main(path, thread_filter=None):
    d = json.load(open(path))
    frames = d["shared"]["frames"]
    profs = d["profiles"]

    ranked = sorted(profs, key=profile_weight, reverse=True)
    print(f"threads/profiles: {len(profs)}\n\nTop threads by total wall time:")
    for p in ranked[:10]:
        print(f"  {profile_weight(p):14.0f}  {p.get('name', '?')}")

    if thread_filter:
        cand = [p for p in ranked if thread_filter.lower() in p.get("name", "").lower()]
        busy = cand[0] if cand else ranked[0]
    else:
        busy = ranked[0]
    _ = analyze_profile  # used below

    st, tt = analyze_profile(busy)
    W = profile_weight(busy) or 1
    print(f"\n=== thread: {busy.get('name')}  totalW={W:.0f} ===")
    print("\nTop SELF-time frames (where the CPU was):")
    for fi, w in st.most_common(25):
        print(f"  {100 * w / W:5.1f}%  {frames[fi]['name'][:100]}")
    print("\nTop INCLUSIVE-time frames (function + everything it called):")
    for fi, w in tt.most_common(30):
        print(f"  {100 * w / W:5.1f}%  {frames[fi]['name'][:100]}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: analyze_speedscope.py <file.speedscope.json> [thread_substring]")
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
