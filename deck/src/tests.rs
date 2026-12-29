use crate::{
    command::{Error, Query},
    demo::Demo,
    model::{Group, Tone, Tool},
    reports::collect,
};
use serde_json::{Value, json};
use std::sync::atomic::{AtomicUsize, Ordering};

struct Stub<F>(F);
impl<F: Fn(&[&str]) -> Result<Value, Error> + Sync> Query for Stub<F> {
    fn json(&self, args: &[&str]) -> Result<Value, Error> {
        (self.0)(args)
    }
}

fn from_data(tool: Tool, data: Value) -> Vec<Group> {
    collect(tool, &Stub(|_: &[&str]| Ok(data.clone())), None).unwrap()
}

#[test]
fn sample_covers_every_section() {
    for tool in Tool::ALL {
        let groups = collect(tool, &Demo, None).unwrap();
        assert!(groups.iter().all(|g| !g.items.is_empty()));
    }
}

#[test]
fn fleet_machine_icons_use_the_report_and_recognize_offline_macbooks() {
    let groups = collect(Tool::Fleet, &Demo, None).unwrap();
    let machines = &groups[0].items;
    assert_eq!(machines[0].machine_icon(), "laptop");
    assert_eq!(machines[1].machine_icon(), "Machines");
    assert_eq!(machines[2].machine_icon(), "Machines");
    assert!(
        machines
            .iter()
            .filter(|m| m.archived)
            .all(|m| m.machine_icon() == "server")
    );
    let offline = |name| crate::model::Item::new(name, "macOS · arm64", "Offline", Tone::Neutral);
    assert_eq!(offline("macbook").machine_icon(), "laptop");
    assert_eq!(offline("MacBook-Pro").machine_icon(), "laptop");
    assert_eq!(offline("mac-mini").machine_icon(), "Machines");
}

#[test]
fn managed_cloud_icons_follow_the_provider_in_every_phase() {
    for provider in ["openai", "anthropic"] {
        for phase in ["running", "cleanup_pending", "archived"] {
            let q = Stub(|args: &[&str]| match args {
                ["status", "--json"] => Ok(json!({"version":1,"status":"ok","data":{
                    "machines":{"worker":{"phase":phase,"provider":provider}},"jobs":{}
                }})),
                _ => Err(Error::Unavailable),
            });
            let groups = collect(Tool::Fleet, &q, None).unwrap();
            assert_eq!(groups[0].items[0].machine_icon(), "server");
        }
    }
}

#[test]
fn fleet_load_and_job_order() {
    let groups = collect(Tool::Fleet, &Demo, None).unwrap();
    let machines = &groups[0].items;
    assert_eq!(machines[0].status, "Ready");
    assert_eq!(machines[1].status, "Busy");
    assert_eq!(machines[3].status, "Offline");
    assert!(machines[3].meters.is_empty());
    assert_eq!(machines[0].meters[1].fraction, 19.5 / 32.);
    assert_eq!(groups[2].items[0].title, "integration");
}

#[test]
fn fleet_groups_show_ordered_members_and_task_routes_even_without_readings() {
    let groups = collect(Tool::Fleet, &Demo, None).unwrap();
    let pools = &groups[1];
    assert_eq!(pools.label, "Machine Groups");
    assert!(pools.note.is_none());
    let linux = pools.items.iter().find(|i| i.key == "Linux").unwrap();
    assert_eq!(linux.machine_keys, ["Boreal", "Cirrus", "Ember"]);
    assert_eq!(linux.status, "Capacity");
    assert_eq!(linux.fields[0].1, "audit, build, tests");
    assert!(
        pools
            .items
            .iter()
            .any(|i| i.key == "Cloud" && i.machine_keys.is_empty())
    );
    assert!(
        pools
            .items
            .iter()
            .any(|i| i.key == "Local" && i.machine_keys.iter().any(|name| name == "Drift"))
    );
}

