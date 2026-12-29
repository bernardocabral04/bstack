use super::{Deck, Panel};
use crate::model::{Item, Tone, Tool};

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum Page {
    Attention,
    Search,
    Section(Tool, usize),
}
impl Page {
    pub fn includes(self, tool: Tool) -> bool {
        match self {
            Self::Section(t, _) => t == tool,
            _ => true,
        }
    }
    pub fn name(self) -> &'static str {
        match self {
            Self::Search => "Search",
            Self::Attention => "Needs attention",
            Self::Section(t, g) => sections(t).get(g).copied().unwrap_or(t.label()),
        }
    }
}
pub(super) fn sections(tool: Tool) -> &'static [&'static str] {
    match tool {
        Tool::Fleet => &["Machines", "Machine Groups", "Jobs"],
        Tool::Home => &[
            "Contexts",
            "Plugins",
            "Agents",
            "MCP Servers",
            "Diagnostics",
        ],
        Tool::Cpa => &["Pools", "Alerts"],
    }
}
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum MachineTab {
    Active,
    Available,
    Archived,
}

impl MachineTab {
    pub const TABS: [(Self, &'static str); 3] = [
        (Self::Active, "Active"),
        (Self::Available, "Available"),
        (Self::Archived, "Archived"),
    ];

    fn includes(self, item: &Item) -> bool {
        match self {
            Self::Active => !item.archived,
            Self::Available => !item.archived && free(item).is_some_and(|n| n > 0),
            Self::Archived => item.archived,
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Sort {
    Default,
    Name,
    Priority,
}
impl Sort {
    pub fn next(self) -> Self {
        match self {
            Self::Default => Self::Priority,
            Self::Priority => Self::Name,
            Self::Name => Self::Default,
        }
    }
    pub fn label(self, page: Page) -> &'static str {
        match self {
            Self::Default => "Sort",
            Self::Name => "Name",
            Self::Priority => match page {
                Page::Section(Tool::Fleet, 0) => "Free slots",
                Page::Section(Tool::Fleet, 1) => "Size",
                Page::Section(Tool::Cpa, 0) => "Lowest quota",
                _ => "Priority",
            },
        }
    }
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct Row {
    pub tool: Tool,
    pub group: usize,
    pub key: String,
}
impl Row {
    fn lookup<'a>(&self, panels: &'a [Panel]) -> Option<&'a Item> {
        panels
            .iter()
            .find(|p| p.tool == self.tool)?
            .groups
            .get(self.group)?
            .records()
            .find(|item| item.key == self.key)
    }
    pub fn is_activity(&self) -> bool {
        self.page() == Page::Section(Tool::Fleet, 2) && self.key == Item::ACTIVITY_KEY
    }
    pub fn page(&self) -> Page {
        Page::Section(self.tool, self.group)
    }
}
pub(super) fn field<'a>(item: &'a Item, k: &str) -> &'a str {
    item.fields
        .iter()
        .find(|f| f.0 == k)
        .map(|f| f.1.as_str())
        .unwrap_or("—")
}
pub(super) fn free(item: &Item) -> Option<u64> {
    let (active, total) = item.slots?;
    Some(if item.status == "Ready" {
        total.saturating_sub(active)
    } else {
        0
    })
}
fn severity(item: &Item) -> u8 {
    match item.tone {
        Tone::Bad => 0,
        _ if item.status == "Offline" => 1,
        Tone::Alert => 2,
        _ => 3,
    }
}
fn needs_attention(row: &Row, item: &Item) -> bool {
    match (row.tool, row.group) {
        (Tool::Fleet, 0) => matches!(
            item.status.as_str(),
            "Offline" | "Incomplete" | "Unverified" | "failed" | "error" | "blocked"
        ),
        (Tool::Fleet, 2) => matches!(
            item.status.as_str(),
            "failed" | "blocked" | "error" | "uncertain"
        ),
        (Tool::Home, 4) => item.tone == Tone::Alert,
        (Tool::Cpa, 1) => true,
        (Tool::Cpa, 0) => item.tone == Tone::Alert,
        _ => false,
    }
}
fn matches(item: &Item, query: &str, category: &str) -> bool {
    if query.is_empty() {
        return true;
    }
    let mut text = format!(
        "{} {} {} {} {}",
        category,
        item.display_name(),
        item.subtitle,
        item.status,
        item.provider_name()
    );
    if category.starts_with("Agent Home ") {
        text.push_str(&format!(" {}", item.key));
    }
    if item.archived {
        text.push_str(" archived");
        if item.release_unverified {
            text.push_str(" archived_unverified");
        }
        text.push_str(&format!(" {}", item.status.replace(' ', "_")));
    }
    for (k, v) in &item.fields {
        text.push_str(&format!(" {k} {v}"));
    }
    for member in &item.members {
        if item.account.is_none() && member.account.is_none() {
            text.push_str(&format!(
                " skills {} {}",
                member.key,
                field(member, "Description")
            ));
        }
        text.push_str(&format!(
            " {} {} {}",
            member.provider_name(),
            member.display_name(),
            member.status
        ));
    }
    for pool in item.pools.iter().chain(&item.machine_keys) {
        text.push_str(&format!(" {pool}"));
    }
    let text = text.to_lowercase();
    query
        .to_lowercase()
        .split_whitespace()
        .all(|w| text.contains(w))
}

