use crate::{
    command::{Error, Query},
    model::{
        Account, Group, Item, Provider, Report, RunningJob,
        Tone::{self, *},
        Tool,
    },
};
use serde_json::Value;
use time::{UtcDateTime, format_description::well_known::Rfc3339};

const INVALID: &str = "The CLI returned an unsupported data format.";

// General labels never accept addresses. CPA display names use a separate validated field.
fn label(value: &str) -> String {
    if value.contains('@')
        || value.contains("://")
        || value.starts_with("sk-")
        || value.chars().any(char::is_control)
    {
        return "Private".into();
    }
    value.chars().take(256).collect()
}

fn text(v: &Value) -> String {
    v.as_str()
        .map(label)
        .unwrap_or_else(|| "Unavailable".into())
}

fn timestamp(v: &Value) -> String {
    let Some(at) = v
        .as_str()
        .and_then(|s| UtcDateTime::parse(s, &Rfc3339).ok())
    else {
        return "Unavailable".into();
    };
    format!(
        "{} {} {} · {:02}:{:02} UTC",
        at.day(),
        &at.month().to_string()[..3],
        at.year(),
        at.hour(),
        at.minute()
    )
}

fn count(n: usize, noun: &str) -> String {
    format!("{n} {noun}{}", if n == 1 { "" } else { "s" })
}

fn number(v: &Value) -> Option<f64> {
    v.as_f64().filter(|n| n.is_finite() && *n >= 0.)
}

fn values(v: &Value) -> String {
    v.as_array()
        .into_iter()
        .flatten()
        .map(text)
        .collect::<Vec<_>>()
        .join(", ")
}

fn status(s: &str) -> Tone {
    match s {
        "succeeded" | "running" | "active" | "ready" | "completed" => Good,
        "error" | "failed" | "critical" | "expired" => Bad,
        "warning" | "queued" | "blocked" | "pending" | "health" => Alert,
        _ => Neutral,
    }
}

pub fn collect(tool: Tool, q: &dyn Query, context: Option<&str>) -> Report {
    match tool {
        Tool::Home => home(q, context),
        Tool::Fleet => fleet(q),
        Tool::Cpa => cpa(&q.json(&["--alerts", "--json"]).map_err(Error::message)?, q),
    }
}

fn home(q: &dyn Query, context: Option<&str>) -> Report {
    let mut args = vec!["capabilities"];
    if let Some(name) = context {
        args.extend(["--context", name]);
    }
    let report = match q.json(&args) {
        Err(Error::Arguments) => {
            args.insert(1, "resolve");
            q.json(&args)
        }
        result => result,
    }
    .map_err(Error::message)?;
    let active = &report["enabled"];
    let catalog = active["plugins"].as_object().ok_or(INVALID)?;
    let skills = active["skills"].as_object().ok_or(INVALID)?;
    let scope = text(&report["context"]);
    let mut plugins = Group::new("Plugins");
    for (name, origin) in catalog {
        let prefix = format!("{name}:");
        let matches: Vec<_> = skills
            .iter()
            .filter(|(key, _)| key.starts_with(&prefix))
            .collect();
        let mut item = Item::new(label(name), count(matches.len(), "skill"), "Enabled", Good);
        item.field("Active context", &scope);
        item.field("Enabled by", text(origin));
        for (key, source) in matches {
            item.field(label(&key[prefix.len()..]), text(source));
        }
        plugins.items.push(item);
    }
    let mut individual = Group::new("Skills");
    for (name, origin) in skills {
        let (plugin, skill) = name.split_once(':').unwrap_or(("Standalone", name));
        let mut item = Item::new(label(skill), label(plugin), "Enabled", Good);
        item.key = label(name);
        item.field("Identifier", item.key.clone());
        item.field("Enabled by", text(origin));
        item.field("Active context", &scope);
        individual.items.push(item);
    }
    let mut setup = Group::new("Setup");
    for (key, title) in [
        ("agents", "Agents"),
        ("mcps", "MCP servers"),
        ("plugins", "Plugins"),
        ("skills", "Skills"),
    ] {
        let mut item = Item::new(title, scope.clone(), "Selection", Neutral);
        item.field("Active context", &scope);
        for (key_name, description) in [("enabled", "Enabled"), ("excluded", "Excluded")] {
            if let Some(map) = report[key_name][key].as_object() {
                item.field(description, map.len().to_string());
                if key_name == "enabled" && matches!(key, "agents" | "mcps") {
                    for (id, source) in map {
                        item.field(label(id.split(':').next().unwrap_or(id)), text(source));
                    }
                }
            }
        }
        setup.items.push(item);
    }
    Ok(vec![plugins, individual, setup])
}

