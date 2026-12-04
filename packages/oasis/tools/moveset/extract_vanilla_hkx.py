"""Optional local BYO-asset helper to extract .hkx clips from a user's own licensed archive.

Extracted files are strictly for personal local use on the user's machine and must never
be committed or redistributed. Fresh clones use procedural clips via `forge-pack init-assets`.
"""

from __future__ import annotations

import argparse
import os
import struct
from pathlib import Path

import lz4.frame

# Exact animation filenames (lowercased) to extract from meshes\actors\character\animations(\male)
WANTED_FILES = {
    "mt_idle.hkx",
    "idlewarmhands.hkx",
    "sneakmtidle.hkx",
    "sneakrun_forward.hkx",
    "sneakwalk_forward.hkx",
    "2hw_attackright.hkx",
    "2hw_attackleft.hkx",
    "1hm_attackright.hkx",
    "1hm_attackleft.hkx",
    "1hm_attackpower.hkx",
    "1hm_attackpowerfwd.hkx",
    "bow_walkforward.hkx",
    "bow_walkbackward.hkx",
    "bow_walkleft.hkx",
    "bow_walkright.hkx",
    "bow_runforward.hkx",
    "bow_runbackward.hkx",
    "bow_runleft.hkx",
    "bow_runright.hkx",
    "bow_sprint.hkx",
    "bow_drawlight.hkx",
    "bow_release.hkx",
}


def _read_bzstring(buf: bytes, offset: int) -> tuple[str, int]:
    length = buf[offset]
    raw = buf[offset + 1 : offset + 1 + length]
    return raw.rstrip(b"\x00").decode("utf-8", errors="replace"), offset + 1 + length


def extract_bsa(bsa_path: Path, out_dir: Path) -> list[str]:
    if not bsa_path.is_file():
        raise FileNotFoundError(f"BSA archive not found: {bsa_path}")

    out_dir.mkdir(parents=True, exist_ok=True)
    with bsa_path.open("rb") as f:
        header = f.read(36)
        magic, version, offset, archive_flags, dir_count, file_count, total_dir_len, total_file_len, _ = struct.unpack(
            "<4s8I", header
        )
        if magic != b"BSA\x00" or version != 105:
            raise ValueError(f"Unsupported BSA header: magic={magic!r}, version={version}")

        default_compressed = bool(archive_flags & 0x4)
        has_dir_names = bool(archive_flags & 0x1)
        has_file_names = bool(archive_flags & 0x2)
        embed_file_names = bool(archive_flags & 0x100)
        if not (has_dir_names and has_file_names):
            raise ValueError("BSA missing directory or file name tables")

        f.seek(offset)
        dir_records = [struct.unpack("<Q2IQ", f.read(24)) for _ in range(dir_count)]
        dir_block_size = total_dir_len + dir_count + file_count * 16
        dir_block = f.read(dir_block_size)
        file_name_table = f.read(total_file_len).split(b"\x00")

        cursor = 0
        file_idx = 0
        extracted: list[str] = []

        for _, count, _, _ in dir_records:
            dir_name, cursor = _read_bzstring(dir_block, cursor)
            dir_norm = dir_name.replace("/", "\\").lower()
            for _ in range(count):
                _, raw_size, file_offset = struct.unpack("<QII", dir_block[cursor : cursor + 16])
                cursor += 16
                fname = file_name_table[file_idx].decode("utf-8", errors="replace") if file_idx < len(file_name_table) else ""
                file_idx += 1
                fname_low = fname.lower()

                if fname_low in WANTED_FILES and (
                    dir_norm == r"meshes\actors\character\animations"
                    or (fname_low == "mt_idle.hkx" and dir_norm == r"meshes\actors\character\animations\male")
                ):
                    compressed = default_compressed ^ bool(raw_size & (1 << 30))
                    payload_size = raw_size & 0x3FFFFFFF
                    f.seek(file_offset)
                    if embed_file_names:
                        name_len = f.read(1)[0]
                        f.read(name_len)
                        payload_size -= 1 + name_len
                    if compressed:
                        _uncompressed_size = struct.unpack("<I", f.read(4))[0]
                        raw_payload = f.read(payload_size - 4)
                        data = lz4.frame.decompress(raw_payload)
                    else:
                        data = f.read(payload_size)

                    dest = out_dir / fname_low
                    dest.write_bytes(data)
                    extracted.append(fname_low)

    missing = sorted(WANTED_FILES - set(extracted))
    if missing:
        raise RuntimeError(f"Missing vanilla HKX entries in {bsa_path}: {missing}")
    return sorted(extracted)


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract vanilla Skyrim SE HKX clips for Oasis moveset.")
    parser.add_argument("--bsa", type=Path, required=True, help="Path to Skyrim - Animations.bsa")
    parser.add_argument("--out", type=Path, required=True, help="Output directory for extracted .hkx files")
    args = parser.parse_args()
    extracted = extract_bsa(args.bsa, args.out)
    print(f"Extracted {len(extracted)} vanilla HKX files to {args.out}")


if __name__ == "__main__":
    main()
