use super::*;
use std::collections::BTreeMap;

pub(crate) const KINDS: [&str; 4] = ["plugins", "skills", "agents", "mcps"];
pub(crate) const LABELS: [&str; 4] = ["Plugins", "Skills", "Agents", "MCP servers"];
type Map = BTreeMap<String, String>;

#[derive(Debug, Default)]
pub(crate) struct Scope {
    pub projects: Vec<String>,
    pub enabled: [Map; 4],
    pub excluded: [Map; 4],
    missing: Map,
}

#[derive(Debug, Default)]
struct Metadata {
    fields: Vec<(String, String)>,
    unavailable: bool,
    skills: Vec<String>,
    summaries: Map,
}

#[derive(Debug, Default)]
pub(crate) struct Home {
    pub current: String,
    pub scopes: BTreeMap<String, Scope>,
    plugins: BTreeMap<String, Metadata>,
    agents: BTreeMap<String, Metadata>,
    harnesses: Vec<String>,
    legacy: bool,
    machines: bool,
}

fn names(value: &Value) -> Vec<String> {
    value
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(label)
        .collect()
}
fn map(value: &Value) -> Result<Map, &'static str> {
    if value.is_null() {
        return Ok(Map::new());
    }
    value
        .as_object()
        .ok_or(INVALID)?
        .iter()
        .map(|(k, v)| Ok((label(k), label(v.as_str().ok_or(INVALID)?))))
        .collect()
}

fn parse(data: &Value, legacy: bool) -> Result<Home, &'static str> {
    let mut home = Home {
        current: label(data["context"].as_str().ok_or(INVALID)?),
        legacy,
        machines: data["machineChecks"] == true,
        harnesses: names(&data["harnesses"]),
        ..Default::default()
    };
    let contexts = if legacy {
        std::slice::from_ref(data)
    } else {
        if data["version"] != 1 {
            return Err(INVALID);
        }
        data["contexts"].as_array().ok_or(INVALID)?.as_slice()
    };
    for c in contexts {
        let key = c["context"].as_str().ok_or(INVALID)?;
        if key.is_empty() || label(key) != key || home.scopes.contains_key(key) {
            return Err(INVALID);
        }
        let mut scope = Scope {
            projects: names(&c["projects"]),
            missing: map(&c["missingMcpProfiles"])?,
            ..Default::default()
        };
        for (i, k) in KINDS.iter().enumerate() {
            if !c["enabled"][*k].is_object() && (!legacy || i < 2) {
                return Err(INVALID);
            }
            scope.enabled[i] = map(&c["enabled"][*k])?;
            scope.excluded[i] = map(&c["excluded"][*k])?;
        }
        home.scopes.insert(key.into(), scope);
    }
    if !home.scopes.contains_key(&home.current) {
        return Err(INVALID);
    }
    for (kind, out, keys) in [
        (
            "plugins",
            &mut home.plugins,
            &[
                ("source", "Source"),
                ("version", "Version"),
                ("repo", "Repository"),
            ][..],
        ),
        (
            "agents",
            &mut home.agents,
            &[("role", "Role"), ("summary", "Responsibility")][..],
        ),
    ] {
        for (key, v) in data[kind].as_object().into_iter().flatten() {
            let mut fields = Vec::new();
            for &(id, title) in keys {
                if let Some(value) = v[id].as_str().filter(|v| !v.is_empty()) {
                    fields.push((title.to_string(), label(value)));
                }
            }
            let revs = names(&v["revisions"]);
            if !revs.is_empty() {
                fields.push((
                    "Pinned revision".into(),
                    revs.iter()
                        .map(|r| r.chars().take(10).collect::<String>())
                        .collect::<Vec<_>>()
                        .join(", "),
                ));
            }
            if v["source"] == "github" {
                let review = v["reviewChanges"]
                    .as_u64()
                    .map(|n| format!("{} in saved report", count(n as usize, "change")))
                    .unwrap_or_else(|| "No matching report".into());
                fields.push(("Updates".into(), review));
            }
            out.insert(
                label(key),
                Metadata {
                    fields,
                    unavailable: v["available"] == false,
                    skills: names(&v["skills"]),
                    summaries: map(&v["summaries"])?,
                },
            );
        }
    }
    Ok(home)
}

pub(crate) fn collect_home(q: &dyn Query, context: Option<&str>) -> Report {
    let mut args = vec!["overview"];
    if let Some(name) = context {
        args.extend(["--context", name]);
    }
    let home = match q.json(&args) {
        Ok(data) => parse(&data, false)?,
        Err(Error::Arguments) => {
            args[0] = "capabilities";
            let data = match q.json(&args) {
                Err(Error::Arguments) => {
                    args.insert(1, "resolve");
                    q.json(&args)
                }
                result => result,
            }
            .map_err(Error::message)?;
            parse(&data, true)?
        }
        Err(e) => return Err(e.message()),
    };
    Ok(home.groups())
}

