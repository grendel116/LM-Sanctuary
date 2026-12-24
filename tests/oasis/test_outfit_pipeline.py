"""Synthetic unit tests for Full-Body A-Pose Paper-Doll Outfit Baker Pipeline."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
PKGS_DIR = REPO_ROOT / "packages"
if str(PKGS_DIR) not in sys.path:
    sys.path.insert(0, str(PKGS_DIR))

from oasis.tools import bake_shell_outfit as baker  # noqa: E402


def _build_synthetic_fullbody_glb(
    out_glb: Path,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Create self-contained rigged full-body GLB (torso, full legs, T-pose arms & 9 bones)."""
    # Joint table: 0=Root, 1=Clavicle.L, 2=UpperArm.L, 3=Forearm.L, 4=Hand.L,
    #              5=Clavicle.R, 6=UpperArm.R, 7=Forearm.R, 8=Hand.R
    verts_pos: list[list[float]] = []
    verts_uv: list[list[float]] = []
    verts_j: list[list[int]] = []
    verts_w: list[list[float]] = []
    tris: list[list[int]] = []

    def add_grid(
        grid_p: np.ndarray,
        u0: float,
        u1: float,
        v0: float,
        v1: float,
        joint_grid: np.ndarray,
        *,
        half_flip: bool = False,
    ) -> None:
        ny, nx, _ = grid_p.shape
        base_idx = len(verts_pos)
        for iy in range(ny):
            fy = iy / float(ny - 1)
            v = v0 + (v1 - v0) * fy
            for ix in range(nx):
                fx = ix / float(nx - 1)
                u = u0 + (u1 - u0) * fx
                verts_pos.append([float(grid_p[iy, ix, 0]), float(grid_p[iy, ix, 1]), float(grid_p[iy, ix, 2])])
                verts_uv.append([u, v])
                verts_j.append([int(joint_grid[iy, ix]), 0, 0, 0])
                verts_w.append([1.0, 0.0, 0.0, 0.0])
        for iy in range(ny - 1):
            for ix in range(nx - 1):
                i00 = base_idx + iy * nx + ix
                i10 = i00 + 1
                i01 = i00 + nx
                i11 = i01 + 1
                if half_flip:
                    tris.append([i00, i10, i01])
                    tris.append([i10, i11, i01])
                else:
                    tris.append([i00, i01, i10])
                    tris.append([i10, i01, i11])

    # 1. Torso/hips Y in [0.86, 1.52] split Front (u=0.05..0.45, v=0.04..0.34) / Back (u=0.55..0.95)
    ny_t, nx_t = 33, 25
    ys_t = np.linspace(0.86, 1.52, ny_t)
    for phi0, phi1, u0, u1 in ((math.pi, 0.0, 0.05, 0.45), (0.0, -math.pi, 0.55, 0.95)):
        phis = np.linspace(phi0, phi1, nx_t)
        grid = np.zeros((ny_t, nx_t, 3), dtype=np.float32)
        jg = np.zeros((ny_t, nx_t), dtype=np.int32)
        for iy, y in enumerate(ys_t):
            rx = 0.155 - 0.032 * math.exp(-((y - 1.16) / 0.10) ** 2) + 0.015 * math.exp(-((y - 1.01) / 0.08) ** 2)
            rz = 0.105 + 0.015 * math.exp(-((y - 1.32) / 0.06) ** 2)
            for ix, phi in enumerate(phis):
                grid[iy, ix] = [rx * math.cos(phi), y, rz * math.sin(phi)]
        add_grid(grid, u0, u1, 0.04, 0.34, jg, half_flip=True)

    # 2. Full-length separated legs Y in [0.06, 0.86] centered at x = +-0.090, r = 0.046
    ny_l, nx_l = 24, 24
    ys_l = np.linspace(0.06, 0.86, ny_l)
    phis_l = np.linspace(0.0, 2.0 * math.pi, nx_l)
    for side, u0, u1 in ((1.0, 0.05, 0.45), (-1.0, 0.55, 0.95)):
        grid = np.zeros((ny_l, nx_l, 3), dtype=np.float32)
        jg = np.zeros((ny_l, nx_l), dtype=np.int32)
        for iy, y in enumerate(ys_l):
            r_l = 0.048 - 0.010 * (1.0 - (y - 0.06) / 0.80)
            for ix, phi in enumerate(phis_l):
                grid[iy, ix] = [side * 0.090 + r_l * math.cos(phi), y, r_l * math.sin(phi)]
        add_grid(grid, u0, u1, 0.38, 0.66, jg, half_flip=False)

    # 3. Left & Right T-pose arms from |X|=0.18 to |X|=0.72 at Y=1.45, Z=-0.03
    ny_a, nx_a = 18, 24
    xs_arm = np.linspace(0.18, 0.72, ny_a)
    phis_a = np.linspace(0.0, 2.0 * math.pi, nx_a)
    for side, j_uarm, j_farm, j_hand, u0, u1 in (
        (1.0, 2, 3, 4, 0.05, 0.45),
        (-1.0, 6, 7, 8, 0.55, 0.95),
    ):
        grid = np.zeros((ny_a, nx_a, 3), dtype=np.float32)
        jg = np.zeros((ny_a, nx_a), dtype=np.int32)
        for iy, ax in enumerate(xs_arm):
            j_id = j_uarm if ax < 0.45 else (j_farm if ax < 0.66 else j_hand)
            jg[iy, :] = j_id
            r_a = 0.042 - 0.012 * ((ax - 0.18) / 0.54)
            for ix, phi in enumerate(phis_a):
                grid[iy, ix] = [side * ax, 1.45 + r_a * math.sin(phi), -0.03 + r_a * math.cos(phi)]
        add_grid(grid, u0, u1, 0.70, 0.96, jg, half_flip=(side < 0))

    pos = np.array(verts_pos, dtype=np.float32)
    uv = np.array(verts_uv, dtype=np.float32)
    joints = np.array(verts_j, dtype=np.uint16)
    weights = np.array(verts_w, dtype=np.float32)
    idx = np.array(tris, dtype=np.uint32).reshape(-1)
    nrm = baker._compute_welded_normals(pos, idx.reshape(-1, 3))
    nv = len(pos)

    # Hierarchical arm bones matching core:actor_skeleton_humanoid rest frame
    # Node indices: 0=mesh, 1=Root, 2=Clavicle.L, 3=UpperArm.L, 4=Forearm.L, 5=Hand.L,
    #               6=Clavicle.R, 7=UpperArm.R, 8=Forearm.R, 9=Hand.R
    nodes = [
        {"mesh": 0, "skin": 0, "name": "SynthMannequin"},
        {"name": "Root", "translation": [0.0, 0.0, 0.0], "children": [2, 6]},
        {"name": "Clavicle.L", "translation": [0.03, 1.50, 0.0], "children": [3]},
        {"name": "UpperArm.L", "translation": [0.15, -0.05, -0.03], "children": [4]},
        {"name": "Forearm.L", "translation": [0.27, 0.0, 0.0], "children": [5]},
        {"name": "Hand.L", "translation": [0.21, 0.0, 0.0]},
        {"name": "Clavicle.R", "translation": [-0.03, 1.50, 0.0], "children": [7]},
        {"name": "UpperArm.R", "translation": [-0.15, -0.05, -0.03], "children": [8]},
        {"name": "Forearm.R", "translation": [-0.27, 0.0, 0.0], "children": [9]},
        {"name": "Hand.R", "translation": [-0.21, 0.0, 0.0]},
    ]
    joint_nodes = [1, 2, 3, 4, 5, 6, 7, 8, 9]
    world_pos = [
        [0.0, 0.0, 0.0],
        [0.03, 1.50, 0.0],
        [0.18, 1.45, -0.03],
        [0.45, 1.45, -0.03],
        [0.66, 1.45, -0.03],
        [-0.03, 1.50, 0.0],
        [-0.18, 1.45, -0.03],
        [-0.45, 1.45, -0.03],
        [-0.66, 1.45, -0.03],
    ]
    ibms = np.zeros((len(joint_nodes), 16), dtype=np.float32)
    for k, wp in enumerate(world_pos):
        m = np.eye(4, dtype=np.float32)
        m[:3, 3] = -np.array(wp, dtype=np.float32)
        ibms[k] = m.T.reshape(-1)  # column-major glTF

    b = bytearray()
    def push(arr: np.ndarray) -> tuple[int, int]:
        off = len(b)
        b.extend(arr.tobytes())
        while len(b) % 4 != 0:
            b.append(0)
        return off, arr.nbytes

    o_p, l_p = push(pos)
    o_n, l_n = push(nrm)
    o_u, l_u = push(uv)
    o_j, l_j = push(joints)
    o_w, l_w = push(weights)
    o_i, l_i = push(idx)
    o_m, l_m = push(ibms)

    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0, 1]}],
        "nodes": nodes,
        "skins": [{"joints": joint_nodes, "inverseBindMatrices": 6}],
        "meshes": [{
            "name": "SynthMannequin",
            "primitives": [{
                "attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2, "JOINTS_0": 3, "WEIGHTS_0": 4},
                "indices": 5,
                "material": 0,
            }],
        }],
        "materials": [{"name": "Clay", "pbrMetallicRoughness": {"baseColorFactor": [1, 1, 1, 1]}}],
        "buffers": [{"byteLength": len(b)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": o_p, "byteLength": l_p, "target": 34962},
            {"buffer": 0, "byteOffset": o_n, "byteLength": l_n, "target": 34962},
            {"buffer": 0, "byteOffset": o_u, "byteLength": l_u, "target": 34962},
            {"buffer": 0, "byteOffset": o_j, "byteLength": l_j, "target": 34962},
            {"buffer": 0, "byteOffset": o_w, "byteLength": l_w, "target": 34962},
            {"buffer": 0, "byteOffset": o_i, "byteLength": l_i, "target": 34963},
            {"buffer": 0, "byteOffset": o_m, "byteLength": l_m},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": nv, "type": "VEC3", "min": [float(v) for v in pos.min(0)], "max": [float(v) for v in pos.max(0)]},
            {"bufferView": 1, "componentType": 5126, "count": nv, "type": "VEC3"},
            {"bufferView": 2, "componentType": 5126, "count": nv, "type": "VEC2"},
            {"bufferView": 3, "componentType": 5123, "count": nv, "type": "VEC4"},
            {"bufferView": 4, "componentType": 5126, "count": nv, "type": "VEC4"},
            {"bufferView": 5, "componentType": 5125, "count": len(idx), "type": "SCALAR"},
            {"bufferView": 6, "componentType": 5126, "count": len(joint_nodes), "type": "MAT4"},
        ],
    }
    baker._write_glb(out_glb, gltf, b)
    eq_v = np.where((np.abs(pos[:, 1] - 1.18) < 0.04))[0]
    assert float(np.mean(pos[eq_v, 0] * nrm[eq_v, 0] + pos[eq_v, 2] * nrm[eq_v, 2])) > 0.05
    return pos, nrm, uv, idx.reshape(-1, 3), joints


