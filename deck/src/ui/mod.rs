mod view;

use crate::{
    Options,
    command::Program,
    demo::Demo,
    model::{Group, Selection, Tool},
    reports,
    tray::{self, Action},
};
use gpui::{Context, FocusHandle, KeyDownEvent, ScrollHandle, Window};
use std::time::{Duration, Instant};
use time::UtcDateTime;

struct Panel {
    tool: Tool,
    program: Option<Program>,
    groups: Vec<Group>,
    selection: Selection,
    loading: bool,
    updated: Option<(Instant, UtcDateTime)>,
    error: Option<&'static str>,
}

impl Panel {
    fn new(tool: Tool, options: &Options) -> Option<Self> {
        let program = if options.demo {
            None
        } else {
            Some(Program::discover(tool, options.workspace.clone())?)
        };
        let groups = if options.demo {
            reports::collect(tool, &Demo, None).expect("Invalid sample")
        } else {
            vec![]
        };
        Some(Self {
            tool,
            program,
            groups,
            selection: Selection::default(),
            loading: false,
            updated: None,
            error: None,
        })
    }
    fn group(&self) -> Option<&Group> {
        self.groups.get(self.selection.group)
    }
    fn count(&self) -> usize {
        self.group().map_or(0, |group| group.items.len())
    }
}

pub struct Deck {
    options: Options,
    panels: Vec<Panel>,
    active: usize,
    focus: FocusHandle,
    list: ScrollHandle,
    detail: ScrollHandle,
    tray: Option<tray_icon::TrayIcon>,
}

impl Deck {
    pub fn new(options: Options, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let focus = cx.focus_handle();
        window.focus(&focus, cx);
        let mut deck = Self {
            options,
            panels: vec![],
            active: 0,
            focus,
            list: ScrollHandle::new(),
            detail: ScrollHandle::new(),
            tray: None,
        };
        deck.reload(cx);
        {
            let (send, events) = async_channel::bounded(8);
            deck.tray = tray::setup(send).ok();
            if deck.options.smoke_ui {
                assert!(deck.tray.is_some(), "Tray creation failed");
            }
            if deck.tray.is_some() {
                cx.spawn_in(window, async move |this, cx| {
                    while let Ok(event) = events.recv().await {
                        if this
                            .update_in(cx, |deck, win, cx| match event {
                                Action::Show => {
                                    cx.activate(true);
                                    win.activate_window();
                                }
                                Action::Refresh => deck.reload(cx),
                                Action::Quit => cx.quit(),
                            })
                            .is_err()
                        {
                            break;
                        }
                    }
                })
                .detach();
            }
        }
        if !deck.options.demo {
            cx.spawn_in(window, async move |this, cx| {
                loop {
                    cx.background_executor()
                        .timer(Duration::from_secs(30))
                        .await;
                    if this
                        .update_in(cx, |deck, window, cx| {
                            if window.is_visible() && window.is_window_active() {
                                deck.refresh(cx);
                            }
                        })
                        .is_err()
                    {
                        break;
                    }
                }
            })
            .detach();
        }
        deck
    }

    fn reload(&mut self, cx: &mut Context<Self>) {
        // Keep panel indices stable until outstanding queries have returned.
        if self.panels.iter().any(|panel| panel.loading) {
            self.refresh(cx);
            return;
        }
        let active = self.panels.get(self.active).map(|p| p.tool);
        let mut previous = std::mem::take(&mut self.panels);
        self.panels = Tool::ALL
            .into_iter()
            .filter_map(|tool| {
                let mut panel = Panel::new(tool, &self.options)?;
                if let Some(i) = previous.iter().position(|p| p.tool == tool) {
                    let mut existing = previous.remove(i);
                    existing.program = panel.program;
                    panel = existing;
                }
                Some(panel)
            })
            .collect();
        self.active = self
            .panels
            .iter()
            .position(|p| Some(p.tool) == active)
            .unwrap_or(0);
        self.refresh(cx);
    }

    pub fn has_readings(&self) -> bool {
        self.panels.get(self.active).is_some_and(|p| p.count() > 0)
    }

