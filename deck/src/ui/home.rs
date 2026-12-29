use super::*;
use crate::{command::Query, reports::home::Home};

#[derive(Default, PartialEq, Eq, Clone, Copy)]
pub(super) enum Tab {
    #[default]
    Overview,
    Instructions,
    Access,
    Compare,
}

type Lines = Result<Vec<(String, String)>, &'static str>;

pub(super) enum Request {
    Instructions(String),
    Profile(String, String),
    Local,
    Machines,
}

#[derive(Default)]
pub(super) struct HomeUi {
    pub tab: Tab,
    pub baseline: Option<String>,
    pub choosing: bool,
    pub blocks: Option<Lines>,
    pub checks: Option<Lines>,
    pub checking: bool,
    pub machines: Option<Lines>,
    pub comparing: bool,
    pub profile_open: bool,
    generation: u64,
}

impl HomeUi {
    pub fn reset(&mut self) {
        self.tab = Tab::Overview;
        self.profile_open = false;
        self.blocks = None;
        self.choosing = false;
        self.generation += 1;
    }
}

fn machine_results(report: &serde_json::Value) -> Lines {
    let invalid = "Machine comparison unavailable.";
    let rows = report["machines"]
        .as_array()
        .filter(|v| !v.is_empty())
        .ok_or(invalid)?;
    let local = rows[0]["head"].as_str().filter(|s| !s.is_empty());
    let mut out = vec![];
    for (i, row) in rows.iter().enumerate() {
        let name = reports::label(row["machine"].as_str().ok_or(invalid)?);
        let head = row["head"]
            .as_str()
            .filter(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_hexdigit()));
        let mut lines = vec![];
        if let Some(head) = head {
            let state = if i == 0 {
                "Local"
            } else if local.is_none() {
                "Revision"
            } else if Some(head) == local {
                "Same revision"
            } else {
                "Different revision"
            };
            lines.push(format!("{state} · {}", &head[..head.len().min(8)]));
        } else {
            lines.push("Revision unavailable".into());
        }
        if let (Some(profiles), Some(mcps)) = (row["profiles"].as_u64(), row["mcps"].as_u64()) {
            lines.push(format!("{profiles} profiles · {mcps} MCPs"));
        }
        let findings = row["findings"]
            .as_array()
            .ok_or(invalid)?
            .iter()
            .filter_map(|f| f["check"].as_str())
            .map(reports::label)
            .collect::<std::collections::BTreeSet<_>>();
        if !findings.is_empty() {
            lines.push(findings.into_iter().collect::<Vec<_>>().join(", "));
        } else if row["status"] != "ok" {
            lines.push("Incomplete checks".into());
        }
        out.push((name, lines.join("\n")));
    }
    Ok(out)
}

pub(super) fn details(q: &dyn Query, request: &Request) -> Lines {
    let invalid = "Agent Home returned an invalid report.";
    let (result, scope) = match request {
        Request::Instructions(key) => (q.json(&["overview", "--instructions", key]), Some(key)),
        Request::Profile(key, id) => (
            q.json(&["overview", "--agent", id, "--context", key]),
            Some(key),
        ),
        Request::Local => (q.json(&["overview", "--check"]), None),
        Request::Machines => {
            return machine_results(
                &q.json(&["doctor", "--fleet", "--json"])
                    .map_err(|e| e.message())?,
            );
        }
    };
    let report = result.map_err(|e| e.message())?;
    if report["version"] != 1 {
        return Err(invalid);
    }
    if let Some(key) = scope {
        if report["context"].as_str() != Some(key.as_str())
            || matches!(request,Request::Profile(_,id) if report["blocks"][0]["source"].as_str()!=Some(id.as_str()))
        {
            return Err(invalid);
        }
        return report["blocks"]
            .as_array()
            .ok_or(invalid)?
            .iter()
            .map(|b| {
                let source = b["source"].as_str().ok_or(invalid)?;
                let body = b["text"].as_str().unwrap_or("Instructions unavailable.");
                Ok((source.to_string(), body.to_string()))
            })
            .collect();
    }
    let checks = report["integrations"]
        .as_object()
        .filter(|v| !v.is_empty())
        .ok_or(invalid)?;
    Ok(checks
        .iter()
        .map(|(key, value)| {
            (
                reports::home::harness(key).into(),
                if value == "current" {
                    "Current"
                } else {
                    "Review"
                }
                .into(),
            )
        })
        .collect())
}

