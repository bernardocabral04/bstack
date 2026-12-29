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
    let mut pixels = vec![0; 32 * 32 * 4];
    for x in 0..32 {
        for y in 0..32 {
            if (3..9).contains(&x) && (12..28).contains(&y)
                || (13..19).contains(&x) && (4..28).contains(&y)
                || (23..29).contains(&x) && (8..28).contains(&y)
            {
                let p = (y * 32 + x) * 4;
                pixels[p..p + 4].copy_from_slice(&[97, 218, 189, 255]);
            }
        }
    }
    let icon = Icon::from_rgba(pixels, 32, 32)?;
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
