"""
core/engine_trellis2.py — TRELLIS.2 image-to-GLB forge on the bundled ComfyUI engine.

Replaces the external snowzurfer/blender-tools TRELLIS server (CUDA-only, :8090).
The graph runs inside the persistent diffusion worker (engine_diffusion `/forge3d`),
so the GPU is owned by one process and the concept-image models are offloaded first.
Node wiring follows Comfy-Org workflow_templates `3d_pixal3d_trellis2_image_to_model.json`
(TRELLIS.2 branch), with game-asset budgets for the mesh post-process.
"""

import json
import os
import random
import urllib.error
import urllib.request
from typing import Any, Dict

from sanctuary.variables.settings import MODELS_DIR, VAE_DIR

# (comfy folder, filename) -> source URL. int8_convrot weights need comfy_kitchen, absent here, so bf16 is used.
REQUIRED_MODELS: Dict[tuple, str] = {
    ("diffusion_models", "trellis_2_bf16.safetensors"): "https://huggingface.co/Comfy-Org/TRELLIS.2/resolve/main/diffusion_models/trellis_2_bf16.safetensors",
    ("vae", "trellis_2_shape_vae_bf16.safetensors"): "https://huggingface.co/Comfy-Org/TRELLIS.2/resolve/main/vae/trellis_2_shape_vae_bf16.safetensors",
    ("vae", "trellis_2_texture_vae_bf16.safetensors"): "https://huggingface.co/Comfy-Org/TRELLIS.2/resolve/main/vae/trellis_2_texture_vae_bf16.safetensors",
    ("clip_vision", "dino_v3_vit_l.safetensors"): "https://huggingface.co/Comfy-Org/TRELLIS.2/resolve/main/clip_vision/dino_v3_vit_l.safetensors",
    ("background_removal", "birefnet.safetensors"): "https://huggingface.co/Comfy-Org/BiRefNet/resolve/main/background_removal/birefnet.safetensors",
}

# shortcut: fixed game-asset budgets (100k faces, 2048px maps); revisit when Oasis exposes per-asset LOD settings.
TARGET_FACES = 100_000
TEXTURE_SIZE = 2048
FORGE_TIMEOUT_S = 1800.0


def missing_models() -> list:
    """Returns 'path (url)' strings for every TRELLIS.2 weight file not on disk."""
    out = []
    for (folder, name), url in REQUIRED_MODELS.items():
        path = os.path.join(VAE_DIR if folder == "vae" else os.path.join(MODELS_DIR, folder), name)
        if not os.path.isfile(path):
            out.append(f"{path} ({url})")
    return out


