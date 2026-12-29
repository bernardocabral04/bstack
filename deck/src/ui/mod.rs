mod home;
mod view;
mod workspace;
use workspace::{MachineTab, Page, Row, Sort};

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
    expanded: Option<String>,
    home_ui: home::HomeUi,
    machine_tab: MachineTab,
    show_slots: bool,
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
            page: Page::Section(Tool::Fleet, 0),
            previous: Page::Attention,
            query: String::new(),
            sort: Sort::Default,
            cursor: None,
            expanded: None,
            home_ui: Default::default(),
            machine_tab: MachineTab::Active,
            show_slots: false,
            copied: false,
            nav: ScrollHandle::new(),
            focus,
            list: ScrollHandle::new(),
            detail: ScrollHandle::new(),
            tray: None,
        };
        deck.reload(cx);
        // Populate the cross-tool inbox and search once at launch.
        for index in 0..deck.panels.len() {
            deck.read(index, cx);
        }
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
            if self.panels.is_empty() {
                self.page = Page::Attention;
            } else {
                self.select_tool(0, cx);
            }
        }
        if let Page::Section(tool, _) = self.previous
            && !self.panels.iter().any(|p| p.tool == tool)
        {
            self.previous = Page::Attention;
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
        let Some(mut program) = panel.program.clone() else {
            return;
        };
        if panel.loading {
            return;
        }
        let details = self.page == Page::Section(Tool::Fleet, 2);
        program.job_details = details;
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
                    Ok(mut groups) => {
                        if p.tool == Tool::Home
                            && let Some(old) = p.groups.first().and_then(|g| g.home.as_ref())
                        {
                            reports::home::Home::select(&mut groups, &old.current);
                        }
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
                let entered_jobs =
                    p.tool == Tool::Fleet && !details && deck.page == Page::Section(Tool::Fleet, 2);
                deck.reconcile();
                // An inventory-only refresh may have started before navigating to Jobs.
                if entered_jobs {
                    deck.read(index, cx);
                }
                cx.notify();
            });
        })
        .detach();
    }

    fn go(&mut self, page: Page, cx: &mut Context<Self>) {
        if page == Page::Search && self.page != Page::Search {
            self.previous = self.page;
        }
        self.home_ui.reset();
        self.page = page;
        self.query.clear();
        self.sort = Sort::Default;
        self.expanded = None;
        self.cursor = None;
        self.copied = false;
        self.list = ScrollHandle::new();
        self.detail = ScrollHandle::new();
        self.reconcile();
        if page == Page::Section(Tool::Home, 0)
            && let Some(index) = self
                .entries(page)
                .iter()
                .position(|(r, _)| Some(r) == self.cursor.as_ref())
        {
            self.list.scroll_to_item(index);
        }
        for index in 0..self.panels.len() {
            let p = &self.panels[index];
            if page.includes(p.tool)
                && (page == Page::Section(Tool::Fleet, 2)
                    || p.updated
                        .is_none_or(|(t, _)| t.elapsed() > Duration::from_secs(30)))
            {
                self.read(index, cx);
            }
        }
        cx.notify();
    }

    fn reconcile(&mut self) {
        let selection = self.selected();
        if self.cursor != selection {
            self.home_ui.reset();
            self.cursor = selection;
            self.detail = ScrollHandle::new();
            self.expanded = None;
        }
        if let Some(key) = &self.expanded
            && !self
                .cursor
                .as_ref()
                .and_then(|r| self.item(r))
                .is_some_and(|p| p.members.iter().any(|m| &m.key == key))
        {
            self.expanded = None;
        }
        self.copied = false;
    }

    fn selected(&self) -> Option<Row> {
        let rows = self.entries(self.page);
        self.cursor
            .as_ref()
            .filter(|r| rows.iter().any(|(v, _)| v == *r))
            .cloned()
            .or_else(|| {
                if self.page == Page::Section(Tool::Home, 0) {
                    let current = &self.home()?.current;
                    rows.iter()
                        .find(|(r, _)| &r.key == current)
                        .map(|(r, _)| r.clone())
                } else {
                    None
                }
            })
            .or_else(|| rows.first().map(|(r, _)| r.clone()))
    }
    fn toggle_member(&mut self, key: &str, cx: &mut Context<Self>) {
        self.cursor = self.selected();
        self.copied = false;
        self.expanded = if self.expanded.as_deref() == Some(key) {
            None
        } else {
            Some(key.to_string())
        };
        cx.notify();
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
        self.home_ui.reset();
        if self.page == Page::Section(Tool::Home, 0) {
            self.use_scope(&r.key);
        }
        self.cursor = Some(r);
        self.expanded = None;
        self.copied = false;
        self.detail = ScrollHandle::new();
        self.list.scroll_to_item(index);
        cx.notify();
    }
    fn follow(&mut self, row: Row, cx: &mut Context<Self>) {
        let member = if row.page() == Page::Section(Tool::Cpa, 0) {
            let from = self.selected();
            let account = from
                .as_ref()
                .filter(|r| r.page() == Page::Section(Tool::Cpa, 1))
                .and_then(|r| self.item(r))
                .map(|a| a.title.as_str());
            self.item(&row)
                .and_then(|pool| {
                    pool.members.iter().find(|m| {
                        Some(m.title.as_str()) == account
                            || (self.page == Page::Search
                                && !self.query.is_empty()
                                && m.display_name()
                                    .to_lowercase()
                                    .contains(&self.query.to_lowercase()))
                    })
                })
                .map(|m| m.key.clone())
        } else {
            None
        };
        if row.page() == Page::Section(Tool::Fleet, 0) {
            self.machine_tab = if self.item(&row).is_some_and(|item| item.archived) {
                MachineTab::Archived
            } else {
                MachineTab::Active
            };
        }
        let skill = if self.page == Page::Search
            && row.page() == Page::Section(Tool::Home, 1)
            && !self.query.is_empty()
        {
            self.item(&row)
                .and_then(|item| {
                    item.members
                        .iter()
                        .find(|m| m.key.to_lowercase().contains(&self.query.to_lowercase()))
                })
                .map(|m| m.key.clone())
        } else {
            None
        };
        self.go(row.page(), cx);
        if let Some(index) = self.entries(self.page).iter().position(|(r, _)| r == &row) {
            self.focus_row(index, cx);
            if let Some(key) = skill {
                self.expanded = Some(key);
            }
            if let Some(key) = member {
                if let Some(index) = self
                    .item(&row)
                    .and_then(|p| p.members.iter().position(|m| m.key == key))
                {
                    self.detail.scroll_to_item(index);
                }
                self.expanded = Some(key);
            }
        }
    }
    fn back(&mut self, cx: &mut Context<Self>) {
        if self.expanded.take().is_none() {
            if self.page == Page::Search {
                self.go(self.previous, cx)
            } else if matches!(self.page, Page::Section(Tool::Home, 1..=4)) {
                self.go(Page::Section(Tool::Home, 0), cx)
            } else {
                self.select_tool(0, cx)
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
        self.home_ui.reset();
        self.cursor = None;
        self.expanded = None;
        self.copied = false;
        self.detail = ScrollHandle::new();
        self.list.set_offset(Default::default());
        self.focus_row(0, cx);
        cx.notify();
    }
    fn copy(&mut self, cx: &mut Context<Self>) {
        if let Some(r) = &self.selected()
            && !r.is_activity()
            && !r.key.starts_with('\0')
            && let Some(item) = self.item(r)
        {
            cx.write_to_clipboard(gpui::ClipboardItem::new_string(
                if r.page() == Page::Section(Tool::Cpa, 1) {
                    let Some(name) = item.account.as_ref().and_then(|a| a.address.clone()) else {
                        return;
                    };
                    name
                } else if r.page() == Page::Section(Tool::Home, 1) {
                    self.expanded.clone().unwrap_or_else(|| item.key.clone())
                } else {
                    item.key.clone()
                },
            ));
            self.copied = true;
            cx.notify();
        }
    }
    fn set_slots_tab(&mut self, slots: bool, cx: &mut Context<Self>) {
        self.show_slots = slots;
        self.detail = ScrollHandle::new();
        cx.notify();
    }
    fn select_machine_tab(&mut self, tab: MachineTab, cx: &mut Context<Self>) {
        if self.machine_tab != tab {
            self.machine_tab = tab;
            if self.sort == Sort::Priority && tab == MachineTab::Archived {
                self.sort = Sort::Default;
            }
            self.reset_list(cx);
        }
    }
    fn sort_next(&mut self, cx: &mut Context<Self>) {
        self.sort = match (self.page, self.machine_tab, self.sort.next()) {
            (Page::Section(Tool::Fleet, 0), MachineTab::Archived, Sort::Priority) => Sort::Name,
            (_, _, sort) => sort,
        };
        self.reset_list(cx);
    }
    fn reset_list(&mut self, cx: &mut Context<Self>) {
        self.home_ui.reset();
        self.cursor = None;
        self.expanded = None;
        self.copied = false;
        self.detail = ScrollHandle::new();
        self.list.set_offset(Default::default());
        cx.notify();
    }
    pub fn select_last_plugin(&mut self, cx: &mut Context<Self>) {
        self.go(Page::Section(Tool::Home, 1), cx);
        self.focus_row(self.entries(self.page).len() - 1, cx);
    }
    pub fn last_plugin_visible(&self) -> bool {
        let rows = self.entries(self.page);
        self.page == Page::Section(Tool::Home, 1)
            && self.cursor.as_ref() == rows.last().map(|(r, _)| r)
            && self.list.bottom_item() + 1 == rows.len()
    }
    pub fn demo_page(&mut self, name: &str, window: &mut Window, cx: &mut Context<Self>) {
        match name {
            "contexts" => {
                self.go(Page::Section(Tool::Home, 0), cx);
                assert_eq!(self.selected().unwrap().key, "studio/client");
                self.focus_row(0, cx);
                assert_eq!(
                    self.entries(Page::Section(Tool::Home, 2))
                        .iter()
                        .filter(|(_, i)| i.status == "Selected")
                        .count(),
                    1
                );
                self.focus_row(2, cx);
                assert_eq!(self.home().unwrap().current, "studio/client");
            }
            "compare" => self.home_tab(home::Tab::Compare, cx),
            "access" => self.home_tab(home::Tab::Access, cx),
            "instructions" => {
                self.home_tab(home::Tab::Instructions, cx);
                self.home_ui.blocks = Some(home::details(
                    &Demo,
                    &home::Request::Instructions("studio/client".into()),
                ));
            }
            "agents" => self.go(Page::Section(Tool::Home, 2), cx),
            "servers" => self.go(Page::Section(Tool::Home, 3), cx),
            "diagnostics" => {
                self.go(Page::Section(Tool::Home, 4), cx);
                self.home_ui.checks = Some(home::details(&Demo, &home::Request::Local));
            }
            "comparison" => {
                self.focus_row(1, cx);
                assert_eq!(self.selected().unwrap().key, "\0machines");
                self.home_ui.machines = Some(home::details(&Demo, &home::Request::Machines));
            }
            "machines" => {
                self.select_tool(0, cx);
                assert_eq!(self.machine_tab, MachineTab::Active);
                assert_eq!(self.entries(self.page).len(), 5);
            }
            "archived" => {
                self.select_machine_tab(MachineTab::Archived, cx);
                assert_eq!(self.entries(self.page).len(), 2);
                self.go(Page::Search, cx);
                self.change_query("Nimbus", cx);
                self.follow(self.selected().unwrap(), cx);
                assert_eq!(self.machine_tab, MachineTab::Archived);
                assert_eq!(self.selected().unwrap().key, "Nimbus");
            }
            "available" => {
                self.select_machine_tab(MachineTab::Available, cx);
                let machines = self.entries(Page::Section(Tool::Fleet, 0));
                assert_eq!(machines.len(), 3);
                assert!(
                    machines
                        .iter()
                        .all(|(_, i)| workspace::free(i).unwrap() > 0)
                );
            }
            "groups" => {
                self.go(Page::Section(Tool::Fleet, 1), cx);
                let idx = self
                    .entries(self.page)
                    .iter()
                    .position(|(_, i)| i.key == "Linux")
                    .unwrap();
                self.focus_row(idx, cx);
                let group = self.item(&self.selected().unwrap()).unwrap();
                assert_eq!(group.machine_keys, ["Boreal", "Cirrus", "Ember"]);
            }
            "group-member" => {
                let group = self.item(&self.selected().unwrap()).unwrap();
                self.follow(
                    Row {
                        tool: Tool::Fleet,
                        group: 0,
                        key: group.machine_keys[0].clone(),
                    },
                    cx,
                );
                assert_eq!(self.machine_tab, MachineTab::Active);
                assert_eq!(self.selected().unwrap().key, "Boreal");
            }
            "jobs" => {
                self.go(Page::Section(Tool::Fleet, 2), cx);
                assert!(self.selected().unwrap().is_activity());
            }
            "slots" => {
                self.set_slots_tab(true, cx);
                assert!(self.show_slots);
            }
            "managed-job" => {
                self.set_slots_tab(false, cx);
                self.focus_row(1, cx);
                assert_eq!(
                    self.related(&self.selected().unwrap()).unwrap().key,
                    "Cirrus"
                );
            }
            "jobs-empty" => {
                self.panels[0].groups[2].items.clear();
                self.reconcile();
                let selected = self.selected().unwrap();
                assert!(selected.is_activity());
                assert_eq!(self.item(&selected).unwrap().machine_keys.len(), 5);
                assert!(self.related(&selected).is_none());
                assert_eq!(
                    self.panels[0].groups[0]
                        .items
                        .iter()
                        .map(|m| m.running.len())
                        .sum::<usize>(),
                    9
                );
            }
            "attention" => {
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
                let r = self.selected().unwrap();
                assert!(
                    r.key == "engineering"
                        || self.related(&r).is_some_and(|x| x.key == "engineering")
                );
                assert_eq!(self.query, "review");
            }
            "return" => {
                self.back(cx);
                assert_eq!(self.page, Page::Attention);
            }
            "pool" | "member" => {
                self.select_tool(2, cx);
                let idx = self
                    .entries(self.page)
                    .iter()
                    .position(|(_, p)| p.title == "Studio")
                    .unwrap();
                self.focus_row(idx, cx);
                let p = self.item(&self.selected().unwrap()).unwrap();
                assert_eq!(p.members.len(), 2);
                assert!(!p.members.iter().any(|m| m.title == "codex-2"));
                if name == "member" {
                    self.toggle_member("claude-1", cx);
                    assert!(self.expanded.is_some());
                }
            }
            "linked-pool" => {
                let target = Row {
                    tool: Tool::Cpa,
                    group: 0,
                    key: "Sandbox".into(),
                };
                self.follow(target, cx);
                assert_eq!(self.expanded.as_deref(), Some("codex-1"));
            }
            "alerts" => {
                self.go(Page::Section(Tool::Cpa, 1), cx);
                self.focus_row(1, cx);
                assert_eq!(self.item(&self.selected().unwrap()).unwrap().pools.len(), 2);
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
        } else if cmd && key == "c" {
            self.copy(cx)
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
                "0" => self.select_tool(0, cx),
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
                "up" | "k" | "down" | "j" | "home" | "end" | "enter" => {
                    let rows = self.entries(self.page);
                    let Some(last) = rows.len().checked_sub(1) else {
                        return;
                    };
                    let pos = rows
                        .iter()
                        .position(|(r, _)| Some(r) == self.cursor.as_ref());
                    if key == "enter" {
                        let (r, item) = &rows[pos.unwrap_or(0)];
                        if self.page == Page::Search || self.page == Page::Attention {
                            self.follow(r.clone(), cx);
                        } else if let Some(member) = item.members.first() {
                            let key = member.key.clone();
                            self.toggle_member(&key, cx);
                        } else if let Some(target) = self.related(r) {
                            self.follow(target, cx)
                        }
                    } else {
                        let index = match key {
                            "home" => 0,
                            "end" => last,
                            "up" | "k" => pos.unwrap_or(0).saturating_sub(1),
                            _ => (pos.unwrap_or(0) + 1).min(last),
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
