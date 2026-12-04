use forge_pack::{build_opak, compile_plugins};
use oasis_core::opak::OpakArchive;
use oasis_core::pools::ResourcePools;
use oasis_sim::run_headless_sim;
use serde_json::{json, Value};
use std::env;
use std::fs;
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
                    "seed": { "type": "integer" },
                    "pools_out": { "type": "string" }
                },
                "required": ["opak_path", "cell_id", "ticks"]
            }
        },
        {
            "name": "audit_resource_pools",
            "description": "Audit exact-milligram ResourcePools state to verify delta_mass_mg == 0 across all buckets.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "pools_state_path": { "type": "string" }
                },
                "required": ["pools_state_path"]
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
        }
    ])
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
            let pools_out = args["pools_out"].as_str().map(Path::new);
            let report = run_headless_sim(Path::new(opak), cell, ticks, seed, pools_out)?;
            serde_json::to_value(report).map_err(|e| e.to_string())
        }
        "audit_resource_pools" => {
            let path = args["pools_state_path"]
                .as_str()
                .ok_or("Missing 'pools_state_path'")?;
            let raw = fs::read_to_string(path).map_err(|e| format!("Failed to read {path}: {e}"))?;
            let pools: ResourcePools =
                serde_json::from_str(&raw).map_err(|e| format!("Invalid pools state: {e}"))?;
            serde_json::to_value(pools.audit()).map_err(|e| e.to_string())
        }
        "list_vfs_assets" => {
            let opak = args["opak_path"].as_str().ok_or("Missing 'opak_path'")?;
            let archive = OpakArchive::open_mmap(Path::new(opak))?;
            serde_json::to_value(&archive.payload.vfs_assets).map_err(|e| e.to_string())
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
