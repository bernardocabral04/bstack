use super::*;

impl Deck {
    fn link(
        &self,
        page: Page,
        id: usize,
        compact: bool,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let selected = self.page == page;
        let label = page.name();
        let count = if page == Page::Attention {
            self.entries(page).len()
        } else {
            0
        };
        row()
            .id(("nav", id))
            .role(Role::Button)
            .aria_label(label)
            .aria_selected(selected)
            .cursor_pointer()
            .flex_none()
            .h(px(if compact { 27. } else { 32. }))
            .gap(px(10.))
            .px(px(10.))
            .rounded(px(6.))
            .when(selected, |d| d.bg(rgb(ACTIVE)))
            .hover(|d| d.bg(rgb(ACTIVE)))
            .child(icon(label, 16., if selected { FG } else { BLUE }))
            .child(
                short(label, 13., if selected { FG } else { TEXT }).font_weight(FontWeight::MEDIUM),
            )
            .child(spacer())
            .when(count > 0, |d| d.child(txt(count.to_string(), 12., WARN)))
            .when(page == Page::Search, |d| {
                d.child(
                    txt(hotkey(), 11., SUB)
                        .px(px(5.))
                        .rounded(px(4.))
                        .border_1()
                        .border_color(rgb(0x37383c)),
                )
            })
            .on_click(cx.listener(move |this, _, _, cx| this.go(page, cx)))
    }
    pub(super) fn rail(&self, compact: bool, cx: &mut Context<Self>) -> Div {
        let mut menu = col()
            .gap(px(2.))
            .px(px(10.))
            .pt(px(6.))
            .pb(px(if compact { 8. } else { 20. }))
            .child(self.link(Page::Search, 0, compact, cx))
            .child(self.link(Page::Attention, 2, compact, cx));
        for (i, p) in self.panels.iter().enumerate() {
            menu = menu.child(
                row()
                    .px(px(10.))
                    .pt(px(if compact { 10. } else { 23. }))
                    .pb(px(if compact { 3. } else { 6. }))
                    .child(txt(p.tool.label(), 12., SUB).font_weight(FontWeight::MEDIUM))
                    .child(spacer())
                    .when(p.error.is_some(), |d| d.child(icon("warn", 14., WARN))),
            );
            for (g, _) in sections(p.tool).iter().enumerate() {
                menu =
                    menu.child(self.link(Page::Section(p.tool, g), 10 + i * 10 + g, compact, cx));
            }
        }
        let status = if self.options.demo {
            "Demo workspace".to_string()
        } else {
            format!(
                "{} tool{} installed",
                self.panels.len(),
                if self.panels.len() == 1 { "" } else { "s" }
            )
        };
        col()
            .bg(rgb(RAIL))
            .w(px(191.))
            .flex_none()
            .border_r_1()
            .border_color(rgb(LINE))
            .child(draggable(
                row()
                    .h(px(52.))
                    .flex_none()
                    .px(px(17.))
                    .gap(px(7.))
                    .child(spacer())
                    .child(
                        svg()
                            .data(include_bytes!("../../../assets/mark.svg"))
                            .size(px(21.))
                            .text_color(rgb(FG)),
                    )
                    .child(title("Deck", 15.)),
            ))
            .child(
                col()
                    .id("sidebar")
                    .flex_1()
                    .min_h_0()
                    .track_scroll(&self.nav)
                    .overflow_y_scroll()
                    .child(menu.flex_none()),
            )
            .child(
                row()
                    .gap(px(9.))
                    .flex_none()
                    .h(px(if compact { 38. } else { 48. }))
                    .px(px(20.))
                    .border_t_1()
                    .border_color(rgb(LINE))
                    .child(icon("Pools", 15., SUB))
                    .child(short(status, 12., SUB)),
            )
    }
    pub(super) fn toolbar(&self, cx: &mut Context<Self>) -> Div {
        let selected = self.selected();
        let tool = selected.as_ref().map(|r| r.tool);
        let source = self.panels.iter().find(|p| Some(p.tool) == tool);
        let loading = self
            .panels
            .iter()
            .any(|p| self.page.includes(p.tool) && p.loading);
        let stamp = source
            .and_then(|p| p.updated)
            .map(|(_, t)| format!("Updated {}", crate::clock::Clock::local(t).time()));
        row()
            .h(px(52.))
            .flex_none()
            .px(px(15.))
            .gap(px(7.))
            .child(draggable(
                row().h_full().flex_1().min_w_0().pl(px(8.)).child(short(
                    stamp.unwrap_or_else(|| tool.map_or("Deck", Tool::label).into()),
                    12.,
                    SUB,
                )),
            ))
            .when(
                selected
                    .as_ref()
                    .filter(|r| !r.is_activity() && !r.key.starts_with('\0'))
                    .is_some_and(|r| {
                        r.page() != Page::Section(Tool::Cpa, 1)
                            || self
                                .item(r)
                                .and_then(|i| i.account.as_ref()?.address.as_ref())
                                .is_some()
                    }),
                |d| {
                    d.child(
                        action(
                            "copy",
                            if self.copied {
                                "Copied"
                            } else if matches!(
                                selected.as_ref().map(Row::page),
                                Some(Page::Section(Tool::Cpa, 1))
                            ) {
                                "Copy email"
                            } else {
                                "Copy ID"
                            },
                        )
                        .id("copy")
                        .role(Role::Button)
                        .aria_label("Copy identifier")
                        .cursor_pointer()
                        .hover(|d| d.bg(rgb(ACTIVE)))
                        .on_click(cx.listener(|d, _, _, cx| d.copy(cx))),
                    )
                },
            )
            .child(
                action("refresh", if loading { "Reading…" } else { "" })
                    .id("refresh")
                    .role(Role::Button)
                    .aria_label("Refresh")
                    .cursor_pointer()
                    .hover(|d| d.bg(rgb(ACTIVE)))
                    .on_click(cx.listener(|d, _, _, cx| d.reload(cx))),
            )
    }
}