#[test]
fn fleet_groups_fail_independently_of_machine_and_job_reads() {
    let q = Stub(|args: &[&str]| match args {
        ["pool", "list", "--json"] => Err(Error::Arguments),
        _ => Demo.json(args),
    });
    let groups = collect(Tool::Fleet, &q, None).unwrap();
    assert!(groups[1].note.is_some() && groups[1].items.is_empty());
    assert_eq!(groups[0].items.len(), 7);
    assert_eq!(groups[2].items.len(), 3);
    let q = Stub(|args: &[&str]| match args {
        ["pool", "list", "--json"] => Ok(json!({"version":1,"status":"ok","data":{"pools":{
            "bad":{"members":[1]}, "good":{"members":["unobserved"],"strategy":"priority"}
        }}})),
        _ => Err(Error::Unavailable),
    });
    let groups = collect(Tool::Fleet, &q, None).unwrap();
    assert!(groups[1].note.is_some());
    assert_eq!(groups[1].items.len(), 1);
    assert_eq!(groups[1].items[0].machine_keys, ["unobserved"]);
}

#[test]
fn jobs_show_executor_activity_when_the_manager_is_empty_or_offline() {
    for offline in [false, true] {
        let q = Stub(|args: &[&str]| match args {
            ["status", "--json"] if offline => Err(Error::Unavailable),
            ["status", "--json"] => Ok(json!({"version":1,"status":"ok","data":{"jobs":{}}})),
            _ => Demo.json(args),
        });
        let groups = collect(Tool::Fleet, &q, None).unwrap();
        let jobs = &groups[2];
        assert_eq!(jobs.note.is_some(), offline);
        assert!(jobs.items.is_empty());
        let activity = jobs.overview.as_ref().unwrap();
        assert_eq!(activity.subtitle, "9 slots in use");
        assert_eq!(activity.status, "4 of 5 reporting");
        assert_eq!(
            activity.machine_keys,
            ["Ember", "Boreal", "Aurora", "Cirrus", "Drift"]
        );
    }
}

#[test]
fn jobs_distinguish_zero_from_missing_readings() {
    for verified in [true, false] {
        let q = Stub(|args: &[&str]| {
            let mut answer = Demo.json(args)?;
            if args[0] == "inspect" {
                answer["data"]["environment_matches"] = json!(verified);
                answer["data"]["heavy_jobs"] = if verified { json!(0) } else { json!(9) };
            }
            Ok(answer)
        });
        let groups = collect(Tool::Fleet, &q, None).unwrap();
        let jobs = &groups[2];
        assert_eq!(jobs.items.len(), 3);
        assert_eq!(
            jobs.overview.as_ref().unwrap().subtitle,
            if verified {
                "0 slots in use"
            } else {
                "No verified readings"
            }
        );
    }
}

#[test]
fn fleet_requires_identity_and_complete_data() {
    for (field, value, status) in [
        ("environment_matches", json!(false), "Unverified"),
        ("available_gib", json!(33), "Incomplete"),
        ("disk_free_gib", Value::Null, "Incomplete"),
        ("cores", json!(0), "Incomplete"),
        ("machine", json!("Other"), "Offline"),
    ] {
        let query = Stub(|args: &[&str]| {
            let mut answer = Demo.json(args)?;
            if args[0] == "inspect" {
                answer["data"][field] = value.clone();
            }
            Ok(answer)
        });
        let result = collect(Tool::Fleet, &query, None).unwrap();
        let row = &result[0].items[0];
        assert_eq!(row.status, status);
        if matches!(status, "Unverified" | "Offline") {
            assert!(row.meters.is_empty());
        }
    }
}

#[test]
fn managed_history_survives_missing_jobs_and_skips_zero_dates() {
    let q = Stub(|args: &[&str]| match args {
        ["status", "--json"] => Ok(json!({"version":1,"status":"partial","data":{
            "machines":{
                "Aurora":{"phase":"cleanup_pending"},
                "pending":{"phase":"cleanup_pending","observedAt":"0001-01-01T00:00:00Z"},
                "retired":{"reason":"archived"},
                "draining":{"phase":"draining"},
                "worker":{"phase":"ready"}
            }
        }})),
        _ => Demo.json(args),
    });
    let groups = collect(Tool::Fleet, &q, None).unwrap();
    let machines = &groups[0].items;
    assert_eq!(machines.len(), 9);
    assert_eq!(machines[0].status, "Ready");
    let archived: Vec<_> = machines.iter().filter(|i| i.archived).collect();
    assert_eq!(archived.len(), 2);
    assert_eq!(archived[0].key, "pending");
    assert_eq!(archived[1].key, "retired");
    assert!(
        !archived[0]
            .fields
            .iter()
            .any(|(key, _)| key == "Last observed")
    );
    assert!(groups[2].note.is_some());
    assert_eq!(groups[2].overview.as_ref().unwrap().machine_keys.len(), 5);
}

