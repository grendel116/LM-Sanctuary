use oasis_core::opak::OpakArchive;
use oasis_sim::{run_headless_sim, ActorIntent, SimWorld};
use serde::Deserialize;
use std::env;
use std::path::{Path, PathBuf};
use std::process;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;
use tiny_http::{Header, Method, Response, Server, StatusCode};

#[derive(Deserialize)]
struct StepReq {
    ticks: Option<u64>,
}

#[derive(Deserialize)]
struct ModeReq {
    playing: bool,
}

#[derive(Deserialize)]
struct IntentReq {
    actor_id: String,
    #[serde(flatten)]
    intent: ActorIntent,
}

#[derive(Deserialize)]
struct SaveSlotReq {
    slot: Option<String>,
}

#[derive(Deserialize)]
struct TransitionCellReq {
    cell_id: String,
    spawn_pos: Option<[f32; 3]>,
    yaw_deg: Option<f32>,
}

fn json_response(status: u16, body: String) -> Response<std::io::Cursor<Vec<u8>>> {
    let header = Header::from_bytes("Content-Type", "application/json").unwrap();
    Response::from_string(body)
        .with_status_code(StatusCode(status))
        .with_header(header)
}

fn serve_daemon(opak_path: PathBuf, cell_id: String, state_dir: PathBuf, port: u16) {
    let archive = OpakArchive::open_mmap(&opak_path).unwrap_or_else(|e| {
        eprintln!("{e}");
        process::exit(1);
    });
    let initial = SimWorld::from_archive(&archive, &cell_id, 42).unwrap_or_else(|e| {
        eprintln!("{e}");
        process::exit(1);
    });

    let shared = Arc::new(Mutex::new(initial));
    let ticker_world = Arc::clone(&shared);
    thread::spawn(move || loop {
        thread::sleep(Duration::from_millis(16));
        if let Ok(mut w) = ticker_world.lock() {
            if w.playing {
                w.step_one_tick();
            }
        }
    });

    let addr = format!("127.0.0.1:{port}");
    let server = Server::http(&addr).unwrap_or_else(|e| {
        eprintln!("Failed to bind {addr}: {e}");
        process::exit(1);
    });
    eprintln!("[oasis-sim] Serving cell '{cell_id}' at http://{addr}");

    for mut req in server.incoming_requests() {
        let url = req.url().to_string();
        let path_only = url.split('?').next().unwrap_or(&url);
        let method = req.method().clone();

        let mut body_str = String::new();
        if matches!(method, Method::Post) {
            let _ = req.as_reader().read_to_string(&mut body_str);
        }

        let resp = match (method, path_only) {
            (Method::Get, "/health") => {
                let w = shared.lock().unwrap();
                json_response(
                    200,
                    serde_json::json!({
                        "ok": true,
                        "tick": w.tick,
                        "playing": w.playing,
                        "cell_id": w.cell.cell_editor_id,
                    })
                    .to_string(),
                )
            }
            (Method::Get, "/world/snapshot") => {
                let w = shared.lock().unwrap();
                json_response(200, serde_json::to_string(&w.snapshot()).unwrap())
            }
            (Method::Get, "/plugins") => {
                let w = shared.lock().unwrap();
                json_response(
                    200,
                    serde_json::json!({
                        "plugins": w.plugins,
                        "records": w.record_summaries,
                    })
                    .to_string(),
                )
            }
            (Method::Get, "/actor/perceive") => {
                let actor_id = url
                    .split('?')
                    .nth(1)
                    .and_then(|q| {
                        q.split('&')
                            .find_map(|kv| kv.strip_prefix("actor="))
                    })
                    .unwrap_or("sebile_01");
                let w = shared.lock().unwrap();
                match w.perceive(actor_id) {
                    Ok(p) => json_response(200, serde_json::to_string(&p).unwrap()),
                    Err(e) => json_response(404, serde_json::json!({ "error": e }).to_string()),
                }
            }
            (Method::Post, "/sim/step") => {
                let ticks = serde_json::from_str::<StepReq>(&body_str)
                    .ok()
                    .and_then(|r| r.ticks)
                    .unwrap_or(1)
                    .min(10000);
                let mut w = shared.lock().unwrap();
                w.step_ticks(ticks);
                json_response(200, serde_json::to_string(&w.snapshot()).unwrap())
            }
            (Method::Post, "/sim/mode") => {
                match serde_json::from_str::<ModeReq>(&body_str) {
                    Ok(req_mode) => {
                        let mut w = shared.lock().unwrap();
                        w.playing = req_mode.playing;
                        json_response(200, serde_json::json!({ "playing": w.playing, "tick": w.tick }).to_string())
                    }
                    Err(e) => json_response(400, serde_json::json!({ "error": e.to_string() }).to_string()),
                }
            }
            (Method::Post, "/sim/reset") => {
                match OpakArchive::open_mmap(&opak_path)
                    .and_then(|arch| SimWorld::from_archive(&arch, &cell_id, 42))
                {
                    Ok(fresh) => {
                        let snap = fresh.snapshot();
                        let mut w = shared.lock().unwrap();
                        *w = fresh;
                        json_response(200, serde_json::to_string(&snap).unwrap())
                    }
                    Err(e) => json_response(500, serde_json::json!({ "error": e }).to_string()),
                }
            }
            (Method::Post, "/sim/save") => {
                let slot = serde_json::from_str::<SaveSlotReq>(&body_str)
                    .ok()
                    .and_then(|r| r.slot)
                    .unwrap_or_else(|| "quicksave".to_string());
                let safe_slot: String = slot
                    .chars()
                    .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
                    .collect();
                let save_path = state_dir.join("saves").join(format!(
                    "{}.osav",
                    if safe_slot.is_empty() { "quicksave" } else { &safe_slot }
                ));
                let w = shared.lock().unwrap();
                let delta = w.capture_save_delta();
                match delta.save_to_path(&save_path) {
                    Ok(()) => json_response(
                        200,
                        serde_json::json!({ "ok": true, "path": save_path.display().to_string(), "tick": delta.tick, "cell_id": delta.cell_id }).to_string(),
                    ),
                    Err(e) => json_response(500, serde_json::json!({ "error": e }).to_string()),
                }
            }
            (Method::Post, "/sim/load") => {
                let slot = serde_json::from_str::<SaveSlotReq>(&body_str)
                    .ok()
                    .and_then(|r| r.slot)
                    .unwrap_or_else(|| "quicksave".to_string());
                let safe_slot: String = slot
                    .chars()
                    .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
                    .collect();
                let save_path = state_dir.join("saves").join(format!(
                    "{}.osav",
                    if safe_slot.is_empty() { "quicksave" } else { &safe_slot }
                ));
                match oasis_core::save::SaveDelta::load_from_path(&save_path) {
                    Ok(delta) => {
                        let mut w = shared.lock().unwrap();
                        let res = if w.cell.cell_editor_id != delta.cell_id {
                            OpakArchive::open_mmap(&opak_path).and_then(|arch| {
                                w.transition_to_cell(&arch, &delta.cell_id, None, None)?;
                                w.apply_save_delta(&delta)
                            })
                        } else {
                            w.apply_save_delta(&delta)
                        };
                        match res {
                            Ok(()) => json_response(200, serde_json::to_string(&w.snapshot()).unwrap()),
                            Err(e) => json_response(500, serde_json::json!({ "error": e }).to_string()),
                        }
                    }
                    Err(e) => json_response(404, serde_json::json!({ "error": e }).to_string()),
                }
            }
            (Method::Post, "/sim/transition_cell") => {
                match serde_json::from_str::<TransitionCellReq>(&body_str) {
                    Ok(treq) => match OpakArchive::open_mmap(&opak_path) {
                        Ok(arch) => {
                            let mut w = shared.lock().unwrap();
                            match w.transition_to_cell(&arch, &treq.cell_id, treq.spawn_pos, treq.yaw_deg) {
                                Ok(()) => json_response(200, serde_json::to_string(&w.snapshot()).unwrap()),
                                Err(e) => json_response(400, serde_json::json!({ "error": e }).to_string()),
                            }
                        }
                        Err(e) => json_response(500, serde_json::json!({ "error": e }).to_string()),
                    },
                    Err(e) => json_response(400, serde_json::json!({ "error": e.to_string() }).to_string()),
                }
            }
            (Method::Post, "/actor/intent") => {
                match serde_json::from_str::<IntentReq>(&body_str) {
                    Ok(ireq) => {
                        let mut w = shared.lock().unwrap();
                        match w.apply_intent(&ireq.actor_id, ireq.intent) {
                            Ok(ent) => json_response(200, serde_json::to_string(&ent).unwrap()),
                            Err(e) => json_response(404, serde_json::json!({ "error": e }).to_string()),
                        }
                    }
                    Err(e) => json_response(400, serde_json::json!({ "error": e.to_string() }).to_string()),
                }
            }
            _ => json_response(404, serde_json::json!({ "error": "Not found" }).to_string()),
        };

        let _ = req.respond(resp);
    }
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
            "Usage:\n  oasis-sim run --opak <path> --cell <id> --ticks <N> [--seed <u64>] [--json]\n  oasis-sim serve --opak <path> --cell <id> --state-dir <dir> --port <u16>"
        );
        process::exit(2);
    }

    match args[1].as_str() {
        "run" => {
            let opak = flag_val(&args, "--opak").expect("--opak required");
            let cell = flag_val(&args, "--cell").expect("--cell required");
            let ticks: u64 = flag_val(&args, "--ticks")
                .and_then(|s| s.parse().ok())
                .unwrap_or(60);
            let seed: u64 = flag_val(&args, "--seed")
                .and_then(|s| s.parse().ok())
                .unwrap_or(42);
            let report = run_headless_sim(
                Path::new(&opak),
                &cell,
                ticks,
                seed,
            )
            .unwrap_or_else(|e| {
                eprintln!("{e}");
                process::exit(1);
            });
            println!("{}", serde_json::to_string_pretty(&report).unwrap());
        }
        "serve" => {
            let opak = PathBuf::from(flag_val(&args, "--opak").expect("--opak required"));
            let cell = flag_val(&args, "--cell").expect("--cell required");
            let state_dir = PathBuf::from(flag_val(&args, "--state-dir").unwrap_or_else(|| ".".to_string()));
            let port: u16 = flag_val(&args, "--port")
                .and_then(|s| s.parse().ok())
                .unwrap_or(5190);
            serve_daemon(opak, cell, state_dir, port);
        }
        other => {
            eprintln!("Unknown subcommand '{other}'");
            process::exit(2);
        }
    }
}