pub(super) fn rows<'a>(
    panels: &'a [Panel],
    page: Page,
    query: &str,
    sort: Sort,
) -> Vec<(Row, &'a Item)> {
    let mut result = vec![];
    for p in panels.iter().filter(|p| page.includes(p.tool)) {
        for (group, g) in p.groups.iter().enumerate() {
            if let Page::Section(_, n) = page
                && n != group
            {
                continue;
            }
            for item in &g.items {
                let row = Row {
                    tool: p.tool,
                    group,
                    key: item.key.clone(),
                };
                if page == Page::Attention && !needs_attention(&row, item) {
                    continue;
                }
                if page == Page::Search
                    && !matches(item, query, &format!("{} {}", p.tool.label(), g.label))
                {
                    continue;
                }
                result.push((row, item));
            }
        }
    }
    match sort {
        Sort::Name => result.sort_by_cached_key(|(_, i)| i.display_name().to_lowercase()),
        Sort::Priority if page == Page::Section(Tool::Fleet, 0) => {
            result.sort_by_key(|(_, i)| std::cmp::Reverse(free(i)))
        }
        Sort::Priority if page == Page::Section(Tool::Fleet, 1) => {
            result.sort_by_key(|(_, i)| std::cmp::Reverse(i.machine_keys.len()))
        }
        Sort::Priority if page == Page::Section(Tool::Cpa, 0) => {
            result.sort_by(|(_, a), (_, b)| {
                let remaining = |i: &Item| {
                    i.members
                        .iter()
                        .flat_map(|m| &m.meters)
                        .map(|m| m.fraction)
                        .fold(f64::INFINITY, f64::min)
                };
                remaining(a).total_cmp(&remaining(b))
            })
        }
        Sort::Priority => result.sort_by_key(|(_, i)| severity(i)),
        Sort::Default if page == Page::Attention => result.sort_by_key(|(_, i)| severity(i)),
        Sort::Default if page == Page::Search && !query.is_empty() => {
            result.sort_by_key(|(_, i)| {
                !i.display_name()
                    .to_lowercase()
                    .contains(&query.to_lowercase())
            })
        }
        _ => {}
    }
    // Only the section itself has an overview. Search and triage list real records.
    if let Page::Section(tool, group) = page
        && let Some(item) = panels
            .iter()
            .find(|p| p.tool == tool)
            .and_then(|p| p.groups.get(group))
            .and_then(|g| g.overview.as_deref())
    {
        result.insert(
            0,
            (
                Row {
                    tool,
                    group,
                    key: item.key.clone(),
                },
                item,
            ),
        );
    }
    result
}