#[test]
fn fleet_keeps_managed_phase_when_inventory_fails() {
    let q = Stub(|args: &[&str]| match args {
        ["list", "--json"] => Err(Error::Unavailable),
        ["status", "--json"] => Ok(json!({"version":1,"status":"partial","data":{
            "machines":{"worker":{"phase":"running","provider":"test"}},"jobs":{}
        }})),
        ["pool", "list", "--json"] => Err(Error::Arguments),
        _ => panic!("Unexpected command"),
    });
    let groups = collect(Tool::Fleet, &q, None).unwrap();
    assert_eq!(groups[0].items[0].status, "running");
    assert!(groups.iter().all(|g| g.note.is_some()));
}

#[test]
fn machine_names_cannot_inject_options_or_commands() {
    let probes = AtomicUsize::new(0);
    let query = Stub(|args: &[&str]| match args {
        ["list", "--json"] => Ok(json!({"version":1,"data":{"machines":{
            "--help":{}, "one; echo":{}, "machine /name":{}, "safe-1":{}
        }}})),
        ["inspect", name, "--json"] => {
            probes.fetch_add(1, Ordering::SeqCst);
            assert_eq!(*name, "safe-1");
            Err(Error::Unavailable)
        }
        _ => Err(Error::Timeout),
    });
    let result = collect(Tool::Fleet, &query, None).unwrap();
    assert_eq!(probes.load(Ordering::SeqCst), 1);
    assert_eq!(result[0].items.len(), 4);
    assert!(result[2].note.is_some());
}

#[test]
fn home_uses_resolve_fallback_only_for_unsupported_syntax() {
    let calls = AtomicUsize::new(0);
    let query = Stub(|args: &[&str]| match calls.fetch_add(1, Ordering::SeqCst) {
        0 => {
            assert_eq!(args, ["overview", "--context", "global"]);
            Err(Error::Arguments)
        }
        1 => {
            assert_eq!(args, ["capabilities", "--context", "global"]);
            Err(Error::Arguments)
        }
        2 => {
            assert_eq!(args, ["capabilities", "resolve", "--context", "global"]);
            Demo.json(args)
        }
        _ => panic!("Unexpected fallback"),
    });
    let result = collect(Tool::Home, &query, Some("global")).unwrap();
    assert_eq!(calls.load(Ordering::SeqCst), 3);
    assert_eq!(result[1].items[1].subtitle, "1 skill");
    assert_eq!(result[1].items[0].subtitle, "3 skills");
    let unavailable = Stub(|args: &[&str]| {
        assert_eq!(args, ["overview"]);
        Err(Error::Timeout)
    });
    assert_eq!(
        collect(Tool::Home, &unavailable, None).unwrap_err(),
        Error::Timeout.message()
    );
}

#[test]
fn account_health_survives_expiry_without_leaking_targets() {
    let mut data = Demo.json(&["--alerts", "--json"]).unwrap();
    data["pools"]["Studio"]["accounts"]["codex-1"] = json!({
        "status":"active","tokenExpired":true,"email":"private@example.org","target":"secret-id"
    });
    data["incomplete"] = json!(["Studio"]);
    data["quotas"]["codex-2"]["windows"]["Session"]["state"] = json!("stale");
    data["alerts"][0]["account"] = json!("private@example.org");
    let report = from_data(Tool::Cpa, data);
    let studio = report[0]
        .items
        .iter()
        .find(|p| p.title == "Studio")
        .unwrap();
    let sandbox = report[0]
        .items
        .iter()
        .find(|p| p.title == "Sandbox")
        .unwrap();
    let shared = studio
        .members
        .iter()
        .find(|m| m.title == "codex-1")
        .unwrap();
    assert_eq!(shared.status, "active · expired");
    assert_eq!(shared.tone, Tone::Alert);
    let other = sandbox
        .members
        .iter()
        .find(|m| m.title == "codex-1")
        .unwrap();
    assert_eq!(other.status, "18.8% left");
    assert_eq!(other.meters[0].value, shared.meters[0].value);
    assert!(
        sandbox
            .members
            .iter()
            .find(|m| m.title == "codex-2")
            .unwrap()
            .meters
            .is_empty()
    );
    assert!(report.iter().all(|g| g.note.is_some()));
    assert_eq!(report[1].items[0].title, "Private");
    let printable = format!("{report:?}");
    assert!(!printable.contains("private@example.org"));
    assert!(!printable.contains("secret-id"));
}