pub(crate) fn project_name(key: &str) -> String {
    let name = key.rsplit('/').next().unwrap_or(key);
    let mut chars = name.chars();
    match chars.next() {
        Some(first) => format!("{}{}", first.to_uppercase(), chars.as_str()),
        None => String::new(),
    }
}

pub(crate) fn harness(name: &str) -> &str {
    match name {
        "codex" => "Codex",
        "claude" => "Claude Code",
        "opencode" => "OpenCode",
        "agy" => "Antigravity",
        other => other,
    }
}

impl Home {
    pub(crate) fn select(groups: &mut Vec<Group>, key: &str) {
        let Some(g) = groups.first_mut() else { return };
        if !g
            .home
            .as_ref()
            .is_some_and(|h| h.current != key && h.scopes.contains_key(key))
        {
            return;
        }
        let mut home = g.home.take().unwrap();
        home.current = key.to_owned();
        *groups = home.groups();
    }

    fn groups(self) -> Vec<Group> {
        let mut contexts = Group::new("Contexts");
        let mut plugins = Group::new("Plugins");
        let mut agents = Group::new("Agents");
        let mut servers = Group::new("MCP Servers");
        let mut diagnostics = Group::new("Diagnostics");
        let mut context_keys = self.scopes.keys().collect::<Vec<_>>();
        context_keys.sort_by_key(|s| *s != "global");
        for key in context_keys {
            let scope = &self.scopes[key];
            let sub = if key == "global" {
                "All projects".into()
            } else if let Some((parent, _)) = key.rsplit_once('/') {
                parent.to_owned()
            } else {
                count(scope.projects.len(), "folder")
            };
            let mut row = Item::new(
                project_name(key),
                sub,
                if key == &self.current { "Selected" } else { "" },
                Neutral,
            );
            row.key = key.clone();
            for path in &scope.projects {
                row.field("Project", path);
            }
            contexts.items.push(row);
        }
        if self.legacy {
            contexts.note =
                Some("Update Agent Home for all contexts, instructions and local checks.");
        }
        let current = &self.current;
        let scope = &self.scopes[current];
        let mut catalog = self
            .plugins
            .keys()
            .chain(scope.enabled[0].keys())
            .chain(scope.excluded[0].keys())
            .cloned()
            .collect::<std::collections::BTreeSet<_>>();
        let mut skills = BTreeMap::<String, Vec<(&String, &String, bool)>>::new();
        for (values, excluded) in [(&scope.enabled[1], false), (&scope.excluded[1], true)] {
            for (id, origin) in values {
                let key = id.split_once(':').map_or("Standalone", |p| p.0).to_string();
                catalog.insert(key.clone());
                skills.entry(key).or_default().push((id, origin, excluded));
            }
        }
        for key in catalog {
            let meta = self.plugins.get(&key);
            let origin = scope.enabled[0].get(&key);
            let members = skills.remove(&key).unwrap_or_default();
            let n = members.iter().filter(|m| !m.2).count();
            let (status, tone) = if meta.is_some_and(|m| m.unavailable) {
                ("Unavailable", Alert)
            } else if origin.is_some() {
                ("Enabled", Good)
            } else if n > 0 {
                ("Partial", Neutral)
            } else if scope.excluded[0].contains_key(&key) {
                ("Excluded", Neutral)
            } else {
                ("Inactive", Neutral)
            };
            let mut row = Item::new(&key, count(n, "skill"), status, tone);
            if let Some(origin) = origin {
                row.field("Enabled by", origin);
            }
            if let Some(origin) = scope.excluded[0].get(&key) {
                row.field("Excluded by", origin);
            }
            if let Some(meta) = meta {
                row.fields.extend(meta.fields.clone());
            }
            let scopes = self
                .scopes
                .iter()
                .filter(|(_, s)| s.enabled[0].contains_key(&key))
                .map(|(k, _)| k.clone())
                .collect::<Vec<_>>();
            if !scopes.is_empty() {
                row.field(
                    "Enabled in",
                    if scopes.len() == self.scopes.len() && !self.legacy {
                        "All contexts".into()
                    } else {
                        scopes.join(", ")
                    },
                );
            }
            for (id, origin, excluded) in members {
                let mut skill = Item::new(
                    id.split_once(':').map_or(id.as_str(), |p| p.1),
                    origin,
                    if excluded { "Excluded" } else { "Enabled" },
                    if excluded { Neutral } else { Good },
                );
                skill.key = id.clone();
                row.members.push(skill);
            }
            if let Some(meta) = meta {
                for id in &meta.skills {
                    if !scope.enabled[1].contains_key(id) && !scope.excluded[1].contains_key(id) {
                        let mut skill = Item::new(
                            id.split_once(':').map_or(id.as_str(), |p| p.1),
                            current,
                            "Inactive",
                            Neutral,
                        );
                        skill.key = id.clone();
                        row.members.push(skill);
                    }
                }
            }
            if let Some(meta) = meta {
                for skill in &mut row.members {
                    if let Some(summary) = meta.summaries.get(&skill.key) {
                        skill.field("Description", summary);
                    }
                }
            }
            if tone == Alert {
                diagnostics.items.push(Item::new(
                    &key,
                    "Linked plugin folder missing",
                    "Review",
                    Alert,
                ));
            }
            plugins.items.push(row);
        }
        plugins
            .items
            .sort_by_key(|i| matches!(i.status.as_str(), "Inactive" | "Excluded"));
        for (index, group) in [(2, &mut agents), (3, &mut servers)] {
            for (excluded, values) in [
                (false, &scope.enabled[index]),
                (true, &scope.excluded[index]),
            ] {
                for (id, origin) in values {
                    let meta = (index == 2).then(|| self.agents.get(id)).flatten();
                    let unavailable = meta.is_some_and(|m| m.unavailable);
                    let mut row = Item::new(
                        id,
                        origin,
                        if excluded {
                            "Excluded"
                        } else if unavailable {
                            "Unavailable"
                        } else {
                            "Selected"
                        },
                        if unavailable { Alert } else { Neutral },
                    );
                    row.field(
                        if excluded {
                            "Excluded by"
                        } else {
                            "Selected by"
                        },
                        origin,
                    );
                    if let Some(meta) = meta {
                        row.fields.extend(meta.fields.clone());
                    }
                    if index == 2 {
                        if let Some((plugin, name)) = id.split_once(':') {
                            row.title = name.into();
                            row.field("Plugin", plugin);
                        }
                        if unavailable {
                            diagnostics.items.push(Item::new(
                                id,
                                "Profile file unavailable",
                                "Review",
                                Alert,
                            ));
                        }
                    } else {
                        if let Some((service, profile)) = id.split_once(':') {
                            row.title = service.into();
                            row.field("Profile", profile);
                        }
                        row.field("Gateway connection", "Not checked");
                        if origin == "mcpMachines" {
                            row.field("Restriction", "Not selected on this machine");
                        }
                    }
                    row.field("Context", current);
                    group.items.push(row);
                }
            }
        }
        // Keep profiles discoverable even when the launch directory resolves to global.
        for (id, meta) in &self.agents {
            if scope.enabled[2].contains_key(id) || scope.excluded[2].contains_key(id) {
                continue;
            }
            let mut item = Item::new(id, "Other contexts", "Inactive", Neutral);
            if let Some((plugin, name)) = id.split_once(':') {
                item.title = name.to_string();
                item.field("Plugin", plugin);
            }
            item.fields.extend(meta.fields.clone());
            let mut roots = std::collections::BTreeSet::new();
            for s in self.scopes.values() {
                if let Some(origin) = s.enabled[2].get(id) {
                    roots.insert(origin.clone());
                }
            }
            if roots.is_empty() {
                item.subtitle = "Not selected".into();
            }
            for origin in roots {
                item.field("Available in", origin);
            }
            agents.items.push(item);
        }
        for (id, origin) in &scope.missing {
            let mut item = Item::new(id, "Missing MCP profile", "Review", Alert);
            item.field("Selected by", origin);
            diagnostics.items.push(item);
        }
        if !self.legacy {
            let mut local = Item::new(
                "Local integrations",
                format!("{} configured", self.harnesses.len()),
                "On demand",
                Neutral,
            );
            local.key = "\0installation".into();
            for id in &self.harnesses {
                local.field(harness(id), "Not checked");
            }
            diagnostics.items.insert(0, local);
            if self.machines {
                let mut machines = Item::new("Machine comparison", "Via SSH", "On demand", Neutral);
                machines.key = "\0machines".into();
                diagnostics.items.insert(1, machines);
            }
        }
        contexts.home = Some(self);
        vec![contexts, plugins, agents, servers, diagnostics]
    }
}

impl Scope {
    pub(crate) fn changes(&self, base: &Self, i: usize) -> Vec<(String, String)> {
        let ids = self.enabled[i]
            .keys()
            .chain(self.excluded[i].keys())
            .chain(base.enabled[i].keys())
            .chain(base.excluded[i].keys())
            .collect::<std::collections::BTreeSet<_>>();
        ids.into_iter()
            .filter_map(|id| {
                let old = (base.enabled[i].get(id), base.excluded[i].get(id));
                let new = (self.enabled[i].get(id), self.excluded[i].get(id));
                if old == new {
                    return None;
                }
                let change = match (old, new) {
                    ((Some(a), _), (Some(b), _)) => format!("{a} → {b}"),
                    (_, (Some(origin), _)) => format!("Added · {origin}"),
                    (_, (_, Some(origin))) => format!("Excluded · {origin}"),
                    ((Some(_), _), _) => "Removed".into(),
                    _ => "Exclusion lifted".into(),
                };
                Some((id.clone(), change))
            })
            .collect()
    }
}
