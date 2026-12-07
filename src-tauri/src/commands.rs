use crate::cli::{absolute_clean_path, clean_path_string, resolve_startup_source, StartupSource};
use crate::fs_ops::{
    apply_preset_subfolders, count_photos_in_folder, find_photo_sidecars, format_photo_badge_tags,
    is_same_path, is_video_extension, list_photo_files, move_bundle_without_overwrite,
    parse_preset_folder_names, sort_photo_files, video_mime_for_filename,
};
use crate::image_ops::{get_taken_date_timestamp, PhotoCacheState, PhotoMetaResponse};
use crate::settings::{
    get_settings_path, load_settings_raw, sanitize_settings, save_settings_atomic, AppSettings,
};
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use tauri::{ipc::Response, State};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MoveRecord {
    pub source_path: String,
    pub dest_path: String,
    pub filename: String,
    pub dest_folder: String,
    pub sidecars: Vec<(String, String)>,
    pub sidecar_names: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InitAppPayload {
    pub startup: StartupSource,
    pub settings: AppSettings,
    pub settings_recovered: bool,
    pub photos: Vec<String>,
    pub initial_index: usize,
    pub dest_counts: HashMap<String, usize>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ScanFolderPayload {
    pub photos: Vec<String>,
    pub initial_index: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PresetApplyResult {
    pub slots: HashMap<u8, String>,
    pub created_count: usize,
    pub reused_count: usize,
}

pub struct AppBackendState {
    pub startup_source: Mutex<StartupSource>,
    pub photo_cache: Arc<PhotoCacheState>,
    pub file_op_lock: tokio::sync::Mutex<()>,
    pub move_history: Mutex<Vec<MoveRecord>>,
    pub allowed_video_dirs: Mutex<HashSet<String>>,
}

fn normalize_dir_key(dir: &Path) -> String {
    let cleaned = clean_path_string(&absolute_clean_path(dir));
    if cfg!(windows) {
        cleaned.to_ascii_lowercase()
    } else {
        cleaned
    }
}

impl AppBackendState {
    pub fn new(startup: StartupSource) -> Self {
        Self {
            startup_source: Mutex::new(startup),
            photo_cache: Arc::new(PhotoCacheState::new(12)),
            file_op_lock: tokio::sync::Mutex::new(()),
            move_history: Mutex::new(Vec::new()),
            allowed_video_dirs: Mutex::new(HashSet::new()),
        }
    }

    pub fn allow_video_dir(&self, dir: &Path) {
        if dir.as_os_str().is_empty() || !dir.is_dir() {
            return;
        }
        let key = normalize_dir_key(dir);
        if let Ok(mut guard) = self.allowed_video_dirs.lock() {
            guard.insert(key);
        }
    }

    pub fn allow_settings_dirs(&self, settings: &AppSettings) {
        if !settings.source_folder.is_empty() {
            self.allow_video_dir(Path::new(&settings.source_folder));
        }
        for folder in settings.destination_folders.values() {
            if !folder.is_empty() {
                self.allow_video_dir(Path::new(folder));
            }
        }
    }

    pub fn is_video_path_allowed(&self, file_path: &Path) -> bool {
        let Some(parent) = file_path.parent() else {
            return false;
        };
        let key = normalize_dir_key(parent);
        self.allowed_video_dirs
            .lock()
            .map(|guard| guard.contains(&key))
            .unwrap_or(false)
    }
}

fn scan_sorted_photos(
    folder: &str,
    sort_option: &str,
    preserve_filename: Option<&str>,
) -> Result<(Vec<String>, usize), String> {
    let dir = Path::new(folder);
    if !dir.is_dir() {
        return Err(format!("폴더를 찾을 수 없습니다.\n{}", folder));
    }
    let files = list_photo_files(dir)?;
    let sorted = sort_photo_files(dir, files, sort_option, get_taken_date_timestamp);
    let idx = preserve_filename
        .and_then(|target| {
            sorted
                .iter()
                .position(|name| name.eq_ignore_ascii_case(target))
        })
        .unwrap_or(0);
    Ok((sorted, idx))
}

#[tauri::command]
pub async fn init_app(state: State<'_, AppBackendState>) -> Result<InitAppPayload, String> {
    let startup = state
        .startup_source
        .lock()
        .map(|s| s.clone())
        .unwrap_or_default();

    let settings_path = get_settings_path();
    let (raw_cfg, backup_path) = load_settings_raw(&settings_path);
    let settings_recovered = raw_cfg.is_none() && (backup_path.is_some() || settings_path.exists());
    let mut settings = raw_cfg.map(sanitize_settings).unwrap_or_default();

    let mut initial_filename = startup.initial_filename.clone();
    if let Some(cli_folder) = startup.folder.as_ref() {
        settings.source_folder = cli_folder.clone();
        settings
            .destination_folders
            .retain(|_, v| !is_same_path(v, &settings.source_folder));
    } else {
        initial_filename = None;
    }

    state.allow_settings_dirs(&settings);

    let source_clone = settings.source_folder.clone();
    let sort_clone = settings.selected_sort_option.clone();
    let (photos, initial_index) = if !source_clone.is_empty() && Path::new(&source_clone).is_dir() {
        tokio::task::spawn_blocking(move || {
            scan_sorted_photos(&source_clone, &sort_clone, initial_filename.as_deref())
                .unwrap_or_default()
        })
        .await
        .unwrap_or_default()
    } else {
        (Vec::new(), 0)
    };

    let dest_counts = settings
        .destination_folders
        .iter()
        .map(|(k, v)| (k.clone(), count_photos_in_folder(Path::new(v))))
        .collect();

    Ok(InitAppPayload {
        startup,
        settings,
        settings_recovered,
        photos,
        initial_index,
        dest_counts,
    })
}

#[tauri::command]
pub async fn scan_folder(
    folder: String,
    sort_option: String,
    preserve_filename: Option<String>,
    state: State<'_, AppBackendState>,
) -> Result<ScanFolderPayload, String> {
    state.photo_cache.invalidate_preloads();
    state.allow_video_dir(Path::new(&folder));
    let (photos, initial_index) = tokio::task::spawn_blocking(move || {
        scan_sorted_photos(&folder, &sort_option, preserve_filename.as_deref())
    })
    .await
    .map_err(|e| format!("스캔 작업 오류: {}", e))??;

    Ok(ScanFolderPayload {
        photos,
        initial_index,
    })
}

#[tauri::command]
pub async fn get_photo_meta(
    path: String,
    state: State<'_, AppBackendState>,
) -> Result<PhotoMetaResponse, String> {
    let cache = Arc::clone(&state.photo_cache);
    tokio::task::spawn_blocking(move || {
        let p = Path::new(&path);
        let filename = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
        if is_video_extension(filename) {
            if !p.is_file() {
                return Err(format!("동영상 파일을 찾을 수 없습니다.\n{}", p.display()));
            }
            let sidecars = p
                .parent()
                .map(|parent| find_photo_sidecars(parent, filename))
                .unwrap_or_default();
            let badge_tags = format_photo_badge_tags(filename, &sidecars);
            return Ok(PhotoMetaResponse {
                media_kind: "video".to_string(),
                width: 0,
                height: 0,
                mime: video_mime_for_filename(filename).to_string(),
                badge_tags,
                sidecars,
            });
        }

        let rendered = cache.get_or_load(p)?;
        let sidecars = p
            .parent()
            .map(|parent| find_photo_sidecars(parent, filename))
            .unwrap_or_default();
        let badge_tags = format_photo_badge_tags(filename, &sidecars);
        Ok(PhotoMetaResponse {
            media_kind: "image".to_string(),
            width: rendered.width,
            height: rendered.height,
            mime: rendered.mime.clone(),
            badge_tags,
            sidecars,
        })
    })
    .await
    .map_err(|e| format!("사진 메타 읽기 오류: {}", e))?
}

#[tauri::command]
pub async fn get_photo_bytes(
    path: String,
    state: State<'_, AppBackendState>,
) -> Result<Response, String> {
    let cache = Arc::clone(&state.photo_cache);
    let rendered = tokio::task::spawn_blocking(move || cache.get_or_load(Path::new(&path)))
        .await
        .map_err(|e| format!("사진 읽기 오류: {}", e))??;
    Ok(Response::new(rendered.bytes.clone()))
}

#[tauri::command]
pub fn preload_photos(paths: Vec<String>, state: State<'_, AppBackendState>) {
    state.photo_cache.preload_paths(paths);
}

#[tauri::command]
pub fn clear_photo_cache(state: State<'_, AppBackendState>) {
    state.photo_cache.clear();
}

#[tauri::command]
pub async fn move_photo(
    source_folder: String,
    dest_folder: String,
    filename: String,
    state: State<'_, AppBackendState>,
) -> Result<MoveRecord, String> {
    let _guard = state.file_op_lock.lock().await;
    let src_dir = PathBuf::from(&source_folder);
    let dst_dir = PathBuf::from(&dest_folder);
    state.allow_video_dir(&src_dir);
    state.allow_video_dir(&dst_dir);
    let src_path = src_dir.join(&filename);
    let dst_path = dst_dir.join(&filename);

    let sidecar_names = find_photo_sidecars(&src_dir, &filename);
    let mut pairs = vec![(src_path.clone(), dst_path.clone())];
    let mut sidecar_pairs = Vec::with_capacity(sidecar_names.len());
    for sc in &sidecar_names {
        let sc_src = src_dir.join(sc);
        let sc_dst = dst_dir.join(sc);
        pairs.push((sc_src.clone(), sc_dst.clone()));
        sidecar_pairs.push((clean_path_string(&sc_src), clean_path_string(&sc_dst)));
    }

    let pairs_move = pairs;
    tokio::task::spawn_blocking(move || move_bundle_without_overwrite(&pairs_move))
        .await
        .map_err(|e| format!("이동 작업 오류: {}", e))??;

    let record = MoveRecord {
        source_path: clean_path_string(&src_path),
        dest_path: clean_path_string(&dst_path),
        filename,
        dest_folder,
        sidecars: sidecar_pairs,
        sidecar_names,
    };
    if let Ok(mut hist) = state.move_history.lock() {
        hist.push(record.clone());
    }
    Ok(record)
}

#[tauri::command]
pub async fn undo_move(state: State<'_, AppBackendState>) -> Result<MoveRecord, String> {
    let _guard = state.file_op_lock.lock().await;
    let last = state
        .move_history
        .lock()
        .map_err(|_| "기록 잠금 오류".to_string())?
        .last()
        .cloned()
        .ok_or_else(|| "실행 취소할 작업이 없습니다.".to_string())?;

    let dst_restore = PathBuf::from(&last.dest_path);
    let src_restore = PathBuf::from(&last.source_path);
    if !dst_restore.exists() {
        return Err(format!("이동된 파일을 찾을 수 없습니다.\n{}", last.dest_path));
    }
    let Some(parent_dir) = src_restore.parent() else {
        return Err("복원할 원본 폴더가 없습니다.".to_string());
    };
    if !parent_dir.is_dir() {
        return Err(format!(
            "원본 폴더를 찾을 수 없습니다.\n{}",
            parent_dir.display()
        ));
    }
    state.allow_video_dir(parent_dir);
    if let Some(dst_parent) = dst_restore.parent() {
        state.allow_video_dir(dst_parent);
    }

    let mut reverse_pairs = vec![(dst_restore, src_restore)];
    let mut restored_sidecars = Vec::new();
    for (sc_src, sc_dst) in &last.sidecars {
        let sc_dst_path = PathBuf::from(sc_dst);
        let sc_src_path = PathBuf::from(sc_src);
        if sc_dst_path.exists() {
            if let Some(name) = sc_src_path.file_name().and_then(|n| n.to_str()) {
                restored_sidecars.push(name.to_string());
            }
            reverse_pairs.push((sc_dst_path, sc_src_path));
        }
    }

    tokio::task::spawn_blocking(move || move_bundle_without_overwrite(&reverse_pairs))
        .await
        .map_err(|e| format!("실행 취소 작업 오류: {}", e))??;

    if let Ok(mut hist) = state.move_history.lock() {
        hist.pop();
    }
    let mut returned = last;
    returned.sidecar_names = restored_sidecars;
    Ok(returned)
}

#[tauri::command]
pub fn get_last_moved(state: State<'_, AppBackendState>) -> Option<MoveRecord> {
    state.move_history.lock().ok().and_then(|h| h.last().cloned())
}

#[tauri::command]
pub fn count_photos(folders: HashMap<String, String>) -> HashMap<String, usize> {
    folders
        .into_iter()
        .map(|(k, v)| (k, count_photos_in_folder(Path::new(&v))))
        .collect()
}

#[tauri::command]
pub fn validate_preset_text(raw_text: String) -> Result<Vec<String>, String> {
    parse_preset_folder_names(&raw_text)
}

#[tauri::command]
pub fn apply_preset(
    source_folder: String,
    folder_names: Vec<String>,
    state: State<'_, AppBackendState>,
) -> Result<PresetApplyResult, String> {
    let (slots, created_count, reused_count) =
        apply_preset_subfolders(Path::new(&source_folder), &folder_names)?;
    for folder in slots.values() {
        state.allow_video_dir(Path::new(folder));
    }
    Ok(PresetApplyResult {
        slots,
        created_count,
        reused_count,
    })
}

#[tauri::command]
pub fn save_settings(payload: AppSettings, state: State<'_, AppBackendState>) -> Result<(), String> {
    state.allow_settings_dirs(&payload);
    let settings_path = get_settings_path();
    save_settings_atomic(&settings_path, &payload)
}

#[tauri::command]
pub fn resolve_drop_path(raw_path: String) -> StartupSource {
    resolve_startup_source(&[raw_path])
}

#[tauri::command]
pub fn get_parent_dir(path: String) -> Option<String> {
    if path.trim().is_empty() {
        return None;
    }
    let p = Path::new(&path);
    if !p.is_dir() {
        return None;
    }
    p.parent()
        .filter(|parent| parent.is_dir())
        .map(clean_path_string)
        .or_else(|| Some(path))
}

#[tauri::command]
pub fn check_same_path(path_a: String, path_b: String) -> bool {
    is_same_path(&path_a, &path_b)
}
