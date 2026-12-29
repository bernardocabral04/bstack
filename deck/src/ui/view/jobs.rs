use super::*;

impl Deck {
    pub(super) fn job_tabs(&self, cx: &mut Context<Self>) -> Div {
        row()
            .gap(px(2.))
            .p(px(2.))
            .w(px(194.))
            .rounded(px(7.))
            .bg(rgb(0x323234))
            .children(
                ["Running", "Slots"]
                    .into_iter()
                    .enumerate()
                    .map(|(index, name)| {
                        let active = self.show_slots == (index == 1);
                        row()
                            .id(("job-tab", index))
                            .role(Role::Button)
                            .aria_label(name)
                            .aria_selected(active)
                            .justify_center()
                            .flex_1()
                            .h(px(24.))
                            .rounded(px(5.))
                            .cursor_pointer()
                            .when(active, |d| d.bg(rgb(0x555559)))
                            .when(!active, |d| d.hover(|d| d.bg(rgb(ACTIVE))))
                            .child(short(name, 12.5, FG))
                            .on_click(
                                cx.listener(move |d, _, _, cx| d.set_slots_tab(index == 1, cx)),
                            )
                    }),
            )
    }

    pub(super) fn running_jobs(&self, overview: &Item, cx: &mut Context<Self>) -> Div {
        let fleet = self.panels.iter().find(|p| p.tool == Tool::Fleet).unwrap();
        let mut machines = overview.machine_keys.clone();
        let managed: Vec<_> = fleet.groups[2]
            .items
            .iter()
            .filter(|job| job.status == "running")
            .collect();
        for job in &managed {
            if !machines.contains(&job.subtitle) {
                machines.push(job.subtitle.clone());
            }
        }
        let mut list = col().gap(px(14.));
        for (index, key) in machines.iter().enumerate() {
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
            let mut section = col().flex_none();
            let header = row()
                .gap(px(8.))
                .h(px(34.))
                .rounded(px(5.))
                .child(icon(symbol, 16., BLUE))
                .child(title(key, 14.));
            if let Some(machine) = machine {
                section = section.child(
                    header
                        .id(("running-machine", index))
                        .role(Role::Button)
                        .aria_label(format!("Open {key}"))
                        .cursor_pointer()
                        .hover(|d| d.bg(rgb(ACTIVE)))
                        .child(icon("next", 14., SUB))
                        .on_click(cx.listener(move |d, _, _, cx| d.follow(target.clone(), cx))),
                );
                for task in &machine.running {
                    let info = match &task.directory {
                        Some(folder) => format!("{folder} · PID {}", task.pid),
                        None => format!("PID {}", task.pid),
                    };
                    section = section.child(
                        row()
                            .gap(px(10.))
                            .py(px(8.))
                            .pl(px(4.))
                            .border_b_1()
                            .border_color(rgb(LINE))
                            .child(dot(GOOD))
                            .child(
                                col()
                                    .flex_1()
                                    .gap(px(2.))
                                    .child(title(&task.command, 13.))
                                    .child(short(info, 12., SUB)),
                            )
                            .child(short(&task.elapsed, 12., TEXT)),
                    );
                }
                if overview.machine_keys.contains(key) {
                    let note = match machine.occupied {
                        None => Some("Activity unknown"),
                        Some(0) => Some("No occupied slots"),
                        Some(_) if machine.running.is_empty() && fleet.loading => {
                            Some("Reading job details…")
                        }
                        Some(_) if machine.running.is_empty() => Some("Job details unavailable"),
                        Some(count) if count != machine.running.len() as u64 => {
                            Some("Job and slot counts differ. Refresh to check again.")
                        }
                        _ => None,
                    };
                    if let Some(note) = note {
                        section = section.child(txt(note, 12.5, SUB).pl(px(24.)));
                    }
                }
            } else {
                section = section.child(header);
            }
            for (id, job) in managed
                .iter()
                .enumerate()
                .filter(|(_, job)| &job.subtitle == key)
            {
                let target = Row {
                    tool: Tool::Fleet,
                    group: 2,
                    key: job.key.clone(),
                };
                section = section.child(
                    row()
                        .id(("running-managed", id))
                        .role(Role::Button)
                        .aria_label(format!("Open managed job {}", job.key))
                        .cursor_pointer()
                        .gap(px(10.))
                        .py(px(10.))
                        .pl(px(4.))
                        .hover(|d| d.bg(rgb(ACTIVE)))
                        .child(dot(GOOD))
                        .child(title(&job.title, 13.).flex_1())
                        .child(short("Managed", 12., SUB))
                        .child(icon("next", 14., SUB))
                        .on_click(cx.listener(move |d, _, _, cx| d.follow(target.clone(), cx))),
                );
            }
            list = list.child(section);
        }
        list
    }
}