// Older Fleet reports redact names from release cases. Only classify the
// whole set if every pending case is unverified and the two inventories agree.
// Never pair records by order or infer release from the age of an archive.
fn legacy_archives(q: &dyn Query, status: &Value) -> bool {
    let data = &status["data"];
    let Some(machines) = data["machines"].as_object() else {
        return false;
    };
    if status["status"] != "ok"
        || !data["jobs"].as_object().is_some_and(|v| v.is_empty())
        || !data["mesh"]["links"]
            .as_object()
            .is_some_and(|v| v.is_empty())
        || data.get("migrations").is_some()
    {
        return false;
    }
    let mut ids = std::collections::HashSet::new();
    let mut expected = Vec::new();
    for m in machines.values() {
        let Some(id) = m["externalId"].as_str().filter(|s| !s.is_empty()) else {
            return false;
        };
        if !ids.insert((m["provider"].as_str(), id)) {
            return false;
        }
        if m["phase"] != "cleanup_pending" {
            continue;
        }
        if m.get("releaseState").is_some() || m["managed"] != true || m["reason"] != "archived" {
            return false;
        }
        let (Some(provider), Some(env)) = (m["provider"].as_str(), m["environmentId"].as_str())
        else {
            return false;
        };
        expected.push((provider, !env.is_empty()));
    }
    if expected.is_empty() {
        return false;
    }
    let Ok(report) = q.json(&["operation", "releases", "--json"]) else {
        return false;
    };
    let Some(cases) = report["data"]["cases"].as_array() else {
        return false;
    };
    if report["version"] != 1
        || report["status"] != "cleanup_pending"
        || report["data"]["cleanupPending"] != expected.len()
        || cases.len() != expected.len()
    {
        return false;
    }
    let mut actual = Vec::new();
    for case in cases {
        let (Some(provider), Some(has_env)) =
            (case["provider"].as_str(), case["hasEnvironment"].as_bool())
        else {
            return false;
        };
        if case["archived"] != true
            || case["released"] != false
            || case.get("state").is_some()
            || case["blocker"]
                != if has_env {
                    "release_proof_missing"
                } else {
                    "identity_incomplete"
                }
        {
            return false;
        }
        actual.push((provider, has_env));
    }
    expected.sort_unstable();
    actual.sort_unstable();
    expected == actual
}

fn managed_machine(name: &str, spec: &Value, legacy: bool) -> Item {
    let phase = text(&spec["phase"]);
    let pending = phase == "cleanup_pending";
    let unverified = phase == "archived_unverified"
        || pending && (spec["releaseState"] == "archived_unverified" || legacy);
    let archived = unverified || pending || phase == "archived" || spec["reason"] == "archived";
    let provider = match spec["provider"].as_str() {
        Some("openai") => "OpenAI".into(),
        Some("anthropic") => "Anthropic".into(),
        _ => text(&spec["provider"]),
    };
    let mut row = if unverified {
        Item::new(label(name), &provider, "Release unverified", Neutral)
    } else if pending {
        Item::new(label(name), &provider, "Cleanup pending", Alert)
    } else if archived {
        Item::new(label(name), &provider, "Archived", Neutral)
    } else {
        Item::new(label(name), "Managed", &phase, status(&phase))
    };
    row.archived = archived;
    row.release_unverified = unverified;
    if archived {
        if let Some(generation) = spec["generation"].as_u64() {
            row.field("Generation", generation.to_string());
        }
        if unverified {
            let reason = match spec["releaseBlocker"].as_str() {
                Some("identity_incomplete") => "Incomplete machine identity",
                Some("release_proof_missing") => "Release proof unavailable",
                _ if legacy && spec["environmentId"] == "" => "Incomplete machine identity",
                _ => "Release proof unavailable",
            };
            row.field("Verification", reason);
        } else if pending {
            row.field("Provider release", "Unconfirmed");
        }
        if let Some(at) = spec["observedAt"].as_str()
            && !at.starts_with("0001-01-01")
        {
            row.field("Last observed", timestamp(&spec["observedAt"]));
        }
    } else {
        row.field("Provider", provider);
    }
    row
}

