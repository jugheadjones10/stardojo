#!/usr/bin/env python3
"""Deep-dig a speedscope (evented) trace: aggregate self/inclusive time ACROSS ALL THREADS,
surface our own code's frames, and break down what runs under a chosen frame.

Usage: python cli/flame_dig.py <file.speedscope.json>
"""
import collections
import sys

import json

OURS = ("StardojoMod", "ActionSpace.actions", "observeSpaceTest")
INTEREST = OURS + ("Newtonsoft", "Xml", "Reflection", "Socket", "NetworkStream",
                   "Monitor", "WaitHandle", "Thread.Sleep", "Task.Delay", "GC", "JIT")


def walk(profile):
    """Yield (frame_idx, self_dt, parent_idx) and per-frame self/incl over an evented profile."""
    self_t = collections.Counter()
    incl_t = collections.Counter()
    child_of = collections.defaultdict(collections.Counter)  # parent -> Counter(child -> incl)
    stack, open_at = [], []
    last = None
    for e in profile["events"]:
        at = e["at"]
        if last is not None and stack:
            self_t[stack[-1]] += at - last
        last = at
        if e["type"] == "O":
            stack.append(e["frame"])
            open_at.append(at)
        else:
            if stack:
                fr = stack.pop()
                ot = open_at.pop()
                dur = at - ot
                incl_t[fr] += dur
                if stack:
                    child_of[stack[-1]][fr] += dur
    return self_t, incl_t, child_of


def main(path):
    d = json.load(open(path))
    frames = d["shared"]["frames"]
    profs = d["profiles"]
    name = lambda i: frames[i]["name"]

    all_self = collections.Counter()
    all_incl = collections.Counter()
    child_of = collections.defaultdict(collections.Counter)
    per_thread_ours = collections.Counter()
    grand = 0
    for p in profs:
        st, it, ch = walk(p)
        grand += (p.get("endValue", 0) - p.get("startValue", 0))
        for fi, w in st.items():
            all_self[fi] += w
        for fi, w in it.items():
            all_incl[fi] += w
        for par, cc in ch.items():
            for c, w in cc.items():
                child_of[par][c] += w
        ours_w = sum(w for fi, w in st.items() if any(o in name(fi) for o in OURS))
        if ours_w:
            per_thread_ours[p.get("name", "?")] += ours_w

    total_self = sum(all_self.values()) or 1

    print("== TOP SELF-TIME ACROSS ALL THREADS (where the CPU actually was) ==")
    for fi, w in all_self.most_common(20):
        print(f"  {100*w/total_self:5.1f}%  {name(fi)[:95]}")

    print("\n== OUR CODE: self-time across all threads (by frame) ==")
    ours = [(fi, w) for fi, w in all_self.items() if any(o in name(fi) for o in OURS)]
    ours.sort(key=lambda kv: -kv[1])
    for fi, w in ours[:20]:
        print(f"  {100*w/total_self:5.1f}%  self  {name(fi)[:95]}")
    print(f"  --- our total self across all threads: "
          f"{100*sum(w for _, w in ours)/total_self:.1f}% of all CPU samples")

    print("\n== which threads run our code (self-time) ==")
    for tn, w in per_thread_ours.most_common(10):
        print(f"  {100*w/total_self:5.1f}%  {tn}")

    print("\n== INTERESTING frames by INCLUSIVE time across all threads ==")
    inter = [(fi, w) for fi, w in all_incl.items() if any(k in name(fi) for k in INTEREST)]
    inter.sort(key=lambda kv: -kv[1])
    seen = set()
    for fi, w in inter[:25]:
        print(f"  {100*w/total_self:5.1f}%  incl  {name(fi)[:95]}")

    # Breakdown under key frames
    for target in ("HandleMessageInMain", "GatherGameData", "ExportGameData_v2",
                   "move_relative", "CancelToolAnimationAfterHit", "HandleClientAsync"):
        hits = [fi for fi in range(len(frames)) if target in name(fi)]
        if not hits:
            continue
        merged = collections.Counter()
        for h in hits:
            for c, w in child_of.get(h, {}).items():
                merged[c] += w
        if not merged:
            continue
        tot = sum(merged.values()) or 1
        print(f"\n== children under {target} (inclusive, {100*tot/total_self:.1f}% of all CPU) ==")
        for c, w in merged.most_common(12):
            print(f"  {100*w/tot:5.1f}%  {name(c)[:90]}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "env/trace_20260615_143538.speedscope.json")
