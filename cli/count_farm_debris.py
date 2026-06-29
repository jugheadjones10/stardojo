#!/usr/bin/env python3
"""Count debris (and trees / resource clumps) in a Stardew save's Farm location.

The "debris" total mirrors the env `clear` / `object: Debris` evaluator, which
counts the object_at_tile values ["Weeds", "Stone", "Twig"]. Trees and resource
clumps (stumps/logs/boulders) are reported separately because the evaluator does
NOT count them (trees are terrainFeatures, clumps are a distinct node).

Pure stdlib (argparse + xml.etree), so it runs with any python3 without the env
package or its dependencies.

Examples:
    # By save profile name (resolved under env/tasks/saves/)
    python cli/count_farm_debris.py save_new

    # By direct path to a save XML file
    python cli/count_farm_debris.py --file /path/to/StarDojo_406041616

    # A different location, or machine-readable output
    python cli/count_farm_debris.py save_new --location Town
    python cli/count_farm_debris.py save_new --json
"""
import argparse
import json
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

# Object names the `clear` / Debris evaluator treats as debris (object_at_tile).
DEBRIS_OBJECTS = ("Weeds", "Stone", "Twig")

# Known ResourceClump parentSheetIndex -> label (stumps/logs/boulders/etc.).
CLUMP_LABELS = {
    "600": "Large Stump",
    "602": "Large Log",
    "622": "Boulder",
    "672": "Boulder",
    "752": "Mine Boulder",
    "754": "Mine Boulder",
    "756": "Mine Boulder",
    "758": "Mine Boulder",
    "46": "Meteorite",
}

XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"

REPO_ROOT = Path(__file__).resolve().parents[1]
SAVES_DIR = REPO_ROOT / "env" / "tasks" / "saves"


def resolve_save_file(save: str | None, file: str | None) -> Path:
    """Resolve a save profile name or explicit file path to the save XML file."""
    if file:
        p = Path(file)
        if not p.is_file():
            sys.exit(f"error: --file not found: {p}")
        return p

    if not save:
        sys.exit("error: provide a save profile name or --file <path>")

    # If `save` is itself a path to a file, use it directly.
    direct = Path(save)
    if direct.is_file():
        return direct

    profile_dir = SAVES_DIR / save
    if not profile_dir.is_dir():
        available = sorted(p.name for p in SAVES_DIR.iterdir() if p.is_dir()) if SAVES_DIR.is_dir() else []
        sys.exit(f"error: save profile '{save}' not found under {SAVES_DIR}\n"
                 f"available profiles: {', '.join(available) or '(none)'}")

    # profile_dir/<FarmerName_ID>/<FarmerName_ID>  (skip .bak_pausefix / SaveGameInfo)
    inner = [p for p in profile_dir.iterdir() if p.is_dir()]
    if not inner:
        sys.exit(f"error: no save folder inside {profile_dir}")
    save_folder = inner[0]
    candidate = save_folder / save_folder.name
    if candidate.is_file():
        return candidate

    # Fallback: first file that is not a backup or the info sidecar.
    for p in sorted(save_folder.iterdir()):
        if p.is_file() and not p.name.endswith(".bak_pausefix") and p.name != "SaveGameInfo":
            return p
    sys.exit(f"error: could not find a save file inside {save_folder}")


def find_location(root: ET.Element, name: str) -> ET.Element | None:
    for loc in root.findall(".//locations/GameLocation"):
        if loc.get(XSI_TYPE) == name:
            return loc
        n = loc.find("name")
        if n is not None and n.text == name:
            return loc
    return None


def list_location_names(root: ET.Element) -> list[str]:
    names = []
    for loc in root.findall(".//locations/GameLocation"):
        n = loc.find("name")
        names.append(n.text if n is not None else (loc.get(XSI_TYPE) or "?"))
    return names


