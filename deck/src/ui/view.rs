use super::{Deck, Panel};
use crate::{
    Refresh,
    model::{Gauge, Item, Tone},
};
use gpui::{Context, Div, FontWeight, Render, Role, Window, div, prelude::*, px, rgb, svg};

const INK: u32 = 0x17202e;
const SLATE: u32 = 0x212d3f;
const WELL: u32 = 0x1b2535;
const LINE: u32 = 0x334156;
const PAPER: u32 = 0xf1f6fd;
const FAINT: u32 = 0xadbcd2;
const IRIS: u32 = 0xb4b5ff;
const MINT: u32 = 0x61dabd;
const AMBER: u32 = 0xffbe78;
const RED: u32 = 0xff8e99;
const SELECTED: u32 = 0x303f58;

fn accent(t: Tone) -> u32 {
    match t {
        Tone::Good => MINT,
        Tone::Alert => AMBER,
        Tone::Neutral => IRIS,
        Tone::Bad => RED,
    }
}

fn horizontal() -> Div {
    div().flex().flex_row().items_center()
}
fn stack() -> Div {
    div().flex().flex_col()
}

fn icon(name: &str, size: f32, color: u32) -> impl IntoElement {
    let path = match name {
        "fleet" => {
            r#"<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h2M7 17.5h2"/>"#
        }
        "agent-home" => r#"<path d="M3 11 12 3 21 11V20H3Z M9 20V14H15V20"/>"#,
        "cpa-status" => {
            r#"<path d="M3 17a10 10 0 1 1 18 0 M12 14l5-6 M4 17h16"/><circle cx="12" cy="14" r="1"/>"#
        }
        "Machines" => {
            r#"<rect x="2" y="4" width="20" height="13" rx="2"/><path d="M12 17v4M8 21h8"/>"#
        }
        "Jobs" => r#"<path d="m6 4 14 8-14 8Z"/>"#,
        "Accounts" => r#"<circle cx="12" cy="8" r="4"/><path d="M4 20a8 7 0 0 1 16 0"/>"#,
        "Alerts" => r#"<path d="M4 17h16l-2-4V9a6 6 0 0 0-12 0v4zM10 20h4"/>"#,
        "refresh" => {
            r#"<path d="M20 4v6h-6 M4 20v-6h6 M20 10a8.3 8.3 0 0 0-15-3 M4 14a8.3 8.3 0 0 0 15 3"/>"#
        }
        _ => r#"<path d="m12 3 10 5-10 5L2 8ZM2 12l10 5 10-5M2 16l10 5 10-5"/>"#,
    };
    let data = format!(
        r#"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">{path}</svg>"#
    );
    svg()
        .data(data.as_bytes())
        .size(px(size))
        .text_color(rgb(color))
        .flex_none()
}

fn label(value: impl Into<String>, size: f32, color: u32) -> Div {
    div()
        .text_size(px(size))
        .line_height(px(size + 6.))
        .text_color(rgb(color))
        .child(value.into())
}

fn mark() -> Div {
    horizontal()
        .gap(px(4.))
        .items_end()
        .children([15., 26., 20.].into_iter().enumerate().map(|(i, h)| {
            div()
                .w(px(6.))
                .h(px(h))
                .rounded(px(2.))
                .bg(rgb([IRIS, MINT, PAPER][i]))
        }))
}

fn state(item: &Item) -> Div {
    horizontal()
        .gap(px(6.))
        .child(div().size(px(6.)).rounded_full().bg(rgb(accent(item.tone))))
        .child(label(&item.status, 12., accent(item.tone)).truncate())
}

fn meter(g: &Gauge) -> Div {
    let count = (g.fraction * 44.).round() as usize;
    stack()
        .gap(px(9.))
        .child(
            horizontal()
                .justify_between()
                .child(label(&g.label, 14., PAPER).truncate())
                .child(
                    label(&g.value, 14., accent(g.tone))
                        .font_weight(FontWeight::SEMIBOLD)
                        .flex_none(),
                ),
        )
        .child(horizontal().gap(px(3.)).w_full().children((0..44).map(|i| {
            div()
                .flex_1()
                .h(px(23.))
                .rounded(px(2.))
                .bg(rgb(if i < count { accent(g.tone) } else { LINE }))
        })))
}

