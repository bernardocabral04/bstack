use super::super::home::{Request, Tab};
use super::*;
use crate::reports::home::{Home, LABELS, Scope};

fn caption(s: impl Into<String>) -> Div {
    short(s, 12., SUB)
        .font_weight(FontWeight::SEMIBOLD)
        .mb(px(5.))
}
fn line() -> Div {
    row()
        .flex_none()
        .min_h(px(33.))
        .py(px(6.))
        .gap(px(9.))
        .border_b_1()
        .border_color(rgb(LINE))
}
fn pair(name: &str, value: &str, color: u32) -> Div {
    line()
        .child(txt(name, 13., TEXT).flex_1().min_w_0())
        .child(txt(value, 12., color).text_right().max_w(relative(0.55)))
}
fn group_label(name: &str) -> Div {
    caption(name).mt(px(16.))
}

impl Deck {
    pub(super) fn context_view(&self, item: &Item, home: &Home, cx: &mut Context<Self>) -> Div {
        let key = &item.key;
        let scope = &home.scopes[key];
        let tab = self.home_ui.tab;
        let trail = if key == "global" {
            "Default for every project".to_string()
        } else {
            format!("Global  ›  {}", key.replace('/', "  ›  "))
        };
        let tabs = row()
            .flex_none()
            .p(px(2.))
            .rounded(px(7.))
            .bg(rgb(0x323234))
            .children(
                [
                    (Tab::Overview, "Overview"),
                    (Tab::Instructions, "Instructions"),
                    (Tab::Access, "Access"),
                    (Tab::Compare, "Compare"),
                ]
                .into_iter()
                .enumerate()
                .map(|(i, (t, label))| {
                    row()
                        .id(("scope-tab", i))
                        .role(Role::Button)
                        .aria_selected(t == tab)
                        .aria_label(label)
                        .cursor_pointer()
                        .flex_1()
                        .justify_center()
                        .rounded(px(5.))
                        .h(px(24.))
                        .when(tab == t, |d| d.bg(rgb(0x555559)))
                        .when(tab != t, |d| d.hover(|h| h.bg(rgb(ACTIVE))))
                        .child(short(label, 12., FG))
                        .on_click(cx.listener(move |d, _, _, cx| d.home_tab(t, cx)))
                }),
            );
        let body = match tab {
            Tab::Overview => self.overview(key, scope, cx),
            Tab::Access => self.access(key, scope, cx),
            Tab::Compare => self.comparison(key, home, cx),
            Tab::Instructions => match &self.home_ui.blocks {
                None => empty("Reading instructions…"),
                Some(Err(message)) => empty(message),
                Some(Ok(blocks)) => {
                    col()
                        .gap(px(22.))
                        .children(blocks.iter().map(|(source, text)| {
                            col()
                                .flex_none()
                                .gap(px(7.))
                                .child(title(source, 14.))
                                .children(text.lines().map(|line| txt(line, 13., TEXT)))
                        }))
                }
            },
        };
        col()
            .min_h_0()
            .flex_1()
            .child(
                col()
                    .flex_none()
                    .px(px(PAD))
                    .pt(px(12.))
                    .pb(px(9.))
                    .gap(px(7.))
                    .child(
                        row()
                            .gap(px(10.))
                            .child(icon("Contexts", 24., BLUE))
                            .child(title(&item.title, 23.)),
                    )
                    .child(short(trail, 12.5, SUB).mb(px(9.)))
                    .child(tabs),
            )
            .child(
                col()
                    .id("scope-detail")
                    .min_h_0()
                    .flex_1()
                    .px(px(PAD))
                    .pt(px(8.))
                    .pb(px(30.))
                    .track_scroll(&self.detail)
                    .overflow_y_scroll()
                    .child(body.flex_none()),
            )
    }

