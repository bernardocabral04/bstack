use super::super::MachineTab;
use super::*;

fn condensed(r: &Row, i: &Item) -> (String, String) {
    if r.is_activity() {
        return (i.subtitle.clone(), String::new());
    }
    match r.page() {
        Page::Section(Tool::Cpa, 0) => {
            let warnings = i
                .members
                .iter()
                .filter(|m| matches!(m.tone, Tone::Alert | Tone::Bad))
                .count();
            (
                i.subtitle.clone(),
                if i.tone == Tone::Alert {
                    "Partial".into()
                } else if warnings > 0 {
                    format!("{warnings} flagged")
                } else {
                    String::new()
                },
            )
        }
        Page::Section(Tool::Cpa, 1) => (
            scope(i),
            if field(i, "Remaining") != "—" {
                format!("{} left", field(i, "Remaining"))
            } else {
                i.status.clone()
            },
        ),
        Page::Section(Tool::Fleet, 0) => {
            let detail = match (free(i), i.slots) {
                (Some(n), Some((_, total))) => format!("{n} of {total} slots free"),
                _ => i.subtitle.clone(),
            };
            let state = if i.release_unverified {
                "Unverified"
            } else {
                &i.status
            };
            (detail, state.to_owned())
        }
        Page::Section(Tool::Home, 0) => (i.subtitle.clone(), String::new()),
        _ => (i.subtitle.clone(), i.status.clone()),
    }
}
impl Deck {
    pub(super) fn zero(&self) -> &'static str {
        let mut panels = self.panels.iter().filter(|p| self.page.includes(p.tool));
        if panels.clone().any(|p| p.loading) {
            "Reading status…"
        } else if panels.any(|p| p.error.is_some() || p.groups.iter().any(|g| g.note.is_some())) {
            "No entries in the available data"
        } else if self.page == Page::Section(Tool::Fleet, 0) {
            match self.machine_tab {
                MachineTab::Active => "No active machines",
                MachineTab::Available => "No confirmed free slots",
                MachineTab::Archived => "No archived machines",
            }
        } else if self.page == Page::Section(Tool::Fleet, 1) {
            "No machine groups configured"
        } else if self.page == Page::Section(Tool::Fleet, 2) {
            "No managed jobs or inventory machines reported"
        } else if self.page == Page::Section(Tool::Home, 2) {
            "No agent profiles selected for this context"
        } else if self.page == Page::Section(Tool::Home, 3) {
            "No MCP servers selected for this context"
        } else if self.page == Page::Attention {
            "Nothing needs attention"
        } else if self.page == Page::Search {
            "No matches"
        } else {
            "No entries"
        }
    }

    fn record(
        &self,
        index: usize,
        r: &Row,
        item: &Item,
        selected: bool,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let (sub, status) = condensed(r, item);
        let color = if selected { 0xe0edff } else { SUB };
        let alarm = matches!(item.tone, Tone::Bad | Tone::Alert);
        let label = if r.page() == Page::Section(Tool::Fleet, 0) && item.subtitle.contains("Linux")
        {
            "server"
        } else {
            r.page().name()
        };
        row()
            .id(("item", index))
            .role(Role::Button)
            .aria_selected(selected)
            .aria_label(format!(
                "{} {} {sub} {status}",
                item.provider_name(),
                item.display_name()
            ))
            .px(px(11.))
            .gap(px(10.))
            .h(px(59.))
            .flex_none()
            .rounded(px(8.))
            .cursor_pointer()
            .when(selected, |d| d.bg(rgb(0x0866d4)))
            .when(!selected, |d| d.hover(|h| h.bg(rgb(0x303033))))
            .child(account_icon(
                item,
                18.,
                label,
                if selected {
                    FG
                } else if alarm {
                    tint(item)
                } else {
                    SUB
                },
            ))
            .child(
                col()
                    .flex_1()
                    .gap(px(3.))
                    .child(short(item.display_name(), 13.5, FG).font_weight(FontWeight::SEMIBOLD))
                    .child(
                        row()
                            .gap(px(5.))
                            .child(short(sub, 12., color))
                            .child(spacer())
                            .when(!status.is_empty(), |d| {
                                d.child(
                                    short(
                                        status,
                                        11.5,
                                        if selected {
                                            color
                                        } else if alarm {
                                            tint(item)
                                        } else {
                                            SUB
                                        },
                                    )
                                    .max_w(relative(if item.archived { 0.62 } else { 0.52 })),
                                )
                            }),
                    ),
            )
            .on_click(cx.listener(move |d, _, _, cx| d.focus_row(index, cx)))
    }
    pub(super) fn collection(&self, narrow: bool, cx: &mut Context<Self>) -> Div {
        let page = self.page;
        let entries = self.entries(page);
        let selected = self.selected();
        let mut list = col()
            .id("items")
            .track_scroll(&self.list)
            .flex_1()
            .min_h_0()
            .px(px(7.))
            .pb(px(10.))
            .gap(px(2.))
            .overflow_y_scroll();
        let jobs = (page == Page::Section(Tool::Fleet, 2))
            .then(|| {
                self.panels
                    .iter()
                    .find(|p| p.tool == Tool::Fleet)?
                    .groups
                    .get(2)
            })
            .flatten();
        for (index, (r, i)) in entries.iter().enumerate() {
            let record = self.record(index, r, i, selected.as_ref() == Some(r), cx);
            if r.is_activity() {
                // Keep one scroll child per selectable row for keyboard navigation.
                let mut header = col().flex_none().child(record).child(
                    txt("Managed jobs", 12., SUB)
                        .font_weight(FontWeight::MEDIUM)
                        .px(px(11.))
                        .pt(px(20.))
                        .pb(px(6.)),
                );
                if let Some(group) = jobs
                    && group.items.is_empty()
                {
                    let message = if group.note.is_some() {
                        "Job list unavailable"
                    } else {
                        "No managed jobs reported"
                    };
                    header = header.child(txt(message, 13., TEXT).px(px(11.)).py(px(6.)));
                }
                list = list.child(header);
            } else {
                list = list.child(record);
            }
        }
        let count = entries.len();
        let mut body = col()
            .h_full()
            .w(px(if narrow { 236. } else { 278. }))
            .flex_none()
            .bg(rgb(SURFACE))
            .border_r_1()
            .border_color(rgb(LINE))
            .child(
                row()
                    .h(px(52.))
                    .flex_none()
                    .pl(px(17.))
                    .pr(px(10.))
                    .gap(px(6.))
                    .child(draggable(
                        row()
                            .h_full()
                            .min_w_0()
                            .flex_1()
                            .child(title(page.name(), 15.)),
                    ))
                    .child(
                        action(
                            "sort",
                            if self.sort == super::super::Sort::Default {
                                ""
                            } else {
                                self.sort.label(page)
                            },
                        )
                        .id("sort")
                        .role(Role::Button)
                        .aria_label("Change sort order")
                        .cursor_pointer()
                        .hover(|d| d.bg(rgb(ACTIVE)))
                        .on_click(cx.listener(|d, _, _, cx| d.sort_next(cx))),
                    ),
            );
        if matches!(page, Page::Section(Tool::Home, 1..=4))
            && let Some(home) = self.home()
        {
            body = body.child(
                row()
                    .id("scope")
                    .role(Role::Button)
                    .aria_label("Choose context")
                    .cursor_pointer()
                    .mx(px(10.))
                    .mb(px(10.))
                    .px(px(9.))
                    .h(px(29.))
                    .flex_none()
                    .rounded(px(7.))
                    .bg(rgb(0x323234))
                    .hover(|d| d.bg(rgb(ACTIVE)))
                    .gap(px(7.))
                    .child(icon("Contexts", 14., BLUE))
                    .child(short(&home.current, 12.5, TEXT))
                    .child(spacer())
                    .child(icon("down", 14., SUB))
                    .on_click(cx.listener(|d, _, _, cx| d.go(Page::Section(Tool::Home, 0), cx))),
            );
        }
        if page == Page::Search {
            body = body.child(
                row()
                    .mx(px(10.))
                    .mb(px(10.))
                    .px(px(9.))
                    .gap(px(5.))
                    .rounded(px(8.))
                    .h(px(29.))
                    .flex_none()
                    .bg(rgb(ACTIVE))
                    .border_1()
                    .border_color(rgb(BLUE))
                    .child(icon("Search", 14., SUB))
                    .child(short(
                        if self.query.is_empty() {
                            "Search Deck"
                        } else {
                            &self.query
                        },
                        13.,
                        if self.query.is_empty() { SUB } else { FG },
                    ))
                    .child(div().w(px(1.)).h(px(15.)).bg(rgb(BLUE))),
            );
        }
        if page == Page::Section(Tool::Fleet, 0) {
            body = body.child(
                row()
                    .mx(px(11.))
                    .mb(px(10.))
                    .p(px(2.))
                    .rounded(px(7.))
                    .flex_none()
                    .bg(rgb(0x323234))
                    .children(MachineTab::TABS.into_iter().enumerate().map(
                        |(index, (tab, name))| {
                            let active = self.machine_tab == tab;
                            row()
                                .id(("filter", index))
                                .role(Role::Button)
                                .aria_label(name)
                                .aria_selected(active)
                                .justify_center()
                                .flex_1()
                                .h(px(23.))
                                .rounded(px(5.))
                                .cursor_pointer()
                                .when(active, |d| d.bg(rgb(0x555559)))
                                .child(short(name, 12., FG))
                                .on_click(
                                    cx.listener(move |d, _, _, cx| d.select_machine_tab(tab, cx)),
                                )
                        },
                    )),
            );
        }
        let summary = if page == Page::Section(Tool::Fleet, 0) {
            let suffix = if count == 1 { "" } else { "s" };
            if self.machine_tab == MachineTab::Archived {
                let unverified = entries.iter().filter(|(_, i)| i.release_unverified).count();
                if unverified > 0 {
                    format!("{count} archived · {unverified} unverified")
                } else {
                    format!("{count} archived machine{suffix}")
                }
            } else {
                let available = entries.iter().filter_map(|(_, i)| free(i)).sum::<u64>();
                let slots = if available == 1 { "slot" } else { "slots" };
                format!("{count} machine{suffix} · {available} confirmed free {slots}")
            }
        } else if let Some(group) = jobs {
            let n = group.items.len();
            if n == 0 && group.note.is_some() {
                "Managed jobs unavailable".into()
            } else {
                format!("{n} managed job{}", if n == 1 { "" } else { "s" })
            }
        } else if page == Page::Section(Tool::Fleet, 1) {
            format!("{count} group{}", if count == 1 { "" } else { "s" })
        } else {
            format!("{count} item{}", if count == 1 { "" } else { "s" })
        };
        body.child(list).child(
            row()
                .h(px(35.))
                .border_t_1()
                .border_color(rgb(LINE))
                .flex_none()
                .justify_center()
                .child(short(summary, 11.5, SUB)),
        )
    }
}
