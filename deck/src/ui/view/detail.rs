use super::*;

impl Deck {
    pub(super) fn detail_page(&self, r: &Row, item: &Item, cx: &mut Context<Self>) -> Div {
        let mut content = col()
            .flex_none()
            .px(px(PAD))
            .py(px(28.))
            .gap(px(20.))
            .child(
                row()
                    .gap(px(9.))
                    .child(icon(r.page().name(), 17., SUB))
                    .child(short(
                        format!("{}   /   {}", r.tool.label(), r.page().name()),
                        13.,
                        SUB,
                    ))
                    .child(spacer())
                    .child(
                        button(
                            "copy",
                            if self.copied {
                                "Copied"
                            } else if r.page() == Page::Section(Tool::Cpa, 2) {
                                "Copy account"
                            } else {
                                "Copy ID"
                            },
                        )
                        .id("copy")
                        .cursor_pointer()
                        .role(Role::Button)
                        .aria_label("Copy identifier")
                        .hover(|d| d.bg(rgb(ACTIVE)))
                        .on_click(cx.listener(|d, _, _, cx| d.copy(cx))),
                    ),
            )
            .child(
                col()
                    .gap(px(6.))
                    .child(txt(&item.title, 24., FG).font_weight(FontWeight::SEMIBOLD))
                    .child(row().gap(px(16.)).child(status(item)).child(short(
                        &item.subtitle,
                        13.,
                        SUB,
                    ))),
            );
        if !item.meters.is_empty() {
            let mut meters = frame()
                .bg(rgb(SURFACE))
                .px(px(20.))
                .py(px(19.))
                .gap(px(18.));
            for m in &item.meters {
                let color = match m.tone {
                    Tone::Alert => WARN,
                    Tone::Bad => BAD,
                    Tone::Neutral => 0xb3b6c1,
                    Tone::Good => GOOD,
                };
                meters = meters.child(
                    col()
                        .gap(px(8.))
                        .child(
                            row()
                                .child(short(&m.label, 13., TEXT))
                                .child(spacer())
                                .child(short(&m.value, 13., FG)),
                        )
                        .child(
                            div().h(px(5.)).rounded_full().bg(rgb(0x303136)).child(
                                div()
                                    .w(relative(m.fraction as f32))
                                    .h_full()
                                    .bg(rgb(color))
                                    .rounded_full(),
                            ),
                        ),
                );
            }
            content = content.child(meters);
        }
        if let Some(target) = self.related(r) {
            let text = format!("Open {}", target.key.chars().take(40).collect::<String>());
            content = content.child(
                row().child(
                    button("arrow", text)
                        .id("related")
                        .cursor_pointer()
                        .role(Role::Button)
                        .aria_label("Open related record")
                        .hover(|d| d.bg(rgb(ACTIVE)))
                        .on_click(cx.listener(move |d, _, _, cx| {
                            d.go(target.page(), cx);
                            d.open(target.clone(), cx)
                        })),
                ),
            );
        }
        let fields = col().children(item.fields.iter().map(|(k, v)| {
            row()
                .gap(px(16.))
                .border_t_1()
                .border_color(rgb(LINE))
                .py(px(12.))
                .child(txt(k, 13., SUB).flex_1().min_w_0())
                .child(txt(v, 13., FG).min_w_0().text_right().max_w(relative(0.65)))
        }));
        content = content.child(fields);
        col().flex_1().min_h_0().child(
            col()
                .id("details")
                .track_scroll(&self.detail)
                .flex_1()
                .min_h_0()
                .overflow_y_scroll()
                .child(content),
        )
    }
}
