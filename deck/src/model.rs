//! Safe, presentation-only values. No complete tool responses cross into GPUI.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Tool {
    Fleet,
    Home,
    Cpa,
}

impl Tool {
    pub const ALL: [Tool; 3] = [Self::Cpa, Self::Fleet, Self::Home];

    pub fn label(self) -> &'static str {
        match self {
            Self::Fleet => "Fleet",
            Self::Home => "Agent Home",
            Self::Cpa => "CPA Management",
        }
    }

    pub fn program(self) -> &'static str {
        match self {
            Self::Fleet => "fleet",
            Self::Home => "agent-home",
            Self::Cpa => "cpa-status",
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Tone {
    Good,
    Alert,
    Neutral,
    Bad,
}

#[derive(Debug)]
pub struct Gauge {
    pub label: String,
    pub value: String,
    pub fraction: f64,
    pub tone: Tone,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Provider {
    ChatGpt,
    Claude,
}
impl Provider {
    pub fn from_id(id: &str) -> Option<Self> {
        let (prefix, n) = id.split_once('-')?;
        if n.is_empty() || !n.bytes().all(|c| c.is_ascii_digit()) {
            return None;
        }
        match prefix {
            "codex" => Some(Self::ChatGpt),
            "claude" => Some(Self::Claude),
            _ => None,
        }
    }
    pub fn label(self) -> &'static str {
        match self {
            Self::ChatGpt => "ChatGPT",
            Self::Claude => "Claude",
        }
    }
    pub fn key(self) -> &'static str {
        match self {
            Self::ChatGpt => "codex",
            Self::Claude => "claude",
        }
    }
}

// Keep addresses out of diagnostics and UI identity keys.
#[derive(Clone)]
pub struct Account {
    pub provider: Provider,
    pub address: Option<String>,
}
impl std::fmt::Debug for Account {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Account")
            .field("provider", &self.provider)
            .finish_non_exhaustive()
    }
}

#[derive(Debug)]
pub struct RunningJob {
    pub pid: u32,
    pub command: String,
    pub directory: Option<String>,
    pub elapsed: String,
}

#[derive(Debug)]
pub struct Item {
    pub key: String,
    pub title: String,
    pub subtitle: String,
    pub status: String,
    pub tone: Tone,
    // Membership is owned by a pool. Keep other memberships and alert scopes explicit.
    pub account: Option<Account>,
    pub members: Vec<Item>,
    pub pools: Vec<String>,
    // Group membership and executor activity reference the Machines section.
    pub machine_keys: Vec<String>,
    pub cloud_server: bool,
    pub archived: bool,
    pub release_unverified: bool,
    pub resources: Option<Box<crate::reports::resources::Resources>>,
    pub occupied: Option<u64>,
    pub running: Vec<RunningJob>,
    pub slots: Option<(u64, u64)>,
    pub meters: Vec<Gauge>,
    pub fields: Vec<(String, String)>,
}

impl Item {
    // Sanitized CLI identifiers cannot contain a control character.
    pub const ACTIVITY_KEY: &'static str = "\0activity";
    pub fn display_name(&self) -> &str {
        match &self.account {
            Some(a) => a.address.as_deref().unwrap_or("Email unavailable"),
            None => &self.title,
        }
    }
    pub fn machine_icon(&self) -> &'static str {
        if self.cloud_server {
            return "server";
        }
        if let Some(sample) = &self.resources {
            return sample.icon;
        }
        // Keep a MacBook recognizable when the collector is unavailable.
        if self
            .key
            .split(['-', '_', ' '])
            .any(|word| word.eq_ignore_ascii_case("macbook"))
        {
            "laptop"
        } else {
            "Machines"
        }
    }

    pub fn provider_name(&self) -> &str {
        self.account.as_ref().map_or("", |a| a.provider.label())
    }
    pub fn new(
        title: impl Into<String>,
        subtitle: impl Into<String>,
        status: impl Into<String>,
        tone: Tone,
    ) -> Self {
        let title = title.into();
        Self {
            key: title.clone(),
            title,
            subtitle: subtitle.into(),
            status: status.into(),
            tone,
            account: None,
            members: vec![],
            pools: vec![],
            machine_keys: vec![],
            cloud_server: false,
            archived: false,
            release_unverified: false,
            resources: None,
            occupied: None,
            running: vec![],
            slots: None,
            meters: vec![],
            fields: vec![],
        }
    }
    pub fn field(&mut self, label: impl Into<String>, value: impl Into<String>) {
        self.fields.push((label.into(), value.into()));
    }
    pub fn gauge(
        &mut self,
        label: impl Into<String>,
        value: impl Into<String>,
        fraction: f64,
        tone: Tone,
    ) {
        self.meters.push(Gauge {
            label: label.into(),
            value: value.into(),
            fraction: fraction.clamp(0., 1.),
            tone,
        });
    }
}

#[derive(Debug)]
pub struct Group {
    pub home: Option<crate::reports::home::Home>,
    pub label: &'static str,
    pub overview: Option<Box<Item>>,
    pub items: Vec<Item>,
    pub note: Option<&'static str>,
}

impl Group {
    pub fn records(&self) -> impl Iterator<Item = &Item> {
        self.overview.as_deref().into_iter().chain(&self.items)
    }
    pub fn new(label: &'static str) -> Self {
        Self {
            label,
            overview: None,
            home: None,
            items: vec![],
            note: None,
        }
    }
}

pub type Report = Result<Vec<Group>, &'static str>;