fn machine(name: &str, spec: &Value, report: Option<&Value>) -> Item {
    let mut row = Item::new(label(name), text(&spec["system"]), "Offline", Neutral);
    let Some(reading) = report.filter(|v| v["version"] == 1 && v["data"]["machine"] == name) else {
        row.field("Reading", "Unavailable");
        return row;
    };
    let v = &reading["data"];
    let blockers = values(&v["blockers"]);
    if v["environment_matches"] != true {
        row.status = "Unverified".into();
        row.tone = Bad;
        return row;
    }
    let complete = reading["status"] == "ok"
        && (v["blockers"].is_array() || v.get("blockers").is_some_and(Value::is_null))
        && ["load", "available_gib", "disk_free_gib", "heavy_jobs"]
            .iter()
            .all(|k| number(&v[*k]).is_some())
        && number(&v["cores"]).is_some_and(|x| x > 0.)
        && number(&v["ram_gib"])
            .is_some_and(|x| x > 0. && number(&v["available_gib"]).is_some_and(|n| n <= x));
    (row.status, row.tone) = if !complete {
        ("Incomplete".into(), Alert)
    } else if blockers.is_empty() {
        ("Ready".into(), Good)
    } else {
        ("Busy".into(), Alert)
    };
    if let (Some(load), Some(cores)) = (number(&v["load"]), number(&v["cores"]))
        && cores > 0.
    {
        row.gauge(
            "CPU load",
            format!("{load:.2} / {cores:.0} cores"),
            load / cores,
            if load > cores { Alert } else { Neutral },
        );
    }
    if let (Some(total), Some(free)) = (number(&v["ram_gib"]), number(&v["available_gib"]))
        && total > 0.
        && free <= total
    {
        let used = total - free;
        row.gauge(
            "Memory used",
            format!("{used:.1} / {total:.1} GiB"),
            used / total,
            if blockers.contains("RAM") {
                Alert
            } else {
                Good
            },
        );
        row.field("Available memory", format!("{free:.1} GiB"));
    }
    if let Some(jobs) = v["heavy_jobs"].as_u64() {
        if complete {
            row.occupied = Some(jobs);
        }
        if let Some(slots) = spec["limits"]["jobs"].as_u64().filter(|s| *s > 0) {
            if complete {
                row.slots = Some((jobs, slots));
                if jobs >= slots && row.status == "Ready" {
                    row.status = "Busy".into();
                    row.tone = Alert;
                }
            }
            row.gauge(
                "Active slots",
                format!("{jobs} / {slots}"),
                jobs as f64 / slots as f64,
                if jobs >= slots { Alert } else { Good },
            );
        } else {
            row.field("Active jobs", jobs.to_string());
        }
    }
    if let Some(free) = number(&v["disk_free_gib"]) {
        row.field("Free disk space", format!("{free:.1} GiB"));
    }
    if !blockers.is_empty() {
        row.field("Capacity limits", blockers);
    }
    if v["observedAt"].is_string() {
        row.field("Observed", timestamp(&v["observedAt"]));
    }
    row
}