    fn overview(&self, key: &str, scope: &Scope, cx: &mut Context<Self>) -> Div {
        let mut content = col().child(row().gap(px(6.)).children(LABELS.iter().enumerate().map(
            |(i, label)| {
                let target = [1, 1, 2, 3][i];
                let key = key.to_owned();
                col()
                    .id(("count", i))
                    .role(Role::Button)
                    .aria_label(format!("Open {label}"))
                    .flex_1()
                    .gap(px(3.))
                    .rounded(px(6.))
                    .p(px(6.))
                    .cursor_pointer()
                    .hover(|h| h.bg(rgb(ACTIVE)))
                    .child(title(scope.enabled[i].len().to_string(), 20.))
                    .child(short(*label, 12., SUB))
                    .on_click(cx.listener(move |d, _, _, cx| {
                        d.use_scope(&key);
                        d.go(Page::Section(Tool::Home, target), cx)
                    }))
            },
        )));
        if !scope.projects.is_empty() {
            content =
                content
                    .child(group_label("Project folders"))
                    .children(scope.projects.iter().map(|path| {
                        line().child(icon("Contexts", 15., SUB)).child(txt(
                            format!("~/{path}"),
                            13.,
                            TEXT,
                        ))
                    }));
        }
        let mut origins = vec![key];
        let mut k = key;
        while let Some((parent, _)) = k.rsplit_once('/') {
            origins.push(parent);
            k = parent;
        }
        if key != "global" {
            origins.push("global");
        }
        for (index, origin) in origins.iter().enumerate() {
            let plugins = scope.enabled[0]
                .iter()
                .filter(|(_, source)| source.as_str() == *origin)
                .map(|(id, _)| id)
                .collect::<Vec<_>>();
            let label = if index == 0 {
                if key == "global" {
                    "Global plugins"
                } else {
                    "Added here"
                }
            } else {
                "Inherited from"
            };
            let heading = if index == 0 {
                label.to_owned()
            } else {
                format!("{label} {origin}")
            };
            if plugins.is_empty() && index > 0 {
                continue;
            }
            content = content.child(group_label(&heading));
            if plugins.is_empty() {
                content = content.child(txt("No plugins added here.", 13., SUB));
            }
            for (n, id) in plugins.into_iter().enumerate() {
                content = content.child(self.resource_link(key, 1, id, (index, n), cx));
            }
        }
        content
    }
    fn resource_link(
        &self,
        key: &str,
        group: usize,
        id: &str,
        index: (usize, usize),
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let scope = key.to_owned();
        let target = Row {
            tool: Tool::Home,
            group,
            key: id.to_owned(),
        };
        let name = target.page().name();
        line()
            .id(("resource", index.0 * 100000 + index.1))
            .role(Role::Button)
            .aria_label(format!("Open {id}"))
            .cursor_pointer()
            .hover(|h| h.bg(rgb(ACTIVE)))
            .child(icon(name, 15., BLUE))
            .child(short(id, 13., FG))
            .child(spacer())
            .child(icon("next", 14., SUB))
            .on_click(cx.listener(move |d, _, _, cx| {
                d.use_scope(&scope);
                d.follow(target.clone(), cx)
            }))
    }
    fn access(&self, key: &str, scope: &Scope, cx: &mut Context<Self>) -> Div {
        let mut out = col();
        for (i, map) in scope
            .excluded
            .iter()
            .enumerate()
            .filter(|(_, m)| !m.is_empty())
        {
            out = out
                .child(group_label(&format!("Excluded · {}", LABELS[i])))
                .children(map.iter().map(|(id, origin)| pair(id, origin, WARN)));
        }
        for i in [2, 3, 0, 1] {
            let map = &scope.enabled[i];
            if map.is_empty() {
                continue;
            }
            out = out.child(group_label(&format!("{} · {}", LABELS[i], map.len())));
            for (n, (id, origin)) in map.iter().enumerate() {
                if i == 1 {
                    out = out.child(pair(id, origin, SUB));
                } else {
                    out = out.child(
                        row()
                            .gap(px(8.))
                            .child(col().flex_1().child(self.resource_link(
                                key,
                                [1, 1, 2, 3][i],
                                id,
                                (i, n),
                                cx,
                            )))
                            .child(short(origin, 12., SUB)),
                    );
                }
            }
        }
        if scope
            .enabled
            .iter()
            .chain(&scope.excluded)
            .all(|m| m.is_empty())
        {
            empty("No capabilities configured")
        } else {
            out
        }
    }
    fn comparison(&self, key: &str, home: &Home, cx: &mut Context<Self>) -> Div {
        let parent = key.rsplit_once('/').map_or("global", |p| p.0);
        let Some(base) = self
            .home_ui
            .baseline
            .as_deref()
            .filter(|b| *b != key && home.scopes.contains_key(*b))
            .or_else(|| {
                home.scopes
                    .keys()
                    .find(|k| k.as_str() == parent && parent != key)
                    .map(String::as_str)
            })
            .or_else(|| {
                home.scopes
                    .keys()
                    .find(|k| k.as_str() != key)
                    .map(String::as_str)
            })
        else {
            return empty("A second context is required to compare access.");
        };
        let mut out = col().child(caption("Compare access against")).child(
            row()
                .id("baseline")
                .role(Role::Button)
                .aria_label("Choose comparison context")
                .cursor_pointer()
                .px(px(10.))
                .h(px(31.))
                .rounded(px(7.))
                .bg(rgb(0x323234))
                .hover(|h| h.bg(rgb(ACTIVE)))
                .child(short(base, 13., FG))
                .child(spacer())
                .child(icon("down", 14., SUB))
                .on_click(cx.listener(|d, _, _, cx| {
                    d.home_ui.choosing = !d.home_ui.choosing;
                    cx.notify();
                })),
        );
        if self.home_ui.choosing {
            return out.children(
                home.scopes
                    .keys()
                    .filter(|k| k.as_str() != key)
                    .enumerate()
                    .map(|(i, k)| {
                        let target = k.clone();
                        line()
                            .id(("baseline", i))
                            .cursor_pointer()
                            .hover(|h| h.bg(rgb(ACTIVE)))
                            .child(short(k, 13., if k == base { BLUE } else { TEXT }))
                            .on_click(cx.listener(move |d, _, _, cx| {
                                d.home_ui.baseline = Some(target.clone());
                                d.home_ui.choosing = false;
                                d.detail = Default::default();
                                cx.notify();
                            }))
                    }),
            );
        }
        let mut count = 0;
        for (i, name) in LABELS.iter().enumerate() {
            let changes = home.scopes[key].changes(&home.scopes[base], i);
            if !changes.is_empty() {
                count += changes.len();
                out = out.child(group_label(&format!("{name} · {}", changes.len())));
                for (id, change) in changes {
                    out = out.child(pair(
                        &id,
                        &change,
                        if change.starts_with("Added") {
                            GOOD
                        } else if change.starts_with("Removed") || change.starts_with("Excluded") {
                            WARN
                        } else {
                            TEXT
                        },
                    ));
                }
            }
        }
        if count == 0 {
            out = out.child(empty("Same access and rule origins."));
        }
        out
    }

