pub mod cli;
pub mod commands;
pub mod fs_ops;
pub mod image_ops;
pub mod settings;
pub mod video_protocol;

use cli::resolve_startup_source;
use commands::AppBackendState;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let raw_args: Vec<String> = std::env::args().skip(1).collect();
    let startup = resolve_startup_source(&raw_args);
    let backend = AppBackendState::new(startup);

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(backend)
        .register_asynchronous_uri_scheme_protocol("video", video_protocol::handle_video_protocol)
        .invoke_handler(tauri::generate_handler![
            commands::init_app,
            commands::reload_settings,
            commands::scan_folder,
            commands::get_photo_meta,
            commands::get_photo_bytes,
            commands::preload_photos,
            commands::clear_photo_cache,
            commands::move_photo,
            commands::undo_move,
            commands::acknowledge_manual_recovery,
            commands::get_last_moved,
            commands::get_move_history_count,
            commands::count_photos,
            commands::validate_preset_text,
            commands::apply_preset,
            commands::save_settings,
            commands::resolve_drop_path,
            commands::get_parent_dir,
            commands::check_same_path,
        ])
        .run(tauri::generate_context!())
        .expect("error while running Photo Sorter");
}
