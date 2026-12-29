use super::*;

pub(super) fn state(item: &Item) -> Div {
    row()
        .gap(px(7.))
        .child(dot(tint(item)))
        .child(short(&item.status, 12.5, TEXT))
}
pub(super) fn fields(i: &Item) -> Div {
    col().children(i.fields.iter().map(|(k, v)| {
        row()
            .gap(px(12.))
            .py(px(9.))
            .border_b_1()
            .border_color(rgb(LINE))
            .child(txt(k, 13., SUB).flex_1().min_w_0())
            .child(txt(v, 13., FG).min_w_0().max_w(relative(0.65)).text_right())
    }))
}
fn meters(i: &Item) -> Div {
    col().gap(px(16.)).children(i.meters.iter().map(|m| {
        let color = match m.tone {
            Tone::Alert => WARN,
            Tone::Bad => BAD,
            Tone::Neutral => BLUE,
            Tone::Good => GOOD,
        };
        let window = m.label.strip_suffix(" remaining");
        let mut gauge = col()
            .gap(px(7.))
            .child(
                row()
                    .gap(px(10.))
                    .child(short(window.unwrap_or(&m.label), 13., TEXT))
                    .child(spacer())
                    .child(title(&m.value, 13.)),
            )
            .child(
                div().h(px(6.)).rounded_full().bg(rgb(0x424245)).child(
                    div()
                        .w(relative(m.fraction as f32))
                        .h_full()
                        .bg(rgb(color))
                        .rounded_full(),
                ),
            );
        if let Some(name) = window {
            let reset = field(i, &format!("{name} reset"));
            if reset != "—" && reset != "Unavailable" {
                gauge = gauge.child(short(format!("Resets {reset}"), 11.5, SUB));
            }
        }
        gauge
    }))
}
impl Deck {
    fn account(&self, index: usize, member: &Item, cx: &mut Context<Self>) -> Div {
        let key = member.key.clone();
        let expanded = self.expanded.as_ref() == Some(&key);
        let mut account = col()
            .flex_none()
            .gap(px(14.))
            .py(px(18.))
            .border_t_1()
            .border_color(rgb(LINE))
            .child(
                row()
                    .id(("member", index))
                    .gap(px(9.))
                    .cursor_pointer()
                    .role(Role::Button)
                    .aria_label(format!(
                        "{} · {} · {}",
                        member.provider_name(),
                        member.display_name(),
                        member.status
                    ))
                    .rounded(px(6.))
                    .py(px(4.))
                    .hover(|d| d.bg(rgb(ACTIVE)))
                    .child(account_icon(member, 21., "Accounts", SUB))
                    .child(
                        txt(member.display_name(), 14., FG)
                            .min_w_0()
                            .font_weight(FontWeight::SEMIBOLD),
                    )
                    .child(spacer())
                    .child(
                        row()
                            .gap(px(7.))
                            .child(dot(if member.subtitle == "active" {
                                GOOD
                            } else {
                                WARN
                            }))
                            .child(short(&member.subtitle, 12., TEXT)),
                    )
                    .child(icon(if expanded { "down" } else { "next" }, 15., SUB))
                    .on_click(cx.listener(move |d, _, _, cx| d.toggle_member(&key, cx))),
            );
        if !member.pools.is_empty() {
            account = account.child(txt(
                format!("Shared with {}", member.pools.join(", ")),
                12.,
                SUB,
            ));
        }
        if expanded {
            account = account.child(meters(member));
            if member.fields.is_empty() && member.meters.is_empty() {
                account = account.child(txt("Quota unavailable", 12., SUB));
            }
            for (k, v) in member.fields.iter().filter(|(k, _)| !k.ends_with(" reset")) {
                account = account.child(
                    row()
                        .gap(px(7.))
                        .child(short(k, 12., SUB))
                        .child(short(v, 12., TEXT)),
                );
            }
        } else if !member.meters.is_empty() {
            account = account.child(
                row()
                    .gap(px(22.))
                    .children(member.meters.iter().take(2).map(|m| {
                        let color = match m.tone {
                            Tone::Alert => WARN,
                            Tone::Bad => BAD,
                            _ => GOOD,
                        };
                        col()
                            .flex_1()
                            .gap(px(6.))
                            .child(
                                row()
                                    .gap(px(6.))
                                    .child(short(m.label.trim_end_matches(" remaining"), 12., SUB))
                                    .child(spacer())
                                    .child(short(&m.value, 12., TEXT)),
                            )
                            .child(
                                div().h(px(5.)).rounded_full().bg(rgb(0x414145)).child(
                                    div()
                                        .w(relative(m.fraction as f32))
                                        .h_full()
                                        .rounded_full()
                                        .bg(rgb(color)),
                                ),
                            )
                    })),
            );
        } else {
            account = account.child(txt("Quota unavailable", 12., SUB));
        }
        account
    }
    fn machine_members(&self, group: &Item, activity: bool, cx: &mut Context<Self>) -> Div {
        if group.machine_keys.is_empty() {
            return txt("No machines assigned to this group.", 13., SUB);
        }
        let mut list = col().child(title("Machines", 13.).pb(px(6.)));
        for (index, key) in group.machine_keys.iter().enumerate() {
            let target = Row {
                tool: Tool::Fleet,
                group: 0,
                key: key.clone(),
            };
            let machine = self.item(&target);
            let symbol = if machine.is_some_and(|m| m.subtitle.contains("Linux")) {
                "server"
            } else {
                "Machines"
            };
            let mut line = row()
                .gap(px(10.))
                .py(px(12.))
                .px(px(6.))
                .border_b_1()
                .border_color(rgb(LINE))
                .child(icon(symbol, 18., TEXT))
                .child(
                    col()
                        .flex_1()
                        .gap(px(3.))
                        .child(title(key, 13.5))
                        .when_some(machine, |d, m| d.child(short(&m.subtitle, 12., SUB))),
                );
            if let Some(machine) = machine {
                let mut reading = col().items_end().gap(px(3.)).child(state(machine));
                if activity {
                    let usage = match (machine.occupied, machine.slots) {
                        (Some(n), Some((_, total))) => format!("{n} of {total} slots in use"),
                        (Some(n), None) => format!("{n} in use"),
                        _ => "Activity unknown".into(),
                    };
                    reading = reading.child(short(usage, 12., SUB));
                } else if let (Some(n), Some((_, total))) = (free(machine), machine.slots) {
                    reading = reading.child(short(format!("{n} of {total} slots free"), 12., SUB));
                }
                list = list.child(
                    line.child(reading)
                        .child(icon("next", 15., SUB))
                        .id(("machine", index))
                        .role(Role::Button)
                        .aria_label(format!("Open {key} · {}", machine.status))
                        .cursor_pointer()
                        .hover(|d| d.bg(rgb(ACTIVE)))
                        .on_click(cx.listener(move |d, _, _, cx| d.follow(target.clone(), cx))),
                );
            } else {
                line = line.child(short("No reading", 12., SUB));
                list = list.child(line);
            }
        }
        list
    }
    fn jump(
        &self,
        target: Row,
        text: String,
        index: usize,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        row()
            .id(("jump", index))
            .role(Role::Button)
            .aria_label(text.clone())
            .cursor_pointer()
            .gap(px(8.))
            .h(px(32.))
            .rounded(px(6.))
            .hover(|d| d.bg(rgb(ACTIVE)))
            .child(icon(target.page().name(), 16., BLUE))
            .child(short(text, 13., BLUE))
            .child(icon("next", 14., BLUE))
            .on_click(cx.listener(move |d, _, _, cx| d.follow(target.clone(), cx)))
    }
    pub(super) fn inspector(&self, r: &Row, item: &Item, cx: &mut Context<Self>) -> Div {
        if r.tool == Tool::Home
            && r.group == 0
            && let Some(home) = self.home()
        {
            return self.context_view(item, home, cx);
        }
        if let Some(resources) = item
            .resources
            .as_deref()
            .filter(|s| self.options.demo || s.fresh())
        {
            return self.machine_resources(item, resources, cx);
        }
        let machine_group = r.page() == Page::Section(Tool::Fleet, 1);
        let pool = r.page() == Page::Section(Tool::Cpa, 0);
        let alert = r.page() == Page::Section(Tool::Cpa, 1);
        let mut heading = col().gap(px(7.)).child(
            row()
                .gap(px(12.))
                .child(account_icon(
                    item,
                    26.,
                    r.page().name(),
                    if pool || machine_group || r.is_activity() {
                        BLUE
                    } else {
                        TEXT
                    },
                ))
                .child(
                    txt(item.display_name(), if alert { 18. } else { 23. }, FG)
                        .font_weight(FontWeight::SEMIBOLD)
                        .min_w_0(),
                ),
        );
        if r.is_activity() {
            heading = heading.child(txt(
                format!("{} · {}", item.subtitle, item.status),
                13.,
                SUB,
            ));
        } else if machine_group {
            heading = heading.child(txt(
                format!("{} · {} strategy", item.subtitle, item.status),
                13.,
                SUB,
            ));
        } else if pool {
            heading = heading.child(
                row()
                    .gap(px(10.))
                    .child(txt(format!("Pool · {}", item.subtitle), 13., SUB))
                    .when(item.tone == Tone::Alert, |d| d.child(state(item))),
            );
        } else {
            heading = heading.child(row().gap(px(12.)).child(state(item)).child(short(
                &item.subtitle,
                13.,
                SUB,
            )));
        }
        let mut body = col()
            .px(px(PAD))
            .pt(px(12.))
            .pb(px(32.))
            .flex_none()
            .gap(px(22.))
            .child(heading);
        if pool {
            let mut members = col()
                .id("members")
                .px(px(PAD))
                .pb(px(32.))
                .min_h_0()
                .flex_1()
                .track_scroll(&self.detail)
                .overflow_y_scroll();
            if item.members.is_empty() {
                members = members.child(empty("No accounts reported for this pool."));
            }
            for (idx, member) in item.members.iter().enumerate() {
                members = members.child(self.account(idx, member, cx));
            }
            return col()
                .flex_1()
                .min_h_0()
                .child(body.pb(px(16.)))
                .child(members);
        }
        {
            if alert {
                let mut links = col().gap(px(4.)).child(title("Affected pools", 13.));
                if item.pools.is_empty() {
                    links = links.child(txt("Pool unknown", 13., SUB));
                }
                for (idx, name) in item.pools.iter().enumerate() {
                    let target = Row {
                        tool: Tool::Cpa,
                        group: 0,
                        key: name.clone(),
                    };
                    if self.item(&target).is_some() {
                        links = links.child(self.jump(target, name.clone(), idx, cx));
                    } else {
                        links = links.child(txt(name, 13., TEXT));
                    }
                }
                body = body.child(links);
            } else if let Some(target) = self.related(r) {
                body = body.child(self.jump(target.clone(), format!("Open {}", target.key), 0, cx));
            }
            if !item.meters.is_empty() {
                body = body.child(meters(item));
            }
            if r.tool == Tool::Home && item.key == "\0installation" {
                body = body.child(self.checks(item, cx));
            } else if r.tool == Tool::Home && item.key == "\0machines" {
                body = body.child(self.machine_comparison(cx));
            } else if !item.fields.is_empty() {
                body = body.child(fields(item));
            }
            if r.page() == Page::Section(Tool::Home, 2) && item.status == "Inactive" {
                for (i, (_, key)) in item
                    .fields
                    .iter()
                    .filter(|(k, _)| k == "Available in")
                    .enumerate()
                {
                    let target = Row {
                        tool: Tool::Home,
                        group: 0,
                        key: key.clone(),
                    };
                    if self.item(&target).is_some() {
                        body = body.child(self.jump(target, format!("Inspect {key}"), i + 1, cx));
                    }
                }
            }
            if r.page() == Page::Section(Tool::Home, 2) && item.status == "Selected" {
                body = body.child(self.profile(item, cx));
            }
            if r.page() == Page::Section(Tool::Home, 1) && !item.members.is_empty() {
                body = body.child(self.skill_list(item, cx));
            }
            if r.is_activity() {
                let content = if self.show_slots {
                    self.machine_members(item, true, cx)
                } else {
                    self.running_jobs(item, cx)
                };
                return col()
                    .flex_1()
                    .min_h_0()
                    .child(body.pb(px(10.)).gap(px(14.)).child(self.job_tabs(cx)))
                    .child(
                        col()
                            .id("job-detail")
                            .flex_1()
                            .min_h_0()
                            .px(px(PAD))
                            .pb(px(24.))
                            .track_scroll(&self.detail)
                            .overflow_y_scroll()
                            .child(content.flex_none()),
                    );
            } else if machine_group {
                body = body.child(self.machine_members(item, false, cx));
            }
        }
        col().flex_1().min_h_0().child(
            col()
                .id("inspector")
                .flex_1()
                .min_h_0()
                .track_scroll(&self.detail)
                .overflow_y_scroll()
                .child(body),
        )
    }
}
