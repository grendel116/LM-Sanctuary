from __future__ import annotations

from pathlib import Path
import re


RECORD_FOLDERS = {
    "Actor": "actors",
    "Animation": "animations",
    "Article": "articles",
    "Board": "boards",
    "Cell": "cells",
    "Grade": "grades",
    "Item": "items",
    "Light": "lights",
    "Map": "maps",
    "Monster": "monsters",
    "Object": "objects",
    "Particle": "particles",
    "Physics": "physics",
    "Prefab": "prefabs",
    "Shader": "shaders",
    "Skeleton": "skeletons",
    "Sound": "sound_effects",
    "Soundscape": "soundscapes",
    "Substance": "substances",
    "Weather": "weathers",
    "Wind": "winds",
}


def record_folder(record_type: str) -> str:
    folder = RECORD_FOLDERS.get(str(record_type or "").strip())
    if not folder:
        raise ValueError(f"Unsupported record_type for record file: {record_type!r}")
    return folder


def safe_record_stem(editor_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", str(editor_id or "").strip()).strip("_").lower()


def plugin_record_path(plugin_dir: Path, editor_id: str, record_type: str) -> Path:
    return (
        plugin_dir
        / "records"
        / record_folder(record_type)
        / f"{safe_record_stem(editor_id)}.yaml"
    )


def staging_record_path(staging_dir: Path, editor_id: str, record_type: str) -> Path:
    return plugin_record_path(staging_dir, editor_id, record_type)