    pub(super) fn skill_list(&self, item: &Item, cx: &mut Context<Self>) -> Div {
        col()
            .child(caption("Skills"))
            .children(item.members.iter().enumerate().map(|(n, skill)| {
                let key = skill.key.clone();
                let expanded = self.expanded.as_ref() == Some(&key);
                let matched = self.page == Page::Search
                    && !self.query.is_empty()
                    && self
                        .query
                        .to_lowercase()
                        .split_whitespace()
                        .any(|q| skill.key.to_lowercase().contains(q));
                col()
                    .flex_none()
                    .child(
                        line()
                            .id(("skill", n))
                            .role(Role::Button)
                            .aria_label(skill.key.clone())
                            .cursor_pointer()
                            .hover(|h| h.bg(rgb(ACTIVE)))
                            .child(icon("Skills", 14., if matched { GOOD } else { BLUE }))
                            .child(short(&skill.title, 13., FG))
                            .child(spacer())
                            .child(short(
                                if skill.tone == Tone::Neutral {
                                    &skill.status
                                } else {
                                    &skill.subtitle
                                },
                                12.,
                                SUB,
                            ))
                            .child(icon(if expanded { "down" } else { "next" }, 14., SUB))
                            .on_click(cx.listener(move |d, _, _, cx| d.toggle_member(&key, cx))),
                    )
                    .when(expanded, |d| {
                        d.child(txt(&skill.key, 12.5, BLUE).py(px(6.)))
                            .when(field(skill, "Description") != "—", |d| {
                                d.child(txt(field(skill, "Description"), 13., TEXT).pb(px(6.)))
                            })
                            .child(txt(
                                if skill.status == "Inactive" {
                                    format!("Not selected in {}", skill.subtitle)
                                } else {
                                    format!("{} by {}", skill.status, skill.subtitle)
                                },
                                12.,
                                SUB,
                            ))
                    })
            }))
    }
    pub(super) fn profile(&self, item: &Item, cx: &mut Context<Self>) -> Div {
        let id = item.key.clone();
        let key = field(item, "Context").to_string();
        let open = self.home_ui.profile_open;
        let mut out = col().gap(px(8.)).child(
            row()
                .id("agent-profile")
                .role(Role::Button)
                .aria_label("Profile instructions")
                .cursor_pointer()
                .gap(px(6.))
                .child(icon(if open { "down" } else { "next" }, 15., BLUE))
                .child(short("Profile instructions", 13., BLUE))
                .on_click(cx.listener(move |d, _, _, cx| {
                    d.home_ui.reset();
                    if !open {
                        d.home_ui.profile_open = true;
                        d.request_home(Request::Profile(key.clone(), id.clone()), cx);
                    }
                    cx.notify();
                })),
        );
        if open {
            out = out.child(match &self.home_ui.blocks {
                None => empty("Reading profile…"),
                Some(Err(message)) => empty(message),
                Some(Ok(lines)) => {
                    col().children(lines.iter().map(|(_, body)| txt(body, 13., TEXT)))
                }
            });
        }
        out
    }

