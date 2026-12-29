mod collections;
mod detail;
mod navigation;
mod table;
use super::{
    Deck, Page, Row,
    workspace::{field, free, sections},
};
use crate::{
    Refresh,
    model::{Item, Tone, Tool},
};
use gpui::{
    Context, Div, FontWeight, Render, Role, Window, div, prelude::*, px, relative, rgb, svg,
};
use table::{header, status};
const BASE: u32 = 0x101113;
const RAIL: u32 = 0x151618;
const SURFACE: u32 = 0x17181b;
const LINE: u32 = 0x292a2e;
const ACTIVE: u32 = 0x27282d;
const FG: u32 = 0xf2f2f4;
const TEXT: u32 = 0xc4c5cb;
const SUB: u32 = 0x9698a3;
const GOOD: u32 = 0x57c699;
const WARN: u32 = 0xf2b56c;
const BAD: u32 = 0xf47d80;
const BLUE: u32 = 0x9caaff;
const PAD: f32 = 32.;
fn row() -> Div {
    div().flex().flex_row().items_center()
}
fn col() -> Div {
    div().flex().flex_col().min_w_0()
}
fn txt(s: impl Into<String>, size: f32, c: u32) -> Div {
    div()
        .text_size(px(size))
        .line_height(px(size + 6.))
        .text_color(rgb(c))
        .child(s.into())
}
fn short(s: impl Into<String>, size: f32, c: u32) -> Div {
    txt(s, size, c).min_w_0().truncate()
}
fn title(s: impl Into<String>, sz: f32) -> Div {
    short(s, sz, FG).font_weight(FontWeight::SEMIBOLD)
}
fn spacer() -> Div {
    div().flex_1()
}
fn dot(c: u32) -> Div {
    div().size(px(7.)).flex_none().rounded_full().bg(rgb(c))
}
fn tint(i: &Item) -> u32 {
    match i.tone {
        Tone::Alert => WARN,
        Tone::Bad => BAD,
        Tone::Good => GOOD,
        Tone::Neutral => SUB,
    }
}
fn icon(name: &str, size: f32, c: u32) -> impl IntoElement {
    let path = match name {
        "Overview" => {
            r#"<rect x="3" y="3" width="7" height="7" rx="1.6"/><rect x="14" y="3" width="7" height="7" rx="1.6"/><rect x="3" y="14" width="7" height="7" rx="1.6"/><rect x="14" y="14" width="7" height="7" rx="1.6"/>"#
        }
        "Search" => r#"<circle cx="10.5" cy="10.5" r="7.5"/><path d="m16 16 5 5"/>"#,
        "Needs attention" => {
            r#"<path d="M3 13 6 4h12l3 9v6a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1zM3 13h5l2 3h4l2-3h5"/>"#
        }
        "Machines" => {
            r#"<rect x="2" y="4" width="20" height="14" rx="2"/><path d="M12 18v3m-4 0h8"/>"#
        }
        "server" => {
            r#"<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h2M7 17.5h2"/>"#
        }
        "Jobs" => r#"<path d="M2 12h5l3-9 4 18 3-9h5"/>"#,
        "Skills" => r#"<path d="m14 2-11 12h8l-1 8 11-13h-8z"/>"#,
        "Plugins" => {
            r#"<path d="M9 4H4v6a3 3 0 1 1 0 5v5h5a3 3 0 1 1 6 0h5v-6a3 3 0 1 0 0-5V4h-5a3 3 0 0 0-6 0z"/>"#
        }
        "Setup" => {
            r#"<path d="M4 7h4m4 0h8M4 17h9m4 0h3"/><circle cx="10" cy="7" r="2.4"/><circle cx="15" cy="17" r="2.4"/>"#
        }
        "Accounts" => {
            r#"<circle cx="12" cy="12" r="9"/><circle cx="12" cy="10" r="3"/><path d="M6 19c1-5 11-5 12 0"/>"#
        }
        "Alerts" => r#"<path d="M4 17h16l-2-4V9a6 6 0 0 0-12 0v4zM10 20a2.5 2.5 0 0 0 4 0"/>"#,
        "Pools" => r#"<path d="m2 8 10-5 10 5-10 5zM2 12l10 5 10-5M2 16l10 5 10-5"/>"#,
        "refresh" => {
            r#"<path d="M20 4v6h-6 M4 20v-6h6 M20 10a8.3 8.3 0 0 0-15-3 M4 14a8.3 8.3 0 0 0 15 3"/>"#
        }
        "back" => r#"<path d="m10 5-7 7 7 7M3 12h18"/>"#,
        "copy" => {
            r#"<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M4 16V5q0-2 2-2h10"/>"#
        }
        "sort" => r#"<path d="M8 20V4m-5 5 5-5 5 5m3-5v16m-5-5 5 5 5-5"/>"#,
        "warn" => r#"<circle cx="12" cy="12" r="9"/><path d="M12 7v6m0 3v.4"/>"#,
        "next" => r#"<path d="m9 6 6 6-6 6"/>"#,
        "arrow" => r#"<path d="M4 12h16m-6-6 6 6-6 6"/>"#,
        _ => r#"<circle cx="12" cy="12" r="8"/>"#,
    };
    let data = format!(
        r#"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">{path}</svg>"#
    );
    svg()
        .data(data.as_bytes())
        .size(px(size))
        .text_color(rgb(c))
        .flex_none()
}
fn button(name: &'static str, text: impl Into<String>) -> Div {
    row()
        .flex_none()
        .gap(px(7.))
        .rounded(px(7.))
        .border_1()
        .border_color(rgb(0x34353a))
        .bg(rgb(0x202124))
        .h(px(29.))
        .px(px(10.))
        .child(icon(name, 14., TEXT))
        .child(short(text, 12., FG).font_weight(FontWeight::MEDIUM))
}
fn empty(s: &str) -> Div {
    row().py(px(26.)).justify_center().child(txt(s, 13., SUB))
}
fn frame() -> Div {
    col()
        .flex_none()
        .rounded(px(10.))
        .overflow_hidden()
        .border_1()
        .border_color(rgb(LINE))
}
fn hotkey() -> &'static str {
    if cfg!(target_os = "macos") {
        "⌘ K"
    } else {
        "Ctrl K"
    }
}

