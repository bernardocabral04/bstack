use std::sync::Arc;
use tray_icon::{
    Icon, TrayIcon, TrayIconBuilder,
    menu::{Menu, MenuEvent, MenuItem},
};

#[derive(Clone, Copy)]
pub enum Action {
    Show,
    Refresh,
    Quit,
}

pub fn setup(send: async_channel::Sender<Action>) -> Result<TrayIcon, Box<dyn std::error::Error>> {
    let menu = Menu::new();
    for (id, name) in [
        ("show", "Show Deck"),
        ("refresh", "Refresh"),
        ("quit", "Quit Deck"),
    ] {
        menu.append(&MenuItem::with_id(id, name, true, None))?;
    }
    let pixels = image::load_from_memory(include_bytes!("../assets/tray.png"))?.into_rgba8();
    let icon = Icon::from_rgba(pixels.into_raw(), 32, 32)?;
    let builder = TrayIconBuilder::new()
        .with_tooltip("BStack Deck")
        .with_menu(Box::new(menu));
    #[cfg(target_os = "macos")]
    let builder = builder.with_icon_templated(icon);
    #[cfg(not(target_os = "macos"))]
    let builder = builder.with_icon(icon);
    let tray = builder.build()?;
    MenuEvent::set_event_handler(Some(Arc::new(move |event| {
        let action = match event.id.0.as_str() {
            "show" => Action::Show,
            "refresh" => Action::Refresh,
            "quit" => Action::Quit,
            _ => return,
        };
        let _ = send.try_send(action);
    })));
    Ok(tray)
}