#[test]
fn cpa_lowest_observed_quota_sets_severity() {
    let mut data = Demo.json(&["--alerts", "--json"]).unwrap();
    data["pools"]["Sandbox"]["accounts"]
        .as_object_mut()
        .unwrap()
        .remove("codex-1");
    let report = from_data(Tool::Cpa, data);
    let pools = &report[0].items;
    assert_eq!(report.len(), 2);
    assert_eq!(report[0].label, "Pools");
    assert_eq!(report[1].label, "Alerts");
    let sandbox = pools.iter().find(|p| p.title == "Sandbox").unwrap();
    let studio = pools.iter().find(|p| p.title == "Studio").unwrap();
    assert_eq!(sandbox.subtitle, "1 account");
    assert_eq!(studio.subtitle, "2 accounts");
    assert_eq!(
        studio
            .members
            .iter()
            .find(|m| m.title == "claude-1")
            .unwrap()
            .status,
        "42.1% left"
    );
    assert_eq!(sandbox.members[0].tone, Tone::Bad);
    assert_eq!(sandbox.members[0].title, "codex-2");
}

#[test]
fn membership_without_quota_and_alert_scope() {
    let mut data = Demo.json(&["--alerts", "--json"]).unwrap();
    data["pools"]["Sandbox"]["accounts"]["new"] = json!({"status":"active"});
    data["pools"]["Empty"] = json!({"accounts":{}});
    data["quotas"]["orphan"] = json!({"pools":["Sandbox"],"windows":{}});
    data["alerts"] = json!([{"account":"codex-1","kind":"quota"},{"account":"codex-2","pool":"Sandbox","kind":"quota"},{"account":"unknown","kind":"health"}]);
    let groups = from_data(Tool::Cpa, data);
    let sandbox = groups[0]
        .items
        .iter()
        .find(|p| p.title == "Sandbox")
        .unwrap();
    assert_eq!(
        sandbox
            .members
            .iter()
            .find(|m| m.title == "new")
            .unwrap()
            .status,
        "No reading"
    );
    assert!(!sandbox.members.iter().any(|m| m.title == "orphan"));
    assert!(
        groups[0]
            .items
            .iter()
            .find(|p| p.title == "Empty")
            .unwrap()
            .members
            .is_empty()
    );
    assert_eq!(groups[1].items[0].pools, ["Sandbox", "Studio"]);
    assert_eq!(groups[1].items[1].pools, ["Sandbox"]);
    assert!(groups[1].items[2].pools.is_empty());
}

#[test]
fn display_normalizes_fractional_timestamps_before_local_conversion() {
    let query = Stub(|args: &[&str]| {
        let mut data = Demo.json(args)?;
        if args[0] == "inspect" {
            data["data"]["observedAt"] = json!("2026-03-20T00:32:08.123456+01:00");
        }
        Ok(data)
    });
    let report = collect(Tool::Fleet, &query, None).unwrap();
    assert_eq!(
        report[0].items[0].fields.last().unwrap().1,
        crate::clock::timestamp("2026-03-19T23:32:08.123456Z").unwrap()
    );
}

#[test]
fn unexpected_cli_formats_fail_closed() {
    for tool in Tool::ALL {
        assert!(collect(tool, &Stub(|_: &[&str]| Ok(json!({}))), None).is_err());
    }
}

