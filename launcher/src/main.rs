use std::env;
use std::fs;
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

const RELEASE: &str =
    "https://github.com/LarpingAgent/OpenClashAI/releases/download/v1.0.0";
const PY_MARKER: &str = ".clashai-python-2f6836cb6132302a";
const LIBS_MARKER: &str = ".clashai-libs-57c7056d8fcb3026";

fn local_appdata() -> PathBuf {
    env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

fn payload_dir() -> PathBuf {
    local_appdata().join("OpenClashAI").join("payload")
}

fn clashai_root() -> PathBuf {
    local_appdata().join("Clash AI")
}

fn tar() -> &'static str {
    // bsdtar in System32 reads zip; a GNU tar earlier on PATH does not
    let sys = r"C:\Windows\System32\tar.exe";
    if Path::new(sys).is_file() {
        sys
    } else {
        "tar.exe"
    }
}

fn run_quiet(args: &[&str]) -> bool {
    Command::new(args[0])
        .args(&args[1..])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

fn download(url: &str, dest: &Path) -> bool {
    if let Some(parent) = dest.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let tmp = dest.with_extension("part");
    let mut ok = false;
    for curl in ["curl.exe", "curl"] {
        ok = Command::new(curl)
            .arg("--silent")
            .arg("--show-error")
            .arg("--fail")
            .arg("--location")
            .arg("--retry")
            .arg("3")
            .arg("-o")
            .arg(&tmp)
            .arg(url)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .map(|s| s.success())
            .unwrap_or(false);
        if ok {
            break;
        }
    }
    if ok {
        let _ = fs::rename(&tmp, dest);
    } else {
        let _ = fs::remove_file(&tmp);
    }
    ok && dest.is_file()
}

fn ensure_file(_cache_name: &str, asset: &str, dest: &Path) -> bool {
    if dest.is_file() {
        return true;
    }
    eprintln!("downloading {asset} ...");
    download(&format!("{RELEASE}/{asset}"), dest)
}

fn ensure_payload(payload: &Path) -> bool {
    // Clash AI.exe (patched window binary)
    if !ensure_file("", "Clash-AI.exe", &payload.join("Clash AI.exe")) {
        eprintln!("could not download Clash-AI.exe");
        return false;
    }
    // server bundle: fake_server.py + certs
    let bundle = payload.join("server-bundle.zip");
    let srv_dir = payload.join("server");
    if !(srv_dir.join("fake_server.py").is_file()
        && srv_dir.join("server-cert-new.pem").is_file()
        && srv_dir.join("server-key.pem").is_file()
        && srv_dir.join("release_key.pem").is_file())
    {
        if !download(&format!("{RELEASE}/server-bundle.zip"), &bundle) {
            eprintln!("could not download server-bundle.zip");
            return false;
        }
        let _ = fs::create_dir_all(&srv_dir);
        let srv_s = srv_dir.to_string_lossy().to_string();
        let bundle_s = bundle.to_string_lossy().to_string();
        if !run_quiet(&[tar(), "-xf", &bundle_s, "-C", &srv_s]) {
            eprintln!("could not unpack server-bundle.zip");
            return false;
        }
        let _ = fs::remove_file(&bundle);
    }
    srv_dir.join("fake_server.py").is_file()
}

fn ensure_runtime(root: &Path) -> bool {
    let rt = root.join("runtime");
    let py = rt.join("pythonw.exe");
    if py.is_file() && rt.join(PY_MARKER).is_file() && rt.join(LIBS_MARKER).is_file() {
        return true;
    }
    let cache = payload_dir().join("cache");
    let py_zip = cache.join("python-3.13-win.zip");
    let libs_zip = cache.join("libs-win.zip");
    if !ensure_file("", "python-3.13-win.zip", &py_zip)
        || !ensure_file("", "libs-win.zip", &libs_zip)
    {
        eprintln!("could not download runtime parts");
        return false;
    }
    let _ = fs::create_dir_all(rt.join("Lib").join("site-packages"));
    let rt_s = rt.to_string_lossy().to_string();
    let sp_s = rt.join("Lib").join("site-packages").to_string_lossy().to_string();
    let py_s = py_zip.to_string_lossy().to_string();
    let libs_s = libs_zip.to_string_lossy().to_string();
    if !run_quiet(&[tar(), "-xf", &py_s, "-C", &rt_s]) {
        eprintln!("failed to unpack python runtime");
        return false;
    }
    if !run_quiet(&[tar(), "-xf", &libs_s, "-C", &sp_s]) {
        eprintln!("failed to unpack python libraries");
        return false;
    }
    let _ = fs::write(rt.join(PY_MARKER), b"");
    let _ = fs::write(rt.join(LIBS_MARKER), b"");
    py.is_file()
}

fn ensure_local_model(root: &Path) -> bool {
    // the ~740 MB torch runtime + free model weights, shipped as a release asset
    let lm = root.join("local-model");
    let marker = lm.join("model").join("517176ed7949297c798b8bb8.bin");
    if marker.is_file() {
        return true;
    }
    let cache = payload_dir().join("cache");
    let zip = cache.join("local-model-win.zip");
    if !ensure_file("", "local-model-win.zip", &zip) {
        eprintln!("could not download local-model-win.zip");
        return false;
    }
    // zip entries are prefixed with "local-model/" — extract at the Clash AI root
    let root_s = root.to_string_lossy().to_string();
    let zip_s = zip.to_string_lossy().to_string();
    if !run_quiet(&[tar(), "-xf", &zip_s, "-C", &root_s]) {
        eprintln!("failed to unpack local-model-win.zip");
        return false;
    }
    marker.is_file()
}

fn port_open(port: u16) -> bool {
    TcpStream::connect(("127.0.0.1", port)).is_ok()
}

fn wait_port(port: u16, secs: u64) -> bool {
    let deadline = Instant::now() + Duration::from_secs(secs);
    while Instant::now() < deadline {
        if port_open(port) {
            return true;
        }
        thread::sleep(Duration::from_millis(300));
    }
    false
}

fn main() {
    let payload = payload_dir();
    let root = clashai_root();
    let _ = fs::create_dir_all(&root);

    if !ensure_payload(&payload) {
        std::process::exit(1);
    }
    if !ensure_runtime(&root) {
        eprintln!("could not prepare the Python runtime");
        std::process::exit(1);
    }
    let _ = fs::create_dir_all(root.join("local-model"));
    if !ensure_local_model(&root) {
        eprintln!("warning: local model payload missing — the bot will have no model");
    }

    // start the fake server unless something already answers on 443
    let mut server: Option<Child> = None;
    if !port_open(443) {
        let py = root.join("runtime").join("python.exe");
        let srv = payload.join("server").join("fake_server.py");
        let child = Command::new(&py)
            .arg(&srv)
            .current_dir(srv.parent().unwrap())
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn();
        match child {
            Ok(c) => server = Some(c),
            Err(e) => {
                eprintln!("could not start fake server: {e}");
                std::process::exit(1);
            }
        }
        if !wait_port(443, 60) {
            eprintln!("fake server did not come up on 127.0.0.1:443");
            if let Some(mut c) = server.take() {
                let _ = c.kill();
            }
            std::process::exit(1);
        }
    }

    let app = payload.join("Clash AI.exe");
    let mut win = match Command::new(&app).spawn() {
        Ok(w) => w,
        Err(e) => {
            eprintln!("could not start Clash AI.exe: {e}");
            if let Some(mut c) = server.take() {
                let _ = c.kill();
            }
            std::process::exit(1);
        }
    };

    let _ = win.wait();
    if let Some(mut c) = server.take() {
        let _ = c.kill();
    }
}
