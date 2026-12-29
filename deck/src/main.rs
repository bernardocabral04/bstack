#![cfg_attr(target_os = "windows", windows_subsystem = "windows")]

mod clock;
mod command;
mod demo;
mod model;
mod reports;
#[cfg(test)]
mod tests;
mod tray;
mod ui;

use gpui::{
    App, AppContext, Bounds, KeyBinding, Menu, MenuItem, QuitMode, TitlebarOptions, WindowBounds,
    WindowOptions, actions, px, size,
};
use model::Tool;
use std::{env, path::PathBuf};
use ui::Deck;

actions!(deck, [Quit, Refresh, Find, ShowPools]);

#[derive(Default)]
struct Options {
    demo: bool,
    context: Option<String>,
    workspace: PathBuf,
    smoke_ui: bool,
    #[cfg(feature = "visual-check")]
    capture: Option<PathBuf>,
}

fn usage() -> ! {
    eprintln!("Usage: deck [--demo | --context NAME] [--smoke | --smoke-ui]");
    std::process::exit(2)
}

fn main() {
    let mut args = env::args().skip(1);
    let mut opts = Options {
        workspace: env::current_dir().unwrap_or_default(),
        ..Default::default()
    };
    let mut smoke = false;
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--smoke" => smoke = true,
            "--smoke-ui" => opts.smoke_ui = true,
            "--demo" => opts.demo = true,
            "--context" => {
                opts.context = Some(
                    args.next()
                        .filter(|v| !v.is_empty() && !v.starts_with('-'))
                        .unwrap_or_else(|| usage()),
                )
            }
            #[cfg(feature = "visual-check")]
            "--capture-demo" => {
                opts.capture = Some(PathBuf::from(args.next().unwrap_or_else(|| usage())));
                opts.smoke_ui = true;
            }
            "--help" | "-h" => {
                println!(
                    "BStack Deck\n  deck [--context NAME]\n  deck --demo\n  deck --smoke\n  deck --smoke-ui"
                );
                return;
            }
            _ => usage(),
        }
    }
    opts.demo |= opts.smoke_ui || smoke;
    if opts.demo && opts.context.is_some() {
        usage();
    }
    if smoke {
        for tool in Tool::ALL {
            let groups =
                reports::collect(tool, &demo::Demo, None).expect("Invalid sample response");
            assert!(groups.iter().all(|g| !g.items.is_empty()));
            println!("{} sample passed", tool.label());
        }
        return;
    }
    let smoke_ui = opts.smoke_ui;
    #[cfg(feature = "visual-check")]
    let capture = opts.capture.take();
    gpui_platform::application()
        .with_quit_mode(QuitMode::LastWindowClosed)
        .run(move |cx: &mut App| {
            let (quit, refresh) = if cfg!(target_os = "macos") {
                ("cmd-q", "cmd-r")
            } else {
                ("ctrl-q", "ctrl-r")
            };
            cx.bind_keys([
                KeyBinding::new(quit, Quit, None),
                KeyBinding::new(refresh, Refresh, None),
                KeyBinding::new(
                    if cfg!(target_os = "macos") {
                        "cmd-k"
                    } else {
                        "ctrl-k"
                    },
                    Find,
                    None,
                ),
                KeyBinding::new(
                    if cfg!(target_os = "macos") {
                        "cmd-shift-p"
                    } else {
                        "ctrl-shift-p"
                    },
                    ShowPools,
                    None,
                ),
            ]);
            cx.on_action(|_: &Quit, cx| cx.quit());
            cx.set_menus([
                Menu::new("Deck").items([MenuItem::action("Quit Deck", Quit)]),
                Menu::new("View").items([
                    MenuItem::action("Search", Find),
                    MenuItem::action("Show Pools", ShowPools),
                    MenuItem::separator(),
                    MenuItem::action("Refresh", Refresh),
                ]),
            ]);
            let minimum = size(px(880.), px(560.));
            let initial = size(px(1080.), px(704.));
            #[cfg(feature = "visual-check")]
            let initial = if capture.is_some() && env::var_os("DECK_CAPTURE_MINIMUM").is_some() {
                minimum
            } else {
                initial
            };
            let bounds = Bounds::centered(None, initial, cx);
            let opening = cx.open_window(
                WindowOptions {
                    window_bounds: Some(WindowBounds::Windowed(bounds)),
                    window_min_size: Some(minimum),
                    titlebar: Some(TitlebarOptions {
                        title: Some("BStack Deck".into()),
                        appears_transparent: cfg!(target_os = "macos"),
                        traffic_light_position: cfg!(target_os = "macos")
                            .then_some(gpui::point(px(18.), px(19.))),
                    }),
                    ..Default::default()
                },
                move |window, cx| cx.new(|cx| Deck::new(opts, window, cx)),
            );
            cx.spawn(async move |cx| {
                let handle = opening.await.expect("Unable to create the Deck window");
                if !smoke_ui {
                    cx.update(|cx| cx.activate(true));
                    return;
                }
                // An occluded macOS window can skip frames indefinitely. Draw each
                // test state explicitly before checking layout or capturing pixels.
                for name in [
                    "machines",
                    "available",
                    "archived",
                    "groups",
                    "group-member",
                    "jobs",
                    "slots",
                    "managed-job",
                    "jobs-empty",
                    "attention",
                    "search",
                    "detail",
                    "return",
                    "pool",
                    "member",
                    "alerts",
                    "linked-pool",
                    "contexts",
                    "compare",
                    "access",
                    "instructions",
                    "agents",
                    "servers",
                    "diagnostics",
                    "comparison",
                ] {
                    handle
                        .update(cx, |deck, window, cx| deck.demo_page(name, window, cx))
                        .expect("Workspace navigation");
                    cx.update_window(handle.into(), |_, window, cx| window.draw(cx).clear(cx))
                        .expect("Draw workspace");
                    #[cfg(feature = "visual-check")]
                    if let Some(ref folder) = capture {
                        handle
                            .update(cx, |_, window, _| {
                                window
                                    .render_to_image()
                                    .expect("Render workspace")
                                    .save(folder.join(format!("deck-{name}.png")))
                                    .expect("Save workspace");
                            })
                            .expect("Capture workspace");
                    }
                }
                for index in 0..Tool::ALL.len() {
                    handle
                        .update(cx, |deck, _, cx| deck.select_tool(index, cx))
                        .expect("Demo navigation");
                    cx.update_window(handle.into(), |_, window, cx| window.draw(cx).clear(cx))
                        .expect("Draw demo");
                    handle
                        .update(cx, |deck, _window, _| {
                            assert!(deck.has_readings());
                            #[cfg(feature = "visual-check")]
                            if let Some(ref folder) = capture {
                                let file =
                                    folder.join(format!("deck-{}.png", Tool::ALL[index].program()));
                                let image = _window.render_to_image().expect("Render demo");
                                assert!(image.width() > 400 && image.height() > 300);
                                image.save(file).expect("Save demo");
                            }
                        })
                        .expect("Demo view");
                    if Tool::ALL[index] == Tool::Home {
                        handle
                            .update(cx, |deck, _, cx| deck.select_last_plugin(cx))
                            .expect("Inspect the final plugin");
                        cx.update_window(handle.into(), |_, window, cx| window.draw(cx).clear(cx))
                            .expect("Draw demo");
                        handle
                            .update(cx, |deck, _window, _| {
                                #[cfg(feature = "visual-check")]
                                if let Some(ref folder) = capture {
                                    _window
                                        .render_to_image()
                                        .expect("Render skills")
                                        .save(folder.join("deck-skills.png"))
                                        .expect("Save skills");
                                }
                                assert!(deck.last_plugin_visible());
                            })
                            .expect("Demo scrolling");
                    }
                }
                println!("Deck UI smoke passed");
                cx.update(|cx| cx.quit());
            })
            .detach();
        });
}
