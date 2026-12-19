use forge_pack::{build_opak, compile_plugins, export_schema_json, init_audio_assets, init_plugin};
use oasis_core::mesh_gen::ensure_core_and_sanctuary_assets;
use oasis_core::opak::OpakArchive;
use oasis_core::records::PluginKind;
use std::env;
use std::path::Path;
use std::process;

use oasis_core::skeleton::{AnimationClip, CompiledSkeleton, SkeletonDef};
use std::fs;

fn convert_plugins_to_glb(plugins_dir: &Path) -> Result<usize, String> {
    let core_dir = plugins_dir.join("core.oesm");
    let skel_yaml = core_dir.join("meshes/actors/humanoid/skeleton.yaml");
    let skel_glb = core_dir.join("meshes/actors/humanoid/skeleton.glb");
    let skel_def: SkeletonDef = if skel_yaml.is_file() {
        let raw = fs::read_to_string(&skel_yaml).map_err(|e| e.to_string())?;
        let def: SkeletonDef = serde_yaml::from_str(&raw).map_err(|e| e.to_string())?;
        fs::write(&skel_glb, def.to_glb_bytes()).map_err(|e| e.to_string())?;
        let _ = fs::remove_file(&skel_yaml);
        def
    } else {
        SkeletonDef::from_glb_bytes(&fs::read(&skel_glb).map_err(|e| e.to_string())?)?
    };
    let skel = CompiledSkeleton::from_def(&skel_def)?;
    let mut n = 0usize;
    for ent in fs::read_dir(plugins_dir).map_err(|e| e.to_string())? {
        let pdir = ent.map_err(|e| e.to_string())?.path();
        let rdir = pdir.join("records");
        if !rdir.is_dir() { continue; }
        let mut stack = vec![rdir];
        while let Some(d) = stack.pop() {
            for sub in fs::read_dir(&d).map_err(|e| e.to_string())? {
                let sp = sub.map_err(|e| e.to_string())?.path();
                if sp.is_dir() { stack.push(sp); continue; }
                if sp.extension().and_then(|e| e.to_str()) != Some("yaml") { continue; }
                let mut doc: serde_yaml::Value = serde_yaml::from_str(&fs::read_to_string(&sp).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
                let rt = doc.get("record_type").and_then(|v| v.as_str()).unwrap_or("").to_string();
                let mut ch = false;
                if let Some(data) = doc.get_mut("data").and_then(|v| v.as_mapping_mut()) {
                    if let Some(sv) = data.get_mut(serde_yaml::Value::String("skeleton_path".into())) {
                        if sv.as_str() == Some("meshes/actors/humanoid/skeleton.yaml") {
                            *sv = serde_yaml::Value::String("meshes/actors/humanoid/skeleton.glb".into());
                            ch = true;
                        }
                    }
                    if rt == "Animation" {
                        if let Some(tv) = data.remove(&serde_yaml::Value::String("tracks".into())) {
                            if let Some(tm) = tv.as_mapping() {
                                if !tm.is_empty() {
                                    let cn = data.get(serde_yaml::Value::String("clip_name".into())).and_then(|v| v.as_str()).unwrap_or("clip").to_string();
                                    let dur = data.get(serde_yaml::Value::String("duration_s".into())).and_then(|v| v.as_f64()).unwrap_or(0.6) as f32;
                                    let lp = data.get(serde_yaml::Value::String("looping".into())).and_then(|v| v.as_bool()).unwrap_or(false);
                                    let tracks = serde_yaml::from_value(serde_yaml::Value::Mapping(tm.clone())).map_err(|e| e.to_string())?;
                                    let clip = AnimationClip { schema_version: 1, name: cn.clone(), duration_s: dur, looping: lp, tracks };
                                    let rel = format!("animations/{cn}.glb");
                                    let og = pdir.join(&rel);
                                    if let Some(par) = og.parent() { fs::create_dir_all(par).map_err(|e| e.to_string())?; }
                                    fs::write(&og, clip.to_glb_bytes(&skel)).map_err(|e| e.to_string())?;
                                    data.insert(serde_yaml::Value::String("clip_path".into()), serde_yaml::Value::String(rel));
                                    n += 1;
                                    ch = true;
                                }
                            }
                        }
                    }
                }
                if ch { fs::write(&sp, serde_yaml::to_string(&doc).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?; }
            }
        }
    }
    Ok(n)
}

fn flag_val(args: &[String], flag: &str) -> Option<String> {
    args.iter()
        .position(|a| a == flag)
        .and_then(|i| args.get(i + 1))
        .cloned()
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        eprintln!(
            "Usage:\n  forge-pack schema [--json]\n  forge-pack init-plugin <plugin_dir> --id <id> [--kind plugin|master] [--masters core,...] [--author <name>] [--description <desc>] [--loadorder <loadorder.yaml>] [--allow-base-edit]\n  forge-pack validate <loadorder.yaml> [--json]\n  forge-pack build <loadorder.yaml> --out <world.opak> [--json]\n  forge-pack inspect <world.opak> <form_or_editor_id> [--json]\n  forge-pack init-assets <plugins_dir>"
        );
        process::exit(2);
    }

    let as_json = args.iter().any(|a| a == "--json");
    match args[1].as_str() {
        "schema" => {
            println!("{}", serde_json::to_string_pretty(&export_schema_json()).unwrap());
            return;
        }
        "init-plugin" => {
            let Some(plugin_dir) = args.get(2) else {
                eprintln!("Missing <plugin_dir>");
                process::exit(2);
            };
            let id = flag_val(&args, "--id").unwrap_or_else(|| {
                eprintln!("Missing --id <plugin_id>");
                process::exit(2);
            });
            let kind = match flag_val(&args, "--kind").as_deref() {
                Some("master") => PluginKind::Master,
                _ => PluginKind::Plugin,
            };
            let masters: Vec<String> = flag_val(&args, "--masters")
                .map(|m| {
                    m.split(',')
                        .map(|s| s.trim().to_string())
                        .filter(|s| !s.is_empty())
                        .collect()
                })
                .unwrap_or_else(|| {
                    if matches!(kind, PluginKind::Plugin) {
                        vec!["core".to_string()]
                    } else {
                        Vec::new()
                    }
                });
            let author = flag_val(&args, "--author");
            let desc = flag_val(&args, "--description");
            let lo = flag_val(&args, "--loadorder");
            let allow_base = args.iter().any(|a| a == "--allow-base-edit");
            let res = init_plugin(
                Path::new(plugin_dir),
                &id,
                kind,
                &masters,
                author.as_deref(),
                desc.as_deref(),
                lo.as_deref().map(Path::new),
                allow_base,
            )
            .unwrap_or_else(|e| {
                eprintln!("{e}");
                process::exit(1);
            });
            println!("{}", serde_json::to_string_pretty(&res).unwrap());
            return;
        }
        _ if args.len() < 3 => {
            eprintln!("Missing required path argument for '{}'", args[1]);
            process::exit(2);
        }
        "convert-glb" => {
            let count = convert_plugins_to_glb(Path::new(&args[2])).unwrap_or_else(|e| { eprintln!("{e}"); process::exit(1); });
            println!("{}", serde_json::json!({"ok": true, "converted_animations": count}));
        }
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
        other => {
            eprintln!("Unknown subcommand '{other}'");
            process::exit(2);
        }
    }
}