#[test]
#[ignore = "queries installed tools and configured services"]
fn live_installed_tools() {
    let workspace = std::env::current_dir().unwrap();
    let mut found = 0;
    for tool in Tool::ALL {
        let Some(mut program) = crate::command::Program::discover(tool, workspace.clone()) else {
            continue;
        };
        program.job_details = tool == Tool::Fleet;
        let report = collect(tool, &program, None)
            .unwrap_or_else(|message| panic!("{} failed. {message}", tool.label()));
        assert!(!report.is_empty());
        if tool == Tool::Fleet {
            println!("Machine groups reported: {}", report[1].items.len());
            for machine in report[0].items.iter().filter(|m| m.occupied.is_some()) {
                println!(
                    "Executor: {} occupied, {} identified",
                    machine.occupied.unwrap(),
                    machine.running.len()
                );
            }
            if let Some(activity) = &report[2].overview {
                println!(
                    "Jobs: {} · {} · {} managed",
                    activity.subtitle,
                    activity.status,
                    report[2].items.len()
                );
            }
        }
        if tool == Tool::Cpa {
            let accounts = report[0]
                .items
                .iter()
                .flat_map(|p| &p.members)
                .collect::<Vec<_>>();
            let resolved = accounts
                .iter()
                .filter(|m| m.display_name().contains('@') && !m.display_name().contains('…'))
                .count();
            println!("Full email matches {resolved}/{}", accounts.len());
        }
        for group in &report {
            for item in group
                .items
                .iter()
                .flat_map(|i| std::iter::once(i).chain(&i.members))
            {
                assert!(item.pools.iter().all(|name| !name.contains('@')));
                for meter in &item.meters {
                    assert!((0.0..=1.0).contains(&meter.fraction));
                }
                for field in [&item.title, &item.subtitle, &item.status] {
                    assert!(!field.contains('@'));
                }
                for (key, value) in &item.fields {
                    assert!(!key.contains('@') && !value.contains('@'));
                }
            }
        }
        println!("{} returned {} sections", tool.label(), report.len());
        found += 1;
    }
    assert!(found > 0, "No supported commands found");
}

#[test]
fn cpa_icons_addresses_and_alerts_use_the_same_membership() {
    let groups = collect(Tool::Cpa, &Demo, None).unwrap();
    let pool = groups[0]
        .items
        .iter()
        .find(|p| p.title == "Studio")
        .unwrap();
    let claude = pool.members.iter().find(|m| m.key == "claude-1").unwrap();
    assert_eq!(claude.provider_name(), "Claude");
    assert_eq!(claude.display_name(), "jules@example.org");
    let shared = groups[1]
        .items
        .iter()
        .find(|m| m.title == "codex-1")
        .unwrap();
    assert_eq!(shared.provider_name(), "ChatGPT");
    assert_eq!(shared.display_name(), "alex@example.com");
    assert!(!format!("{groups:?}").contains('@'));
}

#[test]
fn ambiguous_inventory_never_guesses_an_address_by_number() {
    struct Ambiguous;
    impl Query for Ambiguous {
        fn json(&self, args: &[&str]) -> Result<Value, Error> {
            Demo.json(args)
        }
        fn inventory(&self, pool: &str) -> Option<Value> {
            if pool != "Studio" {
                return None;
            }
            Some(json!({"pools":{"Studio":{"providers":{
                "codex":[{"identity":1,"email":"avery@example.com"},{"identity":2,"email":"alex@example.com"}],
                "claude":[{"email":"jules@example.org\nsecret"}]}}}}))
        }
    }
    let report = collect(Tool::Cpa, &Ambiguous, None).unwrap();
    assert!(
        report[0]
            .items
            .iter()
            .flat_map(|p| &p.members)
            .all(|m| m.display_name().contains('…'))
    );
    assert!(
        report[1]
            .items
            .iter()
            .all(|i| i.display_name().contains('…'))
    );
}

#[test]
fn jobs_require_matching_identity_and_never_ingest_command_lines() {
    struct Details(bool);
    impl Query for Details {
        fn json(&self, args: &[&str]) -> Result<Value, Error> {
            Demo.json(args)
        }
        fn running(&self, name: &str) -> Option<Value> {
            assert!(matches!(name, "Aurora" | "Boreal" | "Ember"));
            let identity = if self.0 { name } else { "another-machine" };
            Some(
                json!({"version":1,"machine":name, "environment":identity, "host":name, "jobs":[
                    {"pid":17,"program":"bun","action":"test","directory":"/private/path","argv":["private"],"elapsed":"02:01"},
                    {"pid":17,"program":"bun","elapsed":"02:01"},
                    {"pid":18,"program":"unsafe --private","elapsed":"02:00"},
                    {"pid":0,"program":"node","elapsed":"00:01"}
                ]}),
            )
        }
    }
    let report = collect(Tool::Fleet, &Details(true), None).unwrap();
    let tasks = &report[0].items[0].running;
    assert_eq!(tasks.len(), 1);
    assert_eq!(tasks[0].command, "bun test");
    assert_eq!(tasks[0].pid, 17);
    assert_eq!(tasks[0].directory, None);
    assert!(!format!("{tasks:?}").contains("private"));
    let mismatch = collect(Tool::Fleet, &Details(false), None).unwrap();
    assert!(mismatch[0].items.iter().all(|m| m.running.is_empty()));
    assert_eq!(mismatch[0].items[0].occupied, Some(2));
}

