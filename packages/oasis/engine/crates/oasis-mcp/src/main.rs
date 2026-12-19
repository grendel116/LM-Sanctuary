use forge_pack::{
    build_opak, compile_plugins, export_schema_json, init_plugin, revert_form_yaml,
    save_form_yaml, update_cell_ref_yaml,
};
use oasis_core::glb_mesh::inspect_glb_summary;
use oasis_core::opak::OpakArchive;
use oasis_core::records::{PluginKind, RecordType};
use oasis_sim::run_headless_sim;
use serde_json::{json, Value};
use std::env;
use std::io::{self, BufRead, Write};
use std::path::Path;
use std::process;

fn tools_schema() -> Value {
    json!([
        {
            "name": "validate_records",
            "description": "Validate Oasis YAML plugins, load order, FormIDs, and material bounds.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "loadorder_path": { "type": "string" }
                },
                "required": ["loadorder_path"]
            }
        },
        {
            "name": "pack_plugins",
            "description": "Compile Oasis YAML plugins into a deterministic .opak binary archive.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "loadorder_path": { "type": "string" },
                    "output_opak": { "type": "string" }
                },
                "required": ["loadorder_path", "output_opak"]
            }
        },
        {
            "name": "inspect_form",
            "description": "Inspect a compiled record by FormID hex or EditorID including override provenance.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "opak_path": { "type": "string" },
                    "form_or_editor_id": { "type": "string" }
                },
                "required": ["opak_path", "form_or_editor_id"]
            }
        },
        {
            "name": "run_headless_sim",
            "description": "Run deterministic 60Hz headless simulation in a cell and return conservation audit + telemetry.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "opak_path": { "type": "string" },
                    "cell_id": { "type": "string" },
                    "ticks": { "type": "integer" },
                    "seed": { "type": "integer" }
                },
                "required": ["opak_path", "cell_id", "ticks"]
            }
        },
        {
            "name": "list_vfs_assets",
            "description": "List resolved virtual assets and override provenance in a compiled .opak archive.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "opak_path": { "type": "string" }
                },
                "required": ["opak_path"]
            }
        },
        {
            "name": "export_schema",
            "description": "Export machine-readable Oasis schema (RecordTypes, AuthoringRecord, PluginManifest, LoadOrder, SaveDelta, Rhai host API, error codes).",
            "inputSchema": { "type": "object", "properties": {} }
        },
        {
            "name": "init_plugin",
            "description": "Scaffold a new Oasis plugin directory (plugin.yaml + standard VFS dirs) and optionally register it in loadorder.yaml.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "plugin_dir": { "type": "string" },
                    "id": { "type": "string" },
                    "kind": { "type": "string", "enum": ["plugin", "master"] },
                    "masters": { "type": "array", "items": { "type": "string" } },
                    "author": { "type": "string" },
                    "description": { "type": "string" },
                    "loadorder_path": { "type": "string" },
                    "allow_base_edit": { "type": "boolean" }
                },
                "required": ["plugin_dir", "id"]
            }
        },
        {
            "name": "save_form",
            "description": "Create or override a YAML Form record inside a writable plugin directory.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "plugin_dir": { "type": "string" },
                    "record_type": { "type": "string" },
                    "editor_id": { "type": "string" },
                    "data": { "type": "object" },
                    "create": { "type": "boolean" },
                    "local_id": { "type": "integer" },
                    "disabled": { "type": "boolean" },
                    "allow_base_edit": { "type": "boolean" }
                },
                "required": ["plugin_dir", "record_type", "editor_id", "data"]
            }
        },
        {
            "name": "revert_form",
            "description": "Remove an override or record YAML file matching editor_id from a writable plugin directory.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "plugin_dir": { "type": "string" },
                    "editor_id": { "type": "string" },
                    "allow_base_edit": { "type": "boolean" }
                },
                "required": ["plugin_dir", "editor_id"]
            }
        },
        {
            "name": "update_cell_ref",
            "description": "Create or update a PlacedRef entry in a Cell record YAML inside a writable plugin directory.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "plugin_dir": { "type": "string" },
                    "cell_id": { "type": "string" },
                    "ref_id": { "type": "string" },
                    "base": { "type": "string" },
                    "position": { "type": "array", "items": { "type": "number" } },
                    "rotation_deg": { "type": "array", "items": { "type": "number" } },
                    "scale": { "type": "number" },
                    "disabled": { "type": "boolean" },
                    "allow_base_edit": { "type": "boolean" }
                },
                "required": ["plugin_dir", "cell_id", "ref_id"]
            }
        },
        {
            "name": "inspect_glb",
            "description": "Inspect a .glb asset file and return mesh/node/triangle counts and bounds.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "glb_path": { "type": "string" }
                },
                "required": ["glb_path"]
            }
        },
        {
            "name": "render_inspection",
            "description": "Render multi-view headless inspection PNGs for an Oasis Form or .glb asset via oasis.cli render-inspection.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "form": { "type": "string" },
                    "glb": { "type": "string" },
                    "views": { "type": "array", "items": { "type": "string" } },
                    "pose": { "type": "string" },
                    "out_dir": { "type": "string" }
                }
            }
        }
    ])
}