def build_graph(image_name: str, seed: int, filename_prefix: str) -> Dict[str, Any]:
    """ComfyUI API-format prompt: image -> background mask -> TRELLIS.2 shape+texture -> PBR-baked GLB.

    `image_name` is relative to the Comfy input directory (LoadImage rejects paths outside it).
    """
    def ks(model: str, src: str, steps: int, cfg: float, scheduler: str) -> Dict[str, Any]:
        return {"class_type": "KSampler", "inputs": {
            "model": [model, 0], "seed": seed, "steps": steps, "cfg": cfg, "sampler_name": "euler",
            "scheduler": scheduler, "positive": [src, 0], "negative": [src, 1], "latent_image": [src, 2], "denoise": 1.0}}

    return {
        "unet": {"class_type": "UNETLoader", "inputs": {"unet_name": "trellis_2_bf16.safetensors", "weight_dtype": "default"}},
        "cfg_struct": {"class_type": "CFGOverride", "inputs": {"model": ["unet", 0], "cfg": 1.0, "start_percent": 0.667, "end_percent": 1.0}},
        "rescale_struct": {"class_type": "RescaleCFG", "inputs": {"model": ["cfg_struct", 0], "multiplier": 0.7}},
        "model_struct": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["rescale_struct", 0], "shift": 5.0}},
        "cfg_shape": {"class_type": "CFGOverride", "inputs": {"model": ["unet", 0], "cfg": 1.0, "start_percent": 0.769, "end_percent": 1.0}},
        "model_shape": {"class_type": "RescaleCFG", "inputs": {"model": ["cfg_shape", 0], "multiplier": 0.5}},
        "dino": {"class_type": "CLIPVisionLoader", "inputs": {"clip_name": "dino_v3_vit_l.safetensors"}},
        "shape_vae": {"class_type": "VAELoader", "inputs": {"vae_name": "trellis_2_shape_vae_bf16.safetensors"}},
        "tex_vae": {"class_type": "VAELoader", "inputs": {"vae_name": "trellis_2_texture_vae_bf16.safetensors"}},
        "image": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "bg_model": {"class_type": "LoadBackgroundRemovalModel", "inputs": {"bg_removal_name": "birefnet.safetensors"}},
        "mask": {"class_type": "RemoveBackground", "inputs": {"bg_removal_model": ["bg_model", 0], "image": ["image", 0]}},
        "crop": {"class_type": "ImageCropToMask", "inputs": {
            "images": ["image", 0], "masks": ["mask", 0], "width": 1024, "height": 1024,
            "pad_factor": 1.0, "grow_mask": 0, "background": "#000000"}},
        "cond": {"class_type": "Trellis2Conditioning", "inputs": {"clip_vision_model": ["dino", 0], "image": ["crop", 0]}},
        "empty": {"class_type": "EmptyTrellis2LatentStructure", "inputs": {"batch_size": 1}},
        "ks_struct": {"class_type": "KSampler", "inputs": {
            "model": ["model_struct", 0], "seed": seed, "steps": 12, "cfg": 7.5, "sampler_name": "euler",
            "scheduler": "normal", "positive": ["cond", 0], "negative": ["cond", 1], "latent_image": ["empty", 0], "denoise": 1.0}},
        "voxel": {"class_type": "VaeDecodeStructureTrellis2", "inputs": {"samples": ["ks_struct", 0], "vae": ["shape_vae", 0], "resolution": "32"}},
        "shape_stage": {"class_type": "Trellis2ShapeStage", "inputs": {"positive": ["cond", 0], "negative": ["cond", 1], "voxel": ["voxel", 0]}},
        "ks_shape": ks("model_shape", "shape_stage", 20, 7.5, "normal"),
        "upsample": {"class_type": "Trellis2UpsampleStage", "inputs": {
            "positive": ["shape_stage", 0], "negative": ["shape_stage", 1], "shape_latent": ["ks_shape", 0],
            "vae": ["shape_vae", 0], "target_resolution": 1536}},
        "ks_upsample": ks("model_shape", "upsample", 12, 7.5, "simple"),
        "shape_mesh": {"class_type": "VaeDecodeShapeTrellis", "inputs": {"samples": ["ks_upsample", 0], "vae": ["shape_vae", 0]}},
        "tex_stage": {"class_type": "Trellis2TextureStage", "inputs": {
            "positive": ["upsample", 0], "negative": ["upsample", 1], "shape_latent": ["ks_upsample", 0]}},
        "ks_tex": ks("unet", "tex_stage", 12, 1.0, "normal"),
        "tex_voxel": {"class_type": "VaeDecodeTextureTrellis", "inputs": {
            "samples": ["ks_tex", 0], "vae": ["tex_vae", 0], "shape_subdivides": ["shape_mesh", 1]}},
        "remesh": {"class_type": "RemeshMesh", "inputs": {
            "mesh": ["shape_mesh", 0], "resolution": 512, "sign_mode": "udf", "sign_mode.qef": False,
            "sign_mode.drop_inverted_components": True, "sign_mode.drop_enclosed_components": False,
            "band": 1.0, "project_back": 0.0, "fix_poles": False, "smooth_iters": 2,
            "drop_small_components": 0.01, "precluster_max_verts": 20_000_000}},
        "decimate": {"class_type": "DecimateMesh", "inputs": {"mesh": ["remesh", 0], "target_face_count": TARGET_FACES, "placement_mode": "midpoint"}},
        "smooth": {"class_type": "MeshSmoothNormals", "inputs": {"mesh": ["decimate", 0], "crease_angle": 180.0}},
        "unwrap": {"class_type": "UnwrapMesh", "inputs": {
            "mesh": ["smooth", 0], "segmenter": "adaptive", "resolution": TEXTURE_SIZE, "padding": 1, "weld_distance": 0.0002}},
        "bake_color": {"class_type": "BakeTextureFromVoxel", "inputs": {
            "mesh": ["unwrap", 0], "voxel_colors": ["tex_voxel", 0], "texture_size": TEXTURE_SIZE, "reference_mesh": ["shape_mesh", 0]}},
        "bake_normal": {"class_type": "BakeNormalMapFromMesh", "inputs": {
            "low_poly": ["unwrap", 0], "high_poly": ["remesh", 0], "resolution": TEXTURE_SIZE, "cage_distance": 0.05, "ignore_backfaces": True}},
        "bake_ao": {"class_type": "BakeAmbientOcclusion", "inputs": {
            "low_poly": ["unwrap", 0], "high_poly": ["remesh", 0], "resolution": 1024, "samples": 64,
            "max_distance": 0.71, "strength": 1.0, "bias": 0.01}},
        "textured": {"class_type": "ApplyTextureToMesh", "inputs": {
            "mesh": ["unwrap", 0], "base_color": ["bake_color", 0], "metallic": ["bake_color", 1],
            "roughness": ["bake_color", 2], "occlusion": ["bake_ao", 0], "normal_map": ["bake_normal", 0]}},
        "final": {"class_type": "MeshSmoothNormals", "inputs": {"mesh": ["textured", 0], "crease_angle": 180.0}},
        "save": {"class_type": "SaveGLB", "inputs": {"mesh": ["final", 0], "filename_prefix": filename_prefix}},
    }


def forge_glb(image_path: str, out_path: str, seed: int | None = None) -> None:
    """Client side (Flask process): asks the diffusion worker to forge `image_path` into a GLB at `out_path`."""
    from sanctuary.core import engine_diffusion

    if not engine_diffusion.ensure_server_running():
        raise RuntimeError("Could not start the diffusion worker for TRELLIS.2 (see logs/diffusion_daemon.log).")
    payload = {
        "image_path": os.path.abspath(image_path),
        "out_path": os.path.abspath(out_path),
        "seed": random.randint(0, 2**31 - 1) if seed is None else int(seed),
    }
    req = urllib.request.Request(
        f"{engine_diffusion.DIFFUSION_SERVER_URL}/forge3d",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=FORGE_TIMEOUT_S) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as http_err:
        try:
            detail = json.loads(http_err.read().decode("utf-8")).get("error") or str(http_err)
        except (ValueError, OSError):
            detail = str(http_err)
        raise RuntimeError(f"TRELLIS.2 forge failed: {detail}") from http_err
    if body.get("status") != "ok" or not os.path.isfile(out_path):
        raise RuntimeError(f"TRELLIS.2 forge returned no GLB at {out_path}: {body}")
