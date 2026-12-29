use super::*;
use crate::reports::resources::{Reading, Resources};

fn gauge(label: &str, reading: Option<&Reading>) -> Div {
    let mut line = row().gap(px(10.)).child(short(label, 13., SUB).w(px(40.)));
    let Some(value) = reading else {
        return line.child(spacer()).child(short("No reading", 13., SUB));
    };
    line = line.child(
        div()
            .flex_1()
            .h(px(5.))
            .rounded_full()
            .bg(rgb(ACTIVE))
            .child(
                div()
                    .h_full()
                    .w(relative(value.fraction))
                    .rounded_full()
                    .bg(rgb(TEXT)),
            ),
    );
    line.child(
        row()
            .min_w(px(125.))
            .justify_end()
            .child(title(&value.value, 13.5))
            .child(short(&value.suffix, 13.5, SUB)),
    )
}

fn pair(label: &str, value: &str) -> Div {
    row()
        .gap(px(6.))
        .child(short(label, 12.5, SUB))
        .child(spacer())
        .child(title(value, 12.5))
}

fn rates(section: &str, labels: [&str; 2], values: &[String; 2]) -> Div {
    col()
        .flex_1()
        .gap(px(4.))
        .child(title(section, 13.))
        .child(pair(labels[0], &values[0]))
        .child(pair(labels[1], &values[1]))
}

fn details(s: &Resources) -> Div {
    col()
        .rounded(px(11.))
        .bg(rgb(RAIL))
        .p(px(13.))
        .gap(px(11.))
        .child(gauge("Swap", s.swap.as_ref()))
        .child(
            row()
                .gap(px(34.))
                .py(px(11.))
                .border_t_1()
                .border_b_1()
                .border_color(rgb(ACTIVE))
                .child(rates("Disk I/O", ["Read", "Write"], &s.disk_io))
                .child(rates("Network", ["Download", "Upload"], &s.network)),
        )
        .child(
            col()
                .gap(px(5.))
                .child(pair("CPU pressure", &s.pressure[0]))
                .child(pair("Memory pressure", &s.pressure[1]))
                .child(pair("Disk pressure", &s.pressure[2])),
        )
}

impl Deck {
    pub(super) fn machine_resources(
        &self,
        item: &Item,
        s: &Resources,
        cx: &mut Context<Self>,
    ) -> Div {
        let expanded = !self.resources_collapsed;
        let name = s.name.as_deref().unwrap_or(&item.title);
        let header = row()
            .id("resource-header")
            .gap(px(10.))
            .role(Role::Button)
            .aria_label(format!(
                "{} resource details for {name}",
                if expanded { "Hide" } else { "Show" }
            ))
            .cursor_pointer()
            .rounded(px(6.))
            .hover(|d| d.bg(rgb(RAIL)))
            .child(icon(item.machine_icon(), 24., TEXT))
            .child(title(name, 19.))
            .child(spacer())
            .child(icon(if expanded { "down" } else { "next" }, 17., SUB))
            .on_click(cx.listener(|d, _, _, cx| d.toggle_resources(cx)));
        let mut capacity = col()
            .gap(px(6.))
            .pt(px(12.))
            .border_t_1()
            .border_color(rgb(LINE));
        for meter in &item.meters {
            if meter.label != "Memory used" || s.ram.is_none() {
                capacity = capacity.child(pair(&meter.label, &meter.value));
            }
        }
        for (k, v) in &item.fields {
            if k == "Observed" || (k == "Free disk space" && s.disk.is_some()) {
                continue;
            }
            capacity = capacity.child(pair(k, v));
        }
        let body = col()
            .flex_none()
            .px(px(PAD))
            .pt(px(12.))
            .pb(px(24.))
            .gap(px(13.))
            .child(
                col().gap(px(5.)).child(header).child(
                    row()
                        .gap(px(10.))
                        .child(detail::state(item))
                        .when(name != item.title, |d| {
                            d.child(short(&item.title, 12., SUB))
                        })
                        .child(short(&item.subtitle, 12., SUB)),
                ),
            )
            .child(
                col()
                    .gap(px(9.))
                    .child(gauge("CPU", s.cpu.as_ref()))
                    .child(gauge("RAM", s.ram.as_ref()))
                    .child(gauge("Disk", s.disk.as_ref())),
            )
            .when(expanded, |d| d.child(details(s)))
            .child(short(format!("Last seen {}", s.last_seen()), 12., SUB))
            .child(capacity);
        col().flex_1().min_h_0().child(
            col()
                .id("machine-resources")
                .flex_1()
                .min_h_0()
                .track_scroll(&self.detail)
                .overflow_y_scroll()
                .child(body),
        )
    }
}