fn detail(item: &Item) -> Div {
    stack()
        .gap(px(25.))
        .px(px(35.))
        .py(px(30.))
        .child(
            stack()
                .gap(px(7.))
                .child(state(item))
                .child(
                    label(&item.title, 29., PAPER)
                        .w_full()
                        .font_weight(FontWeight::SEMIBOLD),
                )
                .child(label(&item.subtitle, 14., FAINT)),
        )
        .when(!item.meters.is_empty(), |el| {
            el.child(stack().gap(px(22.)).children(item.meters.iter().map(meter)))
        })
        .child(stack().children(item.fields.iter().map(|(k, v)| {
            horizontal()
                .w_full()
                .border_t_1()
                .border_color(rgb(LINE))
                .gap(px(16.))
                .py(px(11.))
                .child(label(k, 13., FAINT).flex_1().min_w_0())
                .child(label(v, 13., PAPER).text_right().max_w(px(260.)).min_w_0())
        })))
}

fn hint(title: &str, body: &str) -> Div {
    stack()
        .flex_1()
        .justify_center()
        .items_center()
        .p(px(32.))
        .gap(px(10.))
        .child(label(title, 21., PAPER).font_weight(FontWeight::SEMIBOLD))
        .child(label(body, 14., FAINT).max_w(px(420.)).text_center())
}

impl Deck {
    fn header(&self, cx: &mut Context<Self>) -> Div {
        let demo = self.options.demo;
        let loading = self.panels.get(self.active).is_some_and(|p| p.loading);
        horizontal()
            .h(px(73.))
            .flex_none()
            .px(px(25.))
            .gap(px(12.))
            .bg(rgb(INK))
            .border_b_1()
            .border_color(rgb(LINE))
            .child(mark())
            .child(
                label("Deck", 23., PAPER)
                    .font_weight(FontWeight::BOLD)
                    .mr(px(14.)),
            )
            .children(self.panels.iter().enumerate().map(|(i, p)| {
                let selected = i == self.active;
                let fg = if selected { PAPER } else { FAINT };
                horizontal()
                    .id(("tool", i))
                    .gap(px(8.))
                    .h(px(36.))
                    .px(px(12.))
                    .rounded(px(9.))
                    .role(Role::Button)
                    .aria_label(p.tool.label())
                    .aria_selected(selected)
                    .cursor_pointer()
                    .hover(|x| x.bg(rgb(SLATE)))
                    .when(selected, |x| x.bg(rgb(SELECTED)))
                    .child(icon(
                        p.tool.program(),
                        17.,
                        if selected { MINT } else { fg },
                    ))
                    .child(label(p.tool.label(), 14., fg).font_weight(FontWeight::MEDIUM))
                    .on_click(cx.listener(move |this, _, _, cx| this.select_tool(i, cx)))
            }))
            .child(div().flex_1())
            .when(demo, |el| {
                el.child(label("Demo", 12., AMBER).font_weight(FontWeight::SEMIBOLD))
            })
            .when(!demo, |el| {
                el.child(
                    horizontal()
                        .id("refresh")
                        .cursor_pointer()
                        .gap(px(7.))
                        .rounded(px(8.))
                        .px(px(10.))
                        .h(px(33.))
                        .role(Role::Button)
                        .aria_label("Refresh")
                        .hover(|x| x.bg(rgb(SLATE)))
                        .child(icon("refresh", 16., MINT))
                        .child(label(
                            if loading { "Reading…" } else { "Refresh" },
                            13.,
                            PAPER,
                        ))
                        .on_click(cx.listener(|this, _, _, cx| this.reload(cx))),
                )
            })
    }

