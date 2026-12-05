"""Snapshot four extreme whole-body poses (contact / passing / back-extended / passing) from each local gait clip.

Writes gait_snapshots.json: {clip: {"n": cycle fraction list, "poses": [{bone: {"rot": [...], "pos": [...]}}]}}.
Run once locally: python packages/oasis/tools/moveset/extract_gait_poses.py
"""
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from anim_io import parse_animation_glb_bytes  # noqa: E402

ANIMS = ROOT / "plugins/core.oesm/meshes/actors/humanoid/animations"
SKEL = yaml.safe_load((ROOT / "plugins/core.oesm/meshes/actors/humanoid/skeleton.yaml").read_text(encoding="utf-8"))
CLIPS = [f"{g}_{d}" for g in ("stroll", "jog") for d in ("fwd", "bwd", "left", "right")] + ["dash_fwd"]


def sample(keys, t):
    if t <= keys[0]["time_s"]:
        return keys[0]["rot_deg"], keys[0].get("pos_offset") or [0, 0, 0]
    for a, b in zip(keys, keys[1:]):
        if a["time_s"] <= t <= b["time_s"]:
            u = (t - a["time_s"]) / max(b["time_s"] - a["time_s"], 1e-9)
            pa, pb = a.get("pos_offset") or [0, 0, 0], b.get("pos_offset") or [0, 0, 0]
            return ([x + (y - x) * u for x, y in zip(a["rot_deg"], b["rot_deg"])],
                    [x + (y - x) * u for x, y in zip(pa, pb)])
    return keys[-1]["rot_deg"], keys[-1].get("pos_offset") or [0, 0, 0]


out = {}
for name in CLIPS:
    dur, _, tracks = parse_animation_glb_bytes((ANIMS / f"{name}.anim.glb").read_bytes(), SKEL)
    th = tracks["Thigh.L"]
    ts = [k["time_s"] for k in th]
    ax = max((0, 2), key=lambda a: max(k["rot_deg"][a] for k in th) - min(k["rot_deg"][a] for k in th))
    vals = [k["rot_deg"][ax] for k in th]
    t_lo, t_hi = ts[vals.index(min(vals))], ts[vals.index(max(vals))]
    span = (t_hi - t_lo) % dur
    times = [t_lo, (t_lo + span / 2) % dur, t_hi, (t_hi + (dur - span) / 2) % dur]
    times = sorted(times + [(x + dur / 2) % dur for x in times], key=lambda x: (x - t_lo) % dur)
    times = [x for i, x in enumerate(times) if i == 0 or ((x - times[i - 1]) % dur) > 0.04 * dur]
    poses = []
    for t in times:
        pose = {}
        for bone, keys in tracks.items():
            rot, pos = sample(keys, t)
            pose[bone] = {"rot": [round(v, 1) for v in rot]}
            if any(abs(v) > 1e-3 for v in pos):
                pose[bone]["pos"] = [round(v, 3) for v in pos]
        poses.append(pose)
    frac = [round(((t - t_lo) % dur) / dur, 3) for t in times]
    print(name, "axis", "xz"[ax // 2], "frac", frac)
    out[name] = {"n": frac, "poses": poses}

for out_clip in out.values():
    out_clip["loop"] = True

# Non-gait clips: keep the N frames that deviate most from a straight line between the kept frames.
OTHER = {  # clip -> (looping, keys to keep)
    "idle_breathe": (True, 6), "warm_hands": (True, 6), "prowl_idle": (True, 6), "prowl_fwd": (True, 7), "wade_fwd": (True, 7),
    "paddle_tread": (True, 6), "paddle_fwd": (True, 6), "paddle_bwd": (True, 6), "paddle_left": (True, 6), "paddle_right": (True, 6),
    "short_carry": (True, 6), "long_carry": (True, 6), "bow_carry": (True, 6), "hop_airborne": (True, 6),
    "halt_settle": (False, 6), "hop_launch": (False, 6), "hop_land": (False, 6), "bow_draw": (False, 6), "bow_loose": (False, 6),
    "rise_front": (False, 6), "rise_back": (False, 6),
}


def vec(tracks, t):
    v = []
    for bone in sorted(tracks):
        rot, pos = sample(tracks[bone], t)
        v += list(rot) + [p * 100 for p in pos]
    return v


for name, (loop, keep) in OTHER.items():
    dur, _, tracks = parse_animation_glb_bytes((ANIMS / f"{name}.anim.glb").read_bytes(), SKEL)
    times = sorted({round(k["time_s"], 4) for ks in tracks.values() for k in ks if k["time_s"] <= dur})
    if loop and times[-1] < dur - 1e-3:
        times.append(dur)
    vecs = {t: vec(tracks, t) for t in times}
    kept = [times[0], times[-1]]
    while len(kept) < keep + (1 if loop else 0) and len(kept) < len(times):
        best, err = None, -1.0
        for t in times:
            if t in kept or any(abs(t - k) < 0.06 * dur for k in kept):
                continue
            lo = max(k for k in kept if k < t)
            hi = min(k for k in kept if k > t)
            u = (t - lo) / (hi - lo)
            e = max(abs(vecs[t][i] - (vecs[lo][i] + (vecs[hi][i] - vecs[lo][i]) * u)) for i in range(len(vecs[t])))
            if e > err:
                best, err = t, e
        if best is None:
            break
        kept.append(best)
    kept = sorted(kept)
    if loop:
        kept = kept[:-1]
    poses = []
    for t in kept:
        pose = {}
        for bone, keys in tracks.items():
            rot, pos = sample(keys, t)
            pose[bone] = {"rot": [round(v, 1) for v in rot]}
            if any(abs(v) > 1e-3 for v in pos):
                pose[bone]["pos"] = [round(v, 3) for v in pos]
        poses.append(pose)
    frac = [round(t / dur, 3) for t in kept]
    print(name, "dur", round(dur, 2), "keys", len(times), "->", frac)
    out[name] = {"n": frac, "poses": poses, "loop": loop}

(Path(__file__).parent / "gait_snapshots.json").write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
