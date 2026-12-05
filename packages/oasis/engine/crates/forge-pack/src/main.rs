use forge_pack::{build_opak, compile_plugins, init_audio_assets};
use oasis_core::anim_style::{apply_clip_style, ClipStyle};
use oasis_core::hkx::{retarget_hkx_to_oasis, HkxAnimation, HkxSkeleton};
use oasis_core::mesh_gen::ensure_core_and_sanctuary_assets;
use oasis_core::opak::OpakArchive;
use oasis_core::skeleton::{CompiledSkeleton, SkeletonDef};
use serde::Deserialize;
use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::fs;
use std::path::Path;
use std::process;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct MovesetManifest {
    roots: BTreeMap<String, String>,
    skeleton_hkx: String,
    oasis_skeleton: String,
    out_dir: String,
    clips: Vec<MovesetClipEntry>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct MovesetClipEntry {
    id: String,
    src_root: String,
    path: String,
    #[serde(rename = "loop")]
    looping: bool,
    style: ClipStyle,
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 3 {
        eprintln!(
            "Usage:\n  forge-pack validate <loadorder.yaml> [--json]\n  forge-pack build <loadorder.yaml> --out <world.opak> [--json]\n  forge-pack inspect <world.opak> <form_or_editor_id> [--json]\n  forge-pack init-assets <plugins_dir>\n  forge-pack import-moveset <manifest.yaml>"
        );
        process::exit(2);
    }

    let as_json = args.iter().any(|a| a == "--json");
    match args[1].as_str() {
        "init-assets" => {
            ensure_core_and_sanctuary_assets(Path::new(&args[2])).unwrap_or_else(|e| {
                eprintln!("{e}");
                process::exit(1);
            });
            init_audio_assets(Path::new(&args[2])).unwrap_or_else(|e| {
                eprintln!("{e}");
                process::exit(1);
            });
            println!("{{\"ok\":true}}");
        }
        "validate" => {
            let (report, _) = compile_plugins(Path::new(&args[2]));
            if as_json {
                println!("{}", serde_json::to_string_pretty(&report).unwrap());
            } else {
                println!(
                    "validate ok={} plugins={} records={} errors={} warnings={}",
                    report.ok,
                    report.plugins.len(),
                    report.record_count,
                    report.errors.len(),
                    report.warnings.len()
                );
                for err in &report.errors {
                    eprintln!("[{}] {}: {}", err.code, err.file, err.message);
                }
            }
            if !report.ok {
                process::exit(1);
            }
        }
        "build" => {
            let out_idx = args.iter().position(|a| a == "--out").unwrap_or_else(|| {
                eprintln!("Missing --out <world.opak>");
                process::exit(2);
            });
            let out_path = args.get(out_idx + 1).unwrap_or_else(|| {
                eprintln!("Missing path after --out");
                process::exit(2);
            });
            let report = build_opak(Path::new(&args[2]), Path::new(out_path));
            if as_json {
                println!("{}", serde_json::to_string_pretty(&report).unwrap());
            } else {
                println!(
                    "build ok={} opak={} blake3={} compile_ms={}",
                    report.ok, report.opak_path, report.blake3, report.compile_ms
                );
            }
            if !report.ok {
                process::exit(1);
            }
        }
        "inspect" => {
            let Some(query) = args.get(3) else {
                eprintln!("Missing <form_or_editor_id>");
                process::exit(2);
            };
            let archive = OpakArchive::open_mmap(Path::new(&args[2])).unwrap_or_else(|e| {
                eprintln!("{e}");
                process::exit(1);
            });
            let rec = archive.lookup(query).unwrap_or_else(|| {
                eprintln!("Record '{query}' not found in {}", args[2]);
                process::exit(1);
            });
            println!("{}", serde_json::to_string_pretty(rec).unwrap());
        }
        "import-moveset" => {
            let manifest_path = &args[2];
            let manifest_raw = fs::read_to_string(manifest_path).unwrap_or_else(|e| {
                eprintln!("Failed reading moveset manifest '{manifest_path}': {e}");
                process::exit(1);
            });
            let manifest: MovesetManifest = serde_yaml::from_str(&manifest_raw).unwrap_or_else(|e| {
                eprintln!("Failed parsing moveset manifest '{manifest_path}': {e}");
                process::exit(1);
            });

            let sky_bytes = fs::read(&manifest.skeleton_hkx).unwrap_or_else(|e| {
                eprintln!("Failed reading skeleton_hkx '{}': {e}", manifest.skeleton_hkx);
                process::exit(1);
            });
            let sky_skel = HkxSkeleton::from_hkx_bytes(&sky_bytes).unwrap_or_else(|e| {
                eprintln!("Failed parsing skeleton_hkx '{}': {e}", manifest.skeleton_hkx);
                process::exit(1);
            });
            let oasis_raw = fs::read_to_string(&manifest.oasis_skeleton).unwrap_or_else(|e| {
                eprintln!("Failed reading oasis_skeleton '{}': {e}", manifest.oasis_skeleton);
                process::exit(1);
            });
            let oasis_def: SkeletonDef = serde_yaml::from_str(&oasis_raw).unwrap_or_else(|e| {
                eprintln!("Failed parsing oasis_skeleton '{}': {e}", manifest.oasis_skeleton);
                process::exit(1);
            });
            let oasis_skel = CompiledSkeleton::from_def(&oasis_def).unwrap_or_else(|e| {
                eprintln!("Failed compiling oasis_skeleton '{}': {e}", manifest.oasis_skeleton);
                process::exit(1);
            });

            let out_dir = Path::new(&manifest.out_dir);
            fs::create_dir_all(out_dir).unwrap_or_else(|e| {
                eprintln!("Failed creating out_dir '{}': {e}", manifest.out_dir);
                process::exit(1);
            });

            let mut expected_files = BTreeSet::new();
            for entry in &manifest.clips {
                let root_dir = manifest.roots.get(&entry.src_root).unwrap_or_else(|| {
                    eprintln!(
                        "Clip '{}' references unknown src_root '{}' (path '{}')",
                        entry.id, entry.src_root, entry.path
                    );
                    process::exit(1);
                });
                let input_path = Path::new(root_dir).join(&entry.path);
                if !input_path.is_file() {
                    eprintln!(
                        "Clip '{}' source file missing: {}",
                        entry.id,
                        input_path.display()
                    );
                    process::exit(1);
                }
                let anim_bytes = fs::read(&input_path).unwrap_or_else(|e| {
                    eprintln!(
                        "Clip '{}' failed reading '{}': {e}",
                        entry.id,
                        input_path.display()
                    );
                    process::exit(1);
                });
                let anim = HkxAnimation::from_hkx_bytes(&anim_bytes).unwrap_or_else(|e| {
                    eprintln!(
                        "Clip '{}' failed parsing '{}': {e}",
                        entry.id,
                        input_path.display()
                    );
                    process::exit(1);
                });
                let mut clip = retarget_hkx_to_oasis(
                    &sky_skel,
                    &anim,
                    &oasis_skel,
                    &entry.id,
                    entry.looping,
                    true,
                )
                .unwrap_or_else(|e| {
                    eprintln!(
                        "Clip '{}' failed retargeting '{}': {e}",
                        entry.id,
                        input_path.display()
                    );
                    process::exit(1);
                });
                apply_clip_style(&mut clip, entry.style);

                let filename = format!("{}.anim.glb", entry.id);
                let out_path = out_dir.join(&filename);
                let glb = clip.to_glb_bytes(&oasis_skel);
                fs::write(&out_path, &glb).unwrap_or_else(|e| {
                    eprintln!(
                        "Clip '{}' failed writing '{}': {e}",
                        entry.id,
                        out_path.display()
                    );
                    process::exit(1);
                });
                expected_files.insert(filename);
                println!(
                    "{{\"ok\":true,\"id\":\"{}\",\"style\":\"{:?}\",\"duration_s\":{:.4},\"frames\":{},\"bytes\":{}}}",
                    entry.id,
                    entry.style,
                    clip.duration_s,
                    anim.num_frames,
                    glb.len()
                );
            }

            let mut removed = 0usize;
            if let Ok(read_dir) = fs::read_dir(out_dir) {
                for item in read_dir.flatten() {
                    let path = item.path();
                    if let Some(name) = path.file_name().and_then(|n| n.to_str()) {
                        if name.ends_with(".anim.glb") && !expected_files.contains(name) {
                            fs::remove_file(&path).unwrap_or_else(|e| {
                                eprintln!("Failed removing stale clip '{}': {e}", path.display());
                                process::exit(1);
                            });
                            removed += 1;
                        }
                    }
                }
            }
            println!(
                "{{\"ok\":true,\"imported\":{},\"pruned_stale\":{removed}}}",
                manifest.clips.len()
            );
        }
        other => {
            eprintln!("Unknown subcommand '{other}'");
            process::exit(2);
        }
    }
}
