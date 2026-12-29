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
            .child(icon(label, 16., if selected { FG } else { SUB }))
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
            .child(self.link(Page::Overview, 1, compact, cx))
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
            .w(px(208.))
            .flex_none()
            .border_r_1()
            .border_color(rgb(LINE))
            .child(
                row()
                    .id("home")
                    .role(Role::Button)
                    .aria_label("Deck overview")
                    .cursor_pointer()
                    .h(px(if compact { 52. } else { 62. }))
                    .flex_none()
                    .px(px(19.))
                    .gap(px(9.))
                    .child(
                        svg()
                            .data(include_bytes!("../../../assets/mark.svg"))
                            .size(px(25.))
                            .text_color(rgb(FG)),
                    )
                    .child(title("Deck", 18.))
                    .on_click(cx.listener(|d, _, _, cx| d.go(Page::Overview, cx))),
            )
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
    pub(super) fn bar(&self, cx: &mut Context<Self>) -> Div {
        let page = self.page;
        let loading = self
            .panels
            .iter()
            .any(|p| page.includes(p.tool) && p.loading);
        let stamp = self
            .panels
            .iter()
            .filter(|p| page.includes(p.tool))
            .filter_map(|p| p.updated)
            .map(|(_, t)| t)
            .min();
        let back = self.opened.is_some() || page == Page::Search;
        row()
            .h(px(52.))
            .flex_none()
            .px(px(22.))
            .gap(px(10.))
            .border_b_1()
            .border_color(rgb(LINE))
            .when(back, |d| {
                d.child(
                    row()
                        .id("back")
                        .role(Role::Button)
                        .aria_label("Go back")
                        .cursor_pointer()
                        .rounded(px(5.))
                        .p(px(4.))
                        .hover(|d| d.bg(rgb(ACTIVE)))
                        .child(icon("back", 16., FG))
                        .on_click(cx.listener(|d, _, _, cx| d.back(cx))),
                )
            })
            .child(icon(page.name(), 16., SUB))
            .when_some(
                if let Page::Section(tool, _) = page {
                    Some(tool)
                } else {
                    None
                },
                |d, tool| {
                    d.child(short(tool.label(), 13., SUB))
                        .child(icon("next", 12., SUB))
                },
            )
            .child(title(page.name(), 13.))
            .when_some(self.opened.as_ref().and_then(|r| self.item(r)), |d, i| {
                d.child(icon("next", 12., SUB))
                    .child(short(&i.title, 13., TEXT).max_w(px(190.)))
            })
            .child(spacer())
            .when_some(stamp, |d, t| {
                d.child(short(
                    format!("Updated {:02}:{:02} UTC", t.hour(), t.minute()),
                    12.,
                    SUB,
                ))
            })
            .when(!self.options.demo, |d| {
                d.child(
                    button("refresh", if loading { "Refreshing" } else { "Refresh" })
                        .id("refresh")
                        .role(Role::Button)
                        .aria_label("Refresh")
                        .cursor_pointer()
                        .hover(|d| d.bg(rgb(ACTIVE)))
                        .on_click(cx.listener(|d, _, _, cx| d.reload(cx))),
                )
            })
    }
}
