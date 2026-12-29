use super::*;

impl Deck {
    fn availability(&self, cx: &mut Context<Self>) -> impl IntoElement {
        row()
            .id("available")
            .role(Role::Button)
            .aria_label("Only show machines with free slots")
            .aria_selected(self.available_only)
            .cursor_pointer()
            .gap(px(7.))
            .h(px(26.))
            .rounded(px(6.))
            .px(px(6.))
            .hover(|d| d.bg(rgb(ACTIVE)))
            .child(
                row()
                    .w(px(23.))
                    .h(px(14.))
                    .rounded_full()
                    .px(px(2.))
                    .bg(rgb(if self.available_only { GOOD } else { 0x404148 }))
                    .when(self.available_only, |d| d.justify_end())
                    .child(div().size(px(10.)).rounded_full().bg(rgb(FG))),
            )
            .child(short("Available only", 12., TEXT))
            .on_click(cx.listener(|d, _, _, cx| d.toggle_available(cx)))
    }
    fn block(&self, page: Page, label: &str, limit: usize, cx: &mut Context<Self>) -> Div {
        let records = self.entries(page);
        let machine = page == Page::Section(Tool::Fleet, 0);
        let mut block = col().flex_none().gap(px(13.));
        let summary = if machine {
            let ready = records
                .iter()
                .filter(|(_, i)| free(i).is_some_and(|n| n > 0))
                .count();
            let available = records.iter().filter_map(|(_, i)| free(i)).sum::<u64>();
            if records.iter().any(|(_, i)| i.slots.is_some()) {
                format!(
                    "{available} free slot{} on {ready} machine{}",
                    if available == 1 { "" } else { "s" },
                    if ready == 1 { "" } else { "s" }
                )
            } else {
                "".into()
            }
        } else {
            format!("{}", records.len())
        };
        let title_row = row()
            .gap(px(10.))
            .child(title(label, 16.))
            .child(short(summary, 12., SUB))
            .child(spacer())
            .when(machine, |d| {
                d.child(self.availability(cx))
                    .child(div().h(px(14.)).w(px(1.)).bg(rgb(LINE)))
            })
            .child(
                row()
                    .id(("see", limit))
                    .cursor_pointer()
                    .gap(px(5.))
                    .role(Role::Button)
                    .aria_label(format!("Open {}", page.name()))
                    .child(txt("View all", 12., TEXT))
                    .child(icon("arrow", 14., SUB))
                    .hover(|d| d.bg(rgb(ACTIVE)))
                    .on_click(cx.listener(move |d, _, _, cx| d.go(page, cx))),
            );
        let mut table = frame().when(page != Page::Attention, |d| d.child(header(page)));
        if records.is_empty() {
            table = table.child(self.zero(page));
        } else {
            for (idx, (r, i)) in records.into_iter().take(limit).enumerate() {
                table = table.child(self.record(page, r, i, idx, cx));
            }
        }
        block = block.child(title_row).child(table);
        block
    }
    fn zero(&self, page: Page) -> Div {
        let mut panels = self.panels.iter().filter(|p| page.includes(p.tool));
        empty(if panels.clone().any(|p| p.loading) {
            "Reading status…"
        } else if panels.any(|p| p.error.is_some() || p.groups.iter().any(|g| g.note.is_some())) {
            "No entries in the available data"
        } else if page == Page::Section(Tool::Fleet, 0) && self.available_only {
            "No machines with confirmed free slots. Turn off Available only to see all machines."
        } else if page == Page::Attention {
            "Nothing needs attention"
        } else if page == Page::Search {
            "No matches. Try another name or status."
        } else {
            "No entries in this section"
        })
    }
    pub(super) fn overview(&self, cx: &mut Context<Self>) -> Div {
        let mut content = col().flex_none().gap(px(28.)).px(px(PAD)).py(px(26.));
        let has = |tool| self.panels.iter().any(|p| p.tool == tool);
        if has(Tool::Fleet) {
            content =
                content.child(self.block(Page::Section(Tool::Fleet, 0), "Machine capacity", 5, cx));
        }
        if has(Tool::Fleet) || has(Tool::Cpa) {
            content = content.child(self.block(Page::Attention, "Needs attention", 4, cx));
        }
        if has(Tool::Fleet) {
            content =
                content.child(self.block(Page::Section(Tool::Fleet, 1), "Recent jobs", 3, cx));
        }
        if has(Tool::Cpa) {
            content =
                content.child(self.block(Page::Section(Tool::Cpa, 0), "Account quotas", 6, cx));
        }
        if has(Tool::Home) {
            content =
                content.child(self.block(Page::Section(Tool::Home, 0), "Active plugins", 7, cx));
        }
        col().flex_1().min_h_0().child(
            col()
                .id("overview")
                .flex_1()
                .min_h_0()
                .overflow_y_scroll()
                .track_scroll(&self.list)
                .child(content),
        )
    }

    pub(super) fn table(&self, cx: &mut Context<Self>) -> Div {
        let page = self.page;
        let entries = self.entries(page);
        let mut top = row().flex_none().h(px(76.)).gap(px(10.));
        if page == Page::Search {
            top = top.child(
                row()
                    .gap(px(9.))
                    .flex_1()
                    .min_w_0()
                    .child(icon("Search", 18., SUB))
                    .child(short(
                        if self.query.is_empty() {
                            "Search tools, names and status…"
                        } else {
                            &self.query
                        },
                        16.,
                        if self.query.is_empty() { SUB } else { FG },
                    ))
                    .child(div().h(px(18.)).w(px(1.)).bg(rgb(BLUE))),
            );
        } else {
            top = top.child(title(page.name(), 21.)).child(spacer());
        }
        top = top
            .when(page == Page::Section(Tool::Fleet, 0), |d| {
                d.child(self.availability(cx))
            })
            .child(txt(
                format!(
                    "{} result{}",
                    entries.len(),
                    if entries.len() == 1 { "" } else { "s" }
                ),
                12.,
                SUB,
            ))
            .child(
                button("sort", self.sort.label(page))
                    .id("sort")
                    .role(Role::Button)
                    .aria_label("Change sort order")
                    .cursor_pointer()
                    .hover(|d| d.bg(rgb(ACTIVE)))
                    .on_click(cx.listener(|d, _, _, cx| d.sort_next(cx))),
            );
        let mut list = col()
            .id("table")
            .track_scroll(&self.list)
            .flex_1()
            .min_h_0()
            .overflow_y_scroll();
        if entries.is_empty() {
            list = list.child(self.zero(page))
        }
        for (index, (r, i)) in entries.into_iter().enumerate() {
            list = list.child(self.record(page, r, i, index, cx));
        }
        col()
            .flex_1()
            .min_h_0()
            .px(px(PAD))
            .pb(px(20.))
            .child(top)
            .child(header(page).rounded_t(px(7.)))
            .child(list)
    }
}