#[test]
fn legacy_archives_require_a_matching_idle_set() {
    let status = json!({"version":1,"status":"ok","data":{"jobs":{},"mesh":{"links":{}},"machines":{
        "one":{"phase":"cleanup_pending","reason":"archived","managed":true,"provider":"openai","environmentId":"","externalId":"a"},
        "two":{"phase":"cleanup_pending","reason":"archived","managed":true,"provider":"anthropic","environmentId":"env","externalId":"b"}
    }}});
    let report = json!({"version":1,"status":"cleanup_pending","data":{"cleanupPending":2,"cases":[
        {"provider":"anthropic","hasEnvironment":true,"archived":true,"released":false,"blocker":"release_proof_missing"},
        {"provider":"openai","hasEnvironment":false,"archived":true,"released":false,"blocker":"identity_incomplete"}
    ]}});
    let check = |snapshot: &Value, releases: &Value| {
        let q = Stub(|args: &[&str]| match args {
            ["status", "--json"] => Ok(snapshot.clone()),
            ["operation", "releases", "--json"] => Ok(releases.clone()),
            _ => Err(Error::Unavailable),
        });
        collect(Tool::Fleet, &q, None).unwrap()[0]
            .items
            .iter()
            .filter(|i| i.release_unverified)
            .count()
    };
    assert_eq!(check(&status, &report), 2);
    for blocker in [
        "machine_busy",
        "links_pending",
        "check_not_due",
        "identity_ambiguous",
    ] {
        let mut mixed = report.clone();
        mixed["data"]["cases"][0]["blocker"] = json!(blocker);
        assert_eq!(check(&status, &mixed), 0);
    }
    let mut changed = status.clone();
    changed["data"]["machines"]["one"]["externalId"] = json!("b");
    changed["data"]["machines"]["one"]["provider"] = json!("anthropic");
    assert_eq!(check(&changed, &report), 0);
    let mut busy = status.clone();
    busy["data"]["jobs"]["task"] = json!({"status":"running","name":"one"});
    assert_eq!(check(&busy, &report), 0);
    let mut native = status;
    native["data"]["machines"]["two"]["releaseState"] = json!("cleanup_pending");
    native["data"]["machines"]["one"]["releaseState"] = json!("archived_unverified");
    native["data"]["machines"]["one"]["releaseBlocker"] = json!("identity_incomplete");
    assert_eq!(check(&native, &report), 1);
}

#[test]
#[ignore = "reads the installed Fleet CLI"]
fn live_fleet_archive_summary() {
    let program =
        crate::command::Program::discover(Tool::Fleet, std::env::current_dir().unwrap()).unwrap();
    let groups = collect(Tool::Fleet, &program, None).unwrap();
    let machines = &groups[0].items;
    for icon in ["laptop", "Machines", "server"] {
        let count = machines.iter().filter(|m| m.machine_icon() == icon).count();
        println!("{icon}: {count}");
    }
    let unverified = machines.iter().filter(|m| m.release_unverified).count();
    let archived = machines.iter().filter(|m| m.archived).count();
    assert!(
        machines
            .iter()
            .filter(|m| m.release_unverified)
            .all(|m| m.archived && m.slots.is_none())
    );
    println!(
        "Fleet: {} active, {archived} archived, {unverified} unverified",
        machines.len() - archived
    );
}

#[test]
fn context_selection_and_comparison_keep_origins_and_exclusions() {
    use crate::reports::home::Home;
    let mut groups = collect(Tool::Home, &Demo, None).unwrap();
    let home = groups[0].home.as_ref().unwrap();
    let here = &home.scopes["studio/client"];
    let base = &home.scopes["studio"];
    assert_eq!(
        here.changes(base, 0),
        [("notes".into(), "Added · studio/client".into())]
    );
    assert!(
        here.changes(base, 1)
            .contains(&("notes:publish".into(), "Excluded · studio".into()))
    );
    assert_eq!(here.changes(base, 3).len(), 1);
    assert_eq!(
        groups[1]
            .items
            .iter()
            .find(|i| i.key == "notes")
            .unwrap()
            .members
            .len(),
        2
    );
    Home::select(&mut groups, "global");
    assert_eq!(
        groups[2]
            .items
            .iter()
            .filter(|i| i.status == "Selected")
            .count(),
        1
    );
    assert!(groups[2].items.iter().any(|i| i.status == "Inactive"));
    assert_eq!(groups[3].items.len(), 1);
    assert_eq!(
        groups[1]
            .items
            .iter()
            .find(|i| i.key == "notes")
            .unwrap()
            .status,
        "Inactive"
    );
    Home::select(&mut groups, "unknown");
    assert_eq!(groups[0].home.as_ref().unwrap().current, "global");
}