fn running_job(job: &Value) -> Option<RunningJob> {
    let token = |field: &str| {
        job[field].as_str().filter(|s| {
            !s.is_empty()
                && s.len() <= 63
                && !s.starts_with("sk-")
                && s.bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"-_.+".contains(&c))
        })
    };
    let pid = u32::try_from(job["pid"].as_u64()?)
        .ok()
        .filter(|v| *v > 0)?;
    let mut command = token("program")?.to_owned();
    if let Some(step) = token("step") {
        command.push_str(&format!(" → {step}"));
    }
    if let Some(action) = token("action") {
        command.push_str(&format!(" {action}"));
    }
    let elapsed = job["elapsed"].as_str().filter(|s| {
        !s.is_empty()
            && s.len() <= 24
            && s.bytes()
                .all(|c| c.is_ascii_digit() || c == b':' || c == b'-')
    })?;
    Some(RunningJob {
        pid,
        command,
        directory: token("directory").map(str::to_owned),
        elapsed: elapsed.into(),
    })
}

fn read_machine(q: &dyn Query, name: &str, spec: &Value) -> Item {
    let allowed = !name.starts_with('-')
        && !name.is_empty()
        && name.len() <= 128
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b));
    if !allowed {
        return machine(name, spec, None);
    }
    let reading = q.json(&["inspect", name, "--json"]).ok();
    let mut row = machine(name, spec, reading.as_ref());
    if row.occupied.is_some_and(|n| n > 0)
        && let Some(data) = q.running(name)
        && data["version"] == 1
        && data["machine"] == name
        && spec["environment"].as_str().is_some_and(|s| !s.is_empty())
        && data["environment"] == spec["environment"]
        && data["host"] == spec["host"]
        && let Some(jobs) = data["jobs"].as_array()
    {
        for job in jobs.iter().take(64).filter_map(running_job) {
            if !row.running.iter().any(|existing| existing.pid == job.pid) {
                row.running.push(job);
            }
        }
    }
    row
}

fn machine_groups(q: &dyn Query) -> Group {
    let mut groups = Group::new("Machine Groups");
    let response = q.json(&["pool", "list", "--json"]).ok();
    let Some((data, pools)) = response
        .as_ref()
        .filter(|v| v["version"] == 1)
        .and_then(|v| Some((v, v["data"]["pools"].as_object()?)))
    else {
        groups.note = Some("Machine groups are unavailable.");
        return groups;
    };
    if data["status"] != "ok" {
        groups.note = Some("The machine group list is incomplete.");
    }
    let routes = data["data"]["routes"].as_object();
    for (name, spec) in pools {
        let Some(members) = spec["members"]
            .as_array()
            .filter(|list| list.iter().all(Value::is_string))
        else {
            groups.note = Some("The machine group list is incomplete.");
            continue;
        };
        let strategy = match spec["strategy"].as_str() {
            Some("affinity") => "Affinity".into(),
            Some("capacity") => "Capacity".into(),
            Some("priority") => "Priority".into(),
            _ => text(&spec["strategy"]),
        };
        let mut item = Item::new(
            label(name),
            count(members.len(), "machine"),
            strategy,
            Neutral,
        );
        item.machine_keys = members.iter().map(text).collect();
        if let Some(routes) = routes {
            let mut tasks = routes
                .iter()
                .filter(|(_, pools)| {
                    pools
                        .as_array()
                        .is_some_and(|ids| ids.iter().any(|id| id.as_str() == Some(name)))
                })
                .map(|(task, _)| label(task))
                .collect::<Vec<_>>();
            tasks.sort_unstable();
            if !tasks.is_empty() {
                item.field("Task routes", tasks.join(", "));
            }
        }
        groups.items.push(item);
    }
    groups
}

// Executor processes and managed jobs have different identifiers. Keep this snapshot
// separate from manager records, which may describe the same work.
fn machine_activity(machines: &[Item]) -> Item {
    let mut ranked: Vec<_> = machines.iter().collect();
    ranked.sort_by_key(|m| std::cmp::Reverse(m.occupied));
    let reporting = ranked.iter().filter(|m| m.occupied.is_some()).count();
    let used: u128 = ranked
        .iter()
        .filter_map(|m| m.occupied)
        .map(u128::from)
        .sum();
    let summary = if reporting == 0 {
        "No verified readings".into()
    } else {
        format!("{used} slot{} in use", if used == 1 { "" } else { "s" })
    };
    let mut activity = Item::new(
        "Machine activity",
        summary,
        format!("{reporting} of {} reporting", machines.len()),
        Neutral,
    );
    activity.key = Item::ACTIVITY_KEY.into();
    activity.machine_keys = ranked.iter().map(|m| m.key.clone()).collect();
    activity
}