    pub fn select_last_skill(&mut self, cx: &mut Context<Self>) {
        self.switch_group(1, cx);
        self.select_row(self.panels[self.active].count() - 1, cx);
    }

    pub fn last_skill_visible(&self) -> bool {
        let p = &self.panels[self.active];
        p.group().is_some_and(|group| group.label == "Skills")
            && p.selection.row + 1 == p.count()
            && self.list.bottom_item() == p.selection.row
    }

    pub fn select_tool(&mut self, index: usize, cx: &mut Context<Self>) {
        if index >= self.panels.len() {
            return;
        }
        self.active = index;
        self.list.scroll_to_item(self.panels[index].selection.row);
        self.detail.set_offset(Default::default());
        if self.panels[index]
            .updated
            .is_none_or(|(t, _)| t.elapsed() > Duration::from_secs(30))
        {
            self.refresh(cx);
        }
        cx.notify();
    }

    fn refresh(&mut self, cx: &mut Context<Self>) {
        if self.panels.is_empty() {
            cx.notify();
            return;
        }
        let index = self.active;
        let panel = &mut self.panels[index];
        let Some(program) = panel.program.clone() else {
            return;
        };
        if panel.loading {
            return;
        }
        panel.loading = true;
        cx.notify();
        let context = self.options.context.clone();
        let (send, recv) = async_channel::bounded(1);
        std::thread::spawn(move || {
            let report = reports::collect(program.tool, &program, context.as_deref());
            let _ = send.send_blocking(report);
        });
        cx.spawn(async move |this, cx| {
            let result = recv
                .recv()
                .await
                .unwrap_or(Err("The reader stopped. Retry to reconnect."));
            let _ = this.update(cx, |deck, cx| {
                let p = &mut deck.panels[index];
                p.loading = false;
                match result {
                    Ok(groups) => {
                        p.selection.reconcile(&p.groups, &groups);
                        p.groups = groups;
                        p.updated = Some((Instant::now(), UtcDateTime::now()));
                        p.error = None;
                    }
                    Err(error) => {
                        p.error = Some(error);
                        p.groups.clear();
                        p.selection = Selection::default();
                        p.updated = None;
                    }
                }
                cx.notify();
            });
        })
        .detach();
    }

    fn switch_group(&mut self, index: usize, cx: &mut Context<Self>) {
        let Some(p) = self.panels.get_mut(self.active) else {
            return;
        };
        if index >= p.groups.len() {
            return;
        }
        p.selection = Selection {
            group: index,
            row: 0,
        };
        self.list.set_offset(Default::default());
        self.detail.set_offset(Default::default());
        cx.notify();
    }

    fn select_row(&mut self, index: usize, cx: &mut Context<Self>) {
        let Some(p) = self.panels.get_mut(self.active) else {
            return;
        };
        if index >= p.count() {
            return;
        }
        p.selection.row = index;
        self.list.scroll_to_item(index);
        self.detail.set_offset(Default::default());
        cx.notify();
    }

    fn key(&mut self, event: &KeyDownEvent, _: &mut Window, cx: &mut Context<Self>) {
        let key = event.keystroke.key.as_str();
        if key == "r" {
            self.reload(cx);
            cx.stop_propagation();
            return;
        }
        let Some(p) = self.panels.get(self.active) else {
            return;
        };
        match key {
            "1" | "2" | "3" => self.select_tool(key.parse::<usize>().unwrap() - 1, cx),
            "up" | "k" => self.select_row(p.selection.row.saturating_sub(1), cx),
            "down" | "j" => self.select_row(p.selection.row + 1, cx),
            "home" => self.select_row(0, cx),
            "end" => self.select_row(p.count().saturating_sub(1), cx),
            "right" => self.switch_group(p.selection.group + 1, cx),
            "left" => self.switch_group(p.selection.group.saturating_sub(1), cx),
            "tab" => {
                let len = self.panels.len();
                let step = if event.keystroke.modifiers.shift {
                    len - 1
                } else {
                    1
                };
                self.select_tool((self.active + step) % len, cx)
            }

            _ => return,
        }
        cx.stop_propagation();
    }
}
