use forge_pack::{build_opak, compile_plugins, init_audio_assets};
use oasis_core::mesh_gen::ensure_core_and_sanctuary_assets;
use oasis_core::opak::OpakArchive;
use std::env;
use std::path::Path;
use std::process;

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 3 {
        eprintln!(
            "Usage:\n  forge-pack validate <loadorder.yaml> [--json]\n  forge-pack build <loadorder.yaml> --out <world.opak> [--json]\n  forge-pack inspect <world.opak> <form_or_editor_id> [--json]\n  forge-pack init-assets <plugins_dir>"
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
        other => {
            eprintln!("Unknown subcommand '{other}'");
            process::exit(2);
        }
    }
}
