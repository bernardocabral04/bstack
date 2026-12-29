//! Safe, presentation-only values. No complete tool responses cross into GPUI.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Tool {
    Fleet,
    Home,
    Cpa,
}

impl Tool {
    pub const ALL: [Tool; 3] = [Self::Fleet, Self::Home, Self::Cpa];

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

#[derive(Debug)]
pub struct Item {
    pub key: String,
    pub title: String,
    pub subtitle: String,
    pub status: String,
    pub tone: Tone,
    // Membership is owned by a pool. Keep other memberships and alert scopes explicit.
    pub members: Vec<Item>,
    pub pools: Vec<String>,
    pub slots: Option<(u64, u64)>,
    pub meters: Vec<Gauge>,
    pub fields: Vec<(String, String)>,
}

impl Item {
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
            members: vec![],
            pools: vec![],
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
    pub label: &'static str,
    pub items: Vec<Item>,
    pub note: Option<&'static str>,
}

impl Group {
    pub fn new(label: &'static str) -> Self {
        Self {
            label,
            items: vec![],
            note: None,
        }
    }
}

pub type Report = Result<Vec<Group>, &'static str>;
