use super::*;

fn columns(page: Page) -> [(&'static str, f32); 3] {
    match page {
        Page::Section(Tool::Fleet, 0) => [("Status", 111.), ("CPU load", 123.), ("Memory", 123.)],
        Page::Section(Tool::Fleet, 1) => [("Machine", 124.), ("State", 112.), ("Updated", 177.)],
        Page::Section(Tool::Cpa, 0) => [
            ("Pools", 125.),
            ("Lowest quota", 125.),
            ("Reset · UTC", 175.),
        ],
        Page::Section(Tool::Cpa, 2) => [("Issue", 128.), ("Window", 115.), ("Priority", 110.)],
        Page::Section(Tool::Home, 1) => [("Plugin", 140.), ("Enabled by", 130.), ("State", 100.)],
        Page::Section(Tool::Home, 2) => [("Context", 146.), ("Enabled", 100.), ("Excluded", 100.)],
        Page::Section(Tool::Home, 0) => [("Skills", 95.), ("Enabled by", 160.), ("State", 105.)],
        Page::Section(Tool::Cpa, 1) => [("Members", 130.), ("Health", 115.), ("", 0.)],
        Page::Search => [("Section", 112.), ("Tool", 132.), ("State", 116.)],
        _ => [("Reason", 192.), ("Source", 131.), ("", 0.)],
    }
}
pub(super) fn header(page: Page) -> Div {
    let label = match page {
        Page::Section(Tool::Fleet, 0) => "Machine",
        Page::Section(Tool::Fleet, 1) => "Job",
        Page::Section(Tool::Cpa, 0 | 2) => "Account",
        Page::Section(Tool::Cpa, 1) => "Pool",
        _ => "Name",
    };
    row()
        .flex_none()
        .h(px(34.))
        .px(px(15.))
        .bg(rgb(SURFACE))
        .child(short(label, 12., SUB).flex_1())
        .children(
            columns(page)
                .into_iter()
                .map(|(s, w)| txt(s, 12., SUB).w(px(w))),
        )
        .when(page == Page::Section(Tool::Fleet, 0), |d| {
            d.child(short("Free slots", 12., SUB).w(px(75.)))
        })
        .child(div().w(px(16.)))
}
fn gauge(i: &Item, k: &str) -> Div {
    let value = if k == "Quota" {
        i.meters
            .iter()
            .min_by(|a, b| a.fraction.total_cmp(&b.fraction))
    } else {
        i.meters.iter().find(|m| m.label == k)
    };
    let Some(m) = value else {
        return txt("—", 13., SUB);
    };
    let color = if k == "Quota" {
        match m.tone {
            Tone::Bad => BAD,
            Tone::Alert => WARN,
            _ => GOOD,
        }
    } else if m.fraction >= 0.9 {
        WARN
    } else {
        0xb3b6c1
    };
    row()
        .gap(px(8.))
        .child(
            div()
                .w(px(48.))
                .h(px(5.))
                .rounded_full()
                .bg(rgb(0x303136))
                .child(
                    div()
                        .h_full()
                        .rounded_full()
                        .w(relative(m.fraction as f32))
                        .bg(rgb(color)),
                ),
        )
        .child(txt(
            if k == "Quota" {
                m.value.clone()
            } else {
                format!("{:.0}%", 100. * m.fraction)
            },
            12.,
            TEXT,
        ))
}
pub(super) fn status(i: &Item) -> Div {
    row()
        .gap(px(7.))
        .child(dot(tint(i)))
        .child(short(&i.status, 12.5, TEXT))
}
fn reason(r: &Row, i: &Item) -> String {
    if r.page() == Page::Section(Tool::Cpa, 2) {
        if field(i, "Remaining") != "—" {
            return format!("{} · {} left", field(i, "Window"), field(i, "Remaining"));
        }
        return format!("{} · {}", i.subtitle, i.status);
    }
    if i.status == "Offline" {
        return "No response".into();
    }
    i.status.clone()
}
fn table_cells(page: Page, r: &Row, i: &Item) -> [Div; 3] {
    let val = |v: &str| short(v, 12.5, TEXT);
    match page {
        Page::Section(Tool::Fleet, 0) => [status(i), gauge(i, "CPU load"), gauge(i, "Memory used")],
        Page::Section(Tool::Fleet, 1) => [val(&i.subtitle), status(i), val(field(i, "Updated"))],
        Page::Section(Tool::Home, 0 | 1) => {
            [val(&i.subtitle), val(field(i, "Enabled by")), status(i)]
        }
        Page::Section(Tool::Home, 2) => [
            val(&i.subtitle),
            val(field(i, "Enabled")),
            val(field(i, "Excluded")),
        ],
        Page::Section(Tool::Cpa, 0) => [
            val(&i.subtitle),
            gauge(i, "Quota"),
            if !i.status.ends_with("% left") {
                status(i)
            } else {
                let reset = i
                    .meters
                    .iter()
                    .min_by(|a, b| a.fraction.total_cmp(&b.fraction))
                    .and_then(|m| m.label.strip_suffix(" remaining"))
                    .map(|w| field(i, &format!("{w} reset")))
                    .unwrap_or("—");
                val(reset.trim_end_matches(" UTC"))
            },
        ],
        Page::Section(Tool::Cpa, 1) => [val(&i.subtitle), status(i), div()],
        Page::Section(Tool::Cpa, 2) => [val(&i.subtitle), val(field(i, "Window")), status(i)],
        Page::Search => [val(r.page().name()), val(r.tool.label()), status(i)],
        _ => [val(&reason(r, i)), val(r.tool.label()), div()],
    }
}
impl Deck {
    pub(super) fn record(
        &self,
        page: Page,
        r: Row,
        i: &Item,
        index: usize,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let selected = self.cursor.as_ref() == Some(&r) && self.page == page;
        let machine = page == Page::Section(Tool::Fleet, 0);
        let alert = page == Page::Attention;
        let label = if machine && i.subtitle.contains("Linux") {
            "server"
        } else if alert {
            "warn"
        } else {
            r.page().name()
        };
        let color = if alert {
            if i.tone == Tone::Bad { BAD } else { WARN }
        } else {
            SUB
        };
        let name = if self.page == Page::Overview && page == Page::Section(Tool::Home, 0) {
            "plugin"
        } else if self.page == Page::Overview && page == Page::Section(Tool::Cpa, 0) {
            "account"
        } else if self.page == Page::Overview && alert {
            "incident"
        } else if self.page == Page::Overview && machine {
            "capacity"
        } else {
            "record"
        };
        let cells = table_cells(page, &r, i);
        row()
            .id((name, index))
            .flex_none()
            .h(px(if machine { 54. } else { 44. }))
            .px(px(15.))
            .role(Role::Button)
            .aria_label(format!("{} {}", i.title, i.status))
            .aria_selected(selected)
            .when(index > 0 || self.page != Page::Overview || !alert, |d| {
                d.border_t_1().border_color(rgb(LINE))
            })
            .when(selected, |d| d.bg(rgb(ACTIVE)))
            .hover(|d| d.bg(rgb(0x212226)))
            .cursor_pointer()
            .child(
                row()
                    .flex_1()
                    .min_w_0()
                    .pr(px(10.))
                    .gap(px(11.))
                    .child(icon(label, 16., color))
                    .child(
                        col()
                            .gap(px(1.))
                            .child(short(&i.title, 13., FG).font_weight(FontWeight::MEDIUM))
                            .when(machine, |d| d.child(short(&i.subtitle, 11.5, SUB))),
                    ),
            )
            .children(
                cells
                    .into_iter()
                    .zip(columns(page))
                    .map(|(cell, (_, w))| cell.w(px(w)).flex_none().pr(px(8.)).overflow_hidden()),
            )
            .when(machine, |d| {
                d.child(
                    short(
                        free(i).map_or_else(
                            || "—".into(),
                            |n| format!("{} / {}", n, i.slots.unwrap().1),
                        ),
                        13.,
                        TEXT,
                    )
                    .w(px(75.)),
                )
            })
            .child(icon("next", 14., SUB))
            .on_click(cx.listener(move |d, _, _, cx| d.open(r.clone(), cx)))
    }
}