fn opt_vec3(v: Option<&Value>) -> Result<Option<[f32; 3]>, String> {
    let Some(val) = v else { return Ok(None) };
    if val.is_null() {
        return Ok(None);
    }
    let arr = val.as_array().ok_or("Expected [x, y, z] array")?;
    if arr.len() < 3 {
        return Err("Expected 3-element [x, y, z] array".to_string());
    }
    Ok(Some([
        arr[0].as_f64().ok_or("Invalid vec3[0]")? as f32,
        arr[1].as_f64().ok_or("Invalid vec3[1]")? as f32,
        arr[2].as_f64().ok_or("Invalid vec3[2]")? as f32,
    ]))
}

fn dispatch_tool(name: &str, args: &Value) -> Result<Value, String> {
    match name {
        "validate_records" => {
            let p = args["loadorder_path"]
                .as_str()
                .ok_or("Missing 'loadorder_path'")?;
            let (report, _) = compile_plugins(Path::new(p));
            serde_json::to_value(report).map_err(|e| e.to_string())
        }
        "pack_plugins" => {
            let lo = args["loadorder_path"]
                .as_str()
                .ok_or("Missing 'loadorder_path'")?;
            let out = args["output_opak"]
                .as_str()
                .ok_or("Missing 'output_opak'")?;
            let report = build_opak(Path::new(lo), Path::new(out));
            serde_json::to_value(report).map_err(|e| e.to_string())
        }
        "inspect_form" => {
            let opak = args["opak_path"].as_str().ok_or("Missing 'opak_path'")?;
            let q = args["form_or_editor_id"]
                .as_str()
                .ok_or("Missing 'form_or_editor_id'")?;
            let archive = OpakArchive::open_mmap(Path::new(opak))?;
            let rec = archive
                .lookup(q)
                .ok_or_else(|| format!("Record '{q}' not found"))?;
            serde_json::to_value(rec).map_err(|e| e.to_string())
        }
        "run_headless_sim" => {
            let opak = args["opak_path"].as_str().ok_or("Missing 'opak_path'")?;
            let cell = args["cell_id"].as_str().ok_or("Missing 'cell_id'")?;
            let ticks = args["ticks"].as_u64().ok_or("Missing 'ticks'")?;
            let seed = args["seed"].as_u64().unwrap_or(42);
            let report = run_headless_sim(Path::new(opak), cell, ticks, seed)?;
            serde_json::to_value(report).map_err(|e| e.to_string())
        }
        "list_vfs_assets" => {
            let opak = args["opak_path"].as_str().ok_or("Missing 'opak_path'")?;
            let archive = OpakArchive::open_mmap(Path::new(opak))?;
            serde_json::to_value(&archive.payload.vfs_assets).map_err(|e| e.to_string())
        }
        "export_schema" => Ok(export_schema_json()),
        "init_plugin" => {
            let plugin_dir = args["plugin_dir"].as_str().ok_or("Missing 'plugin_dir'")?;
            let id = args["id"].as_str().ok_or("Missing 'id'")?;
            let kind = match args.get("kind").and_then(|v| v.as_str()) {
                Some("master") => PluginKind::Master,
                _ => PluginKind::Plugin,
            };
            let masters: Vec<String> = args
                .get("masters")
                .and_then(|v| v.as_array())
                .map(|arr| {
                    arr.iter()
                        .filter_map(|v| v.as_str().map(|s| s.to_string()))
                        .collect()
                })
                .unwrap_or_else(|| {
                    if matches!(kind, PluginKind::Plugin) {
                        vec!["core".to_string()]
                    } else {
                        Vec::new()
                    }
                });
            let author = args.get("author").and_then(|v| v.as_str());
            let desc = args.get("description").and_then(|v| v.as_str());
            let lo = args.get("loadorder_path").and_then(|v| v.as_str()).map(Path::new);
            let allow_base = args
                .get("allow_base_edit")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            init_plugin(Path::new(plugin_dir), id, kind, &masters, author, desc, lo, allow_base)
        }
        "save_form" => {
            let plugin_dir = args["plugin_dir"].as_str().ok_or("Missing 'plugin_dir'")?;
            let rt_str = args["record_type"].as_str().ok_or("Missing 'record_type'")?;
            let record_type: RecordType = serde_json::from_value(json!(rt_str))
                .map_err(|_| format!("Invalid record_type '{rt_str}'"))?;
            let editor_id = args["editor_id"].as_str().ok_or("Missing 'editor_id'")?;
            let data = args.get("data").cloned().ok_or("Missing 'data'")?;
            let create = args.get("create").and_then(|v| v.as_bool()).unwrap_or(false);
            let local_id = args.get("local_id").and_then(|v| v.as_u64()).map(|n| n as u32);
            let disabled = args.get("disabled").and_then(|v| v.as_bool());
            let allow_base = args
                .get("allow_base_edit")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            save_form_yaml(
                Path::new(plugin_dir),
                record_type,
                editor_id,
                data,
                create,
                local_id,
                disabled,
                allow_base,
            )
        }
        "revert_form" => {
            let plugin_dir = args["plugin_dir"].as_str().ok_or("Missing 'plugin_dir'")?;
            let editor_id = args["editor_id"].as_str().ok_or("Missing 'editor_id'")?;
            let allow_base = args
                .get("allow_base_edit")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            revert_form_yaml(Path::new(plugin_dir), editor_id, allow_base)
        }
        "update_cell_ref" => {
            let plugin_dir = args["plugin_dir"].as_str().ok_or("Missing 'plugin_dir'")?;
            let cell_id = args["cell_id"].as_str().ok_or("Missing 'cell_id'")?;
            let ref_id = args["ref_id"].as_str().ok_or("Missing 'ref_id'")?;
            let base = args.get("base").and_then(|v| v.as_str());
            let position = opt_vec3(args.get("position"))?;
            let rotation_deg = opt_vec3(args.get("rotation_deg"))?;
            let scale = args.get("scale").and_then(|v| v.as_f64()).map(|f| f as f32);
            let disabled = args.get("disabled").and_then(|v| v.as_bool());
            let allow_base = args
                .get("allow_base_edit")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            update_cell_ref_yaml(
                Path::new(plugin_dir),
                cell_id,
                ref_id,
                base,
                position,
                rotation_deg,
                scale,
                disabled,
                allow_base,
            )
        }
        "inspect_glb" => {
            let glb_path = args["glb_path"].as_str().ok_or("Missing 'glb_path'")?;
            let bytes = std::fs::read(glb_path)
                .map_err(|e| format!("Failed reading '{glb_path}': {e}"))?;
            let summary = inspect_glb_summary(&bytes, glb_path)?;
            serde_json::to_value(&summary).map_err(|e| e.to_string())
        }
        "render_inspection" => {
            let form = args.get("form").and_then(|v| v.as_str()).filter(|s| !s.is_empty());
            let glb = args.get("glb").and_then(|v| v.as_str()).filter(|s| !s.is_empty());
            if form.is_none() && glb.is_none() {
                return Err("render_inspection requires 'form' or 'glb'".to_string());
            }
            let cwd = env::current_dir().map_err(|e| format!("cwd error: {e}"))?;
            let repo_root = cwd
                .ancestors()
                .find(|d| d.join("packages/oasis/cli.py").is_file())
                .unwrap_or(cwd.as_path())
                .to_path_buf();
            let py_bin = if repo_root.join(".venv/bin/python").is_file() {
                repo_root.join(".venv/bin/python")
            } else if repo_root.join(".venv/Scripts/python.exe").is_file() {
                repo_root.join(".venv/Scripts/python.exe")
            } else {
                Path::new(".venv/bin/python").to_path_buf()
            };
            let mut cmd = process::Command::new(&py_bin);
            cmd.current_dir(&repo_root)
                .env("PYTHONPATH", "packages")
                .args(["-m", "oasis.cli", "render-inspection"]);
            if let Some(f) = form {
                cmd.args(["--form", f]);
            }
            if let Some(g) = glb {
                cmd.args(["--glb", g]);
            }
            if let Some(views) = args.get("views").and_then(|v| v.as_array()) {
                let items: Vec<&str> = views.iter().filter_map(|v| v.as_str()).collect();
                if !items.is_empty() {
                    cmd.args(["--views", &items.join(",")]);
                }
            }
            if let Some(pose) = args.get("pose").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
                cmd.args(["--pose", pose]);
            }
            if let Some(out_dir) = args.get("out_dir").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
                cmd.args(["--out-dir", out_dir]);
            }
            let out = cmd
                .output()
                .map_err(|e| format!("Failed invoking {}: {e}", py_bin.display()))?;
            let stdout = String::from_utf8_lossy(&out.stdout);
            let stderr = String::from_utf8_lossy(&out.stderr);
            if !out.status.success() {
                let detail = if stderr.trim().is_empty() {
                    stdout.trim()
                } else {
                    stderr.trim()
                };
                return Err(format!("render-inspection exited {}: {detail}", out.status));
            }
            let trimmed = stdout.trim();
            serde_json::from_str::<Value>(trimmed)
                .or_else(|_| {
                    trimmed
                        .lines()
                        .rev()
                        .find(|l| l.trim_start().starts_with('{'))
                        .ok_or_else(|| "No JSON object in render-inspection output".to_string())
                        .and_then(|l| serde_json::from_str::<Value>(l).map_err(|e| e.to_string()))
                })
                .map_err(|e| format!("Failed parsing render-inspection JSON: {e}; raw: {trimmed}"))
        }
        other => Err(format!("Unknown MCP tool '{other}'")),
    }
}

