use serde::Serialize;
use std::fs::{self, File};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use uuid::Uuid;

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct RuntimeConfig {
    api_base_url: String,
    api_token: String,
    media_token: String,
}

struct Engine {
    child: Child,
    workspace: PathBuf,
}

impl Drop for Engine {
    fn drop(&mut self) {
        // Only stop this launcher's child. Never signal an already reaped PID.
        if !matches!(self.child.try_wait(), Ok(None)) {
            return;
        }
        let marker = self.workspace.join(format!("stop-{}", self.child.id()));
        let _ = File::create(&marker);
        let deadline = Instant::now() + Duration::from_secs(35);
        while Instant::now() < deadline {
            if matches!(self.child.try_wait(), Ok(Some(_))) {
                let _ = fs::remove_file(marker);
                return;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            let _ = Command::new("taskkill")
                .args(["/PID", &self.child.id().to_string(), "/T", "/F"])
                .creation_flags(0x0800_0000)
                .status();
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
        let _ = fs::remove_file(marker);
    }
}

fn healthy(port: u16, startup_id: &str) -> std::io::Result<bool> {
    let addr: SocketAddr = ([127, 0, 0, 1], port).into();
    let timeout = Duration::from_millis(750);
    let mut stream = TcpStream::connect_timeout(&addr, timeout)?;
    stream.set_read_timeout(Some(timeout))?;
    stream.set_write_timeout(Some(timeout))?;
    write!(stream, "GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n")?;
    let mut response = String::new();
    stream.take(16384).read_to_string(&mut response)?;
    let Some((headers, body)) = response.split_once("\r\n\r\n") else {
        return Ok(false);
    };
    let json: serde_json::Value = serde_json::from_str(body).unwrap_or_default();
    Ok(headers.starts_with("HTTP/1.1 200 ")
        && json["success"] == true
        && json["data"]["status"] == "ok"
        && json["data"]["product"] == "TubeAiFolw"
        && json["data"]["startup_id"] == startup_id)
}

struct Paths {
    backend: PathBuf,
    python: PathBuf,
    data: Option<PathBuf>,
}

impl Paths {
    fn resolve(app: &AppHandle) -> Result<Self, String> {
        if cfg!(debug_assertions) {
            let backend = std::env::var_os("TUBE_BACKEND_DIR")
                .map(PathBuf::from)
                .unwrap_or_else(|| PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../backend"));
            let python = std::env::var_os("TUBE_PYTHON").map(PathBuf::from).unwrap_or_else(|| {
                backend.join(if cfg!(windows) { ".venv/Scripts/python.exe" } else { ".venv-mac/bin/python" })
            });
            Ok(Self { backend, python, data: None })
        } else {
            let root = app.path().resource_dir().map_err(|e| e.to_string())?.join("engine");
            let data = app.path().app_local_data_dir().map_err(|e| e.to_string())?;
            Ok(Self {
                backend: root.join("backend"),
                python: root.join(if cfg!(windows) { "python/python.exe" } else { "python/bin/python3.12" }),
                data: Some(data),
            })
        }
    }
}

fn launch(paths: &Paths) -> Result<(Engine, RuntimeConfig), String> {
    let workspace = paths.data.as_ref().unwrap_or(&paths.backend).join("workspace");
    let logs = workspace.join("logs");
    fs::create_dir_all(&logs).map_err(|e| format!("无法创建日志目录 {e}"))?;
    let log_path = logs.join("desktop-startup.log");
    let log = File::create(&log_path).map_err(|e| e.to_string())?;
    let port = TcpListener::bind("127.0.0.1:0")
        .and_then(|listener| listener.local_addr())
        .map_err(|e| format!("无法分配本地端口 {e}"))?.port();
    let startup_id = Uuid::new_v4().to_string();
    let config = RuntimeConfig {
        api_base_url: format!("http://127.0.0.1:{port}/api"),
        api_token: Uuid::new_v4().to_string(),
        media_token: Uuid::new_v4().to_string(),
    };
    let mut cmd = Command::new(&paths.python);
    cmd.args(["-EsBu", "-X", "utf8", "-m", "app.run"])
        .current_dir(&paths.backend)
        .env("APP_PORT_OVERRIDE", port.to_string())
        .env("TUBE_STARTUP_ID", &startup_id)
        .env("TUBE_API_TOKEN", &config.api_token)
        .env("TUBE_MEDIA_TOKEN", &config.media_token)
        .stdin(Stdio::null())
        .stdout(log.try_clone().map_err(|e| e.to_string())?)
        .stderr(log);
    if let Some(root) = &paths.data {
        cmd.env("TUBE_DATA_ROOT", root);
    } else {
        cmd.env_remove("TUBE_DATA_ROOT");
    }
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000);
    }
    let child = cmd.spawn().map_err(|e| format!("无法启动 {}\n{e}", paths.python.display()))?;
    let mut engine = Engine { child, workspace };
    let deadline = Instant::now() + Duration::from_secs(90);
    while Instant::now() < deadline {
        if let Some(status) = engine.child.try_wait().map_err(|e| e.to_string())? {
            return Err(format!("引擎已退出 ({status})，请检查是否已启动其他实例。\n{}", log_path.display()));
        }
        if healthy(port, &startup_id).unwrap_or(false) {
            return Ok((engine, config));
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    Err(format!("等待引擎就绪超时。\n{}", log_path.display()))
}

type State = Mutex<Option<Engine>>;

fn open_main(app: &AppHandle) -> Result<(), String> {
    let (engine, config) = launch(&Paths::resolve(app)?)?;
    let json = serde_json::to_string(&config).map_err(|e| e.to_string())?;
    let origins = if cfg!(debug_assertions) {
        "['http://127.0.0.1:5173']"
    } else {
        "['tauri://localhost','http://tauri.localhost','https://tauri.localhost']"
    };
    let script = format!(
        "if ({origins}.includes(location.protocol+'//'+location.host)) window.__TUBE_RUNTIME__ = {json};"
    );
    let state = app.state::<State>();
    *state.lock().unwrap() = Some(engine);
    let result = WebviewWindowBuilder::new(app, "main", WebviewUrl::default())
        // Let the Vue upload controls receive HTML5 drop events in WebView2.
        .disable_drag_drop_handler()
        .title("TubeAiFolw")
        .inner_size(1360.0, 860.0)
        .min_inner_size(1024.0, 680.0)
        .center()
        .initialization_script(&script)
        .build();
    if let Err(err) = result {
        state.lock().unwrap().take();
        return Err(err.to_string());
    }
    Ok(())
}

pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(State::new(None))
        .setup(|app| {
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                while let Err(error) = open_main(&handle) {
                    let retry = handle.dialog().message(error)
                        .title("TubeAiFolw 启动失败")
                        .kind(MessageDialogKind::Error)
                        .buttons(MessageDialogButtons::OkCancelCustom("重试".into(), "退出".into()))
                        .blocking_show();
                    if !retry {
                        handle.exit(1);
                        break;
                    }
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error building TubeAiFolw desktop application");
    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            handle.state::<State>().lock().unwrap().take();
        }
    });
}
