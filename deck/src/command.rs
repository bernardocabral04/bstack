//! Discovery uses absolute directories only. An untrusted checkout must never
//! supply the executable via an empty or relative PATH entry.
use crate::model::Tool;
use serde_json::Value;
use std::{
    env,
    io::Read,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::mpsc,
    thread,
    time::{Duration, Instant},
};

pub trait Query: Sync {
    fn resources(&self) -> Option<Value> {
        None
    }

    fn running(&self, _machine: &str) -> Option<Value> {
        None
    }

    fn inventory(&self, _pool: &str) -> Option<Value> {
        None
    }

    fn json(&self, args: &[&str]) -> Result<Value, Error>;
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Error {
    Start,
    Arguments,
    Unavailable,
    Timeout,
    Output,
}

impl Error {
    pub fn message(self) -> &'static str {
        match self {
            Error::Start => "Cannot start the CLI. Check its executable permissions.",
            Error::Arguments => "This CLI version does not support the requested command.",
            Error::Unavailable => {
                "The CLI could not connect. Check the service and its configuration."
            }
            Error::Timeout => "The CLI took too long to reply. Check connectivity and retry.",
            Error::Output => "Unexpected CLI output. Check the installed version.",
        }
    }
}

#[derive(Clone)]
pub struct Program {
    pub tool: Tool,
    pub job_details: bool,
    path: PathBuf,
    search_path: std::ffi::OsString,
    workspace: PathBuf,
}

fn executable(path: &Path) -> bool {
    if !path.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        path.metadata()
            .is_ok_and(|m| m.permissions().mode() & 0o111 != 0)
    }
    #[cfg(not(unix))]
    true
}

impl Program {
    pub fn discover(tool: Tool, workspace: PathBuf) -> Option<Self> {
        let mut dirs: Vec<_> = env::split_paths(&env::var_os("PATH").unwrap_or_default())
            .filter(|p| p.is_absolute())
            .collect();
        #[cfg(target_os = "macos")]
        let system_only = dirs.iter().all(|dir| {
            matches!(
                dir.to_str(),
                Some("/bin" | "/sbin" | "/usr/bin" | "/usr/sbin")
            )
        });
        if let Some(home) = env::home_dir() {
            dirs.push(home.join(".local/bin"));
            if tool == Tool::Home {
                dirs.push(home.join(".agents/bin"));
            }
        }
        #[cfg(target_os = "macos")]
        dirs.extend([
            PathBuf::from("/opt/homebrew/bin"),
            PathBuf::from("/usr/local/bin"),
        ]);
        let name = format!("{}{}", tool.program(), env::consts::EXE_SUFFIX);
        // Finder usually provides only the system PATH, including an older
        // Python interpreter. Prefer an installed Homebrew Python in that case.
        #[cfg(target_os = "macos")]
        if system_only {
            dirs.sort_by_key(|dir| {
                matches!(
                    dir.to_str(),
                    Some("/bin" | "/sbin" | "/usr/bin" | "/usr/sbin")
                )
            });
        }
        let search_path = env::join_paths(&dirs).ok()?;
        let path = dirs
            .into_iter()
            .map(|d| d.join(&name))
            .find(|p| executable(p))?;
        Some(Self {
            tool,
            job_details: false,
            path,
            search_path,
            workspace,
        })
    }
}

const CAP: u64 = 4 * 1024 * 1024;

fn resource_url(origin: &str) -> Option<String> {
    let origin = origin.trim().trim_end_matches('/');
    let authority = origin.strip_prefix("https://")?;
    let host = match authority.split_once(':') {
        Some((host, port)) if port.parse::<u16>().is_ok_and(|n| n > 0) => host,
        _ => authority,
    };
    if host.len() > 253
        || host.split('.').any(|part| {
            part.is_empty()
                || part.len() > 63
                || !part.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-')
        })
    {
        return None;
    }
    Some(format!("{origin}/v1/resources"))
}

impl Query for Program {
    fn resources(&self) -> Option<Value> {
        if self.tool != Tool::Fleet {
            return None;
        }
        let config = env::home_dir()?.join(".config/bstack/deck/fleet-origin");
        let origin = std::fs::read_to_string(config).ok()?;
        let url = resource_url(&origin)?;
        #[cfg(windows)]
        let curl = PathBuf::from(env::var_os("SystemRoot")?).join("System32/curl.exe");
        #[cfg(not(windows))]
        let curl = PathBuf::from("/usr/bin/curl");
        // No curlrc, proxies, redirects, credentials or identity headers.
        self.run(
            &curl,
            &[
                "-q",
                "--fail",
                "--silent",
                "--noproxy",
                "*",
                "--max-time",
                "3",
                "--max-filesize",
                "4194304",
                &url,
            ],
        )
        .ok()
    }