def _render_synthetic_apose_template_and_paint(
    glb_path: Path,
    pos_rest: np.ndarray,
    tris: np.ndarray,
    tpl_path: Path,
    painted_path: Path,
    *,
    paint_transform: tuple[float, float, float] | None = None,
    resize_1024: bool = False,
    pre_isolated_rgba: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Render exact A-pose full-body template + full-body garment paint (torso + wrist cuffs + ankles)."""
    pos_apose, wn_apose, _ = baker.apply_apose_skinning(
        glb_path, pos_rest, tris, baker.DEFAULT_APOSE_ROTATIONS_Z_DEG
    )
    zf, zb = baker._rasterize_ortho_depth_buffers(pos_apose, tris)
    mf = zf > -1e5
    mb = zb < 1e5

    sheet = np.full((baker.SHEET_H, baker.SHEET_W, 3), baker.BG_SRGB_U8, dtype=np.uint8)
    f_shade = np.clip(165.0 + zf * 130.0, 148, 195).astype(np.uint8)
    b_shade = np.clip(165.0 + (-zb) * 130.0, 148, 195).astype(np.uint8)
    for ch in range(3):
        sheet[:, : baker.PANEL_W, ch][mf] = f_shade[mf]
        sheet[:, baker.PANEL_W :, ch][mb] = b_shade[mb]
    Image.fromarray(sheet, mode="RGB").save(tpl_path)

    ys = baker.Z_MAX_M - (np.arange(baker.PANEL_H, dtype=np.float64) + 0.5) / float(baker.PANEL_H) * baker.ORTHO_SCALE_M
    xs = -baker.HALF_WIDTH_M + (np.arange(baker.PANEL_W, dtype=np.float64) + 0.5) / float(baker.PANEL_W) * (2.0 * baker.HALF_WIDTH_M)
    xx, yy = np.meshgrid(xs, ys)

    rib_band = (yy >= 1.280) & (yy <= 1.335) & (np.abs(xx) < 0.19)
    hip_band = (yy >= 0.990) & (yy <= 1.045) & (np.abs(xx) < 0.19)
    wrist_cuffs = (yy >= 0.950) & (yy <= 1.060) & (np.abs(xx) > 0.25)  # strictly on lowered A-pose sleeves/wrists
    ankle_cuffs = (yy >= 0.120) & (yy <= 0.220)  # strictly on lower legs above feet
    thigh_band = (yy >= 0.720) & (yy <= 0.765) & (np.abs(xx) < 0.16)

    painted = sheet.copy() if not pre_isolated_rgba else np.zeros((baker.SHEET_H, baker.SHEET_W, 4), dtype=np.uint8)

    def apply_garment(half_arr: np.ndarray, mask: np.ndarray) -> None:
        if not pre_isolated_rgba:
            half_arr[rib_band & mask] = (140, 224, 242)
            half_arr[hip_band & mask] = (196, 180, 246)
            half_arr[wrist_cuffs & mask] = (242, 198, 92)
            half_arr[ankle_cuffs & mask] = (72, 206, 148)
            half_arr[thigh_band & mask] = (140, 224, 242)
        else:
            half_arr[rib_band & mask] = (140, 224, 242, 255)
            half_arr[hip_band & mask] = (196, 180, 246, 255)
            half_arr[wrist_cuffs & mask] = (242, 198, 92, 255)
            half_arr[ankle_cuffs & mask] = (72, 206, 148, 255)
            half_arr[thigh_band & mask] = (140, 224, 242, 255)

    apply_garment(painted[:, : baker.PANEL_W], mf)
    apply_garment(painted[:, baker.PANEL_W :], mb)

    if paint_transform is not None:
        import cv2
        sc, tx, ty = paint_transform
        m = np.array([[sc, 0.0, tx], [0.0, sc, ty]], dtype=np.float32)
        for off in (0, baker.PANEL_W):
            sub = painted[:, off : off + baker.PANEL_W]
            bval = (0, 0, 0, 0) if pre_isolated_rgba else baker.BG_SRGB_U8
            painted[:, off : off + baker.PANEL_W] = cv2.warpAffine(sub, m, (baker.PANEL_W, baker.PANEL_H), borderValue=bval)

    im_out = Image.fromarray(painted, mode="RGBA" if pre_isolated_rgba else "RGB")
    if resize_1024:
        im_out = im_out.resize((1024, 1024), Image.Resampling.BILINEAR)
    im_out.save(painted_path)
    return pos_apose, wn_apose


def test_fullbody_apose_bake_sleeves_ankles_lateral_and_thigh_guard(tmp_path: Path) -> None:
    glb = tmp_path / "synth_fullbody.glb"
    tpl_png = tmp_path / "synth_apose_template.png"
    painted_png = tmp_path / "synth_painted_apose_1024.png"
    out_tex = tmp_path / "out_fullbody.png"
    out_shell = tmp_path / "out_fullbody_shell.glb"

    pos_rest, nrm_rest, uv, tris, _ = _build_synthetic_fullbody_glb(glb)
    pos_apose, nrm_apose = _render_synthetic_apose_template_and_paint(
        glb,
        pos_rest,
        tris,
        tpl_png,
        painted_png,
        paint_transform=(0.96, 10.0, -12.0),
        resize_1024=True,
        pre_isolated_rgba=False,
    )

    res = baker.bake_shell_outfit(
        body_glb=glb,
        painted_path=painted_png,
        out_tex_path=out_tex,
        template_png_path=tpl_png,
        out_shell_glb=out_shell,
        shell_offset_m=0.0012,
    )
    assert res["ok"] is True
    assert out_tex.is_file()
    assert out_shell.is_file()

    rgba = np.array(Image.open(out_tex), dtype=np.uint8)
    assert rgba.shape == (2048, 2048, 4)

    # 1. Lateral torso rib band (Y~1.305) & hip band (Y~1.015) wrap 360 deg across |N.x| > 0.85
    lat_torso = np.where(
        ((np.abs(pos_apose[:, 1] - 1.305) < 0.015) | (np.abs(pos_apose[:, 1] - 1.015) < 0.015))
        & (np.abs(pos_apose[:, 0]) < 0.19)
        & (np.abs(nrm_apose[:, 0]) > 0.85)
    )[0]
    assert len(lat_torso) >= 8
    for vi in lat_torso:
        px = int(round(uv[vi, 0] * 2048))
        py = int(round(uv[vi, 1] * 2048))
        assert int(rgba[max(0, py - 1) : py + 2, max(0, px - 1) : px + 2, 3].max()) >= 180

    # 2. A-pose long-sleeve wrist cuffs MUST bake cleanly onto T-pose rest-arm UV islands (|X_rest| > 0.50m)
    wrist_verts = np.where(
        (pos_apose[:, 1] >= 0.965)
        & (pos_apose[:, 1] <= 1.045)
        & (np.abs(pos_apose[:, 0]) > 0.25)
        & (np.abs(pos_rest[:, 0]) > 0.50)
    )[0]
    assert len(wrist_verts) >= 16
    for vi in wrist_verts:
        px = int(round(uv[vi, 0] * 2048))
        py = int(round(uv[vi, 1] * 2048))
        assert int(rgba[max(0, py - 1) : py + 2, max(0, px - 1) : px + 2, 3].max()) >= 180

    # 3. Full-body ankle trouser cuffs MUST bake cleanly 360 deg onto lower legs (Y in [0.13, 0.21])
    ankle_verts = np.where((pos_rest[:, 1] >= 0.135) & (pos_rest[:, 1] <= 0.205))[0]
    assert len(ankle_verts) >= 16
    for vi in ankle_verts:
        px = int(round(uv[vi, 0] * 2048))
        py = int(round(uv[vi, 1] * 2048))
        assert int(rgba[max(0, py - 1) : py + 2, max(0, px - 1) : px + 2, 3].max()) >= 180

    # 4. Strict upper medial inner-thigh guard: ZERO painted pixels on inward-facing upper thigh gap
    tri_p = pos_rest[tris].mean(axis=1)
    tri_n = nrm_rest[tris].mean(axis=1)
    tri_uv = uv[tris].mean(axis=1)
    sign_x = np.where(tri_p[:, 0] >= 0.0, 1.0, -1.0)
    medial = (tri_p[:, 1] >= 0.68) & (tri_p[:, 1] < 0.84) & (np.abs(tri_p[:, 0]) < 0.08) & (tri_n[:, 0] * sign_x < -0.35)
    assert np.sum(medial) >= 6
    for m_uv in tri_uv[medial]:
        px = int(round(m_uv[0] * 2048))
        py = int(round(m_uv[1] * 2048))
        assert rgba[py, px, 3] == 0

    # 5. Conformed shell stays in rest T-pose with exact UVs & +1.2mm outward normal offset
    s_pos, _, s_uv, _, _ = baker._evaluate_glb_mesh(out_shell)
    assert float(np.max(np.abs(s_uv - uv))) < 1e-6
    assert float(np.max(np.abs(s_pos[:, 0]))) > 0.70  # still in T-pose!
    assert float(np.min(np.sum((s_pos - pos_rest) * nrm_rest, axis=1))) >= 0.0011


def test_fullbody_apose_pre_isolated_rgba_input(tmp_path: Path) -> None:
    glb = tmp_path / "synth_fullbody_rgba.glb"
    tpl_png = tmp_path / "synth_apose_tpl_rgba.png"
    painted_rgba = tmp_path / "synth_apose_painted_rgba.png"
    out_tex = tmp_path / "out_apose_rgba.png"

    pos_rest, _, uv, tris, _ = _build_synthetic_fullbody_glb(glb)
    pos_apose, _ = _render_synthetic_apose_template_and_paint(
        glb,
        pos_rest,
        tris,
        tpl_png,
        painted_rgba,
        paint_transform=None,
        resize_1024=False,
        pre_isolated_rgba=True,
    )

    res = baker.bake_shell_outfit(
        body_glb=glb,
        painted_path=painted_rgba,
        out_tex_path=out_tex,
    )
    assert res["opaque_px"] > 5000
    rgba = np.array(Image.open(out_tex), dtype=np.uint8)
    wrist_verts = np.where((pos_apose[:, 1] >= 0.965) & (pos_apose[:, 1] <= 1.045) & (np.abs(pos_apose[:, 0]) > 0.25))[0]
    assert len(wrist_verts) >= 8
    for vi in wrist_verts:
        px = int(round(uv[vi, 0] * 2048))
        py = int(round(uv[vi, 1] * 2048))
        assert int(rgba[max(0, py - 1) : py + 2, max(0, px - 1) : px + 2, 3].max()) >= 180


def test_generic_cylindrical_bridge_and_silhouette_rim_grazing_guard(tmp_path: Path) -> None:
    """Generic baker bridges continuous bands across |N.z|<0.35 while rejecting <10px dangling rim smears at |N.z|<0.40."""
    import cv2

    glb = tmp_path / "synth_rim.glb"
    tpl_png = tmp_path / "synth_rim_tpl.png"
    painted_png = tmp_path / "synth_rim_paint.png"
    out_tex = tmp_path / "synth_rim_out.png"

    pos_rest, nrm_rest, uv, tris, _ = _build_synthetic_fullbody_glb(glb)
    pos_apose, wn_apose = _render_synthetic_apose_template_and_paint(
        glb,
        pos_rest,
        tris,
        tpl_png,
        painted_png,
        paint_transform=None,
        resize_1024=False,
        pre_isolated_rgba=False,
    )
    # Paint a synthetic narrow (< 8px deep) dangling rim tassel strictly along Front outer hip contour (Y in [0.90, 0.95])
    # and verify it does NOT smear horizontally onto shallow grazing outer thigh vertices (|N.z| < 0.40).
    arr = np.array(Image.open(painted_png).convert("RGB"), dtype=np.uint8)
    zf, zb = baker._rasterize_ortho_depth_buffers(pos_apose, tris)
    mf = zf > -1e5
    dist_f = cv2.distanceTransform(mf.astype(np.uint8), cv2.DIST_L2, 5)
    ys = baker.Z_MAX_M - (np.arange(baker.PANEL_H, dtype=np.float64) + 0.5) / float(baker.PANEL_H) * baker.ORTHO_SCALE_M
    xs = -baker.HALF_WIDTH_M + (np.arange(baker.PANEL_W, dtype=np.float64) + 0.5) / float(baker.PANEL_W) * (2.0 * baker.HALF_WIDTH_M)
    xx, yy = np.meshgrid(xs, ys)
    tassel = mf & (yy >= 0.895) & (yy <= 0.955) & (np.abs(xx) >= 0.13) & (np.abs(xx) < 0.19) & (dist_f < 4.5)
    arr[:, : baker.PANEL_W][tassel] = (230, 80, 190)
    Image.fromarray(arr, mode="RGB").save(painted_png)

    res = baker.bake_shell_outfit(
        body_glb=glb,
        painted_path=painted_png,
        out_tex_path=out_tex,
        template_png_path=tpl_png,
    )
    assert res["ok"] is True
    rgba = np.array(Image.open(out_tex), dtype=np.uint8)

    # Continuous Front<->Back hip band (Y~1.015) bridges cleanly across |N.z| < 0.35
    bridge_verts = np.where((np.abs(pos_apose[:, 1] - 1.015) < 0.015) & (np.abs(wn_apose[:, 2]) < 0.35) & (np.abs(wn_apose[:, 0]) > 0.70))[0]
    assert len(bridge_verts) >= 2
    for vi in bridge_verts:
        px = int(round(uv[vi, 0] * 2048))
        py = int(round(uv[vi, 1] * 2048))
        assert int(rgba[max(0, py - 1) : py + 2, max(0, px - 1) : px + 2, 3].max()) >= 180

    # Dangling 4.5px rim tassel (Y in [0.90, 0.95]) must NOT smear onto shallow grazing outer hip (|N.z| < 0.22)
    grazing_hip = np.where(
        (pos_apose[:, 1] >= 0.905)
        & (pos_apose[:, 1] <= 0.945)
        & (np.abs(pos_apose[:, 0]) >= 0.14)
        & (np.abs(pos_apose[:, 0]) < 0.25)
        & (np.abs(wn_apose[:, 2]) < 0.22)
        & (np.abs(wn_apose[:, 0]) > 0.85)
    )[0]
    assert len(grazing_hip) >= 2
    for vi in grazing_hip:
        px = int(round(uv[vi, 0] * 2048))
        py = int(round(uv[vi, 1] * 2048))
        assert int(rgba[py, px, 3]) <= 16


def _build_synthetic_head_neck_glb(out_glb: Path) -> None:
    """Create a self-contained synthetic head+neck GLB joining Y=1.52 collar up to crown Y=1.78."""
    verts_pos: list[list[float]] = []
    verts_uv: list[list[float]] = []
    verts_j: list[list[int]] = []
    verts_w: list[list[float]] = []
    tris: list[list[int]] = []

    ny_n, nx_n = 10, 25
    ys = np.linspace(1.52, 1.76, ny_n)
    phis = np.linspace(-math.pi, math.pi, nx_n)
    for iy, y in enumerate(ys):
        if y <= 1.615:
            r = 0.056 - 0.004 * math.sin((y - 1.52) / 0.095 * math.pi)
        else:
            t = (y - 1.615) / (1.76 - 1.615)
            r = 0.056 + 0.045 * math.sin(min(1.0, t * 1.1) * math.pi)
        for ix, phi in enumerate(phis):
            # phi=-pi/+pi at back centerline (x=0, z<0) matching head_default seam
            x = r * math.sin(phi)
            if abs(ix) == 0 or ix == nx_n - 1:
                x = 0.0
            z = r * math.cos(phi)
            verts_pos.append([float(x), float(y), float(z)])
            verts_uv.append([ix / float(nx_n - 1), iy / float(ny_n - 1)])
            verts_j.append([0, 0, 0, 0])
            verts_w.append([1.0, 0.0, 0.0, 0.0])

    for iy in range(ny_n - 1):
        for ix in range(nx_n - 1):
            i00 = iy * nx_n + ix
            i10 = i00 + 1
            i01 = i00 + nx_n
            i11 = i01 + 1
            tris.append([i00, i10, i01])
            tris.append([i10, i11, i01])

    pos = np.array(verts_pos, dtype=np.float32)
    uv = np.array(verts_uv, dtype=np.float32)
    joints = np.array(verts_j, dtype=np.uint16)
    weights = np.array(verts_w, dtype=np.float32)
    idx = np.array(tris, dtype=np.uint32).reshape(-1)
    nrm = baker._compute_welded_normals(pos, idx.reshape(-1, 3))
    nv = len(pos)

    nodes = [
        {"mesh": 0, "skin": 0, "name": "SynthHead"},
        {"name": "Neck", "translation": [0.0, 1.52, 0.0]},
    ]
    ibm = np.eye(4, dtype=np.float32)
    ibm[:3, 3] = np.array([0.0, -1.52, 0.0], dtype=np.float32)
    ibms = ibm.T.reshape(1, 16)

    b = bytearray()
    def push(arr: np.ndarray) -> tuple[int, int]:
        off = len(b)
        b.extend(arr.tobytes())
        while len(b) % 4 != 0:
            b.append(0)
        return off, arr.nbytes

    o_p, l_p = push(pos)
    o_n, l_n = push(nrm)
    o_u, l_u = push(uv)
    o_j, l_j = push(joints)
    o_w, l_w = push(weights)
    o_i, l_i = push(idx)
    o_m, l_m = push(ibms)

    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0, 1]}],
        "nodes": nodes,
        "skins": [{"joints": [1], "inverseBindMatrices": 6}],
        "meshes": [{
            "name": "SynthHead",
            "primitives": [{
                "attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2, "JOINTS_0": 3, "WEIGHTS_0": 4},
                "indices": 5,
                "material": 0,
            }],
        }],
        "materials": [{"name": "Clay", "pbrMetallicRoughness": {"baseColorFactor": [1, 1, 1, 1]}}],
        "buffers": [{"byteLength": len(b)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": o_p, "byteLength": l_p, "target": 34962},
            {"buffer": 0, "byteOffset": o_n, "byteLength": l_n, "target": 34962},
            {"buffer": 0, "byteOffset": o_u, "byteLength": l_u, "target": 34962},
            {"buffer": 0, "byteOffset": o_j, "byteLength": l_j, "target": 34962},
            {"buffer": 0, "byteOffset": o_w, "byteLength": l_w, "target": 34962},
            {"buffer": 0, "byteOffset": o_i, "byteLength": l_i, "target": 34963},
            {"buffer": 0, "byteOffset": o_m, "byteLength": l_m},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": nv, "type": "VEC3", "min": [float(v) for v in pos.min(0)], "max": [float(v) for v in pos.max(0)]},
            {"bufferView": 1, "componentType": 5126, "count": nv, "type": "VEC3"},
            {"bufferView": 2, "componentType": 5126, "count": nv, "type": "VEC2"},
            {"bufferView": 3, "componentType": 5123, "count": nv, "type": "VEC4"},
            {"bufferView": 4, "componentType": 5126, "count": nv, "type": "VEC4"},
            {"bufferView": 5, "componentType": 5125, "count": len(idx), "type": "SCALAR"},
            {"bufferView": 6, "componentType": 5126, "count": 1, "type": "MAT4"},
        ],
    }
    baker._write_glb(out_glb, gltf, b)


def test_3view_neck_extended_bake_side_bust_hip_collar_and_misalignment(tmp_path: Path) -> None:
    """Verify 3-view bake (Front|Side(arms hidden)|Back) + neck sleeve attachment, side accuracy & misalignment registration."""
    import cv2

    body_glb = tmp_path / "synth_3v_body.glb"
    head_glb = tmp_path / "synth_3v_head.glb"
    tpl_png = tmp_path / "synth_3v_tpl.png"
    painted_png = tmp_path / "synth_3v_paint.png"
    out_tex = tmp_path / "synth_3v_out.png"
    out_shell = tmp_path / "synth_3v_shell.glb"

    pos_b, _, _, tris_b, _ = _build_synthetic_fullbody_glb(body_glb)
    _build_synthetic_head_neck_glb(head_glb)
    pos_h, _, _, tris_h, _ = baker._evaluate_glb_mesh(head_glb)

    pos_b_ap, _, vert_reg_b = baker.apply_apose_skinning(body_glb, pos_b, tris_b, baker.DEFAULT_APOSE_ROTATIONS_Z_DEG)
    keep_side_tri = (
        (vert_reg_b[tris_b[:, 0]] != baker.REG_ARM_L)
        & (vert_reg_b[tris_b[:, 0]] != baker.REG_ARM_R)
        & (vert_reg_b[tris_b[:, 1]] != baker.REG_ARM_L)
        & (vert_reg_b[tris_b[:, 1]] != baker.REG_ARM_R)
        & (vert_reg_b[tris_b[:, 2]] != baker.REG_ARM_L)
        & (vert_reg_b[tris_b[:, 2]] != baker.REG_ARM_R)
    )
    zf_b, zb_b = baker._rasterize_ortho_depth_buffers(pos_b_ap, tris_b)
    xs_b = baker._rasterize_ortho_side_depth_buffer(pos_b_ap, tris_b[keep_side_tri])
    zf_h, zb_h = baker._rasterize_ortho_depth_buffers(pos_h, tris_h)
    xs_h = baker._rasterize_ortho_side_depth_buffer(pos_h, tris_h)

    mf = (zf_b > -1e5) | (zf_h > -1e5)
    ms = (xs_b > -1e5) | (xs_h > -1e5)
    mb = (zb_b < 1e5) | (zb_h < 1e5)

    zf_comb = np.maximum(zf_b, zf_h)
    xs_comb = np.maximum(xs_b, xs_h)
    zb_comb = np.minimum(zb_b, zb_h)

    sheet = np.full((baker.SHEET_H, baker.SHEET_W_3VIEW, 3), baker.BG_SRGB_U8, dtype=np.uint8)
    f_shade = np.clip(165.0 + zf_comb * 130.0, 148, 195).astype(np.uint8)
    s_shade = np.clip(165.0 + xs_comb * 130.0, 148, 195).astype(np.uint8)
    b_shade = np.clip(165.0 + (-zb_comb) * 130.0, 148, 195).astype(np.uint8)
    for ch in range(3):
        sheet[:, : baker.PANEL_W, ch][mf] = f_shade[mf]
        sheet[:, baker.PANEL_W : baker.PANEL_W * 2, ch][ms] = s_shade[ms]
        sheet[:, baker.PANEL_W * 2 :, ch][mb] = b_shade[mb]
    Image.fromarray(sheet, mode="RGB").save(tpl_png)

    ys = baker.Z_MAX_M - (np.arange(baker.PANEL_H, dtype=np.float64) + 0.5) / float(baker.PANEL_H) * baker.ORTHO_SCALE_M
    xs = -baker.HALF_WIDTH_M + (np.arange(baker.PANEL_W, dtype=np.float64) + 0.5) / float(baker.PANEL_W) * (2.0 * baker.HALF_WIDTH_M)
    xx, yy = np.meshgrid(xs, ys)

    choker = (yy >= 1.535) & (yy <= 1.585)
    rib_band = (yy >= 1.280) & (yy <= 1.340) & (np.abs(xx) < 0.19)
    hip_band = (yy >= 0.990) & (yy <= 1.045) & (np.abs(xx) < 0.19)
    wrist_cuffs = (yy >= 0.950) & (yy <= 1.060) & (np.abs(xx) > 0.25)

    painted = sheet.copy()
    for off, mask in ((0, mf), (baker.PANEL_W, ms), (baker.PANEL_W * 2, mb)):
        half = painted[:, off : off + baker.PANEL_W]
        half[choker & mask] = (140, 224, 242)
        half[rib_band & mask] = (196, 180, 246)
        half[hip_band & mask] = (196, 180, 246)
        if off != baker.PANEL_W:
            half[wrist_cuffs & mask] = (242, 198, 92)

    # Simulate slight per-panel Imagen misalignment on Side panel
    m_side = np.array([[0.97, 0.0, 8.0], [0.0, 0.97, -9.0]], dtype=np.float32)
    painted[:, baker.PANEL_W : baker.PANEL_W * 2] = cv2.warpAffine(
        painted[:, baker.PANEL_W : baker.PANEL_W * 2],
        m_side,
        (baker.PANEL_W, baker.PANEL_H),
        borderValue=baker.BG_SRGB_U8,
    )
    Image.fromarray(painted, mode="RGB").save(painted_png)

    res = baker.bake_shell_outfit(
        body_glb=body_glb,
        painted_path=painted_png,
        out_tex_path=out_tex,
        template_png_path=tpl_png,
        out_shell_glb=out_shell,
        shell_offset_m=0.0012,
        head_glb=head_glb,
    )
    assert res["ok"] is True
    assert res["views"] == 3
    assert res["has_neck_sleeve"] is True

    s_pos, s_nrm, s_uv, s_tris, _ = baker._evaluate_glb_mesh(out_shell)
    assert len(s_pos) > len(pos_b)
    assert float(s_pos[:, 1].max()) > 1.59
    # Verify neck sleeve UV seam splits cleanly without wrapping across [0.30..0.84]
    neck_tris = s_tris[np.all(s_tris >= len(pos_b), axis=1)]
    assert len(neck_tris) >= 16
    u_span = s_uv[neck_tris][:, :, 0].max(axis=1) - s_uv[neck_tris][:, :, 0].min(axis=1)
    assert float(u_span.max()) < 0.25

    rgba = np.array(Image.open(out_tex), dtype=np.uint8)
    # 1. 360-deg neck choker painted cleanly around Front, Side, and Back of neck collar
    neck_verts = np.where((np.arange(len(s_pos)) >= len(pos_b)) & (s_pos[:, 1] >= 1.545) & (s_pos[:, 1] <= 1.575))[0]
    assert len(neck_verts) >= 10
    for vi in neck_verts:
        px = int(round(s_uv[vi, 0] * 2047))
        py = int(round(s_uv[vi, 1] * 2047))
        assert int(rgba[max(0, py - 1) : py + 2, max(0, px - 1) : px + 2, 3].max()) >= 180

    # 2. Lateral chest & hip surfaces (|N.x| > 0.85) receive exact Side projection
    lat_verts = np.where(
        (np.arange(len(s_pos)) < len(pos_b))
        & ((np.abs(s_pos[:, 1] - 1.310) < 0.015) | (np.abs(s_pos[:, 1] - 1.018) < 0.015))
        & (np.abs(s_nrm[:, 0]) > 0.85)
    )[0]
    assert len(lat_verts) >= 4
    for vi in lat_verts:
        px = int(round(s_uv[vi, 0] * 2047))
        py = int(round(s_uv[vi, 1] * 2047))
        assert int(rgba[max(0, py - 1) : py + 2, max(0, px - 1) : px + 2, 3].max()) >= 180

    # 3. Wrist cuffs on A-pose sleeves stay intact even though arms are hidden in Side panel
    wrist_verts = np.where((pos_b_ap[:, 1] >= 0.965) & (pos_b_ap[:, 1] <= 1.045) & (np.abs(pos_b_ap[:, 0]) > 0.25))[0]
    assert len(wrist_verts) >= 8
    for vi in wrist_verts:
        px = int(round(s_uv[vi, 0] * 2047))
        py = int(round(s_uv[vi, 1] * 2047))
        assert int(rgba[max(0, py - 1) : py + 2, max(0, px - 1) : px + 2, 3].max()) >= 180

    # 4. Medial inner thighs remain 0 alpha
    tri_p = s_pos[s_tris].mean(axis=1)
    tri_n = s_nrm[s_tris].mean(axis=1)
    tri_uv = s_uv[s_tris].mean(axis=1)
    sign_x = np.where(tri_p[:, 0] >= 0.0, 1.0, -1.0)
    medial = (tri_p[:, 1] >= 0.68) & (tri_p[:, 1] < 0.84) & (np.abs(tri_p[:, 0]) < 0.08) & (tri_n[:, 0] * sign_x < -0.35)
    for m_uv in tri_uv[medial]:
        px = int(round(m_uv[0] * 2047))
        py = int(round(m_uv[1] * 2047))
        assert rgba[py, px, 3] == 0