fn fleet(q: &dyn Query) -> Report {
    let mut machines = Group::new("Machines");
    let mut jobs = Group::new("Jobs");
    let groups = machine_groups(q);
    let inventory = q.json(&["list", "--json"]);
    let status_report = q.json(&["status", "--json"]);
    let legacy = status_report
        .as_ref()
        .is_ok_and(|r| r["version"] == 1 && legacy_archives(q, r));
    if let Ok(ref response) = inventory
        && response["version"] == 1
        && let Some(map) = response["data"]["machines"].as_object()
    {
        // Keep probes bounded even for a very large fleet. No shell is involved.
        let names = map.keys().take(12).collect::<Vec<_>>();
        for batch in names.chunks(4) {
            std::thread::scope(|scope| {
                let work = batch
                    .iter()
                    .map(|&name| scope.spawn(move || read_machine(q, name, &map[name])))
                    .collect::<Vec<_>>();
                machines
                    .items
                    .extend(work.into_iter().filter_map(|task| task.join().ok()));
            });
        }
        if map.len() > 12 {
            machines.note = Some("Showing the first 12 machines to limit network probes.");
        }
    } else {
        machines.note = Some("The local inventory is unavailable.");
    }
    if !machines.items.is_empty() {
        jobs.overview = Some(Box::new(machine_activity(&machines.items)));
    }
    if let Ok(ref response) = status_report
        && response["version"] == 1
        && response["data"].is_object()
    {
        let job_map = response["data"]["jobs"].as_object();
        if response["status"] != "ok" || job_map.is_none() {
            jobs.note = Some("The Fleet manager returned a partial report.");
        }
        let mut records: Vec<_> = job_map.into_iter().flatten().collect();
        records.sort_by(|a, b| b.1["updatedAt"].as_str().cmp(&a.1["updatedAt"].as_str()));
        for (id, task) in records {
            let state = text(&task["status"]);
            let mut item = Item::new(
                label(id),
                text(&task["name"]),
                state.clone(),
                status(&state),
            );
            item.field("Machine", text(&task["name"]));
            item.field("Mode", text(&task["mode"]));
            item.field("Updated", timestamp(&task["updatedAt"]));
            jobs.items.push(item);
        }
        if let Some(managed) = response["data"]["machines"].as_object() {
            for (name, spec) in managed {
                if machines.items.iter().any(|m| m.title == *name) {
                    continue;
                }
                machines.items.push(managed_machine(name, spec, legacy));
            }
        }
    } else {
        jobs.note = Some("The Fleet manager is unavailable.");
        if machines.note.is_some()
            && machines.items.is_empty()
            && groups.items.is_empty()
            && groups.note.is_some()
        {
            return Err(inventory
                .err()
                .or(status_report.err())
                .map(Error::message)
                .unwrap_or(INVALID));
        }
    }
    Ok(vec![machines, groups, jobs])
}

fn health(info: &Value) -> String {
    let state = text(&info["status"]);
    if info["tokenExpired"] == true {
        format!("{state} · expired")
    } else {
        state
    }
}

