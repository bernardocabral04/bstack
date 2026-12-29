mod view;
mod workspace;
use workspace::{Page, Row, Sort};

use crate::{
    Options,
    command::Program,
    demo::Demo,
    model::{Group, Tool},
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
            loading: false,
            updated: None,
            error: None,
        })
    }
}

pub struct Deck {
    options: Options,
    panels: Vec<Panel>,
    page: Page,
    previous: Page,
    query: String,
    sort: Sort,
    cursor: Option<Row>,
    opened: Option<Row>,
    available_only: bool,
    copied: bool,
    nav: ScrollHandle,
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
            page: Page::Overview,
            previous: Page::Overview,
            query: String::new(),
            sort: Sort::Default,
            cursor: None,
            opened: None,
            available_only: false,
            copied: false,
            nav: ScrollHandle::new(),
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

        if let Page::Section(tool, _) = self.page
            && !self.panels.iter().any(|p| p.tool == tool)
        {
            self.go(Page::Overview, cx);
        }
        if let Page::Section(tool, _) = self.previous
            && !self.panels.iter().any(|p| p.tool == tool)
        {
            self.previous = Page::Overview;
        }
        self.reconcile();
        self.refresh(cx);
    }

    fn refresh(&mut self, cx: &mut Context<Self>) {
        for index in 0..self.panels.len() {
            if self.page.includes(self.panels[index].tool) {
                self.read(index, cx);
            }
        }
        cx.notify();
    }

    fn read(&mut self, index: usize, cx: &mut Context<Self>) {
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
                        p.groups = groups;
                        p.updated = Some((Instant::now(), UtcDateTime::now()));
                        p.error = None;
                    }
                    Err(error) => {
                        p.error = Some(error);
                        p.groups.clear();
                        p.updated = None;
                    }
                }
                deck.reconcile();
                cx.notify();
            });
        })
        .detach();
    }

    fn go(&mut self, page: Page, cx: &mut Context<Self>) {
        if page == Page::Search && self.page != Page::Search {
            self.previous = self.page;
        }
        self.page = page;
        self.query.clear();
        self.sort = Sort::Default;
        self.opened = None;
        self.cursor = None;
        self.copied = false;
        self.list = ScrollHandle::new();
        self.detail = ScrollHandle::new();
        for index in 0..self.panels.len() {
            let p = &self.panels[index];
            if page.includes(p.tool)
                && p.updated
                    .is_none_or(|(t, _)| t.elapsed() > Duration::from_secs(30))
            {
                self.read(index, cx);
            }
        }
        cx.notify();
    }

    fn reconcile(&mut self) {
        if self.opened.as_ref().is_some_and(|r| self.item(r).is_none()) {
            self.opened = None;
        }
        if self.cursor.as_ref().is_some_and(|r| self.item(r).is_none()) {
            self.cursor = None;
        }
        self.copied = false;
    }

    pub fn select_tool(&mut self, index: usize, cx: &mut Context<Self>) {
        if let Some(p) = self.panels.get(index) {
            self.go(Page::Section(p.tool, 0), cx);
        }
    }

    pub fn has_readings(&self) -> bool {
        !self.entries(self.page).is_empty()
    }

    fn focus_row(&mut self, index: usize, cx: &mut Context<Self>) {
        let Some((r, _)) = self.entries(self.page).into_iter().nth(index) else {
            return;
        };
        self.cursor = Some(r);
        self.list.scroll_to_item(index);
        cx.notify();
    }

    fn open(&mut self, row: Row, cx: &mut Context<Self>) {
        if self.item(&row).is_none() {
            return;
        }
        self.opened = Some(row.clone());
        self.cursor = Some(row);
        self.copied = false;
        self.detail = ScrollHandle::new();
        cx.notify();
    }
    fn back(&mut self, cx: &mut Context<Self>) {
        if self.opened.take().is_none() {
            if self.page == Page::Search {
                self.go(self.previous, cx)
            } else {
                self.go(Page::Overview, cx)
            }
        }
        cx.notify();
    }
    fn change_query(&mut self, s: &str, cx: &mut Context<Self>) {
        self.query.extend(
            s.chars()
                .filter(|c| !c.is_control())
                .take(120usize.saturating_sub(self.query.chars().count())),
        );
        self.cursor = None;
        self.list.set_offset(Default::default());
        self.focus_row(0, cx);
        cx.notify();
    }
    fn copy(&mut self, cx: &mut Context<Self>) {
        if let Some(r) = &self.opened
            && let Some(item) = self.item(r)
        {
            cx.write_to_clipboard(gpui::ClipboardItem::new_string(
                if r.page() == Page::Section(Tool::Cpa, 2) {
                    item.title.clone()
                } else {
                    item.key.clone()
                },
            ));
            self.copied = true;
            cx.notify();
        }
    }
    fn toggle_available(&mut self, cx: &mut Context<Self>) {
        self.available_only = !self.available_only;
        self.cursor = None;
        self.list.set_offset(Default::default());
        cx.notify();
    }
    fn sort_next(&mut self, cx: &mut Context<Self>) {
        self.sort = self.sort.next();
        self.cursor = None;
        self.list.set_offset(Default::default());
        cx.notify();
    }
    pub fn select_last_skill(&mut self, cx: &mut Context<Self>) {
        self.go(Page::Section(Tool::Home, 1), cx);
        self.focus_row(self.entries(self.page).len() - 1, cx);
    }
    pub fn last_skill_visible(&self) -> bool {
        let rows = self.entries(self.page);
        self.page == Page::Section(Tool::Home, 1)
            && self.cursor.as_ref() == rows.last().map(|(r, _)| r)
            && self.list.bottom_item() + 1 == rows.len()
    }
    pub fn demo_page(&mut self, name: &str, window: &mut Window, cx: &mut Context<Self>) {
        match name {
            "overview" => self.go(Page::Overview, cx),
            "available" => {
                self.toggle_available(cx);
                let machines = self.entries(Page::Section(Tool::Fleet, 0));
                assert_eq!(machines.len(), 3);
                assert!(
                    machines
                        .iter()
                        .all(|(_, i)| workspace::free(i).unwrap() > 0)
                );
            }
            "attention" => {
                self.toggle_available(cx);
                self.go(Page::Attention, cx);
                assert_eq!(self.entries(self.page).len(), 3);
            }
            "search" => {
                self.go(Page::Search, cx);
                for letter in ["r", "e", "v", "i", "e", "w"] {
                    self.key(
                        &KeyDownEvent {
                            keystroke: gpui::Keystroke::parse(letter).unwrap(),
                            is_held: false,
                            prefer_character_input: false,
                        },
                        window,
                        cx,
                    );
                }
                assert!(self.cursor.is_some());
            }
            "detail" => {
                self.key(
                    &KeyDownEvent {
                        keystroke: gpui::Keystroke::parse("enter").unwrap(),
                        is_held: false,
                        prefer_character_input: false,
                    },
                    window,
                    cx,
                );
                assert_eq!(
                    self.related(self.opened.as_ref().unwrap()).unwrap().key,
                    "engineering"
                );
                assert!(self.opened.is_some());
            }
            "return" => {
                self.back(cx);
                assert_eq!(self.query, "review");
                self.back(cx);
                assert_eq!(self.page, Page::Attention);
            }
            _ => unreachable!(),
        }
    }

    fn key(&mut self, event: &KeyDownEvent, _: &mut Window, cx: &mut Context<Self>) {
        let stroke = &event.keystroke;
        let key = stroke.key.as_str();
        let cmd = stroke.modifiers.platform || stroke.modifiers.control;
        if key == "escape" {
            self.back(cx);
        } else if cmd && key == "k" || key == "/" && self.page != Page::Search {
            self.go(Page::Search, cx);
        } else if self.opened.is_some() {
            if cmd && key == "c" {
                self.copy(cx)
            } else {
                return;
            }
        } else if self.page == Page::Search
            && !matches!(key, "up" | "down" | "enter" | "home" | "end")
        {
            if cmd && key == "v" {
                if let Some(text) = cx.read_from_clipboard().and_then(|i| i.text()) {
                    self.change_query(&text, cx)
                }
            } else if key == "backspace" {
                self.query.pop();
                self.change_query("", cx)
            } else if !cmd && key == "space" {
                self.change_query(" ", cx)
            } else if !cmd && let Some(ch) = &stroke.key_char {
                self.change_query(ch, cx)
            } else if !cmd && key.chars().count() == 1 {
                self.change_query(key, cx)
            } else {
                return;
            }
        } else if !cmd {
            match key {
                "0" => self.go(Page::Overview, cx),
                "r" => self.reload(cx),
                "1" | "2" | "3" => self.select_tool(key.parse::<usize>().unwrap() - 1, cx),
                "tab" if !self.panels.is_empty() => {
                    let n = self.panels.len();
                    let current = self
                        .panels
                        .iter()
                        .position(|p| matches!(self.page,Page::Section(t,_) if t==p.tool));
                    self.select_tool(
                        if stroke.modifiers.shift {
                            (current.unwrap_or(0) + n - 1) % n
                        } else {
                            current.map_or(0, |v| (v + 1) % n)
                        },
                        cx,
                    );
                }
                "left" | "right" => {
                    if let Page::Section(tool, i) = self.page {
                        let n = workspace::sections(tool).len();
                        self.go(
                            Page::Section(
                                tool,
                                if key == "left" {
                                    (i + n - 1) % n
                                } else {
                                    (i + 1) % n
                                },
                            ),
                            cx,
                        );
                    }
                }
                "up" | "k" | "down" | "j" | "home" | "end" | "enter"
                    if self.page != Page::Overview =>
                {
                    let rows = self.entries(self.page);
                    let Some(last) = rows.len().checked_sub(1) else {
                        return;
                    };
                    let pos = rows
                        .iter()
                        .position(|(r, _)| Some(r) == self.cursor.as_ref());
                    if key == "enter" {
                        self.open(rows[pos.unwrap_or(0)].0.clone(), cx)
                    } else {
                        let index = match key {
                            "home" => 0,
                            "end" => last,
                            "up" | "k" => pos.unwrap_or(0).saturating_sub(1),
                            _ => pos.map_or(0, |i| (i + 1).min(last)),
                        };
                        self.focus_row(index, cx);
                    }
                }
                _ => return,
            }
        } else {
            return;
        }
        cx.stop_propagation();
    }
}
