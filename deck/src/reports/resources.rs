//! Fleet's optional GET /v1/resources projection. Only the exact inventory host
//! is an identity. Names, list positions and available capacity are unrelated.
use super::{label, number};
use crate::clock::Clock;
use serde_json::Value;
use time::UtcDateTime;

#[derive(Debug)]
pub struct Reading {
    pub fraction: f32,
    pub value: String,
    pub suffix: String,
}

#[derive(Debug)]
pub struct Resources {
    pub name: Option<String>,
    pub icon: &'static str,
    pub seen: UtcDateTime,
    pub cpu: Option<Reading>,
    pub ram: Option<Reading>,
    pub disk: Option<Reading>,
    pub swap: Option<Reading>,
    pub disk_io: [String; 2],
    pub network: [String; 2],
    pub pressure: [String; 3],
}

impl Resources {
    pub fn fresh(&self) -> bool {
        (0..45).contains(&(UtcDateTime::now() - self.seen).whole_seconds())
    }
    pub fn last_seen(&self) -> String {
        Clock::local(self.seen).time()
    }
}

fn decimal(n: f64) -> String {
    format!("{n:.1}").trim_end_matches(".0").replace('.', ",")
}

fn capacity(v: &Value, part: &str, total: &str, free: bool) -> Option<Reading> {
    let amount = v[part].as_u64()?;
    let total = v[total].as_u64()?;
    if amount > total || (total == 0 && part != "usedSwapBytes") {
        return None;
    }
    let used = if free { total - amount } else { amount };
    let gb = |n: u64| decimal(n as f64 / 1e9);
    Some(Reading {
        fraction: used as f32 / total.max(1) as f32,
        value: if free {
            format!("{} GB", gb(amount))
        } else {
            gb(amount)
        },
        suffix: if free {
            " free".into()
        } else {
            format!(" / {} GB", gb(total))
        },
    })
}

fn rate(v: &Value) -> String {
    let Some(mut n) = number(v).filter(|n| *n <= 1e15) else {
        return "—".into();
    };
    for unit in ["B", "KB", "MB", "GB", "TB", "PB"] {
        if n < 1000. || unit == "PB" {
            return format!("{} {unit}/s", decimal(n));
        }
        n /= 1000.;
    }
    unreachable!()
}

fn percent(v: &Value) -> Option<f64> {
    number(v).filter(|n| *n <= 100.)
}

fn pressure(v: &Value, psi: &str, level: &str) -> String {
    if !v[psi].is_null() {
        return match (percent(&v[psi]), v[level].is_null()) {
            (Some(n), true) => format!("{}% PSI", decimal(n)),
            _ => "—".into(),
        };
    }
    let status = match v[level].as_str() {
        Some("normal") => "Normal",
        Some("warning") => "Warning",
        Some("critical") => "Critical",
        _ => return "—".into(),
    };
    if level.ends_with("Estimate") {
        format!("Est. {status}")
    } else {
        status.into()
    }
}

pub(super) fn for_host(data: &Value, host: &str) -> Option<Resources> {
    let mut matches = data["machines"]
        .as_array()?
        .iter()
        .filter(|v| v["id"] == host);
    let v = matches.next()?;
    if host.is_empty() || matches.next().is_some() {
        return None;
    }
    let age = v["ageSeconds"].as_u64().filter(|s| *s < 45)?;
    Some(Resources {
        name: v["name"]
            .as_str()
            .map(label)
            .filter(|s| !s.is_empty() && s != "Private" && s.len() <= 64),
        icon: match v["icon"].as_str() {
            Some("laptop") => "laptop",
            Some("server" | "cloud") => "server",
            _ => "Machines",
        },
        seen: UtcDateTime::now() - time::Duration::seconds(age as i64),
        cpu: percent(&v["cpuPercent"]).map(|n| Reading {
            value: format!("{}%", decimal(n)),
            fraction: n as f32 / 100.,
            suffix: String::new(),
        }),
        ram: capacity(v, "usedMemoryBytes", "totalMemoryBytes", false),
        disk: capacity(v, "freeDiskBytes", "totalDiskBytes", true),
        swap: capacity(v, "usedSwapBytes", "totalSwapBytes", false),
        disk_io: [
            rate(&v["diskReadBytesPerSecond"]),
            rate(&v["diskWriteBytesPerSecond"]),
        ],
        network: [
            rate(&v["receivedBytesPerSecond"]),
            rate(&v["sentBytesPerSecond"]),
        ],
        pressure: [
            pressure(v, "cpuPressurePercent", "cpuPressureEstimate"),
            pressure(v, "memoryPressurePercent", "memoryPressure"),
            pressure(v, "diskPressurePercent", "diskPressureEstimate"),
        ],
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn exact_unique_host_and_fresh_sample_required() {
        let mut data =
            json!({"machines":[{"id":"host-a","name":"host-b","ageSeconds":44,"cpuPercent":6}]});
        assert!(for_host(&data, "host-a").is_some());
        assert!(for_host(&data, "host-b").is_none());
        for age in [json!(45), json!(-1), Value::Null] {
            data["machines"][0]["ageSeconds"] = age;
            assert!(for_host(&data, "host-a").is_none());
        }
        let duplicate = json!({"id":"host-a","ageSeconds":3});
        assert!(for_host(&json!({"machines":[duplicate,duplicate]}), "host-a").is_none());
    }

    #[test]
    fn missing_invalid_and_zero_are_distinct() {
        let data = json!({"machines":[{"id":"host","ageSeconds":0,"cpuPercent":110,
            "freeDiskBytes":4000000000_u64,"totalDiskBytes":16000000000_u64,
            "usedMemoryBytes":40,"totalMemoryBytes":20,"usedSwapBytes":0,"totalSwapBytes":0,
            "diskReadBytesPerSecond":0,"sentBytesPerSecond":-8,"receivedBytesPerSecond":401500,
            "cpuPressureEstimate":"normal","diskPressureEstimate":"critical","diskPressurePercent":5,
            "memoryPressurePercent":1.3}]});
        let r = for_host(&data, "host").unwrap();
        assert!(r.cpu.is_none() && r.ram.is_none());
        assert_eq!(r.swap.unwrap().fraction, 0.);
        let disk = r.disk.unwrap();
        assert_eq!(disk.fraction, 0.75);
        assert_eq!(disk.value, "4 GB");
        assert_eq!(r.disk_io, ["0 B/s", "—"]);
        assert_eq!(r.network, ["401,5 KB/s", "—"]);
        assert_eq!(r.pressure, ["Est. Normal", "1,3% PSI", "—"]);
    }
}