fn pool_member(id: &str, info: &Value, quota: Option<&Value>) -> Result<Item, &'static str> {
    let state = health(info);
    let mut item = Item::new(label(id), &state, "No reading", Neutral);
    if let Some(account) = quota {
        let mut lowest = None::<f64>;
        for (window, measurement) in account["windows"].as_object().ok_or(INVALID)? {
            if measurement["state"] != "observed" {
                item.field(label(window), text(&measurement["state"]));
                continue;
            }
            if let Some(left) = number(&measurement["remainingPercent"]).filter(|n| *n <= 100.) {
                item.gauge(
                    format!("{} remaining", label(window)),
                    format!("{left:.1}%"),
                    left / 100.,
                    quota_tone(left),
                );
                lowest = Some(lowest.map_or(left, |old| old.min(left)));
                item.field(
                    format!("{} reset", label(window)),
                    timestamp(&measurement["resetAt"]),
                );
            }
        }
        if let Some(lowest) = lowest {
            item.tone = quota_tone(lowest);
            item.status = format!("{lowest:.1}% left");
        }
    }
    if state != "active" {
        item.status = state;
        item.tone = Alert;
    }
    Ok(item)
}

// The two commands assign different transient numbers. Join only a unique
// provider + masked address inside the same pool, never by ordinal or position.
fn email_parts(address: &str) -> Option<(&str, &str)> {
    let (local, domain) = address.split_once('@')?;
    if address.len() > 254
        || local.is_empty()
        || local.len() > 64
        || !domain.contains('.')
        || !domain.split('.').all(|part| {
            !part.is_empty() && part.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-')
        })
    {
        return None;
    }
    let valid = |c: u8| c.is_ascii_alphanumeric() || b"._%+-".contains(&c);
    if local.bytes().all(valid)
        || local
            .strip_suffix('…')
            .is_some_and(|s| s.len() == 1 && valid(s.as_bytes()[0]))
    {
        Some((local, domain))
    } else {
        None
    }
}

fn display_account(
    id: &str,
    info: &Value,
    pool: &str,
    inventory: Option<&Value>,
) -> Option<Account> {
    let provider = Provider::from_id(id)?;
    let address = info["email"].as_str().and_then(|email| {
        let (local, domain) = email_parts(email)?;
        if !local.ends_with('…') {
            return Some(email.to_owned());
        }
        let mut matches = inventory
            .and_then(|v| v["pools"][pool]["providers"][provider.key()].as_array())
            .into_iter()
            .flatten()
            .filter_map(|account| account["email"].as_str())
            .filter(|candidate| {
                email_parts(candidate).is_some_and(|(name, host)| {
                    !name.contains('…')
                        && name.as_bytes()[0] == local.as_bytes()[0]
                        && host.eq_ignore_ascii_case(domain)
                })
            });
        match (matches.next(), matches.next()) {
            (Some(full), None) => Some(full.to_owned()),
            _ => Some(email.to_owned()),
        }
    });
    Some(Account { provider, address })
}

