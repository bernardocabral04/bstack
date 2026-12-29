//! Synthetic CLI responses available only by explicit opt-in.
use crate::command::{Error, Query};
use serde_json::{Value, json};

pub struct Demo;

impl Query for Demo {
    fn resources(&self) -> Option<Value> {
        Some(json!({"machines":[
            {"id":"Aurora","name":"Aurora","icon":"laptop","ageSeconds":6,"cpuPercent":29,
             "usedMemoryBytes":20937965568_u64,"totalMemoryBytes":34359738368_u64,
             "freeDiskBytes":260919263232_u64,"totalDiskBytes":512000000000_u64,
             "usedSwapBytes":5000000000_u64,"totalSwapBytes":6400000000_u64,
             "diskReadBytesPerSecond":401500,"diskWriteBytesPerSecond":515700,
             "receivedBytesPerSecond":12000,"sentBytesPerSecond":10300,
             "cpuPressureEstimate":"normal","memoryPressure":"normal","diskPressureEstimate":"normal"},
            {"id":"Boreal","icon":"desktop","ageSeconds":8,"cpuPercent":91,
             "usedMemoryBytes":58841051955_u64,"totalMemoryBytes":68719476736_u64,
             "freeDiskBytes":77416785510_u64,"totalDiskBytes":1000000000000_u64,
             "usedSwapBytes":0,"totalSwapBytes":0,"diskReadBytesPerSecond":0,
             "diskWriteBytesPerSecond":36000000,"receivedBytesPerSecond":253300000,"sentBytesPerSecond":84100,
             "cpuPressurePercent":14.2,"memoryPressurePercent":1.8,"diskPressurePercent":0.3}
        ]}))
    }

    fn running(&self, name: &str) -> Option<Value> {
        let tasks = match name {
            "Aurora" => vec![
                ("cargo", "build", "desktop"),
                ("xcodebuild", "test", "mobile"),
            ],
            "Boreal" => vec![
                ("bun", "test", "web"),
                ("go", "test", "gateway"),
                ("npm", "build", "studio"),
            ],
            "Ember" => vec![
                ("cargo", "clippy", "core"),
                ("bun", "test", "client"),
                ("go", "test", "worker"),
                ("cargo", "build", "agent"),
            ],
            _ => return None,
        };
        let jobs = tasks.iter().enumerate().map(|(i, (program, action, directory))| {
            json!({"pid":14201 + i*153, "program":program, "action":action, "directory":directory, "elapsed":format!("0{}:21", 8-i*2)})
        }).collect::<Vec<_>>();
        Some(json!({"version":1,"machine":name, "environment":name, "host":name, "jobs":jobs}))
    }

    fn inventory(&self, pool: &str) -> Option<Value> {
        let providers = match pool {
            "Studio" => {
                json!({"codex":[{"email":"alex@example.com"}],"claude":[{"email":"jules@example.org"}]})
            }
            "Sandbox" => {
                json!({"codex":[{"email":"mia@example.net"},{"email":"alex@example.com"}]})
            }
            _ => return None,
        };
        Some(json!({"pools":{(pool):{"providers":providers}}}))
    }