    fn running(&self, machine: &str) -> Option<Value> {
        if self.tool != Tool::Fleet || !self.job_details {
            return None;
        }
        let path = self
            .path
            .with_file_name(format!("fleet-jobs{}", env::consts::EXE_SUFFIX));
        if !executable(&path) {
            return None;
        }
        self.run(&path, &[machine, "--json"]).ok()
    }

    fn inventory(&self, pool: &str) -> Option<Value> {
        if self.tool != Tool::Cpa
            || !pool.as_bytes().first().is_some_and(u8::is_ascii_lowercase)
            || !pool
                .bytes()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
        {
            return None;
        }
        let path = self
            .path
            .with_file_name(format!("cpa-inventory{}", env::consts::EXE_SUFFIX));
        self.run(&path, &["--pool", pool, "--accounts"]).ok()
    }
    fn json(&self, args: &[&str]) -> Result<Value, Error> {
        self.run(&self.path, args)
    }
}
impl Program {
    fn run(&self, path: &Path, args: &[&str]) -> Result<Value, Error> {
        let mut cmd = Command::new(path);
        let cwd = if self.tool == Tool::Home {
            self.workspace.clone()
        } else {
            env::home_dir().unwrap_or_else(|| self.workspace.clone())
        };
        cmd.current_dir(cwd)
            .env("PATH", &self.search_path)
            .args(args)
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .stdout(Stdio::piped());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000);
        }
        #[cfg(target_os = "macos")]
        {
            use std::os::unix::process::CommandExt;
            cmd.process_group(0);
        }
        let mut child = cmd.spawn().map_err(|_| Error::Start)?;
        let stdout = child.stdout.take().ok_or(Error::Start)?;
        let (send, recv) = mpsc::channel();
        thread::spawn(move || {
            let mut data = Vec::new();
            let result = stdout.take(CAP + 1).read_to_end(&mut data).map(|_| data);
            let _ = send.send(result);
        });
        let machine_check = self.tool == Tool::Home && args == ["doctor", "--fleet", "--json"];
        let timeout = match (self.tool, args) {
            _ if machine_check => 120,
            (Tool::Home, ["overview", "--check"]) => 60,
            (Tool::Cpa, _) => 30,
            _ => 10,
        };
        let deadline = Instant::now() + Duration::from_secs(timeout);
        let status = loop {
            match child.try_wait() {
                Ok(Some(status)) => break status,
                Ok(None) if Instant::now() < deadline => thread::sleep(Duration::from_millis(50)),
                _ => {
                    // Only the private process group created for this invocation.
                    #[cfg(target_os = "macos")]
                    let _ = Command::new("/bin/kill")
                        .arg("-TERM")
                        .arg("--")
                        .arg(format!("-{}", child.id()))
                        .stderr(Stdio::null())
                        .status();
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(Error::Timeout);
                }
            }
        };
        let partial = path.file_stem().is_some_and(|name| name != "curl")
            && (machine_check && matches!(status.code(), Some(1 | 2))
                || matches!(
                    (self.tool, status.code()),
                    (Tool::Cpa, Some(2)) | (Tool::Fleet, Some(5))
                ));
        if !status.success() && !partial {
            return Err(if status.code() == Some(2) {
                Error::Arguments
            } else {
                Error::Unavailable
            });
        }
        let data = recv
            .recv_timeout(Duration::from_secs(1))
            .map_err(|_| Error::Timeout)?
            .map_err(|_| Error::Output)?;
        if data.len() as u64 > CAP {
            return Err(Error::Output);
        }
        serde_json::from_slice(&data).map_err(|_| Error::Output)
    }
}

#[test]
fn resource_origin_is_https_only_without_credentials_or_path() {
    assert_eq!(
        resource_url("https://collector.example:443/\n").unwrap(),
        "https://collector.example:443/v1/resources"
    );
    for invalid in [
        "http://example.org",
        "https://a@b",
        "https://a/path",
        "https://a?b",
        "https://a:0",
        "https://a,b",
        "https://",
    ] {
        assert!(resource_url(invalid).is_none());
    }
}
