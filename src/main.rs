// macro-pulse — a tiny local dashboard server.
//
// On start it reads config.toml (port + python path), refreshes
// data/macro_state.json by running `python fetch_macro.py`, then serves
// dashboard.html at `/`, the JSON at `/api/data` and a manual refresh at
// `/api/refresh`.

use std::fs;
use std::path::PathBuf;
use std::process::Command;
use std::sync::Arc;
use std::thread;

use serde::Deserialize;
use tiny_http::{Header, Request, Response, Server, StatusCode};

#[derive(Deserialize)]
struct Config {
    server: ServerConfig,
}

#[derive(Deserialize)]
struct ServerConfig {
    port: u16,
    python: String,
    script: String,
    data_file: String,
    dashboard: String,
}

struct Paths {
    python: String,
    script: String,
    data_file: String,
    dashboard: String,
}

fn run_fetch(paths: &Paths) -> bool {
    Command::new(&paths.python)
        .arg(&paths.script)
        .status()
        .map(|status| status.success())
        .unwrap_or(false)
}

fn content_type(value: &str) -> Header {
    Header::from_bytes(&b"Content-Type"[..], value.as_bytes())
        .expect("valid header")
}

fn respond(request: Request, status: u16, mime: &str, body: Vec<u8>) {
    let response = Response::from_data(body)
        .with_status_code(StatusCode(status))
        .with_header(content_type(mime));
    let _ = request.respond(response);
}

fn serve_file(request: Request, path: &str, mime: &str) {
    match fs::read(path) {
        Ok(bytes) => respond(request, 200, mime, bytes),
        Err(err) => {
            let body = format!("{path}: {err}\n");
            respond(request, 404, "text/plain; charset=utf-8", body.into_bytes());
        }
    }
}

fn handle(request: Request, paths: &Paths) {
    let url = request.url().to_string();
    let route = url.split('?').next().unwrap_or("");
    match route {
        "/" => serve_file(request, &paths.dashboard, "text/html; charset=utf-8"),
        "/api/data" => {
            serve_file(request, &paths.data_file, "application/json; charset=utf-8")
        }
        "/api/refresh" => {
            let ok = run_fetch(paths);
            let body = if ok {
                r#"{"status":"ok"}"#
            } else {
                r#"{"status":"error"}"#
            };
            respond(request, 200, "application/json; charset=utf-8", body.into());
        }
        _ => respond(
            request,
            404,
            "text/plain; charset=utf-8",
            b"not found\n".to_vec(),
        ),
    }
}

#[cfg(windows)]
fn open_browser(url: &str) {
    let _ = Command::new("cmd").args(["/C", "start", "", url]).spawn();
}

#[cfg(not(windows))]
fn open_browser(url: &str) {
    let _ = Command::new("xdg-open").arg(url).spawn();
}

fn main() {
    let config_text = fs::read_to_string("config.toml").expect("cannot read config.toml");
    let config: Config = toml::from_str(&config_text).expect("cannot parse config.toml");
    let srv = config.server;

    let python = std::env::var("MACRO_PULSE_PYTHON").unwrap_or(srv.python);
    let paths = Arc::new(Paths {
        python,
        script: srv.script,
        data_file: srv.data_file,
        dashboard: srv.dashboard,
    });

    println!("[macro-pulse] refreshing data ...");
    if !run_fetch(&paths) {
        if PathBuf::from(&paths.data_file).exists() {
            eprintln!("[warn] fetch failed; serving the previous {}", paths.data_file);
        } else {
            eprintln!("[error] fetch failed and {} is missing", paths.data_file);
            std::process::exit(1);
        }
    }

    let addr = format!("127.0.0.1:{}", srv.port);
    let url = format!("http://{addr}");
    let server = match Server::http(&addr) {
        Ok(server) => Arc::new(server),
        Err(err) => {
            eprintln!("[macro-pulse] cannot bind {addr} ({err})");
            eprintln!("[macro-pulse] an instance is probably already running - \
                       opening {url} in the browser");
            open_browser(&url);
            std::process::exit(0);
        }
    };
    println!("[macro-pulse] serving on {url}  (Ctrl+C to stop)");
    open_browser(&url);

    let mut workers = Vec::new();
    for _ in 0..4 {
        let server = Arc::clone(&server);
        let paths = Arc::clone(&paths);
        workers.push(thread::spawn(move || loop {
            match server.recv() {
                Ok(request) => handle(request, &paths),
                Err(_) => break,
            }
        }));
    }
    for worker in workers {
        let _ = worker.join();
    }
}