fn run_stdio_server() {
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut out = stdout.lock();

    for line_res in stdin.lock().lines() {
        let Ok(line) = line_res else { break };
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }

        let req: Value = match serde_json::from_str(trimmed) {
            Ok(v) => v,
            Err(e) => {
                let err_resp = json!({
                    "jsonrpc": "2.0",
                    "id": null,
                    "error": { "code": -32700, "message": format!("Parse error: {e}") }
                });
                let _ = writeln!(out, "{err_resp}");
                let _ = out.flush();
                continue;
            }
        };

        let id = req.get("id").cloned();
        let method = req.get("method").and_then(|m| m.as_str()).unwrap_or("");
        let params = req.get("params").cloned().unwrap_or_else(|| json!({}));

        if id.is_none() || method == "notifications/initialized" {
            continue;
        }

        let result_or_err = match method {
            "initialize" => Ok(json!({
                "protocolVersion": "2024-11-05",
                "capabilities": { "tools": {} },
                "serverInfo": { "name": "oasis-mcp", "version": "0.1.0" }
            })),
            "ping" => Ok(json!({})),
            "tools/list" => Ok(json!({ "tools": tools_schema() })),
            "tools/call" => {
                let tool_name = params["name"].as_str().unwrap_or("");
                let tool_args = params.get("arguments").cloned().unwrap_or_else(|| json!({}));
                match dispatch_tool(tool_name, &tool_args) {
                    Ok(val) => Ok(json!({
                        "content": [{ "type": "text", "text": serde_json::to_string_pretty(&val).unwrap() }],
                        "isError": false
                    })),
                    Err(msg) => Ok(json!({
                        "content": [{ "type": "text", "text": msg }],
                        "isError": true
                    })),
                }
            }
            other => Err((-32601, format!("Method not found: {other}"))),
        };

        let resp = match result_or_err {
            Ok(result) => json!({ "jsonrpc": "2.0", "id": id, "result": result }),
            Err((code, message)) => {
                json!({ "jsonrpc": "2.0", "id": id, "error": { "code": code, "message": message } })
            }
        };

        let _ = writeln!(out, "{resp}");
        let _ = out.flush();
    }
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.get(1).map(|s| s.as_str()) == Some("call") {
        let Some(tool_name) = args.get(2) else {
            eprintln!("Usage: oasis-mcp call <tool_name> <json_args>");
            process::exit(2);
        };
        let raw_args = args.get(3).map(|s| s.as_str()).unwrap_or("{}");
        let parsed_args: Value = serde_json::from_str(raw_args).unwrap_or_else(|e| {
            eprintln!("Invalid JSON args: {e}");
            process::exit(2);
        });
        match dispatch_tool(tool_name, &parsed_args) {
            Ok(val) => println!("{}", serde_json::to_string_pretty(&val).unwrap()),
            Err(e) => {
                eprintln!("{e}");
                process::exit(1);
            }
        }
        return;
    }

    run_stdio_server();
}