impl Deck {
    fn notices(&self) -> Div {
        let mut notices = col().flex_none();
        for p in self.panels.iter().filter(|p| self.page.includes(p.tool)) {
            let mut messages = vec![];
            if let Some(err) = p.error {
                messages.push(err);
            }
            for g in &p.groups {
                if let Some(note) = g.note
                    && !messages.contains(&note)
                {
                    messages.push(note)
                }
            }
            for message in messages {
                notices = notices.child(
                    row()
                        .gap(px(8.))
                        .pb(px(10.))
                        .child(icon("warn", 15., WARN))
                        .child(txt(format!("{} · {message}", p.tool.label()), 12., WARN)),
                );
            }
        }
        notices
    }
}
impl Render for Deck {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let mut main = col()
            .flex_1()
            .h_full()
            .child(self.bar(cx))
            .child(self.notices().px(px(PAD)));
        if self.panels.is_empty() {
            main = main.child(empty(
                "Install Fleet, Agent Home or CPA Management, then refresh.",
            ));
        } else if let Some(r) = &self.opened
            && let Some(i) = self.item(r)
        {
            main = main.child(self.detail_page(r, i, cx));
        } else if self.page == Page::Overview {
            main = main.child(self.overview(cx));
        } else {
            main = main.child(self.table(cx));
        }
        div()
            .id("deck")
            .role(Role::Application)
            .aria_label("BStack Deck")
            .track_focus(&self.focus)
            .size_full()
            .flex()
            .bg(rgb(BASE))
            .text_color(rgb(FG))
            .on_key_down(cx.listener(Self::key))
            .on_action(cx.listener(|d, _: &Refresh, _, cx| d.reload(cx)))
            .child(self.rail(window.viewport_size().height < px(665.), cx))
            .child(main)
    }
}
