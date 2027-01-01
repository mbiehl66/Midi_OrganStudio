//! The window of the application on a Mac.

use muda::{Menu, PredefinedMenuItem, Submenu};
use std::path::PathBuf;
use std::process::{Child, Command};
use tao::dpi::LogicalSize;
use tao::event::{Event, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoop};
use tao::window::WindowBuilder;
use wry::{BackgroundThrottlingPolicy, NewWindowResponse, PermissionKind, PermissionResponse, WebViewBuilder};

fn open_outside(url: &str) {
    if url.starts_with("https://") || url.starts_with("http://") {
        let _ = Command::new("/usr/bin/open").arg(url).spawn();
    }
}

/// Without these menus the usual keys for copying, closing and quitting do nothing.
fn menus() -> muda::Result<Menu> {
    let app = Submenu::with_items("MIDI Organ Studio", true, &[
        &PredefinedMenuItem::hide(None), &PredefinedMenuItem::hide_others(None), &PredefinedMenuItem::separator(), &PredefinedMenuItem::quit(None),
    ])?;
    let edit = Submenu::with_items("Edit", true, &[
        &PredefinedMenuItem::undo(None), &PredefinedMenuItem::redo(None), &PredefinedMenuItem::separator(), &PredefinedMenuItem::cut(None),
        &PredefinedMenuItem::copy(None), &PredefinedMenuItem::paste(None), &PredefinedMenuItem::select_all(None),
    ])?;
    let window = Submenu::with_items("Window", true, &[
        &PredefinedMenuItem::minimize(None), &PredefinedMenuItem::fullscreen(None), &PredefinedMenuItem::close_window(None),
    ])?;
    Menu::with_items(&[&app, &edit, &window])
}

pub fn show(page: Result<(Child, String), String>, script: String) -> ! {
    let events = EventLoop::new();
    let menu = menus().expect("no menu");
    menu.init_for_nsapp();
    let window = WindowBuilder::new().with_title("MIDI Organ Studio").with_inner_size(LogicalSize::new(1400., 900.)).build(&events).expect("no window");
    let builder = WebViewBuilder::new()
        .with_background_throttling(BackgroundThrottlingPolicy::Disabled)
        .with_autoplay(true)
        .with_new_window_req_handler(|url, _| {
            open_outside(&url);
            NewWindowResponse::Deny
        })
        .with_permission_handler(|kind| match kind {
            PermissionKind::Microphone => PermissionResponse::Allow,
            _ => PermissionResponse::Deny,
        })
        // Saved files go to the Downloads folder, under a name that is still free.
        .with_download_started_handler(|_, path: &mut PathBuf| {
            let name = path.file_name().map(PathBuf::from).unwrap_or("organ-studio".into());
            let Some(folder) = std::env::var_os("HOME").map(|h| PathBuf::from(h).join("Downloads")) else { return false };
            let (stem, end) = (name.file_stem().unwrap_or_default().to_string_lossy().into_owned(), name.extension().map(|e| format!(".{}", e.to_string_lossy())).unwrap_or_default());
            *path = folder.join(&name);
            for i in 2.. {
                if !path.exists() {
                    break;
                }
                *path = folder.join(format!("{stem} {i}{end}"));
            }
            true
        });
    let (mut server, builder) = match page {
        Ok((child, url)) => {
            let home = url.clone();
            let builder = builder.with_initialization_script(script).with_url(&url).with_navigation_handler(move |to| {
                let ours = to.starts_with(&home) || to.starts_with("blob:") || to.starts_with("about:");
                if !ours {
                    open_outside(&to);
                }
                ours
            });
            (Some(child), builder)
        }
        Err(e) => (None, builder.with_html(format!("<body style='font:16px system-ui;padding:3em'><h1>MIDI Organ Studio could not start</h1><p>{e}</p>"))),
    };
    let _view = builder.build(&window).expect("no page");
    events.run(move |event, _, flow| {
        *flow = ControlFlow::Wait;
        let _keep = (&window, &menu);
        match event {
            Event::WindowEvent { event: WindowEvent::CloseRequested, .. } => *flow = ControlFlow::Exit,
            Event::LoopDestroyed => {
                if let Some(child) = &mut server {
                    let _ = child.kill();
                }
            }
            _ => {}
        }
    })
}