    fn json(&self, args: &[&str]) -> Result<Value, Error> {
        Ok(match args {
            ["pool", "list", "--json"] => json!({"version":1,"status":"ok","data":{
                "pools":{
                    "Apple":{"strategy":"priority","members":["Aurora"]},
                    "Cloud":{"strategy":"capacity","members":[]},
                    "Linux":{"strategy":"capacity","members":["Boreal","Cirrus","Ember"]},
                    "Local":{"strategy":"affinity","members":["Aurora","Boreal","Cirrus","Drift","Ember"]}
                },
                "routes":{"build":["Linux"],"tests":["Linux"],"desktop":["Apple"],"audit":["Linux"]}
            }}),
            ["list", "--json"] => json!({"version":1,"status":"ok","data":{"machines":{
                "Aurora":{"environment":"Aurora","host":"Aurora","system":"macOS 26 · Apple silicon","limits":{"jobs":4}},
                "Boreal":{"environment":"Boreal","host":"Boreal","system":"Linux · x86_64","limits":{"jobs":3}},
                "Cirrus":{"environment":"Cirrus","host":"Cirrus","system":"Linux · ARM64","limits":{"jobs":2}},
                "Drift":{"environment":"Drift","host":"Drift","system":"Windows 11 · x86_64","limits":{"jobs":1}},
                "Ember":{"environment":"Ember","host":"Ember","system":"Linux · x86_64","limits":{"jobs":6}}
            }}}),
            ["inspect", name, "--json"] => {
                let (cores, load, total, free, disk, jobs, limits) = match *name {
                    "Aurora" => (12, 3.8, 32., 12.5, 243., 2, vec![]),
                    "Boreal" => (16, 12.4, 64., 9.2, 72.1, 3, vec!["slots"]),
                    "Cirrus" => (8, 2.1, 32., 20., 448.6, 0, vec![]),
                    "Ember" => (24, 12.4, 96., 42.8, 904., 4, vec![]),
                    _ => return Err(Error::Unavailable),
                };
                json!({"version":1,"status":"ok","data":{"machine":name,"cores":cores,"load":load,"ram_gib":total,"available_gib":free,"disk_free_gib":disk,"heavy_jobs":jobs,"blockers":limits,"observedAt":"2026-03-20T14:32:08Z","environment_matches":true}})
            }
            ["status", "--json"] => json!({"version":1,"status":"ok","data":{"machines":{
                "Nimbus":{"generation":1,"phase":"cleanup_pending","reason":"archived","releaseState":"archived_unverified","releaseBlocker":"release_proof_missing","provider":"anthropic","observedAt":"2026-03-19T13:05:12Z"},
                "Stratus":{"generation":2,"phase":"archived","provider":"openai","observedAt":"2026-03-18T09:10:00Z"}
            },"jobs":{
                "build-linux":{"name":"Boreal","mode":"project","status":"running","updatedAt":"2026-03-20T14:31:25Z"},
                "smoke-tests":{"name":"Aurora","mode":"project","status":"succeeded","updatedAt":"2026-03-20T14:26:10Z"},
                "integration":{"name":"Cirrus","mode":"project","status":"queued","updatedAt":"2026-03-20T14:32:08Z"}
            }}}),
            ["doctor", "--fleet", "--json"] => {
                json!({"machines":[{"machine":"Laptop","head":"1d23fed4","findings":[],"status":"ok","profiles":3,"mcps":7},{"machine":"Builder","head":"abc43215","status":"attention","findings":[{"check":"install.pending"}],"profiles":2,"mcps":5}]})
            }
            ["overview", "--agent", id, "--context", key] => {
                json!({"version":1,"context":key,"blocks":[{"source":id,"text":"Review the selected changes and report actionable findings."}]})
            }
            ["overview", "--instructions", key] => json!({"version":1,"context":key,"blocks":[
                {"source":"global","text":"Use the project’s language. Keep changes focused and verify them before handoff."},
                {"source":"studio","text":"Use the shared design library. Include keyboard and screen reader checks in reviews."},
                {"source":"studio/client","text":"Use the client’s staging workspace for previews. Ask before publishing."}]}),
            ["overview", "--check"] => {
                json!({"version":1,"integrations":{"claude":"current","codex":"current","opencode":"review","agy":"current"}})
            }
            ["overview", ..] => {
                let mut client = self.json(&["capabilities"])?;
                client["projects"] = json!(["Projects/studio/client", "Projects/studio/mobile"]);
                client["enabled"]["mcps"]["analytics:client"] = json!("studio/client");
                let mut contexts = vec![];
                for name in [
                    "global",
                    "studio",
                    "studio/client",
                    "studio/internal",
                    "studio/website",
                ] {
                    let mut row = client.clone();
                    row["context"] = json!(name);
                    if name != "studio/client" {
                        row["projects"] = if name == "global" {
                            json!([])
                        } else {
                            json!([format!("Projects/{name}")])
                        };
                        row["excluded"] = json!({});
                        for map in row["enabled"].as_object_mut().unwrap().values_mut() {
                            map.as_object_mut().unwrap().retain(|_, v| {
                                v == "global" || (name != "global" && v == "studio")
                            });
                        }
                    }
                    contexts.push(row);
                }
                json!({"version":1,"context":"studio/client","contexts":contexts,
                    "machineChecks":true,"harnesses":["claude","codex","opencode","agy"],
                    "agents":{"engineering:reviewer":{"role":"review","summary":"Checks changes for regressions and missing tests."},"research:scout":{"role":"research","summary":"Finds primary sources and documents decisions."}},
                    "plugins":{"engineering":{"source":"local","version":"1.0.0"},"fleet":{"source":"linked","version":"2.1.0"},"research":{"source":"github","repo":"studio/research","revisions":["ab1480cfd235881"]},"notes":{"source":"local","version":"1.2.0"}}})
            }
            ["capabilities", ..] => json!({"context":"studio/client","enabled":{
                "plugins":{"engineering":"studio","fleet":"global","notes":"studio/client","research":"global"},
                "skills":{"engineering:review":"studio","engineering:build":"studio","engineering:test":"studio","fleet:manage":"global","research:search":"global",
                "research:annotate":"global","research:cite":"global","research:compare":"global",
                "research:extract":"global","research:format":"global","research:synthesize":"global",
                "research:validate-cross-references-in-multilingual-bibliographies":"global","notes:organize":"studio/client"},
                "agents":{"engineering:reviewer":"studio","research:scout":"global"},
                "mcps":{"docs":"global"}},"excluded":{"skills":{"notes:publish":"studio"}}}),
            ["--alerts", "--json"] => json!({
                "pools":{"Studio":{"accounts":{"codex-1":{"status":"active","email":"a…@example.com"},"claude-1":{"status":"active","email":"j…@example.org"}},"issues":[]},
                         "Sandbox":{"accounts":{"codex-1":{"status":"active","email":"a…@example.com"},"codex-2":{"status":"active","email":"m…@example.net"}},"issues":[]}},
                "quotas":{
                    "claude-1":{"pools":["Studio"],"windows":{"Weekly":{"remainingPercent":65.2,"state":"observed","resetAt":"2026-03-23T00:00:00Z"},"Session":{"remainingPercent":42.1,"state":"observed","resetAt":"2026-03-20T18:00:00Z"}}},
                    "codex-1":{"pools":["Studio","Sandbox"],"windows":{"Weekly":{"remainingPercent":18.8,"state":"observed","resetAt":"2026-03-23T00:00:00Z"}}},
                    "codex-2":{"pools":["Sandbox"],"windows":{"Session":{"remainingPercent":3.4,"state":"observed","resetAt":"2026-03-20T19:00:00Z"}}}},
                "incomplete":[],"alerts":[
                    {"account":"codex-2","pools":["Sandbox"],"kind":"quota","level":"critical","window":"Session","remainingPercent":3.4},
                    {"account":"codex-1","pools":["Studio","Sandbox"],"kind":"quota","level":"warning","window":"Weekly","remainingPercent":18.8}]
            }),
            _ => return Err(Error::Arguments),
        })
    }
}