#[test]
fn snapshot_does_not_expose_connector_settings_or_ignore_missing_profiles() {
    let mut data = Demo.json(&["overview"]).unwrap();
    data["plugins"]["notes"]["headers"] = json!({"Authorization":"forbidden"});
    data["contexts"][2]["missingMcpProfiles"] = json!({"analytics":"studio/client"});
    data["contexts"][2]["enabled"]["skills"]["standalone"] = json!("global");
    let report = from_data(Tool::Home, data);
    assert!(!format!("{report:?}").contains("forbidden"));
    assert!(report[1].items.iter().any(|i| i.title == "Standalone"));
    assert!(
        report[4]
            .items
            .iter()
            .any(|i| i.title == "analytics" && i.tone == Tone::Alert)
    );
}

#[test]
#[ignore = "queries local Agent Home configuration"]
fn live_agent_home_overview() {
    let program =
        crate::command::Program::discover(Tool::Home, std::env::current_dir().unwrap()).unwrap();
    let mut groups = collect(Tool::Home, &program, None).unwrap();
    let home = groups[0].home.as_ref().unwrap();
    let contexts = home.scopes.keys().cloned().collect::<Vec<_>>();
    assert!(!contexts.is_empty() && groups[0].note.is_none());
    for name in &contexts {
        crate::reports::home::Home::select(&mut groups, name);
        assert_eq!(&groups[0].home.as_ref().unwrap().current, name);
    }
    println!("Verified {} contexts", contexts.len());
}

#[test]
fn fleet_resources_are_optional_and_independent_of_capacity() {
    struct Monitor(AtomicUsize);
    impl Query for Monitor {
        fn json(&self, args: &[&str]) -> Result<Value, Error> {
            let mut result = Demo.json(args)?;
            if args == ["inspect", "Boreal", "--json"] {
                result["data"]["environment_matches"] = json!(false);
            }
            Ok(result)
        }
        fn resources(&self) -> Option<Value> {
            self.0.fetch_add(1, Ordering::Relaxed);
            Demo.resources()
        }
    }
    let monitor = Monitor(AtomicUsize::new(0));
    let groups = collect(Tool::Fleet, &monitor, None).unwrap();
    assert_eq!(monitor.0.load(Ordering::Relaxed), 1);
    let machines = &groups[0].items;
    let r = machines[0].resources.as_ref().unwrap();
    assert_eq!(r.cpu.as_ref().unwrap().value, "29%");
    assert_eq!(r.pressure, ["Est. Normal", "Normal", "Est. Normal"]);
    assert_eq!(machines[0].slots, Some((2, 4)));
    assert_eq!(machines[1].status, "Unverified");
    assert!(machines[1].resources.is_none());
    assert!(machines[2].resources.is_none());
    assert_eq!(machines[2].slots, Some((0, 2)));
}

#[test]
#[ignore = "queries the configured Fleet collector and inventory"]
fn live_fleet_resources() {
    let program =
        crate::command::Program::discover(Tool::Fleet, std::env::current_dir().unwrap()).unwrap();
    let groups = collect(Tool::Fleet, &program, None).unwrap();
    let mut count = 0;
    for machine in groups[0].items.iter().filter(|m| m.occupied.is_some()) {
        let Some(r) = &machine.resources else {
            println!("{}: inventory only", machine.key);
            continue;
        };
        assert!(r.fresh());
        let gauges = [&r.cpu, &r.ram, &r.disk, &r.swap]
            .into_iter()
            .flatten()
            .count();
        let rates = r
            .disk_io
            .iter()
            .chain(&r.network)
            .filter(|v| *v != "—")
            .count();
        let pressure = r.pressure.iter().filter(|v| *v != "—").count();
        println!(
            "{}: {gauges}/4 gauges, {rates}/4 rates, {pressure}/3 pressure readings",
            machine.key
        );
        count += 1;
    }
    assert!(count > 0);
}