    pub(super) fn machine_comparison(&self, cx: &mut Context<Self>) -> Div {
        let mut out=col().gap(px(9.)).child(txt("Compare configuration revisions, profiles and MCP counts. This contacts registered machines over SSH and checks the Git remote.",13.,TEXT));
        if self.home_ui.comparing {
            return out.child(empty("Checking machines…"));
        }
        match &self.home_ui.machines {
            Some(Ok(lines)) => {
                for (name, value) in lines {
                    out = out.child(
                        col()
                            .py(px(8.))
                            .gap(px(4.))
                            .border_b_1()
                            .border_color(rgb(LINE))
                            .child(title(name, 14.))
                            .child(txt(value, 13., TEXT)),
                    );
                }
            }
            Some(Err(message)) => out = out.child(txt(*message, 13., WARN)),
            None => {}
        }
        out.child(
            row()
                .id("machines-check")
                .role(Role::Button)
                .aria_label("Compare machines")
                .cursor_pointer()
                .gap(px(8.))
                .h(px(32.))
                .child(icon("refresh", 15., BLUE))
                .child(short("Compare machines", 13., BLUE))
                .on_click(cx.listener(|d, _, _, cx| d.request_home(Request::Machines, cx))),
        )
    }
    pub(super) fn checks(&self, item: &Item, cx: &mut Context<Self>) -> Div {
        let mut out=col().gap(px(8.)).child(txt("Check local integration files against the pinned configuration. This does not contact the Gateway or update plugins.",13.,TEXT));
        if self.home_ui.checking {
            return out.child(empty("Checking integrations…"));
        }
        match &self.home_ui.checks {
            None => out = out.child(detail::fields(item)),
            Some(Ok(results)) => {
                for (name, value) in results {
                    out = out.child(pair(
                        name,
                        value,
                        if value == "Current" { GOOD } else { WARN },
                    ));
                }
            }
            Some(Err(message)) => out = out.child(txt(*message, 13., WARN)),
        }
        out.child(
            row()
                .id("check")
                .role(Role::Button)
                .aria_label("Run local checks")
                .cursor_pointer()
                .gap(px(8.))
                .h(px(32.))
                .child(icon("refresh", 15., BLUE))
                .child(short("Run local checks", 13., BLUE))
                .on_click(cx.listener(|d, _, _, cx| d.request_home(Request::Local, cx))),
        )
    }
}