    fn sidebar(&self, p: &Panel, cx: &mut Context<Self>) -> Div {
        let group = p.group().unwrap();
        let count = group.items.len();
        let mut body = stack()
            .w(px(338.))
            .flex_none()
            .bg(rgb(WELL))
            .border_r_1()
            .border_color(rgb(LINE))
            .child(horizontal().px(px(16.)).gap(px(4.)).py(px(18.)).children(
                p.groups.iter().enumerate().map(|(idx, g)| {
                    let selected = idx == p.selection.group;
                    horizontal()
                        .id(("group", idx))
                        .cursor_pointer()
                        .gap(px(7.))
                        .h(px(30.))
                        .px(px(9.))
                        .rounded(px(7.))
                        .role(Role::Button)
                        .aria_label(g.label)
                        .aria_selected(selected)
                        .when(selected, |d| d.bg(rgb(SELECTED)))
                        .hover(|d| d.bg(rgb(LINE)))
                        .child(
                            label(g.label, 13., if selected { PAPER } else { FAINT })
                                .font_weight(FontWeight::MEDIUM),
                        )
                        .child(label(
                            g.items.len().to_string(),
                            12.,
                            if selected { MINT } else { FAINT },
                        ))
                        .on_click(cx.listener(move |this, _, _, cx| this.switch_group(idx, cx)))
                }),
            ));
        if let Some(note) = group.note {
            body = body.child(label(note, 12., AMBER).px(px(24.)).pb(px(10.)));
        }
        body.child(
            stack()
                .id("list")
                .track_scroll(&self.list)
                .overflow_y_scroll()
                .min_h_0()
                .flex_1()
                .px(px(13.))
                .gap(px(4.))
                .children((0..count).map(|index| {
                    let item = &group.items[index];
                    let selected = index == p.selection.row;
                    horizontal()
                        .id(("row", index))
                        .flex_none()
                        .h(px(66.))
                        .rounded(px(10.))
                        .px(px(12.))
                        .gap(px(12.))
                        .role(Role::Button)
                        .aria_label(format!("{} {}", item.title, item.status))
                        .aria_selected(selected)
                        .cursor_pointer()
                        .hover(|d| d.bg(rgb(if selected { SELECTED } else { SLATE })))
                        .when(selected, |d| d.bg(rgb(SELECTED)))
                        .child(icon(group.label, 19., if selected { MINT } else { FAINT }))
                        .child(
                            stack()
                                .min_w_0()
                                .flex_1()
                                .gap(px(3.))
                                .child(
                                    label(&item.title, 15., PAPER)
                                        .truncate()
                                        .font_weight(FontWeight::MEDIUM),
                                )
                                .child(label(&item.subtitle, 12., FAINT).truncate()),
                        )
                        .child(state(item).max_w(px(102.)))
                        .on_click(cx.listener(move |this, _, _, cx| this.select_row(index, cx)))
                })),
        )
    }

    fn body(&self, cx: &mut Context<Self>) -> Div {
        let Some(p) = self.panels.get(self.active) else {
            return hint(
                "Connect a tool",
                "Install Fleet, Agent Home or CPA Management, then refresh. Deck looks for their commands on this computer.",
            );
        };
        if let Some(error) = p.error {
            return hint(&format!("{} is unavailable", p.tool.label()), error);
        }
        let Some(group) = p.group() else {
            return hint("Reading status", p.tool.program());
        };
        let row = group.items.get(p.selection.row);
        let mut right = stack().flex_1().min_w_0().bg(rgb(SLATE));
        if let Some(item) = row {
            right = right.child(
                stack()
                    .id("detail")
                    .track_scroll(&self.detail)
                    .overflow_y_scroll()
                    .flex_1()
                    .min_h_0()
                    .child(detail(item).flex_none()),
            );
        } else {
            let message = if group.note.is_some() {
                "No complete reading is available."
            } else {
                "No entries in the latest report."
            };
            right = right.child(hint(group.label, message));
        }
        div()
            .flex()
            .flex_1()
            .min_h_0()
            .child(self.sidebar(p, cx))
            .child(right)
    }

    fn footer(&self) -> Div {
        let status = if self.options.demo {
            "Sample data".to_string()
        } else if let Some(p) = self.panels.get(self.active) {
            if p.loading {
                "Refreshing…".to_string()
            } else if let Some((_, at)) = p.updated {
                format!(
                    "Updated {:02}:{:02}:{:02} UTC",
                    at.hour(),
                    at.minute(),
                    at.second()
                )
            } else {
                "No reading".to_string()
            }
        } else {
            "No tools found".to_string()
        };
        horizontal()
            .h(px(43.))
            .flex_none()
            .border_t_1()
            .border_color(rgb(LINE))
            .px(px(24.))
            .gap(px(20.))
            .child(label(
                status,
                12.,
                if self.options.demo { AMBER } else { FAINT },
            ))
            .child(div().flex_1())
            .child(label("Tab   Switch tool", 12., FAINT))
            .child(label("←  →   Sections", 12., FAINT))
            .child(label("↑  ↓   Select", 12., FAINT))
    }
}

impl Render for Deck {
    fn render(&mut self, _window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        stack()
            .id("deck")
            .role(Role::Application)
            .aria_label("BStack Deck")
            .track_focus(&self.focus)
            .size_full()
            .bg(rgb(INK))
            .text_color(rgb(PAPER))
            .on_key_down(cx.listener(Self::key))
            .on_action(cx.listener(|this, _: &Refresh, _, cx| this.reload(cx)))
            .child(self.header(cx))
            .child(self.body(cx))
            .child(self.footer())
    }
}