def analyze_location(loc: ET.Element) -> dict:
    # Objects -> object_at_tile names.
    obj_names = Counter()
    objects = loc.find("objects")
    if objects is not None:
        for item in objects.findall("item"):
            val = item.find("value")
            o = val.find("Object") if val is not None else None
            nm = o.find("name") if o is not None else None
            if nm is not None and nm.text:
                obj_names[nm.text] += 1

    debris = {k: obj_names.get(k, 0) for k in DEBRIS_OBJECTS}

    # Terrain features -> trees / grass / etc.
    tf_types = Counter()
    trees_mature = 0
    trees_sapling = 0
    tf = loc.find("terrainFeatures")
    if tf is not None:
        for item in tf.findall("item"):
            val = item.find("value")
            feat = val.find("TerrainFeature") if val is not None else None
            if feat is None:
                continue
            t = feat.get(XSI_TYPE)
            tf_types[t] += 1
            if t in ("Tree", "FruitTree"):
                stg = feat.find("growthStage")
                try:
                    stage = int(stg.text) if stg is not None else 0
                except ValueError:
                    stage = 0
                if stage >= 5:
                    trees_mature += 1
                else:
                    trees_sapling += 1

    # Resource clumps -> stumps / logs / boulders.
    clump_labels = Counter()
    clumps = loc.find("resourceClumps")
    if clumps is not None:
        for c in clumps.findall("ResourceClump"):
            pi = c.find("parentSheetIndex")
            idx = pi.text if pi is not None else "?"
            clump_labels[CLUMP_LABELS.get(idx, f"index {idx}")] += 1

    return {
        "debris": debris,
        "debris_total": sum(debris.values()),
        "trees": {
            "total": tf_types.get("Tree", 0) + tf_types.get("FruitTree", 0),
            "mature": trees_mature,
            "sapling": trees_sapling,
        },
        "grass": tf_types.get("Grass", 0),
        "resource_clumps": dict(clump_labels),
        "resource_clumps_total": sum(clump_labels.values()),
        "object_total": sum(obj_names.values()),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Count debris/trees/clumps in a Stardew save location.")
    parser.add_argument("save", nargs="?",
                        help="save profile name under env/tasks/saves/ (e.g. save_new), or a save file path")
    parser.add_argument("--file", help="explicit path to a save XML file (overrides positional save)")
    parser.add_argument("--location", default="Farm",
                        help="GameLocation name/type to analyze (default: Farm)")
    parser.add_argument("--list-locations", action="store_true",
                        help="list all location names in the save and exit")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of a text summary")
    args = parser.parse_args(argv)

    save_file = resolve_save_file(args.save, args.file)
    try:
        root = ET.parse(save_file).getroot()
    except ET.ParseError as e:
        sys.exit(f"error: failed to parse XML {save_file}: {e}")

    if args.list_locations:
        for n in list_location_names(root):
            print(n)
        return 0

    loc = find_location(root, args.location)
    if loc is None:
        sys.exit(f"error: location '{args.location}' not found in {save_file.name}")

    result = analyze_location(loc)
    result["save_file"] = str(save_file)
    result["location"] = args.location

    if args.json:
        print(json.dumps(result, indent=2))
        return 0

    d = result["debris"]
    t = result["trees"]
    print(f"Save:     {save_file}")
    print(f"Location: {args.location}")
    print("-" * 48)
    print(f"Debris (clear/Debris evaluator counts these):")
    for name in DEBRIS_OBJECTS:
        print(f"  {name:<8} {d[name]:>5}")
    print(f"  {'TOTAL':<8} {result['debris_total']:>5}")
    print("-" * 48)
    print(f"Trees (NOT counted as debris): {t['total']}  "
          f"(mature {t['mature']}, sapling {t['sapling']})")
    print(f"Grass (NOT counted as debris): {result['grass']}")
    rc = result["resource_clumps"]
    rc_str = ", ".join(f"{k}: {v}" for k, v in sorted(rc.items())) or "(none)"
    print(f"Resource clumps (NOT counted): {result['resource_clumps_total']}  [{rc_str}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