impl Deck {
    pub(super) fn home(&self) -> Option<&Home> {
        self.panels
            .iter()
            .find(|p| p.tool == Tool::Home)?
            .groups
            .first()?
            .home
            .as_ref()
    }
    pub(super) fn use_scope(&mut self, key: &str) {
        if let Some(panel) = self.panels.iter_mut().find(|p| p.tool == Tool::Home) {
            Home::select(&mut panel.groups, key);
        }
    }
    pub(super) fn home_tab(&mut self, tab: Tab, cx: &mut Context<Self>) {
        self.home_ui.reset();
        self.home_ui.tab = tab;
        self.detail = ScrollHandle::new();
        if tab == Tab::Instructions
            && let Some(row) = self.selected()
        {
            self.request_home(Request::Instructions(row.key), cx);
        }
        cx.notify();
    }
    pub(super) fn request_home(&mut self, request: Request, cx: &mut Context<Self>) {
        if matches!(request, Request::Machines) {
            if self.home_ui.comparing {
                return;
            }
            self.home_ui.comparing = true;
            self.home_ui.machines = None;
        } else if matches!(request, Request::Local) {
            if self.home_ui.checking {
                return;
            }
            self.home_ui.checking = true;
            self.home_ui.checks = None;
        }
        let generation = self.home_ui.generation;
        let program = self
            .panels
            .iter()
            .find(|p| p.tool == Tool::Home)
            .and_then(|p| p.program.clone());
        let machines = matches!(request, Request::Machines);
        let instructions = matches!(request, Request::Instructions(_) | Request::Profile(..));
        let demo = self.options.demo;
        let (send, recv) = async_channel::bounded(1);
        std::thread::spawn(move || {
            let result = if demo {
                details(&Demo, &request)
            } else if let Some(p) = program {
                details(&p, &request)
            } else {
                Err("Agent Home unavailable.")
            };
            let _ = send.send_blocking(result);
        });
        cx.spawn(async move |this, cx| {
            let result = recv
                .recv()
                .await
                .unwrap_or(Err("Agent Home stopped responding."));
            let _ = this.update(cx, |deck, cx| {
                if machines {
                    deck.home_ui.comparing = false;
                    deck.home_ui.machines = Some(result);
                } else if instructions {
                    if generation != deck.home_ui.generation {
                        return;
                    }
                    deck.home_ui.blocks = Some(result);
                } else {
                    deck.home_ui.checking = false;
                    deck.home_ui.checks = Some(result);
                }
                cx.notify();
            });
        })
        .detach();
        cx.notify();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn compares_revisions_without_exposing_raw_doctor_responses() {
        let data = json!({"machines":[
            {"machine":"local","head":"123456789","status":"ok","findings":[]},
            {"machine":"peer","head":"abc43215","status":"attention","findings":[{"check":"install.pending","message":"not-for-display"}]},
            {"machine":"offline","status":"unknown","findings":[{"check":"fleet"}]}
        ]});
        let rows = machine_results(&data).unwrap();
        assert_eq!(rows.len(), 3);
        assert!(rows[1].1.contains("Different revision"));
        assert!(rows[2].1.contains("unavailable"));
        assert!(!format!("{rows:?}").contains("not-for-display"));
    }

    #[test]
    fn demo_supports_explicit_detail_requests() {
        assert_eq!(details(&Demo, &Request::Local).unwrap().len(), 4);
        assert_eq!(details(&Demo, &Request::Machines).unwrap().len(), 2);
        assert_eq!(
            details(
                &Demo,
                &Request::Profile("studio/client".into(), "engineering:reviewer".into())
            )
            .unwrap()
            .len(),
            1
        );
    }

    #[test]
    #[ignore = "read-only checks on configured Agent Home peers"]
    fn live_machine_checks() {
        let program = Program::discover(Tool::Home, std::env::current_dir().unwrap()).unwrap();
        let results = details(&program, &Request::Machines).unwrap();
        println!("Machines returned: {}", results.len());
        for (name, result) in results {
            println!("{} · {}", name, result.lines().next().unwrap())
        }
    }
}