impl Deck {
    pub(super) fn entries(&self, page: Page) -> Vec<(Row, &Item)> {
        let mut entries = rows(
            &self.panels,
            page,
            &self.query,
            if self.page == page {
                self.sort
            } else {
                Sort::Default
            },
        );
        if page == Page::Section(Tool::Fleet, 0) {
            entries.retain(|(_, i)| self.machine_tab.includes(i));
        }
        entries
    }
    pub(super) fn item(&self, r: &Row) -> Option<&Item> {
        r.lookup(&self.panels)
    }
    pub(super) fn related(&self, row: &Row) -> Option<Row> {
        if row.is_activity() {
            return None;
        }
        let item = self.item(row)?;
        let (group, name) = match (row.tool, row.group) {
            (Tool::Fleet, 2) => (0, item.subtitle.as_str()),
            (Tool::Home, 2) => (1, field(item, "Plugin")),
            (Tool::Cpa, 1) if item.pools.len() == 1 => (0, item.pools[0].as_str()),
            _ => return None,
        };
        let row = Row {
            tool: row.tool,
            group,
            key: name.to_string(),
        };
        self.item(&row).map(|_| row)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Options, demo::Demo, reports};
    fn panels() -> Vec<Panel> {
        Tool::ALL
            .into_iter()
            .map(|t| {
                Panel::new(
                    t,
                    &Options {
                        demo: true,
                        ..Default::default()
                    },
                )
                .unwrap()
            })
            .collect()
    }
    #[test]
    fn selection_uses_full_skill_id_after_reorder_and_deletion() {
        let mut panels = panels();
        let row = |key: &str| {
            let mut item = Item::new("build", "Plugin", "Enabled", Tone::Good);
            item.key = key.to_string();
            item
        };
        let r = Row {
            tool: Tool::Home,
            group: 1,
            key: "engineering:build".into(),
        };
        panels[1].groups[1].items = vec![row("other:build"), row(&r.key)];
        assert_eq!(r.lookup(&panels).unwrap().key, r.key);
        panels[1].groups[1].items.reverse();
        assert_eq!(r.lookup(&panels).unwrap().key, "engineering:build");
        panels[1].groups[1].items.retain(|i| i.key != r.key);
        assert!(r.lookup(&panels).is_none());
    }
    #[test]
    fn machine_tabs_separate_history_from_active_capacity() {
        let p = panels();
        let data = &p[0].groups[0].items;
        let names = |tab: MachineTab| {
            data.iter()
                .filter(|item| tab.includes(item))
                .map(|item| item.key.as_str())
                .collect::<Vec<_>>()
        };
        assert_eq!(
            names(MachineTab::Active),
            ["Aurora", "Boreal", "Cirrus", "Drift", "Ember"]
        );
        assert_eq!(names(MachineTab::Available), ["Aurora", "Cirrus", "Ember"]);
        assert_eq!(names(MachineTab::Archived), ["Nimbus", "Stratus"]);
        let found = rows(&p, Page::Search, "archived_unverified", Sort::Default);
        assert_eq!(found.len(), 1);
        assert_eq!(found[0].0.key, "Nimbus");
        assert_eq!(
            field(found[0].1, "Verification"),
            "Release proof unavailable"
        );
        assert_eq!(
            field(found[0].1, "Last observed"),
            crate::clock::timestamp("2026-03-19T13:05:12Z").unwrap()
        );
    }

    #[test]
    fn overview_excludes_unavailable_capacity() {
        let machines = reports::collect(Tool::Fleet, &Demo, None).unwrap();
        let data = &machines[0].items;
        assert_eq!(data.iter().filter_map(free).sum::<u64>(), 6);
        assert_eq!(free(&data[3]), None);
        assert_eq!(free(&data[1]), Some(0));
    }
    #[test]
    fn fleet_section_order_search_and_job_attention() {
        let mut p = panels();
        let fleet = &mut p[0];
        let labels: Vec<_> = fleet.groups.iter().map(|g| g.label).collect();
        assert_eq!(labels, sections(Tool::Fleet));
        fleet.groups[2].items[0].status = "failed".into();
        let groups = rows(&p, Page::Section(Tool::Fleet, 1), "", Sort::Priority);
        assert_eq!(groups[0].0.key, "Local");
        let matches = rows(&p, Page::Search, "Boreal audit", Sort::Default);
        assert_eq!(matches.len(), 1);
        assert_eq!(matches[0].0.key, "Linux");
        assert!(
            rows(&p, Page::Attention, "", Sort::Default)
                .iter()
                .any(|(r, _)| r.page().name() == "Jobs" && r.key == "integration")
        );
    }
    #[test]
    fn triage_deduplicates_quota_alerts() {
        let p = panels();
        let list = rows(&p, Page::Attention, "", Sort::Default);
        assert_eq!(list.len(), 3);
        assert_eq!(list[0].1.status, "critical");
        assert!(list.iter().any(|(_, i)| i.status == "Offline"));
        assert!(rows(&p[1..2], Page::Attention, "", Sort::Default).is_empty());
    }
    #[test]
    fn account_search_finds_its_pools_not_an_account_directory() {
        let panels = panels();
        let hits = rows(&panels, Page::Search, "alex@example.com", Sort::Default);
        assert_eq!(
            hits.iter()
                .filter(|(r, _)| r.tool == Tool::Cpa && r.group == 0)
                .count(),
            2
        );
        for page in [Page::Search, Page::Attention] {
            for (r, i) in rows(&panels, page, "", Sort::Default) {
                if r.tool == Tool::Cpa {
                    assert!(
                        r.group == 0 && !i.members.is_empty()
                            || r.group == 1 && !i.pools.is_empty()
                    )
                }
            }
        }
    }
    #[test]
    fn search_and_quota_sort() {
        let p = panels();
        let list = rows(&p, Page::Search, "SKILLS engineering review", Sort::Default);
        assert!(list.iter().any(|(r, _)| r.key == "engineering"));
        assert!(rows(&p, Page::Search, "not-found", Sort::Name).is_empty());
        assert_eq!(
            rows(&p, Page::Section(Tool::Cpa, 0), "", Sort::Priority)[0]
                .1
                .title,
            "Sandbox"
        );
    }
}
