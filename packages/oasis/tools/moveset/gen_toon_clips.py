"""Clean-room cartoon clip generator for the core humanoid.

Every pose is authored here from scratch (no mocap, no extracted third-party clips): 3-5 keys per track,
exaggerated swing, bounce and overshoot. Output is written as inline `tracks:` on the Animation Forms in
`core.oesm/records/animations/locomotion_and_postures.yaml`, replacing the old `clip_path` .anim.glb references.
Idempotent: `python packages/oasis/tools/moveset/gen_toon_clips.py` regenerates the same text.

Rotation convention (degrees, absolute local rotation, XYZ): -X on UpperArm/Thigh swings forward, +X on Calf bends
the knee, -X on Forearm bends the elbow, +X on spine/head leans forward, +Z on a Left limb moves it outward (Right: -Z).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

SNAPSHOTS = json.loads((Path(__file__).with_name("gait_snapshots.json")).read_text(encoding="utf-8"))

FORMS = Path(__file__).resolve().parents[2] / "plugins/core.oesm/records/animations/locomotion_and_postures.yaml"
CORE = [
    "Pelvis", "Spine0", "Spine1", "Chest", "Neck", "Head",
    "Clavicle.L", "UpperArm.L", "Forearm.L", "Hand.L",
    "Clavicle.R", "UpperArm.R", "Forearm.R", "Hand.R",
    "Thigh.L", "Calf.L", "Foot.L", "Thigh.R", "Calf.R", "Foot.R",
]
REST = {"UpperArm.L": [0, 0, 7], "UpperArm.R": [0, 0, -7]}
FWD_BONES = ("Pelvis", "Spine0", "Spine1", "Chest", "Neck", "Head")


def other(b):
    return b[:-1] + ("R" if b.endswith("L") else "L") if b[-2:] in (".L", ".R") else b


def mir(r):
    return [r[0], -r[1], -r[2]]


def kf(t, rot, pos=None):
    return (t, list(rot), pos)


def seq(times, spec):
    """spec: bone -> list of rot or (rot, pos), one per time."""
    out = {}
    for bone, vals in spec.items():
        keys = []
        for t, v in zip(times, vals):
            rot, pos = (v if isinstance(v[0], (list, tuple)) else (v, None))
            keys.append(kf(t, rot, pos))
        out[bone] = keys
    return out


def sym(spec, base, rots):
    spec[base + ".L"] = rots
    spec[base + ".R"] = [mir(r) for r in rots]


def flip_lr(tracks):
    out = {}
    for bone, keys in tracks.items():
        nb = other(bone)
        out[nb] = [kf(t, mir(r), [-p[0], p[1], p[2]] if p else None) for t, r, p in keys]
    return out


def reverse(tracks, dur):
    return {b: sorted([kf(round(dur - t, 4), r, p) for t, r, p in keys], key=lambda k: k[0]) for b, keys in tracks.items()}


def gait(dur, th, kn, arm, el, lean, bob, tw, sway, roll=0.0, th0=0.0, kn0=0.0, py=0.0, out=7.0, nod=3.0, ab=0.0, wob=0.0, hl=34.0, hr=0.0):
    ph = [0, 0.25, 0.5, 0.75]
    thx = [-th, th * 0.15, th * 0.8, -th * 0.4]
    knx = [kn * 0.1, kn * 0.3, kn * 0.35, kn]
    uax = [arm * 0.8 + ab, ab, -arm * 1.1 + ab, ab]
    spec = {}
    legL = [[th0 + thx[i], 0, 2.0] for i in range(4)]
    calfL = [[kn0 + knx[i], 0, 0] for i in range(4)]
    footL = [[-0.7 * (legL[i][0] + calfL[i][0]) + hl * [-0.15, 0, 1, 1][i], 0, 0] for i in range(4)]
    armL = [[uax[i], 0, out] for i in range(4)]
    foreL = [[-(el + 0.35 * max(0.0, -uax[i])), 0, 0] for i in range(4)]
    handL = [[0.3 * foreL[i][0], 0, 0] for i in range(4)]
    clavL = [[0, [3, 0, -3, 0][i] * arm / 30.0, 0] for i in range(4)]
    for name, vals in (("Thigh", legL), ("Calf", calfL), ("Foot", footL), ("UpperArm", armL),
                       ("Forearm", foreL), ("Hand", handL), ("Clavicle", clavL)):
        spec[name + ".L"] = vals
        spec[name + ".R"] = [mir(vals[(i + 2) % 4]) for i in range(4)]
    yaw = [-tw, 0, tw, 0]
    spec["Pelvis"] = [([lean * 0.25, yaw[i], [0, hr, 0, -hr][i]], [[0, sway, 0, -sway][i], py + [-0.5, 1, -0.5, 1][i] * bob, 0]) for i in range(4)]
    spec["Spine0"] = [[lean * 0.4, -yaw[i] * 0.7, [0, -roll, 0, roll][i]] for i in range(4)]
    spec["Spine1"] = [[lean * 0.3, -yaw[i] * 0.7, 0] for i in range(4)]
    spec["Chest"] = [[lean * 0.3, -yaw[i] * 0.8, 0] for i in range(4)]
    spec["Neck"] = [[-lean * 0.2, 0, 0] for i in range(4)]
    spec["Head"] = [[-lean * 0.8 + [nod, -nod, nod, -nod][i], yaw[i] * 0.6, [0, wob, 0, -wob][i]] for i in range(4)]
    times = [round(dur * p, 4) for p in ph]
    tracks = seq(times, spec)
    for keys in tracks.values():
        keys.append(kf(dur, keys[0][1], keys[0][2]))
    return tracks


def strafe(dur, s=24, **kw):
    tracks = gait(dur, th=kw.pop("th", 10), kn=kw.pop("kn", 40), arm=kw.pop("arm", 10), el=kw.pop("el", 30),
                  lean=kw.pop("lean", 3), bob=kw.pop("bob", 0.02), tw=3, sway=0.03, roll=0, **kw)
    sw = [1.0, 0.25, -0.5, 0.25]
    ph = [0, 0.25, 0.5, 0.75]
    for bone, off in (("Thigh.L", 0), ("Thigh.R", 2)):
        tracks[bone] = [kf(round(dur * ph[i], 4), [tracks[bone][i][1][0], 0, s * sw[(i + off) % 4]]) for i in range(4)]
        tracks[bone].append(kf(dur, tracks[bone][0][1]))
    for bone in ("Spine0", "Spine1"):
        tracks[bone] = [kf(t, [r[0], r[1], -5], p) for t, r, p in tracks[bone]]
    return tracks


def breath(dur, extra=None):
    h = dur / 2
    spec = {
        "Pelvis": [([0, 0, 0], [0, 0, 0]), ([0, 0, -1.5], [0.012, -0.012, 0]), ([0, 0, 0], [0, 0, 0])],
        "Spine0": [[0, 0, 0], [1.2, 0, 0.8], [0, 0, 0]],
        "Chest": [[0, 0, 0], [2.6, 0, 0], [0, 0, 0]],
        "Neck": [[0, 0, 0], [-1, 0, 0], [0, 0, 0]],
        "Clavicle.L": [[0, 0, 0], [0, 0, 2.5], [0, 0, 0]],
        "Clavicle.R": [[0, 0, 0], [0, 0, -2.5], [0, 0, 0]],
    }
    sym(spec, "UpperArm", [[2, 0, 7], [4, 0, 9], [2, 0, 7]])
    sym(spec, "Forearm", [[-10, 0, 0], [-14, 0, 0], [-10, 0, 0]])
    sym(spec, "Hand", [[4, 0, 0], [8, 0, 0], [4, 0, 0]])
    tracks = seq([0, h, dur], spec)
    tracks.update(seq([0, round(dur * 0.34, 2), round(dur * 0.69, 2), dur],
                      {"Head": [[0, 0, 0], [2, 10, 2], [-1, -6, -1], [0, 0, 0]]}))
    if extra:
        tracks.update(extra)
    return tracks


def warm_hands():
    spec = {
        "Pelvis": [([4, 0, 0], [0, -0.03, 0])] * 5,
        "Spine0": [[8, 0, 0]] * 5, "Spine1": [[6, 0, 0]] * 5, "Chest": [[5, 0, 0]] * 5,
        "Neck": [[6, 0, 0]] * 5, "Head": [[10, 0, 0], [10, 4, 0], [10, 0, 0], [10, -4, 0], [10, 0, 0]],
        "Clavicle.L": [[0, 0, 4], [0, 0, 6], [0, 0, 4], [0, 0, 2], [0, 0, 4]],
        "Clavicle.R": [[0, 0, -2], [0, 0, -4], [0, 0, -6], [0, 0, -4], [0, 0, -2]],
    }
    sym(spec, "UpperArm", [[-50, 12, 16]] * 5)
    spec["Forearm.L"] = [[-72, 0, 0], [-66, 0, 0], [-72, 0, 0], [-78, 0, 0], [-72, 0, 0]]
    spec["Forearm.R"] = [[-72, 0, 0], [-78, 0, 0], [-72, 0, 0], [-66, 0, 0], [-72, 0, 0]]
    sym(spec, "Hand", [[-14, 0, 0], [-6, 0, 0], [-14, 0, 0], [-22, 0, 0], [-14, 0, 0]])
    sym(spec, "Thigh", [[-10, 0, 2]] * 5)
    sym(spec, "Calf", [[14, 0, 0]] * 5)
    sym(spec, "Foot", [[-3, 0, 0]] * 5)
    return seq([0, 0.25, 0.5, 0.75, 1.0], spec)


def prowl_idle(dur):
    base = {"Pelvis": ([12, 0, 0], [0, -0.30, 0]), "Spine0": [20, 0, 0], "Spine1": [8, 0, 0], "Chest": [6, 0, 0], "Neck": [-6, 0, 0]}
    spec = {b: [v, v, v, v] for b, v in base.items()}
    spec["Pelvis"] = [(([12, 0, 0]), [0, y, 0]) for y in (-0.30, -0.29, -0.30, -0.30)]
    spec["Head"] = [[-12, 0, 0], [-12, 14, 2], [-12, -12, -2], [-12, 0, 0]]
    sym(spec, "UpperArm", [[-24, 0, 13]] * 4)
    sym(spec, "Forearm", [[-58, 0, 0]] * 4)
    sym(spec, "Thigh", [[-55, 0, 12]] * 4)
    sym(spec, "Calf", [[105, 0, -10]] * 4)
    sym(spec, "Foot", [[-35, 0, 0]] * 4)
    return seq([0, round(dur * 0.35, 2), round(dur * 0.69, 2), dur], spec)


def halt_settle():
    spec = {
        "Pelvis": [([0, 0, 0], [0, 0, 0]), ([4, 0, 0], [0, -0.05, 0]), ([-1, 0, 0], [0, 0.012, 0]), ([0, 0, 0], [0, 0, 0])],
        "Spine0": [[0, 0, 0], [5, 0, 0], [-1.5, 0, 0], [0, 0, 0]],
        "Chest": [[0, 0, 0], [3, 0, 0], [-1, 0, 0], [0, 0, 0]],
        "Head": [[0, 0, 0], [-5, 0, 0], [1.5, 0, 0], [0, 0, 0]],
    }
    sym(spec, "Thigh", [[0, 0, 2], [-8, 0, 2], [2, 0, 2], [0, 0, 2]])
    sym(spec, "Calf", [[0, 0, 0], [14, 0, 0], [-2, 0, 0], [0, 0, 0]])
    sym(spec, "UpperArm", [[0, 0, 7], [-14, 0, 9], [6, 0, 7], [0, 0, 7]])
    return seq([0, 0.12, 0.3, 0.55], spec)


def hop_launch():
    spec = {
        "Pelvis": [([0, 0, 0], [0, 0, 0]), ([10, 0, 0], [0, -0.17, 0]), ([-4, 0, 0], [0, 0.05, 0]), ([-2, 0, 0], [0, 0.03, 0])],
        "Spine0": [[0, 0, 0], [8, 0, 0], [-3, 0, 0], [-2, 0, 0]],
        "Chest": [[0, 0, 0], [10, 0, 0], [-6, 0, 0], [-4, 0, 0]],
        "Head": [[0, 0, 0], [-8, 0, 0], [-4, 0, 0], [-2, 0, 0]],
    }
    sym(spec, "Thigh", [[0, 0, 2], [-62, 0, 4], [-8, 0, 2], [-14, 0, 2]])
    sym(spec, "Calf", [[0, 0, 0], [78, 0, 0], [6, 0, 0], [22, 0, 0]])
    sym(spec, "Foot", [[0, 0, 0], [-8, 0, 0], [35, 0, 0], [20, 0, 0]])
    sym(spec, "UpperArm", [[0, 0, 7], [38, 0, 8], [-110, 0, 18], [-85, 0, 22]])
    sym(spec, "Forearm", [[-10, 0, 0], [-8, 0, 0], [-12, 0, 0], [-18, 0, 0]])
    return seq([0, 0.18, 0.34, 0.45], spec)


def hop_airborne():
    spec = {"Spine0": [[-3, 0, 0], [-1, 0, 0], [-3, 0, 0]], "Head": [[-6, 0, 0], [-4, 0, 0], [-6, 0, 0]],
            "Pelvis": [([0, 0, 0], [0, 0, 0])] * 3}
    spec["Thigh.L"] = [[-42, 0, 2], [-12, 0, 2], [-42, 0, 2]]
    spec["Thigh.R"] = [[-12, 0, -2], [-42, 0, -2], [-12, 0, -2]]
    spec["Calf.L"] = [[62, 0, 0], [40, 0, 0], [62, 0, 0]]
    spec["Calf.R"] = [[40, 0, 0], [62, 0, 0], [40, 0, 0]]
    sym(spec, "Foot", [[20, 0, 0], [20, 0, 0], [20, 0, 0]])
    sym(spec, "UpperArm", [[-95, 0, 28], [-80, 0, 34], [-95, 0, 28]])
    sym(spec, "Forearm", [[-25, 0, 0], [-35, 0, 0], [-25, 0, 0]])
    return seq([0, 0.42, 0.85], spec)


def hop_land():
    spec = {
        "Spine0": [[0, 0, 0], [14, 0, 0], [-3, 0, 0], [0, 0, 0]],
        "Spine1": [[0, 0, 0], [10, 0, 0], [-2, 0, 0], [0, 0, 0]],
        "Chest": [[0, 0, 0], [10, 0, 0], [-4, 0, 0], [0, 0, 0]],
        "Head": [[0, 0, 0], [-10, 0, 0], [3, 0, 0], [0, 0, 0]],
    }
    sym(spec, "UpperArm", [[-40, 0, 20], [-70, 0, 34], [-20, 0, 14], [0, 0, 7]])
    return seq([0, 0.12, 0.26, 0.42], spec)


def carry(dur, right, left, chest=(0.0, 0.0, 0.0), twist=0.0):
    h = dur / 2
    spec = {"Chest": [[chest[0], chest[1], 0], [chest[0] + 1.2, chest[1], 0], [chest[0], chest[1], 0]],
            "Spine1": [[chest[0] * 0.5, 0, 0]] * 3, "Spine0": [[0, 0, 0]] * 3,
            "Head": [[-chest[0], -chest[1] * 0.5, 0], [-chest[0] - 1, -chest[1] * 0.5, 0], [-chest[0], -chest[1] * 0.5, 0]]}
    for bone, vals in (("UpperArm.R", right[0]), ("Forearm.R", right[1]), ("Hand.R", right[2]), ("Clavicle.R", right[3]),
                       ("UpperArm.L", left[0]), ("Forearm.L", left[1]), ("Hand.L", left[2]), ("Clavicle.L", left[3])):
        a = vals
        b = [vals[0] - 1.5 if "UpperArm" in bone else vals[0] - 2.0 if "Forearm" in bone else vals[0], *vals[1:]]
        spec[bone] = [a, b, a]
    return seq([0, h, dur], spec)


def bow_clip(draw):
    if draw:
        t = [0, 0.3, 0.65]
        spec = {"Chest": [[0, 0, 0], [0, -8, 0], [0, -10, 0]], "Head": [[0, 0, 0], [0, 6, 0], [0, 8, 0]],
                "UpperArm.L": [[-34, -10, 12], [-82, -6, 10], [-86, -4, 8]], "Forearm.L": [[-28, 0, 0], [-6, 0, 0], [-4, 0, 0]],
                "UpperArm.R": [[-8, 0, -9], [-60, 34, -48], [-64, 46, -58]], "Forearm.R": [[-22, 0, 0], [-80, 0, 0], [-96, 0, 0]]}
    else:
        t = [0, 0.08, 0.4]
        spec = {"Chest": [[0, -10, 0], [0, -4, 0], [0, 0, 0]], "Head": [[0, 8, 0], [0, 3, 0], [0, 0, 0]],
                "UpperArm.L": [[-86, -4, 8], [-84, -4, 8], [-34, -10, 12]], "Forearm.L": [[-4, 0, 0], [-6, 0, 0], [-28, 0, 0]],
                "UpperArm.R": [[-64, 46, -58], [-40, 66, -70], [-8, 0, -9]], "Forearm.R": [[-96, 0, 0], [-40, 0, 0], [-22, 0, 0]]}
    return seq(t, spec)


def swim(lean_x=0.0, lean_z=0.0, reach=0.0):
    spec = {"Pelvis": [([0, 0, 0], [0, y, 0]) for y in (0, -0.03, 0)],
            "Spine0": [[lean_x, 0, lean_z]] * 3, "Chest": [[lean_x * 0.5, 0, lean_z * 0.5]] * 3, "Head": [[-lean_x, 0, 0]] * 3}
    spec["Thigh.L"] = [[-50, 0, 6], [-20, 0, 6], [-50, 0, 6]]
    spec["Thigh.R"] = [[-20, 0, -6], [-50, 0, -6], [-20, 0, -6]]
    spec["Calf.L"] = [[60, 0, 0], [25, 0, 0], [60, 0, 0]]
    spec["Calf.R"] = [[25, 0, 0], [60, 0, 0], [25, 0, 0]]
    sym(spec, "Foot", [[10, 0, 0]] * 3)
    spec["UpperArm.L"] = [[-40 - reach, 0, 30], [-40 + reach * 0.3, 0, 38], [-40 - reach, 0, 30]]
    spec["UpperArm.R"] = [[-40 + reach * 0.3, 0, -38], [-40 - reach, 0, -30], [-40 + reach * 0.3, 0, -38]]
    spec["Forearm.L"] = [[-50, 0, 0], [-20, 0, 0], [-50, 0, 0]]
    spec["Forearm.R"] = [[-20, 0, 0], [-50, 0, 0], [-20, 0, 0]]
    return seq([0, 0.6, 1.2], spec)


def rise(back):
    s = -1 if back else 1
    spec = {
        "Pelvis": [([s * 25, 0, 0], [0, -0.4, 0]), ([s * 20, 0, 0], [0, -0.26, 0]), ([-4, 0, 0], [0, 0.03, 0]), ([0, 0, 0], [0, 0, 0])],
        "Spine0": [[s * 22, 0, 0], [s * 16, 0, 0], [-4, 0, 0], [0, 0, 0]],
        "Chest": [[s * 14, 0, 0], [s * 10, 0, 0], [-3, 0, 0], [0, 0, 0]],
        "Head": [[-s * 20, 0, 0], [-s * 14, 0, 0], [3, 0, 0], [0, 0, 0]],
    }
    sym(spec, "Thigh", [[-80, 0, 6], [-60, 0, 4], [-6, 0, 2], [0, 0, 2]])
    sym(spec, "Calf", [[105, 0, 0], [80, 0, 0], [8, 0, 0], [0, 0, 0]])
    sym(spec, "UpperArm", [[-60 * s if not back else 20, 0, 14], [-40 * s if not back else 10, 0, 18], [-75, 0, 20], [0, 0, 7]])
    return seq([0, 0.35, 0.7, 1.0], spec)


# Floppy pass: fraction of the cycle each joint trails its parent (overlapping action / drag) and how much its swing is
# exaggerated. Distal joints lag more and swing wider, so arms whip, wrists flap and the head wobbles behind the body.
LAG = {"Pelvis": 0, "Spine0": .04, "Spine1": .08, "Chest": .12, "Neck": .17, "Head": .23, "Clavicle": .06,
       "UpperArm": .08, "Forearm": .18, "Hand": .30, "Thigh": 0, "Calf": .10, "Foot": .18}
AMP = {"Pelvis": 1.5, "Spine0": 1.7, "Spine1": 1.8, "Chest": 1.8, "Neck": 2.0, "Head": 2.0, "Clavicle": 1.8,
       "UpperArm": 1.2, "Forearm": 1.4, "Hand": 2.4, "Thigh": 1.3, "Calf": 1.6, "Foot": 1.5}
POS_AMP = 1.9


def _cr(p0, p1, p2, p3, u):
    return [0.5 * (2 * b + (-a + c) * u + (2 * a - 5 * b + 4 * c - d) * u * u + (-a + 3 * b - 3 * c + d) * u ** 3)
            for a, b, c, d in zip(p0, p1, p2, p3)]


def _sample(keys, t, loop, dur):
    """Catmull-Rom through the keys (periodic when looping) so motion eases instead of ping-ponging linearly."""
    pts = keys[:-1] if loop else keys
    n = len(pts)
    if loop:
        t %= dur
        i = max(j for j in range(n) if pts[j][0] <= t + 1e-9)
        t1, t2 = pts[i][0], (pts[(i + 1) % n][0] if i + 1 < n else dur)
        u = (t - t1) / (t2 - t1) if t2 > t1 else 0
        ix = [(i - 1) % n, i, (i + 1) % n, (i + 2) % n]
    else:
        t = min(max(t, pts[0][0]), pts[-1][0])
        i = min(max(j for j in range(n) if pts[j][0] <= t + 1e-9), n - 2)
        u = (t - pts[i][0]) / (pts[i + 1][0] - pts[i][0])
        ix = [max(i - 1, 0), i, i + 1, min(i + 2, n - 1)]
    rot = _cr(*[pts[j][1] for j in ix], u)
    pos = None
    if any(pts[j][2] for j in ix):
        pos = _cr(*[pts[j][2] or [0, 0, 0] for j in ix], u)
    return rot, pos


def floppy(dur, tracks, loop, amp=1.0, samples=10):
    out = {}
    for bone, keys in tracks.items():
        grp = bone.split(".")[0]
        if grp not in LAG or len(keys) < 3:
            out[bone] = keys
            continue
        lag, a = LAG[grp] * dur * amp, 1 + (AMP[grp] - 1) * amp
        n = samples if loop else max(len(keys) * 2 - 1, 5)
        ts = [dur * i / n for i in range(n + 1)] if loop else [keys[0][0] + (keys[-1][0] - keys[0][0]) * i / (n - 1) for i in range(n)]
        raw = [_sample(keys, t - lag, loop, dur) for t in ts]
        if loop:
            raw[-1] = raw[0]
        mid = [sum(r[0][k] for r in raw[:-1] if loop or True) / max(len(raw) - (1 if loop else 0), 1) for k in range(3)]
        pmid = [sum((r[1] or [0, 0, 0])[k] for r in raw) / len(raw) for k in range(3)]
        base = raw[0][0] if not loop else None
        res = []
        for t, (r, p) in zip(ts, raw):
            ref = base if base else mid
            res.append(kf(round(t, 4), [ref[k] + (r[k] - ref[k]) * a for k in range(3)],
                          [pmid[k] + (p[k] - pmid[k]) * (1 + (POS_AMP - 1) * amp) for k in range(3)] if p else None))
        out[bone] = res
    return out


CROUCH = {"wade": 14, "idle_breathe": 12, "hop_airborne": 0}


def bend_knees(tracks, deg, static=False):
    """Permanent knee bend: thighs forward, calves back, feet flat, pelvis dropped by exactly the leg shortening so the
    soles stay planted, torso leaned forward to balance the squat."""
    if not deg:
        return tracks
    import math
    out = dict(tracks)
    dur = max(k[-1][0] for k in tracks.values())

    def add(bone, d):
        keys = out.get(bone) or [kf(0, REST.get(bone, [0, 0, 0])), kf(dur, REST.get(bone, [0, 0, 0]))]
        out[bone] = [kf(t, [r[0] + d[0], r[1], r[2] + d[1]], p) for t, r, p in keys]

    for side in ("L", "R"):
        s = 1 if side == "L" else -1
        spread = deg * 0.45
        add(f"Thigh.{side}", (-deg, s * spread))
        add(f"Calf.{side}", (2 * deg, -s * spread))
        add(f"Foot.{side}", (-0.7 * deg, 0))
    for bone, k in (("Spine0", 0.2), ("Spine1", 0.15), ("Chest", 0.15), ("Neck", -0.1), ("Head", -0.3)):
        add(bone, (deg * k, 0))
    drop = -0.9 * (1 - math.cos(math.radians(deg))) * (1.0 if static else 0.5)
    pel = out.get("Pelvis") or [kf(0, [0, 0, 0]), kf(dur, [0, 0, 0])]
    out["Pelvis"] = [kf(t, r, [(p or [0, 0, 0])[0], (p or [0, 0, 0])[1] + drop, (p or [0, 0, 0])[2]]) for t, r, p in pel]
    return out

def snap_tracks(name, dur):
    """Whole-body extreme-pose snapshots taken from the local gait clip (see extract_gait_poses.py)."""
    s = SNAPSHOTS[name]
    bones = {b for p in s["poses"] for b in p}
    tracks = {}
    for b in bones:
        keys = [kf(round(dur * f, 4), p[b]["rot"], p[b].get("pos")) for f, p in zip(s["n"], s["poses"]) if b in p]
        if s["loop"]:
            keys.append(kf(dur, keys[0][1], keys[0][2]))
        tracks[b] = keys
    return tracks


def _flat(pose, y=0.0):
    p = {b: dict(v) for b, v in pose.items()}
    p["Pelvis"] = {"rot": p["Pelvis"]["rot"], "pos": [0.0, y, 0.0]}
    return p


def _big(pose, k=1.35):
    """Exaggerate arm and leg swing in the air; arms also lift outward."""
    p = {b: dict(v) for b, v in pose.items()}
    for b, v in p.items():
        if b.startswith(("UpperArm", "Forearm", "Thigh", "Calf")):
            r = [x * k for x in v["rot"]]
            if b.startswith("Calf"):
                r[0] = min(r[0], 165.0)
            v["rot"] = r
        if b.startswith("UpperArm"):
            v["rot"] = [v["rot"][0], v["rot"][1], v["rot"][2] + (35.0 if b.endswith(".L") else -35.0)]
    return p


def compose_hop():
    """The source hop is one whole jump; physics already owns height, so split it into
    crouch->extend->tuck (launch), tuck loop (airborne) and absorb->rise (land), all sharing the tuck pose."""
    L, A, D = (SNAPSHOTS[k]["poses"] for k in ("hop_launch", "hop_airborne", "hop_land"))
    tuck = _big(_flat(L[2]))
    mid = _big(_flat(A[1]))
    SNAPSHOTS["hop_launch"] = {"n": [0.0, 0.4, 1.0], "poses": [L[0], _big(_flat(L[1])), tuck], "loop": False}
    SNAPSHOTS["hop_airborne"] = {"n": [0.0, 0.4, 0.75], "poses": [tuck, mid, _big(_flat(A[3]))], "loop": True}
    SNAPSHOTS["hop_land"] = {"n": [0.0, 0.12, 0.35, 0.7, 1.0], "poses": [mid, D[1], D[3], D[4], D[5]], "loop": False}


compose_hop()


def build():
    c = {}
    for name, (dur, tr) in _build().items():
        if name.endswith("_carry") or name.startswith("bow_") or name == "warm_hands":
            c[name] = (dur, tr)
        elif name in SNAPSHOTS:
            c[name] = (dur, floppy(dur, snap_tracks(name, dur), SNAPSHOTS[name]["loop"], 0.0))
        else:
            loop = name in LOOPING
            tr = floppy(dur, tr, loop, 0.6 if name in ("idle_breathe", "prowl_idle") else 0.4 if name.startswith(("stroll", "jog", "dash")) else 1.0)
            tr = bend_knees(tr, next((v for k, v in CROUCH.items() if name.startswith(k)), 0), name.startswith("idle"))
            c[name] = (dur, tilt_side(tr, 14) if name.startswith("prowl") else tr)
    return c


def tilt_side(tracks, deg):
    """Constant sideways torso tilt with the head and hips pushed the other way, so the body hangs off one hip."""
    out = dict(tracks)
    for bone, k in (("Spine0", 0.5), ("Spine1", 0.3), ("Chest", 0.2), ("Head", -0.7)):
        out[bone] = [kf(t, [r[0], r[1], r[2] + deg * k], p) for t, r, p in out[bone]]
    out["Pelvis"] = [kf(t, r, [(p or [0, 0, 0])[0] - 0.04, (p or [0, 0, 0])[1], (p or [0, 0, 0])[2]]) for t, r, p in out["Pelvis"]]
    return out


LOOPING = {"idle_breathe", "prowl_idle", "prowl_fwd", "wade_fwd", "dash_fwd"} | {
    f"{g}_{d}" for g in ("stroll", "jog") for d in ("fwd", "bwd", "left", "right")} | {
    f"paddle_{d}" for d in ("tread", "fwd", "bwd", "left", "right")} | {"hop_airborne"}


def _build():
    c = {}
    c["idle_breathe"] = (3.2, breath(3.2))
    c["warm_hands"] = (1.0, warm_hands())
    c["halt_settle"] = (0.55, halt_settle())
    stroll = dict(th=22, th0=-13, kn=47, kn0=14, arm=15, el=22, lean=8, bob=0.03, tw=4, sway=0.03, roll=3, out=12, nod=2.5)
    jog = dict(th=50, th0=-27, kn=135, kn0=-5, arm=20, el=65, hl=44, lean=12, bob=0.07, tw=14, sway=0.02, roll=2, out=14, nod=4)
    for name, p, dur in (("stroll", stroll, 1.2), ("jog", jog, 0.78)):
        c[f"{name}_fwd"] = (dur, gait(dur, **p))
        c[f"{name}_bwd"] = (dur, reverse(gait(dur, **{**p, "lean": -1}), dur))
        left = strafe(dur, th=p["th"] * 0.4, kn=min(p["kn"] * 1.1, 80), arm=p["arm"] * 0.4, el=p["el"], bob=p["bob"], out=p["out"])
        c[f"{name}_left"] = (dur, left)
        c[f"{name}_right"] = (dur, flip_lr(left))
    c["dash_fwd"] = (0.58, gait(0.58, th=63, th0=-31, kn=139, kn0=0, arm=33, el=75, lean=24, bob=0.07, tw=18, sway=0.015, roll=1, out=4, nod=5, ab=-20))
    c["prowl_idle"] = (2.6, prowl_idle(2.6))
    c["prowl_fwd"] = (1.0, gait(1.0, th=24, kn=36, arm=10, el=56, lean=22, bob=0.012, tw=16, sway=0.07, hr=8, roll=3, th0=-52, kn0=98, py=-0.26, out=14, nod=2))
    c["wade_fwd"] = (1.2, gait(1.2, th=30, kn=62, arm=14, el=24, lean=-1, bob=0.012, tw=5, sway=0.04, roll=4, th0=-8, out=26, nod=2, wob=3))
    c["hop_launch"] = (0.45, hop_launch())
    c["hop_airborne"] = (0.85, hop_airborne())
    c["hop_land"] = (0.42, hop_land())
    c["short_carry"] = (2.4, carry(2.4, ([-28, 8, -12], [-42, 0, 0], [8, 0, 0], [0, 0, 2]), ([4, 0, 8], [-12, 0, 0], [0, 0, 0], [0, 0, 0])))
    c["long_carry"] = (2.6, carry(2.6, ([-48, 18, -14], [-44, 0, 0], [0, 0, 0], [0, 0, 2]), ([-54, -24, 16], [-38, 0, 0], [0, 0, 0], [0, 0, -2]), chest=(2.0, 0.0, 0.0)))
    c["bow_carry"] = (2.4, carry(2.4, ([-8, 0, -9], [-22, 0, 0], [0, 0, 0], [0, 0, 0]), ([-34, -10, 12], [-28, 0, 0], [0, 0, 0], [0, 0, 2])))
    c["bow_draw"] = (0.65, bow_clip(True))
    c["bow_loose"] = (0.40, bow_clip(False))
    c["paddle_tread"] = (1.2, swim())
    c["paddle_fwd"] = (1.2, swim(lean_x=10, reach=30))
    c["paddle_bwd"] = (1.2, reverse(swim(lean_x=-6, reach=30), 1.2))
    left = swim(lean_z=-8, reach=20)
    c["paddle_left"] = (1.2, left)
    c["paddle_right"] = (1.2, flip_lr(left))
    c["rise_front"] = (1.0, rise(False))
    c["rise_back"] = (1.0, rise(True))
    return c


def fnum(v, nd=1):
    s = f"{v:.{nd}f}"
    return "0." + "0" * nd if float(s) == 0 else s


def ftime(t):
    s = f"{t:.3f}"
    return s[:-1] if s.endswith("0") else s


def render(dur, tracks, full):
    tracks = dict(tracks)
    if full:
        for b in CORE:
            if b not in tracks:
                tracks[b] = [kf(0, REST.get(b, [0, 0, 0])), kf(dur, REST.get(b, [0, 0, 0]))]
    lines = ["    tracks:"]
    for bone in CORE + [b for b in tracks if b not in CORE]:
        if bone not in tracks:
            continue
        lines.append(f"      {bone}:")
        for t, r, p in tracks[bone]:
            pos = f", pos_offset: [{', '.join(fnum(v, 3) for v in p)}]" if p and any(abs(v) > 1e-6 for v in p) else ""
            lines.append(f"        - {{ time_s: {ftime(t)}, rot_deg: [{', '.join(fnum(v) for v in r)}]{pos} }}")
    return "\n".join(lines)


NEW_FORMS = {  # clip_name -> (local_id, category, looping, full_body)
    "paddle_fwd": (0x000760, "Swimming", True, True), "paddle_bwd": (0x000761, "Swimming", True, True),
    "paddle_left": (0x000762, "Swimming", True, True), "paddle_right": (0x000763, "Swimming", True, True),
    "paddle_tread": (0x000764, "Swimming", True, True),
    "rise_front": (0x000765, "Locomotion", False, True), "rise_back": (0x000766, "Locomotion", False, True),
}


def main():
    clips = build()
    text = FORMS.read_text(encoding="utf-8")
    head, *blocks = re.split(r"(?m)^(?=- record_type:)", text)
    done, out = set(), []
    for blk in blocks:
        m = re.search(r'clip_name: "([a-z_]+)"', blk)
        name = m.group(1) if m else None
        if name in clips:
            dur, tracks = clips[name]
            body = re.sub(r"(?ms)^    (clip_path|tracks):.*\Z", "", blk).rstrip() + "\n"
            body = re.sub(r"(?m)^    duration_s: .*$", f"    duration_s: {dur}", body)
            out.append(body + render(dur, tracks, name != "hop_land") + "\n\n")
            done.add(name)
        else:
            out.append(blk.rstrip() + "\n\n")
    for name, (lid, cat, loop, full) in NEW_FORMS.items():
        if name in done:
            continue
        dur, tracks = clips[name]
        out.append(
            f'- record_type: "Animation"\n  local_id: 0x{lid:06X}\n  editor_id: "core:anim_{name}"\n  keywords: []\n  data:\n'
            f'    clip_name: "{name}"\n    category: "{cat}"\n    duration_s: {dur}\n    looping: {str(loop).lower()}\n'
            f'    full_body: {str(full).lower()}\n' + render(dur, tracks, True) + "\n\n")
    FORMS.write_text(head + "".join(out).rstrip() + "\n", encoding="utf-8")
    print(f"clips={len(clips)} keys={sum(len(k) for _, t in clips.values() for k in t.values())}")


if __name__ == "__main__":
    main()