fn cpa(report: &Value, q: &dyn Query) -> Report {
    let mut pools = Group::new("Pools");
    let mut alerts = Group::new("Alerts");
    let pool_map = report["pools"].as_object().ok_or(INVALID)?;
    let quotas = report["quotas"].as_object().ok_or(INVALID)?;
    let incomplete = report["incomplete"].as_array();
    if incomplete.is_some_and(|p| !p.is_empty()) {
        for group in [&mut pools, &mut alerts] {
            group.note = Some("Partial report. Some pools did not return every reading.");
        }
    }
    // A shared quota is a single measurement, not evidence that the account
    // belongs to a pool. The pool response owns both membership and health.
    for (name, pool) in pool_map {
        let members = pool["accounts"].as_object().ok_or(INVALID)?;
        let partial = pool["issues"].as_array().is_some_and(|v| !v.is_empty())
            || incomplete.is_some_and(|v| v.iter().any(|id| id == name));
        let mut item = Item::new(
            label(name),
            count(members.len(), "account"),
            if partial { "Partial" } else { "Reported" },
            if partial { Alert } else { Neutral },
        );
        let inventory = members
            .values()
            .any(|info| info["email"].as_str().is_some_and(|v| v.contains('…')))
            .then(|| q.inventory(name))
            .flatten();
        for (id, info) in members {
            let mut member = pool_member(id, info, quotas.get(id))?;
            let unique = members.iter().all(|(other, entry)| {
                other == id
                    || Provider::from_id(other) != Provider::from_id(id)
                    || entry["email"] != info["email"]
            });
            member.account = display_account(id, info, name, inventory.as_ref().filter(|_| unique));
            member.pools = pool_map
                .iter()
                .filter(|(other, data)| *other != name && data["accounts"].get(id).is_some())
                .map(|(other, _)| label(other))
                .collect();
            if item.members.iter().any(|m| m.key == member.key) {
                return Err(INVALID);
            }
            item.members.push(member);
        }
        // Never conflate pools whose labels would be identical after redaction.
        if pools.items.iter().any(|other| other.key == item.key) {
            return Err(INVALID);
        }
        pools.items.push(item);
    }
    for alert in report["alerts"].as_array().ok_or(INVALID)? {
        let level = alert["level"].as_str().unwrap_or("health");
        let mut item = Item::new(
            text(&alert["account"]),
            text(&alert["kind"]),
            label(level),
            status(level),
        );

        let mut names = vec![];
        if let Some(name) = alert["pool"].as_str() {
            names.push(label(name));
        }
        if let Some(list) = alert["pools"].as_array() {
            names.extend(list.iter().filter_map(Value::as_str).map(label));
        }
        if names.is_empty()
            && let Some(account) = alert["account"].as_str()
        {
            names.extend(
                pool_map
                    .iter()
                    .filter(|(_, p)| p["accounts"].get(account).is_some())
                    .map(|(name, _)| label(name)),
            );
        }
        names.sort();
        names.dedup();
        item.pools = names;
        for (id, key) in [
            ("window", "Window"),
            ("resetAt", "Reset"),
            ("status", "State"),
        ] {
            if alert[id].is_string() {
                item.field(
                    key,
                    if id == "resetAt" {
                        timestamp(&alert[id])
                    } else {
                        text(&alert[id])
                    },
                );
            }
        }
        if let Some(value) = number(&alert["remainingPercent"]) {
            item.field("Remaining", format!("{value:.1}%"));
        }
        if alert["tokenExpired"] == true {
            item.field("Access", "Expired");
        }

        item.key = format!(
            "{:?}",
            (
                &item.title,
                &item.subtitle,
                text(&alert["window"]),
                &item.pools
            )
        );
        alerts.items.push(item);
    }
    // Keep warnings without a matching upstream alert scoped to their pool.
    for pool in &pools.items {
        for member in &pool.members {
            if !matches!(member.tone, Alert | Bad) {
                continue;
            }
            let kind = if member.subtitle == "active" {
                "quota"
            } else {
                "health"
            };
            if alerts.items.iter().any(|a| {
                a.title == member.title && a.subtitle == kind && a.pools.contains(&pool.title)
            }) {
                continue;
            }
            let mut issue = Item::new(&member.title, kind, &member.status, member.tone);
            issue.pools.push(pool.title.clone());
            issue.key = format!("local:{:?}", (&issue.title, &issue.pools));
            alerts.items.push(issue);
        }
    }
    for issue in &mut alerts.items {
        let Some(provider) = Provider::from_id(&issue.title) else {
            continue;
        };
        let mut names = pools
            .items
            .iter()
            .filter(|pool| issue.pools.contains(&pool.title))
            .flat_map(|pool| &pool.members)
            .filter(|m| m.title == issue.title)
            .filter_map(|m| m.account.as_ref()?.address.as_ref())
            .filter(|s| !s.contains('…'));
        let address = names
            .next()
            .filter(|first| names.all(|next| next == *first))
            .cloned()
            .or_else(|| {
                pools
                    .items
                    .iter()
                    .filter(|pool| issue.pools.contains(&pool.title))
                    .flat_map(|pool| &pool.members)
                    .find(|m| m.title == issue.title)?
                    .account
                    .as_ref()?
                    .address
                    .clone()
                    .filter(|s| s.contains('…'))
            });
        issue.account = Some(Account { provider, address });
    }
    Ok(vec![pools, alerts])
}

fn quota_tone(left: f64) -> Tone {
    if left <= 5. {
        Bad
    } else if left <= 20. {
        Alert
    } else {
        Good
    }
}
