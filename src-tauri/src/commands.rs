use crate::cli::{absolute_lexical_path, clean_path_string, resolve_startup_source, StartupSource};
use crate::fs_ops::{
    apply_preset_subfolders_checked, count_photos_in_folder,
    delete_orphaned_copy_with_verified_source, dir_identity_from_path,
    file_identity_from_path_no_follow, find_photo_sidecars, format_photo_badge_tags, is_same_path,
    is_video_extension, list_photo_files, move_bundle_entries_with_mover,
    move_bundle_entries_without_overwrite, move_without_overwrite_for_undo,
    open_pinned_dir_for_scan, parse_preset_folder_names, pin_verified_dir, pin_verified_parent,
    resolve_sidecar_owner, sort_photo_files, video_mime_for_filename, BundleMoveEntry,
    DirIdentity, FileIdentity, MovedFileItem, SingleMoveError,
};
use crate::image_ops::{
    get_taken_date_timestamp, PhotoCacheState, PhotoMetaResponse, RenderedPhoto,
};
use crate::settings::{
    get_settings_path, load_settings_raw, sanitize_settings, save_settings_atomic, AppSettings,
    SettingsLoadStatus,
};
use lru::LruCache;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::num::NonZeroUsize;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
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
    #[serde(default, skip_serializing)]
    pub items: Vec<MovedFileItem>,
    #[serde(default, skip_serializing)]
    pub dir_identities: Vec<DirIdentity>,
    #[serde(default)]
    pub is_partial_recovery: bool,
    #[serde(default)]
    pub restored_primary: bool,
    #[serde(default)]
    pub has_manual_recovery: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InitAppPayload {
    pub startup: StartupSource,
    pub settings: AppSettings,
    pub settings_recovered: bool,
    pub settings_status: String,
    pub settings_warning: Option<String>,
    pub startup_scan_error: Option<String>,
    pub source_offline: bool,
    pub photos: Vec<String>,
    pub initial_index: usize,
    pub requested_found: bool,
    pub resolved_filename: Option<String>,
    pub dest_counts: HashMap<String, usize>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReloadSettingsPayload {
    pub status: String,
    pub settings: Option<AppSettings>,
    pub warning: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ScanFolderPayload {
    pub photos: Vec<String>,
    pub initial_index: usize,
    pub requested_found: bool,
    pub resolved_filename: Option<String>,
    #[serde(default)]
    pub scan_dir_token: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PresetApplyResult {
    pub slots: HashMap<u8, String>,
    pub created_count: usize,
    pub reused_count: usize,
}

pub fn norm_path_key(path: &Path) -> String {
    let cleaned = clean_path_string(&absolute_lexical_path(path));
    if cfg!(windows) {
        cleaned.to_ascii_lowercase()
    } else {
        cleaned
    }
}

fn norm_dir_key(dir: &Path) -> String {
    norm_path_key(dir)
}

#[derive(Debug, Clone)]
pub struct PreviewTokenEntry {
    pub path_norm: String,
    pub identity: FileIdentity,
}

pub struct AppBackendState {
    pub startup_source: Mutex<StartupSource>,
    pub photo_cache: Arc<PhotoCacheState>,
    pub file_op_lock: tokio::sync::Mutex<()>,
    pub move_history: Mutex<Vec<MoveRecord>>,
    pub active_source_dir: Mutex<Option<(String, Option<DirIdentity>)>>,
    pub active_dest_dirs: Mutex<HashMap<String, Option<DirIdentity>>>,
    pub history_dir_refcounts: Mutex<HashMap<DirIdentity, usize>>,
    pub preview_tokens: Mutex<LruCache<String, PreviewTokenEntry>>,
    pub pending_preview_bytes: Mutex<LruCache<String, Arc<RenderedPhoto>>>,
    pub pending_scan_dirs: Mutex<LruCache<String, (String, DirIdentity)>>,
    pub next_preview_token_seq: AtomicU64,
}

impl AppBackendState {
    pub fn new(startup: StartupSource) -> Self {
        Self {
            startup_source: Mutex::new(startup),
            photo_cache: Arc::new(PhotoCacheState::new(12)),
            file_op_lock: tokio::sync::Mutex::new(()),
            move_history: Mutex::new(Vec::new()),
            active_source_dir: Mutex::new(None),
            active_dest_dirs: Mutex::new(HashMap::new()),
            history_dir_refcounts: Mutex::new(HashMap::new()),
            preview_tokens: Mutex::new(LruCache::new(NonZeroUsize::new(128).unwrap())),
            pending_preview_bytes: Mutex::new(LruCache::new(NonZeroUsize::new(16).unwrap())),
            pending_scan_dirs: Mutex::new(LruCache::new(NonZeroUsize::new(16).unwrap())),
            next_preview_token_seq: AtomicU64::new(1),
        }
    }

    pub fn issue_scan_dir_token(&self, dir: &Path, dir_id: DirIdentity) -> String {
        let seq = self.next_preview_token_seq.fetch_add(1, Ordering::Relaxed);
        let token = format!("sd_{}", seq);
        if let Ok(mut pending) = self.pending_scan_dirs.lock() {
            pending.put(token.clone(), (norm_dir_key(dir), dir_id));
        }
        token
    }

    pub fn get_scan_dir_identity(&self, token: &str, dir: &Path) -> Option<DirIdentity> {
        let target_key = norm_dir_key(dir);
        self.pending_scan_dirs.lock().ok().and_then(|mut pending| {
            pending
                .get(token)
                .filter(|(k, _)| *k == target_key)
                .map(|(_, id)| id.clone())
        })
    }

    pub fn remove_scan_dir_token(&self, token: &str) {
        if let Ok(mut pending) = self.pending_scan_dirs.lock() {
            pending.pop(token);
        }
    }

    pub fn issue_preview_token(
        &self,
        path: &Path,
        identity: FileIdentity,
        rendered: Option<Arc<RenderedPhoto>>,
    ) -> String {
        let seq = self.next_preview_token_seq.fetch_add(1, Ordering::Relaxed);
        let token = format!("pt-{}", seq);
        let entry = PreviewTokenEntry {
            path_norm: norm_path_key(path),
            identity,
        };
        if let Ok(mut tokens) = self.preview_tokens.lock() {
            tokens.put(token.clone(), entry);
        }
        if let Some(photo) = rendered {
            if let Ok(mut pending) = self.pending_preview_bytes.lock() {
                pending.put(token.clone(), photo);
            }
        }
        token
    }

    pub fn get_preview_token(&self, token: &str) -> Option<PreviewTokenEntry> {
        self.preview_tokens
            .lock()
            .ok()
            .and_then(|mut tokens| tokens.get(token).cloned())
    }

    pub fn remove_preview_token(&self, token: &str) {
        if let Ok(mut tokens) = self.preview_tokens.lock() {
            tokens.pop(token);
        }
        if let Ok(mut pending) = self.pending_preview_bytes.lock() {
            pending.pop(token);
        }
    }

    pub fn take_preview_bytes(&self, token: &str, path: &Path) -> Result<Arc<RenderedPhoto>, String> {
        let entry = self.get_preview_token(token).ok_or_else(|| {
            "미리보기 토큰이 만료되었거나 유효하지 않습니다. 사진을 다시 불러오세요.".to_string()
        })?;
        if entry.path_norm != norm_path_key(path) {
            return Err(
                "요청된 이미지 경로가 미리보기 토큰과 일치하지 않습니다.".to_string(),
            );
        }
        let photo = self
            .pending_preview_bytes
            .lock()
            .ok()
            .and_then(|mut pending| pending.pop(token))
            .ok_or_else(|| {
                "미리보기 이미지 버퍼가 만료되었거나 이미 사용되었습니다. 사진을 다시 불러오세요."
                    .to_string()
            })?;
        if photo.file_identity != entry.identity {
            return Err("사진 파일 상태가 변경되어 다시 불러와야 합니다.".to_string());
        }
        Ok(photo)
    }

    pub fn clear_preview_tokens(&self) {
        if let Ok(mut tokens) = self.preview_tokens.lock() {
            tokens.clear();
        }
        if let Ok(mut pending) = self.pending_preview_bytes.lock() {
            pending.clear();
        }
    }

    pub fn invalidate_preview_tokens_for_paths(&self, paths: &[&Path]) {
        if paths.is_empty() {
            return;
        }
        let norms: HashSet<String> = paths.iter().map(|p| norm_path_key(p)).collect();
        let mut stale_tokens: Vec<String> = Vec::new();
        if let Ok(mut tokens) = self.preview_tokens.lock() {
            for (k, v) in tokens.iter() {
                if norms.contains(&v.path_norm) {
                    stale_tokens.push(k.clone());
                }
            }
            for k in &stale_tokens {
                tokens.pop(k);
            }
        }
        if !stale_tokens.is_empty() {
            if let Ok(mut pending) = self.pending_preview_bytes.lock() {
                for k in &stale_tokens {
                    pending.pop(k);
                }
            }
        }
    }

    pub fn pinned_source_dir_identity(&self, dir: &Path) -> Result<DirIdentity, String> {
        let key = norm_dir_key(dir);
        let mut guard = self
            .active_source_dir
            .lock()
            .map_err(|_| "원본 폴더 상태 잠금 오류".to_string())?;
        match guard.as_mut() {
            Some((k, Some(id))) if k == &key => Ok(id.clone()),
            Some((k, id_slot @ None)) if k == &key => {
                let live_id = dir_identity_from_path(dir).map_err(|_| {
                    format!(
                        "활성 원본 폴더의 식별 정보가 없거나 변경되었습니다. 원본 폴더를 다시 선택하세요.\n{}",
                        dir.display()
                    )
                })?;
                *id_slot = Some(live_id.clone());
                Ok(live_id)
            }
            _ => Err(format!(
                "활성 원본 폴더의 식별 정보가 없거나 변경되었습니다. 원본 폴더를 다시 선택하세요.\n{}",
                dir.display()
            )),
        }
    }

    pub fn pinned_dest_dir_identity(&self, dir: &Path) -> Result<DirIdentity, String> {
        let key = norm_dir_key(dir);
        let mut guard = self
            .active_dest_dirs
            .lock()
            .map_err(|_| "분류 폴더 상태 잠금 오류".to_string())?;
        match guard.get_mut(&key) {
            Some(Some(id)) => Ok(id.clone()),
            Some(id_slot @ None) => {
                let live_id = dir_identity_from_path(dir).map_err(|_| {
                    format!(
                        "활성 분류 폴더의 식별 정보가 없거나 변경되었습니다. 해당 분류 폴더 슬롯을 다시 지정하세요.\n{}",
                        dir.display()
                    )
                })?;
                *id_slot = Some(live_id.clone());
                Ok(live_id)
            }
            None => Err(format!(
                "활성 분류 폴더의 식별 정보가 없거나 변경되었습니다. 해당 분류 폴더 슬롯을 다시 지정하세요.\n{}",
                dir.display()
            )),
        }
    }

    pub fn set_active_source_dir_with_identity(&self, source_dir: &Path, dir_id: Option<DirIdentity>) {
        if let Ok(mut guard) = self.active_source_dir.lock() {
            if source_dir.as_os_str().is_empty() {
                *guard = None;
            } else {
                *guard = Some((norm_dir_key(source_dir), dir_id));
            }
        }
    }

    pub fn expected_parent_dir_identity_for_path(
        &self,
        file_path: &Path,
    ) -> Result<Option<DirIdentity>, String> {
        let Some(parent) = file_path.parent().filter(|p| !p.as_os_str().is_empty()) else {
            return Ok(None);
        };
        let parent_key = norm_dir_key(parent);

        if let Ok(mut guard) = self.active_source_dir.lock() {
            if let Some((ref k, ref mut id_opt)) = *guard {
                if *k == parent_key {
                    if let Some(ref dir_id) = *id_opt {
                        return Ok(Some(dir_id.clone()));
                    }
                    let live_id = dir_identity_from_path(parent).map_err(|_| {
                        format!(
                            "활성 원본 폴더의 식별 정보가 없습니다. 원본 폴더를 다시 선택하세요.\n{}",
                            parent.display()
                        )
                    })?;
                    *id_opt = Some(live_id.clone());
                    return Ok(Some(live_id));
                }
            }
        }

        if let Ok(mut guard) = self.active_dest_dirs.lock() {
            if let Some(id_opt) = guard.get_mut(&parent_key) {
                if let Some(ref dir_id) = *id_opt {
                    return Ok(Some(dir_id.clone()));
                }
                let live_id = dir_identity_from_path(parent).map_err(|_| {
                    format!(
                        "활성 분류 폴더의 식별 정보가 없습니다. 해당 분류 폴더 슬롯을 다시 지정하세요.\n{}",
                        parent.display()
                    )
                })?;
                *id_opt = Some(live_id.clone());
                return Ok(Some(live_id));
            }
        }

        if let Ok(hist) = self.move_history.lock() {
            for rec in hist.iter().rev() {
                for it in &rec.items {
                    if Path::new(&it.dest_path)
                        .parent()
                        .is_some_and(|p| norm_dir_key(p) == parent_key)
                    {
                        if let Some(ref dir_id) = it.dest_dir_identity {
                            return Ok(Some(dir_id.clone()));
                        }
                    }
                    if Path::new(&it.source_path)
                        .parent()
                        .is_some_and(|p| norm_dir_key(p) == parent_key)
                    {
                        if let Some(ref dir_id) = it.source_dir_identity {
                            return Ok(Some(dir_id.clone()));
                        }
                    }
                }
            }
        }

        Ok(None)
    }

    pub fn set_active_workspace_dirs(
        &self,
        source_dir: Option<&Path>,
        dest_dirs: Option<Vec<PathBuf>>,
    ) {
        if let Some(src) = source_dir {
            if let Ok(mut guard) = self.active_source_dir.lock() {
                if src.as_os_str().is_empty() {
                    *guard = None;
                } else {
                    *guard = Some((norm_dir_key(src), dir_identity_from_path(src).ok()));
                }
            }
        }
        if let Some(dests) = dest_dirs {
            if let Ok(mut guard) = self.active_dest_dirs.lock() {
                let mut next = HashMap::new();
                for p in dests {
                    if !p.as_os_str().is_empty() {
                        next.insert(norm_dir_key(&p), dir_identity_from_path(&p).ok());
                    }
                }
                *guard = next;
            }
        }
    }

    /// Update allowed workspace directories after settings save WITHOUT re-opening unchanged paths unless explicitly refreshed.
    pub fn sync_active_workspace_dirs(
        &self,
        source_dir: Option<&Path>,
        dest_dirs: Option<Vec<PathBuf>>,
        refresh_source: bool,
        refresh_dest_paths: &[PathBuf],
    ) {
        if let Some(src) = source_dir {
            if let Ok(mut guard) = self.active_source_dir.lock() {
                if src.as_os_str().is_empty() {
                    *guard = None;
                } else {
                    let key = norm_dir_key(src);
                    let needs_refresh = refresh_source
                        || !guard.as_ref().is_some_and(|(existing_k, existing_id)| {
                            existing_k == &key && existing_id.is_some()
                        });
                    if needs_refresh {
                        *guard = Some((key, dir_identity_from_path(src).ok()));
                    }
                }
            }
        }
        if let Some(dests) = dest_dirs {
            let refresh_keys: HashSet<String> =
                refresh_dest_paths.iter().map(|p| norm_dir_key(p)).collect();
            if let Ok(mut guard) = self.active_dest_dirs.lock() {
                let mut next = HashMap::new();
                for p in dests {
                    if p.as_os_str().is_empty() {
                        continue;
                    }
                    let key = norm_dir_key(&p);
                    if !refresh_keys.contains(&key) {
                        if let Some(Some(existing_id)) = guard.get(&key) {
                            next.insert(key, Some(existing_id.clone()));
                            continue;
                        }
                    }
                    next.insert(key, dir_identity_from_path(&p).ok());
                }
                *guard = next;
            }
        }
    }

    pub fn add_history_dir_identities(&self, ids: &[DirIdentity]) {
        if ids.is_empty() {
            return;
        }
        let unique: HashSet<&DirIdentity> = ids.iter().collect();
        if let Ok(mut refcounts) = self.history_dir_refcounts.lock() {
            for id in unique {
                *refcounts.entry(id.clone()).or_insert(0) += 1;
            }
        }
    }

    pub fn remove_history_dir_identities(&self, ids: &[DirIdentity]) {
        if ids.is_empty() {
            return;
        }
        let unique: HashSet<&DirIdentity> = ids.iter().collect();
        if let Ok(mut refcounts) = self.history_dir_refcounts.lock() {
            for id in unique {
                if let Some(cnt) = refcounts.get_mut(id) {
                    if *cnt <= 1 {
                        refcounts.remove(id);
                    } else {
                        *cnt -= 1;
                    }
                }
            }
        }
    }

    pub fn is_video_dir_identity_allowed(&self, dir_id: &DirIdentity) -> bool {
        if self
            .active_source_dir
            .lock()
            .ok()
            .is_some_and(|g| g.as_ref().and_then(|(_, id)| id.as_ref()) == Some(dir_id))
        {
            return true;
        }
        if self
            .active_dest_dirs
            .lock()
            .ok()
            .is_some_and(|g| g.values().any(|id| id.as_ref() == Some(dir_id)))
        {
            return true;
        }
        self.history_dir_refcounts
            .lock()
            .ok()
            .is_some_and(|g| g.get(dir_id).is_some_and(|c| *c > 0))
    }
}

fn resolve_target_selection(
    sorted: &[String],
    preserve_filename: Option<&str>,
) -> (usize, bool, Option<String>) {
    let Some(target) = preserve_filename.map(str::trim).filter(|s| !s.is_empty()) else {
        return (0, true, None);
    };

    if let Some((idx, matched)) = sorted
        .iter()
        .enumerate()
        .find(|(_, name)| name.eq_ignore_ascii_case(target))
    {
        return (idx, true, Some(matched.clone()));
    }

    let lower = target.to_ascii_lowercase();
    if lower.ends_with(".mov") || lower.ends_with(".aae") {
        if let Some(owner) = resolve_sidecar_owner(sorted, target) {
            if let Some((idx, matched)) = sorted
                .iter()
                .enumerate()
                .find(|(_, name)| name.eq_ignore_ascii_case(&owner))
            {
                return (idx, true, Some(matched.clone()));
            }
        }
    }

    (0, false, None)
}

fn read_settings_status(
    settings_path: &Path,
) -> (Option<AppSettings>, bool, String, Option<String>) {
    match load_settings_raw(settings_path) {
        SettingsLoadStatus::Loaded(cfg) => (Some(cfg), false, "loaded".to_string(), None),
        SettingsLoadStatus::Missing => (None, false, "missing".to_string(), None),
        SettingsLoadStatus::CorruptRecovered { backup_path } => (
            None,
            true,
            "corrupt_recovered".to_string(),
            Some(format!(
                "설정 파일이 손상되어 백업({}) 후 기본값으로 복구했습니다.",
                backup_path
            )),
        ),
        SettingsLoadStatus::CorruptBackupFailed { error } => (
            None,
            false,
            "corrupt_backup_failed".to_string(),
            Some(format!(
                "설정 파일이 손상되었으나 백업에 실패해 원본 보존을 위해 자동 저장을 보류합니다: {}",
                error
            )),
        ),
        SettingsLoadStatus::ReadError { error } => (
            None,
            false,
            "read_error".to_string(),
            Some(format!(
                "설정 파일을 읽을 수 없어 기존 설정 보호를 위해 자동 저장을 보류합니다: {}",
                error
            )),
        ),
    }
}

fn scan_sorted_photos_pinned(
    folder: &str,
    sort_option: &str,
    preserve_filename: Option<&str>,
    expected_dir_id: Option<&DirIdentity>,
    capture_dir_id: bool,
) -> Result<(Vec<String>, usize, bool, Option<String>, Option<DirIdentity>), String> {
    let dir = Path::new(folder);
    let (_pin_guard, effective_dir, captured_id) = if let Some(exp_id) = expected_dir_id {
        let (guard, pinned) = pin_verified_dir(dir, exp_id)?;
        (Some(guard), pinned, None)
    } else if capture_dir_id {
        let (guard, pinned, live_id) = open_pinned_dir_for_scan(dir)?;
        (Some(guard), pinned, Some(live_id))
    } else {
        if !dir.is_dir() {
            return Err(format!("폴더를 찾을 수 없습니다.\n{}", folder));
        }
        (None, dir.to_path_buf(), None)
    };

    let files = list_photo_files(&effective_dir)?;
    let sorted = sort_photo_files(&effective_dir, files, sort_option, get_taken_date_timestamp);
    let (idx, requested_found, resolved_filename) =
        resolve_target_selection(&sorted, preserve_filename);
    Ok((sorted, idx, requested_found, resolved_filename, captured_id))
}

#[tauri::command]
pub async fn init_app(state: State<'_, AppBackendState>) -> Result<InitAppPayload, String> {
    let startup = state
        .startup_source
        .lock()
        .map(|s| s.clone())
        .unwrap_or_default();

    let settings_path = get_settings_path();
    let (raw_cfg, settings_recovered, settings_status, settings_warning) =
        read_settings_status(&settings_path);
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

    let dest_dirs: Vec<PathBuf> = settings
        .destination_folders
        .values()
        .map(PathBuf::from)
        .collect();
    state.set_active_workspace_dirs(None, Some(dest_dirs));

    let source_clone = settings.source_folder.clone();
    let sort_clone = settings.selected_sort_option.clone();
    let had_initial_filename = initial_filename.is_some();
    let source_offline = !source_clone.is_empty() && !Path::new(&source_clone).is_dir();

    let (photos, initial_index, requested_found, resolved_filename, startup_scan_error) =
        if !source_clone.is_empty() && !source_offline {
            let scan_folder_arg = source_clone.clone();
            match tokio::task::spawn_blocking(move || {
                scan_sorted_photos_pinned(
                    &scan_folder_arg,
                    &sort_clone,
                    initial_filename.as_deref(),
                    None,
                    true,
                )
            })
            .await
            {
                Ok(Ok((p, idx, found, res, captured_id))) => {
                    state.set_active_source_dir_with_identity(
                        Path::new(&source_clone),
                        captured_id,
                    );
                    (p, idx, found, res, None)
                }
                Ok(Err(err)) => {
                    state.set_active_source_dir_with_identity(Path::new(&source_clone), None);
                    (Vec::new(), 0, !had_initial_filename, None, Some(err))
                }
                Err(err) => {
                    state.set_active_source_dir_with_identity(Path::new(&source_clone), None);
                    (
                        Vec::new(),
                        0,
                        !had_initial_filename,
                        None,
                        Some(format!("초기 폴더 스캔 작업 오류: {}", err)),
                    )
                }
            }
        } else {
            state.set_active_source_dir_with_identity(Path::new(&source_clone), None);
            (Vec::new(), 0, !had_initial_filename, None, None)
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
        settings_status,
        settings_warning,
        startup_scan_error,
        source_offline,
        photos,
        initial_index,
        requested_found,
        resolved_filename,
        dest_counts,
    })
}

#[tauri::command]
pub fn reload_settings() -> Result<ReloadSettingsPayload, String> {
    let settings_path = get_settings_path();
    let (raw_cfg, _, status, warning) = read_settings_status(&settings_path);
    Ok(ReloadSettingsPayload {
        status,
        settings: raw_cfg.map(sanitize_settings),
        warning,
    })
}

#[tauri::command]
pub async fn scan_folder(
    folder: String,
    sort_option: String,
    preserve_filename: Option<String>,
    activate: Option<bool>,
    require_pinned_source: Option<bool>,
    state: State<'_, AppBackendState>,
) -> Result<ScanFolderPayload, String> {
    let require_pinned = require_pinned_source.unwrap_or(false);
    let do_activate = activate.unwrap_or(false);
    let expected_src_id = if require_pinned {
        Some(state.pinned_source_dir_identity(Path::new(&folder))?)
    } else {
        None
    };

    let folder_scan = folder.clone();
    let (photos, initial_index, requested_found, resolved_filename, captured_id) =
        tokio::task::spawn_blocking(move || {
            scan_sorted_photos_pinned(
                &folder_scan,
                &sort_option,
                preserve_filename.as_deref(),
                expected_src_id.as_ref(),
                !require_pinned,
            )
        })
        .await
        .map_err(|e| format!("스캔 작업 오류: {}", e))??;

    state.photo_cache.invalidate_preloads();
    if do_activate && !require_pinned {
        state.set_active_source_dir_with_identity(Path::new(&folder), captured_id.clone());
    }
    let scan_dir_token = if !require_pinned {
        captured_id.map(|id| state.issue_scan_dir_token(Path::new(&folder), id))
    } else {
        None
    };

    Ok(ScanFolderPayload {
        photos,
        initial_index,
        requested_found,
        resolved_filename,
        scan_dir_token,
    })
}

#[tauri::command]
pub async fn get_photo_meta(
    path: String,
    state: State<'_, AppBackendState>,
) -> Result<PhotoMetaResponse, String> {
    let cache = Arc::clone(&state.photo_cache);
    let expected_parent_dir = state.expected_parent_dir_identity_for_path(Path::new(&path))?;
    let path_for_meta = path.clone();
    let result = tokio::task::spawn_blocking(move || {
        let p = Path::new(&path_for_meta);
        let (_parent_guard, effective_path) = match expected_parent_dir.as_ref() {
            Some(dir_id) => {
                let (guard, eff) = pin_verified_parent(p, dir_id)?;
                (Some(guard), eff)
            }
            None => (None, p.to_path_buf()),
        };
        let filename = effective_path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("");
        let effective_parent = effective_path.parent();
        if is_video_extension(filename) {
            let file_id = file_identity_from_path_no_follow(&effective_path)?;
            let sidecars = effective_parent
                .map(|parent| find_photo_sidecars(parent, filename))
                .transpose()?
                .unwrap_or_default();
            let badge_tags = format_photo_badge_tags(filename, &sidecars);
            return Ok::<_, String>((
                PhotoMetaResponse {
                    media_kind: "video".to_string(),
                    width: 0,
                    height: 0,
                    mime: video_mime_for_filename(filename).to_string(),
                    badge_tags,
                    sidecars,
                    preview_token: String::new(),
                },
                file_id,
                None,
            ));
        }

        let rendered = cache.get_or_load_with_effective_path(p, &effective_path)?;
        let sidecars = effective_parent
            .map(|parent| find_photo_sidecars(parent, filename))
            .transpose()?
            .unwrap_or_default();
        let badge_tags = format_photo_badge_tags(filename, &sidecars);
        let id = rendered.file_identity.clone();
        Ok((
            PhotoMetaResponse {
                media_kind: "image".to_string(),
                width: rendered.width,
                height: rendered.height,
                mime: rendered.mime.clone(),
                badge_tags,
                sidecars,
                preview_token: String::new(),
            },
            id,
            Some(rendered),
        ))
    })
    .await
    .map_err(|e| format!("사진 메타 읽기 오류: {}", e))??;

    let (mut meta, identity, rendered_opt) = result;
    meta.preview_token = state.issue_preview_token(Path::new(&path), identity, rendered_opt);
    Ok(meta)
}

#[tauri::command]
pub async fn get_photo_bytes(
    path: String,
    preview_token: Option<String>,
    state: State<'_, AppBackendState>,
) -> Result<Response, String> {
    let tok = preview_token
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| "미리보기 토큰이 없습니다.".to_string())?;
    let rendered = state.take_preview_bytes(tok, Path::new(&path))?;
    Ok(Response::new(rendered.bytes.clone()))
}

#[tauri::command]
pub fn preload_photos(paths: Vec<String>, state: State<'_, AppBackendState>) {
    let pinned_items: Vec<(String, Option<DirIdentity>)> = paths
        .into_iter()
        .filter_map(|p| {
            state
                .expected_parent_dir_identity_for_path(Path::new(&p))
                .ok()
                .map(|dir_id| (p, dir_id))
        })
        .collect();
    state.photo_cache.preload_paths_pinned(pinned_items);
}

#[tauri::command]
pub fn clear_photo_cache(state: State<'_, AppBackendState>) {
    state.photo_cache.clear();
    state.clear_preview_tokens();
}

#[tauri::command]
pub async fn move_photo(
    source_folder: String,
    dest_folder: String,
    filename: String,
    preview_token: Option<String>,
    state: State<'_, AppBackendState>,
) -> Result<MoveRecord, String> {
    let _guard = state.file_op_lock.lock().await;
    let src_dir = PathBuf::from(&source_folder);
    let dst_dir = PathBuf::from(&dest_folder);
    if is_same_path(&source_folder, &dest_folder) {
        return Err("원본 폴더와 분류 폴더가 같아 이동할 수 없습니다.".to_string());
    }
    if !src_dir.is_dir() {
        return Err(format!("원본 폴더를 찾을 수 없습니다.\n{}", source_folder));
    }
    if !dst_dir.is_dir() {
        return Err(format!("분류 폴더를 찾을 수 없습니다.\n{}", dest_folder));
    }

    let pinned_src_id = state.pinned_source_dir_identity(&src_dir)?;
    let pinned_dst_id = state.pinned_dest_dir_identity(&dst_dir)?;
    let (pinned_src_guard, pinned_src_dir) = pin_verified_dir(&src_dir, &pinned_src_id)?;
    let (pinned_dst_guard, _pinned_dst_dir) = pin_verified_dir(&dst_dir, &pinned_dst_id)?;

    let src_path = src_dir.join(&filename);
    let dst_path = dst_dir.join(&filename);

    let tok = preview_token
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| {
            "미리보기 상태가 준비되지 않았습니다. 사진을 다시 불러온 뒤 분류하세요.".to_string()
        })?;
    let token_entry = state.get_preview_token(tok).ok_or_else(|| {
        "미리보기 상태가 변경되었거나 만료되었습니다. 현재 사진을 다시 확인한 뒤 분류하세요.".to_string()
    })?;
    if token_entry.path_norm != norm_path_key(&src_path) {
        return Err(
            "표시 중인 사진과 이동 대상이 일치하지 않습니다. 현재 사진을 다시 확인한 뒤 분류하세요."
                .to_string(),
        );
    }
    let expected_identity = Some(token_entry.identity);

    let mut dir_identities = vec![pinned_src_id.clone()];
    if !dir_identities.contains(&pinned_dst_id) {
        dir_identities.push(pinned_dst_id.clone());
    }

    let sidecar_names = find_photo_sidecars(&pinned_src_dir, &filename)?;
    let mut entries = vec![BundleMoveEntry {
        source_path: src_path.clone(),
        dest_path: dst_path.clone(),
        expected_identity,
        is_primary: true,
        expected_source_dir_identity: Some(pinned_src_id.clone()),
        expected_dest_dir_identity: Some(pinned_dst_id.clone()),
        match_object_id_only: false,
    }];
    let mut sidecar_pairs = Vec::with_capacity(sidecar_names.len());
    for sc in &sidecar_names {
        let sc_src = src_dir.join(sc);
        let sc_dst = dst_dir.join(sc);
        entries.push(BundleMoveEntry {
            source_path: sc_src.clone(),
            dest_path: sc_dst.clone(),
            expected_identity: None,
            is_primary: false,
            expected_source_dir_identity: Some(pinned_src_id.clone()),
            expected_dest_dir_identity: Some(pinned_dst_id.clone()),
            match_object_id_only: false,
        });
        sidecar_pairs.push((clean_path_string(&sc_src), clean_path_string(&sc_dst)));
    }

    let mut invalid_paths: Vec<PathBuf> = vec![src_path.clone(), dst_path.clone()];
    for (s, d) in &sidecar_pairs {
        invalid_paths.push(PathBuf::from(s));
        invalid_paths.push(PathBuf::from(d));
    }

    let entries_move = entries;
    let move_res = tokio::task::spawn_blocking(move || {
        let _src_guard = pinned_src_guard;
        let _dst_guard = pinned_dst_guard;
        move_bundle_entries_without_overwrite(&entries_move)
    })
    .await
    .map_err(|e| format!("이동 작업 오류: {}", e))?;

    let invalid_refs: Vec<&Path> = invalid_paths.iter().map(PathBuf::as_path).collect();
    state.photo_cache.invalidate_paths(&invalid_refs);
    state.invalidate_preview_tokens_for_paths(&invalid_refs);

    match move_res {
        Ok(mut moved_items) => {
            state.remove_preview_token(tok);
            for it in &mut moved_items {
                if it.source_dir_identity.is_none() {
                    it.source_dir_identity = Some(pinned_src_id.clone());
                }
                if it.dest_dir_identity.is_none() {
                    it.dest_dir_identity = Some(pinned_dst_id.clone());
                }
            }
            let record = MoveRecord {
                source_path: clean_path_string(&src_path),
                dest_path: clean_path_string(&dst_path),
                filename,
                dest_folder,
                sidecars: sidecar_pairs,
                sidecar_names,
                items: moved_items,
                dir_identities: dir_identities.clone(),
                is_partial_recovery: false,
                restored_primary: false,
                has_manual_recovery: false,
            };
            if let Ok(mut hist) = state.move_history.lock() {
                hist.push(record.clone());
            }
            state.add_history_dir_identities(&dir_identities);
            Ok(record)
        }
        Err(mut bundle_err) => {
            if !bundle_err.unrecovered_items.is_empty() {
                for it in &mut bundle_err.unrecovered_items {
                    if it.source_dir_identity.is_none() {
                        it.source_dir_identity = Some(pinned_src_id.clone());
                    }
                    if it.dest_dir_identity.is_none() {
                        it.dest_dir_identity = Some(pinned_dst_id.clone());
                    }
                }
                let has_manual = bundle_err
                    .unrecovered_items
                    .iter()
                    .any(|it| it.manual_recovery_only);
                let rem_sidecar_pairs: Vec<(String, String)> = bundle_err
                    .unrecovered_items
                    .iter()
                    .filter(|it| !it.is_primary)
                    .map(|it| (it.source_path.clone(), it.dest_path.clone()))
                    .collect();
                let rem_sidecar_names: Vec<String> = bundle_err
                    .unrecovered_items
                    .iter()
                    .filter(|it| !it.is_primary)
                    .filter_map(|it| {
                        Path::new(&it.source_path)
                            .file_name()
                            .and_then(|n| n.to_str())
                            .map(|s| s.to_string())
                    })
                    .collect();
                let recovery_record = MoveRecord {
                    source_path: clean_path_string(&src_path),
                    dest_path: clean_path_string(&dst_path),
                    filename,
                    dest_folder,
                    sidecars: rem_sidecar_pairs,
                    sidecar_names: rem_sidecar_names,
                    items: bundle_err.unrecovered_items,
                    dir_identities: dir_identities.clone(),
                    is_partial_recovery: true,
                    restored_primary: false,
                    has_manual_recovery: has_manual,
                };
                if let Ok(mut hist) = state.move_history.lock() {
                    hist.push(recovery_record);
                }
                state.add_history_dir_identities(&dir_identities);
                if has_manual {
                    return Err(format!(
                        "{}\n\n(수동 확인이 필요한 항목이 기록되었습니다. 탐색기에서 확인·정리한 뒤 Ctrl+Z로 수동 복구 기록을 해제하세요.)",
                        bundle_err.message
                    ));
                }
                return Err(format!(
                    "{}\n\n(복구되지 않은 항목이 실행 취소 기록에 보존되었습니다. Ctrl+Z로 복원을 재시도할 수 있습니다.)",
                    bundle_err.message
                ));
            }
            Err(bundle_err.message)
        }
    }
}

fn entry_to_moved_item(entry: &BundleMoveEntry) -> MovedFileItem {
    MovedFileItem {
        source_path: clean_path_string(&entry.dest_path),
        dest_path: clean_path_string(&entry.source_path),
        identity: entry.expected_identity.clone().unwrap_or_default(),
        is_primary: entry.is_primary,
        orphaned_copy: false,
        preserved_source_identity: None,
        source_dir_identity: entry.expected_dest_dir_identity.clone(),
        dest_dir_identity: entry.expected_source_dir_identity.clone(),
        manual_recovery_only: false,
    }
}

fn execute_undo_items_blocking(
    items_to_restore: &[MovedFileItem],
) -> Result<(), (String, Vec<MovedFileItem>)> {
    execute_undo_items_blocking_with_mover(items_to_restore, move_without_overwrite_for_undo)
}

fn execute_undo_items_blocking_with_mover<F>(
    items_to_restore: &[MovedFileItem],
    mover: F,
) -> Result<(), (String, Vec<MovedFileItem>)>
where
    F: FnMut(
        &Path,
        &Path,
        Option<&FileIdentity>,
        bool,
        Option<&DirIdentity>,
        Option<&DirIdentity>,
    ) -> Result<FileIdentity, SingleMoveError>,
{
    let manual_paths: Vec<String> = items_to_restore
        .iter()
        .filter(|it| it.manual_recovery_only)
        .map(|it| {
            if it.orphaned_copy {
                format!("{} (원본: {})", it.dest_path, it.source_path)
            } else {
                it.dest_path.clone()
            }
        })
        .collect();
    if !manual_paths.is_empty() {
        return Err((
            format!(
                "자동 실행 취소 시 데이터 유실 위험이 있어 수동 확인이 필요한 항목이 남아 있습니다:\n{}",
                manual_paths.join("\n")
            ),
            items_to_restore.to_vec(),
        ));
    }

    let mut orphan_items: Vec<MovedFileItem> = Vec::new();
    let mut normal_entries: Vec<BundleMoveEntry> = Vec::new();
    let mut restored_dir_ids: HashMap<String, (Option<DirIdentity>, Option<DirIdentity>)> =
        HashMap::new();

    for item in items_to_restore {
        if item.orphaned_copy {
            orphan_items.push(item.clone());
        } else {
            let src_p = PathBuf::from(&item.source_path);
            let Some(parent_dir) = src_p.parent() else {
                return Err(("복원할 원본 폴더가 없습니다.".to_string(), items_to_restore.to_vec()));
            };
            if !parent_dir.is_dir() {
                return Err((
                    format!("원본 폴더를 찾을 수 없습니다.\n{}", parent_dir.display()),
                    items_to_restore.to_vec(),
                ));
            }
            let entry = BundleMoveEntry {
                source_path: PathBuf::from(&item.dest_path),
                dest_path: src_p,
                expected_identity: Some(item.identity.clone()),
                is_primary: item.is_primary,
                expected_source_dir_identity: item.dest_dir_identity.clone(),
                expected_dest_dir_identity: item.source_dir_identity.clone(),
                match_object_id_only: true,
            };
            restored_dir_ids.insert(
                clean_path_string(&entry.source_path),
                (
                    item.source_dir_identity.clone(),
                    item.dest_dir_identity.clone(),
                ),
            );
            normal_entries.push(entry);
        }
    }

    let mut remaining_orphans: Vec<MovedFileItem> = Vec::new();
    let mut orphan_errors: Vec<String> = Vec::new();
    for orphan in orphan_items {
        let Some(ref expected_src_id) = orphan.preserved_source_identity else {
            orphan_errors.push(format!(
                "{}: 보존 원본의 식별 정보가 없어 잔여 복사본 삭제를 중단했습니다.",
                orphan.dest_path
            ));
            remaining_orphans.push(orphan);
            continue;
        };
        if let Err(err) = delete_orphaned_copy_with_verified_source(
            Path::new(&orphan.source_path),
            expected_src_id,
            Path::new(&orphan.dest_path),
            &orphan.identity,
            orphan.source_dir_identity.as_ref(),
            orphan.dest_dir_identity.as_ref(),
        ) {
            orphan_errors.push(format!("{}: {}", orphan.dest_path, err));
            remaining_orphans.push(orphan);
        }
    }
    if !orphan_errors.is_empty() {
        let mut remaining = remaining_orphans;
        for entry in &normal_entries {
            remaining.push(entry_to_moved_item(entry));
        }
        return Err((
            format!(
                "잔여 복사본을 정리하지 못했습니다:\n{}",
                orphan_errors.join("\n")
            ),
            remaining,
        ));
    }

    if normal_entries.is_empty() {
        return Ok(());
    }

    match move_bundle_entries_with_mover(&normal_entries, mover) {
        Ok(_) => Ok(()),
        Err(bundle_err) => {
            let mut remaining: Vec<MovedFileItem> = Vec::new();
            for mut rb in bundle_err.rolled_back_items {
                if let Some((src_dir_id, dst_dir_id)) = restored_dir_ids.get(&rb.dest_path) {
                    if rb.source_dir_identity.is_none() {
                        rb.source_dir_identity = src_dir_id.clone();
                    }
                    if rb.dest_dir_identity.is_none() {
                        rb.dest_dir_identity = dst_dir_id.clone();
                    }
                }
                remaining.push(rb);
            }
            for item in bundle_err.unrecovered_items {
                if item.orphaned_copy || item.manual_recovery_only {
                    remaining.push(item);
                }
            }
            for entry in bundle_err
                .failed_entry
                .iter()
                .chain(bundle_err.unattempted_entries.iter())
            {
                remaining.push(entry_to_moved_item(entry));
            }
            Err((bundle_err.message, remaining))
        }
    }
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

    let items_to_restore: Vec<MovedFileItem> = if !last.items.is_empty() {
        last.items.clone()
    } else {
        let mut fallback = Vec::new();
        let primary_id = file_identity_from_path_no_follow(Path::new(&last.dest_path)).map_err(|e| {
            format!(
                "실행 취소를 중단했습니다: 대상 파일 상태를 확인할 수 없습니다.\n{}",
                e
            )
        })?;
        fallback.push(MovedFileItem {
            source_path: last.source_path.clone(),
            dest_path: last.dest_path.clone(),
            identity: primary_id,
            is_primary: true,
            orphaned_copy: false,
            preserved_source_identity: None,
            source_dir_identity: None,
            dest_dir_identity: None,
            manual_recovery_only: false,
        });
        for (sc_src, sc_dst) in &last.sidecars {
            let sc_id = file_identity_from_path_no_follow(Path::new(sc_dst)).map_err(|e| {
                format!(
                    "실행 취소를 중단했습니다: 대상 파일 상태를 확인할 수 없습니다.\n{}",
                    e
                )
            })?;
            fallback.push(MovedFileItem {
                source_path: sc_src.clone(),
                dest_path: sc_dst.clone(),
                identity: sc_id,
                is_primary: false,
                orphaned_copy: false,
                preserved_source_identity: None,
                source_dir_identity: None,
                dest_dir_identity: None,
                manual_recovery_only: false,
            });
        }
        fallback
    };

    let mut invalid_paths: Vec<PathBuf> = Vec::with_capacity(items_to_restore.len() * 2);
    for it in &items_to_restore {
        invalid_paths.push(PathBuf::from(&it.source_path));
        invalid_paths.push(PathBuf::from(&it.dest_path));
    }

    let restore_clone = items_to_restore.clone();
    let undo_res = tokio::task::spawn_blocking(move || execute_undo_items_blocking(&restore_clone))
        .await
        .map_err(|e| format!("실행 취소 작업 오류: {}", e))?;

    let invalid_refs: Vec<&Path> = invalid_paths.iter().map(PathBuf::as_path).collect();
    state.photo_cache.invalidate_paths(&invalid_refs);
    state.invalidate_preview_tokens_for_paths(&invalid_refs);

    match undo_res {
        Ok(()) => {
            if let Ok(mut hist) = state.move_history.lock() {
                hist.pop();
            }
            state.remove_history_dir_identities(&last.dir_identities);
            let mut returned = last;
            returned.has_manual_recovery = false;
            returned.restored_primary = items_to_restore
                .iter()
                .any(|it| it.is_primary && !it.orphaned_copy);
            returned.sidecar_names = items_to_restore
                .iter()
                .filter(|it| !it.is_primary && !it.orphaned_copy)
                .filter_map(|it| {
                    Path::new(&it.source_path)
                        .file_name()
                        .and_then(|n| n.to_str())
                        .map(|s| s.to_string())
                })
                .collect();
            Ok(returned)
        }
        Err((mut err_msg, remaining_items)) => {
            let has_manual = remaining_items.iter().any(|it| it.manual_recovery_only);
            let mut removed_dir_ids = Vec::new();
            if let Ok(mut hist) = state.move_history.lock() {
                if let Some(top) = hist.last_mut() {
                    if remaining_items.is_empty() {
                        removed_dir_ids = top.dir_identities.clone();
                        hist.pop();
                    } else {
                        top.has_manual_recovery = has_manual;
                        top.items = remaining_items;
                        top.is_partial_recovery = true;
                    }
                }
            }
            if !removed_dir_ids.is_empty() {
                state.remove_history_dir_identities(&removed_dir_ids);
            }
            if has_manual && !err_msg.contains("수동 확인이 필요한 항목") {
                err_msg.push_str("\n\n(수동 확인이 필요한 항목이 기록되었습니다. 탐색기에서 확인·정리한 뒤 Ctrl+Z로 수동 복구 기록을 해제하세요.)");
            }
            Err(err_msg)
        }
    }
}

pub fn acknowledge_manual_recovery_inner(state: &AppBackendState) -> Result<usize, String> {
    let mut removed_dir_ids: Vec<DirIdentity> = Vec::new();
    let remaining_len = {
        let mut hist = state
            .move_history
            .lock()
            .map_err(|_| "기록 잠금 오류".to_string())?;
        if let Some(top) = hist.last_mut() {
            if top.items.iter().any(|it| it.manual_recovery_only) {
                top.items.retain(|it| !it.manual_recovery_only);
                top.has_manual_recovery = false;
                if top.items.is_empty() {
                    removed_dir_ids = top.dir_identities.clone();
                    hist.pop();
                }
            }
        }
        hist.len()
    };
    if !removed_dir_ids.is_empty() {
        state.remove_history_dir_identities(&removed_dir_ids);
    }
    Ok(remaining_len)
}

#[tauri::command]
pub fn acknowledge_manual_recovery(state: State<'_, AppBackendState>) -> Result<usize, String> {
    acknowledge_manual_recovery_inner(&state)
}

#[tauri::command]
pub fn get_last_moved(state: State<'_, AppBackendState>) -> Option<MoveRecord> {
    state.move_history.lock().ok().and_then(|h| h.last().cloned())
}

#[tauri::command]
pub fn get_move_history_count(state: State<'_, AppBackendState>) -> usize {
    state.move_history.lock().map(|h| h.len()).unwrap_or(0)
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
    let pinned_src_id = state.pinned_source_dir_identity(Path::new(&source_folder))?;
    let (slots, created_count, reused_count) = apply_preset_subfolders_checked(
        Path::new(&source_folder),
        &folder_names,
        Some(&pinned_src_id),
    )?;
    Ok(PresetApplyResult {
        slots,
        created_count,
        reused_count,
    })
}

#[tauri::command]
pub fn save_settings(
    payload: AppSettings,
    refresh_source: Option<bool>,
    refresh_dest_paths: Option<Vec<String>>,
    source_scan_token: Option<String>,
    state: State<'_, AppBackendState>,
) -> Result<(), String> {
    let do_refresh_source = refresh_source.unwrap_or(false);
    let dest_dirs: Vec<PathBuf> = payload
        .destination_folders
        .values()
        .map(PathBuf::from)
        .collect();
    let refresh_dest_bufs: Vec<PathBuf> = refresh_dest_paths
        .unwrap_or_default()
        .into_iter()
        .map(PathBuf::from)
        .collect();

    let scanned_source_binding = if do_refresh_source {
        if let Some(tok) = source_scan_token
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            let id = state
                .get_scan_dir_identity(tok, Path::new(&payload.source_folder))
                .ok_or_else(|| {
                    "선택한 폴더의 스캔 식별 정보가 만료되었거나 일치하지 않습니다. 폴더를 다시 선택하세요."
                        .to_string()
                })?;
            Some((tok.to_string(), id))
        } else {
            None
        }
    } else {
        None
    };

    let settings_path = get_settings_path();
    save_settings_atomic(&settings_path, &payload)?;

    if let Some((tok, scanned_id)) = scanned_source_binding {
        state.remove_scan_dir_token(&tok);
        state.set_active_source_dir_with_identity(
            Path::new(&payload.source_folder),
            Some(scanned_id),
        );
        state.sync_active_workspace_dirs(None, Some(dest_dirs), false, &refresh_dest_bufs);
    } else {
        state.sync_active_workspace_dirs(
            Some(Path::new(&payload.source_folder)),
            Some(dest_dirs),
            do_refresh_source,
            &refresh_dest_bufs,
        );
    }
    Ok(())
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

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fs_ops::move_without_overwrite_checked;
    use std::fs;
    use tempfile::tempdir;

    #[test]
    fn resolve_target_selection_matches_sidecar_owner_and_undo_recovers_partial_state() {
        let rev = vec!["X.JPG".to_string(), "X.HEIC".to_string(), "Y.mp4".to_string()];
        let (_idx, found, owner) = resolve_target_selection(&rev, Some("X.AAE"));
        assert!(found);
        assert_eq!(owner.as_deref(), Some("X.HEIC"));

        let (_idx2, found2, owner2) = resolve_target_selection(&rev, Some("Y.AAE"));
        assert!(found2);
        assert_eq!(owner2.as_deref(), Some("Y.mp4"));

        let tmp = tempdir().unwrap();
        let src = tmp.path().join("src");
        let dst = tmp.path().join("dst");
        fs::create_dir_all(&src).unwrap();
        fs::create_dir_all(&dst).unwrap();

        let p_src = src.join("IMG_1.HEIC");
        let p_dst = dst.join("IMG_1.HEIC");
        let s_src = src.join("IMG_1.AAE");
        let s_dst = dst.join("IMG_1.AAE");
        fs::write(&p_dst, b"primary").unwrap();
        fs::write(&s_dst, b"aae").unwrap();
        // Pre-flight collision rejects BEFORE moving anything, keeping all items in remaining
        fs::write(&s_src, b"blocking-aae").unwrap();

        let p_id = file_identity_from_path_no_follow(&p_dst).unwrap();
        let s_id = file_identity_from_path_no_follow(&s_dst).unwrap();
        let src_dir_id = dir_identity_from_path(&src).unwrap();
        let items = vec![
            MovedFileItem {
                source_path: clean_path_string(&p_src),
                dest_path: clean_path_string(&p_dst),
                identity: p_id,
                is_primary: true,
                orphaned_copy: false,
                preserved_source_identity: None,
                source_dir_identity: Some(src_dir_id.clone()),
                dest_dir_identity: None,
                manual_recovery_only: false,
            },
            MovedFileItem {
                source_path: clean_path_string(&s_src),
                dest_path: clean_path_string(&s_dst),
                identity: s_id,
                is_primary: false,
                orphaned_copy: false,
                preserved_source_identity: None,
                source_dir_identity: Some(src_dir_id.clone()),
                dest_dir_identity: None,
                manual_recovery_only: false,
            },
        ];

        let (_msg, remaining) = execute_undo_items_blocking(&items).unwrap_err();
        assert_eq!(remaining.len(), 2);
        assert!(p_dst.exists());
        assert!(s_dst.exists());

        // Remove blocker and verify remaining succeeds cleanly!
        fs::remove_file(&s_src).unwrap();
        execute_undo_items_blocking(&remaining).unwrap();
        assert!(p_src.exists());
        assert!(s_src.exists());
        assert!(!p_dst.exists());
        assert!(!s_dst.exists());

        // manual_recovery_only items MUST NOT be deleted or touched by Undo!
        let manual_file = dst.join("MANUAL_KEEP.jpg");
        let manual_src = src.join("MANUAL_KEEP.jpg");
        fs::write(&manual_file, b"precious-manual").unwrap();
        let manual_id = file_identity_from_path_no_follow(&manual_file).unwrap();
        let manual_item = MovedFileItem {
            source_path: clean_path_string(&manual_src),
            dest_path: clean_path_string(&manual_file),
            identity: manual_id,
            is_primary: true,
            orphaned_copy: true,
            preserved_source_identity: Some(FileIdentity::default()),
            source_dir_identity: Some(src_dir_id.clone()),
            dest_dir_identity: None,
            manual_recovery_only: true,
        };
        let (manual_msg, manual_rem) =
            execute_undo_items_blocking(std::slice::from_ref(&manual_item)).unwrap_err();
        assert!(manual_msg.contains("수동 확인"));
        assert_eq!(manual_rem, vec![manual_item]);
        assert!(manual_file.exists());
        assert_eq!(fs::read(&manual_file).unwrap(), b"precious-manual");

        // Recreated parent folder at same path MUST fail Undo (P1-6 dir identity verification)
        let recreated_check_dst = dst.join("CHECK_PARENT.jpg");
        let recreated_check_src = src.join("CHECK_PARENT.jpg");
        fs::write(&recreated_check_dst, b"check").unwrap();
        let cid = file_identity_from_path_no_follow(&recreated_check_dst).unwrap();
        let renamed_src = tmp.path().join("src_renamed");
        fs::rename(&src, &renamed_src).unwrap();
        fs::create_dir_all(&src).unwrap();
        let parent_mismatch_err = execute_undo_items_blocking(&[MovedFileItem {
            source_path: clean_path_string(&recreated_check_src),
            dest_path: clean_path_string(&recreated_check_dst),
            identity: cid,
            is_primary: true,
            orphaned_copy: false,
            preserved_source_identity: None,
            source_dir_identity: Some(src_dir_id),
            dest_dir_identity: None,
            manual_recovery_only: false,
        }])
        .unwrap_err()
        .0;
        assert!(parent_mismatch_err.contains("원래 폴더가 삭제되었거나"));
        assert!(recreated_check_dst.exists());
        assert!(!recreated_check_src.exists());

        // Verify orphaned_copy refuses when source missing or swapped, and deletes ONLY when source verified intact
        let orphan_copy = dst.join("ORPHAN.jpg");
        let orig_file = src.join("ORPHAN.jpg");
        fs::write(&orig_file, b"orig").unwrap();
        fs::write(&orphan_copy, b"dup").unwrap();
        let orig_id = file_identity_from_path_no_follow(&orig_file).unwrap();
        let orphan_id = file_identity_from_path_no_follow(&orphan_copy).unwrap();

        // Missing original refuses!
        fs::remove_file(&orig_file).unwrap();
        let err_missing_src = execute_undo_items_blocking(&[MovedFileItem {
            source_path: clean_path_string(&orig_file),
            dest_path: clean_path_string(&orphan_copy),
            identity: orphan_id.clone(),
            is_primary: false,
            orphaned_copy: true,
            preserved_source_identity: Some(orig_id.clone()),
            source_dir_identity: None,
            dest_dir_identity: None,
            manual_recovery_only: false,
        }])
        .unwrap_err()
        .0;
        assert!(err_missing_src.contains("보존 원본"));
        assert!(orphan_copy.exists());

        // Verified original intact -> orphan copy deleted cleanly!
        fs::write(&orig_file, b"orig").unwrap();
        let verified_orig_id = file_identity_from_path_no_follow(&orig_file).unwrap();
        execute_undo_items_blocking(&[MovedFileItem {
            source_path: clean_path_string(&orig_file),
            dest_path: clean_path_string(&orphan_copy),
            identity: orphan_id,
            is_primary: false,
            orphaned_copy: true,
            preserved_source_identity: Some(verified_orig_id),
            source_dir_identity: None,
            dest_dir_identity: None,
            manual_recovery_only: false,
        }])
        .unwrap();
        assert!(orig_file.exists());
        assert!(!orphan_copy.exists());

        // sync_active_workspace_dirs preserves captured DirIdentity for unchanged path unless refresh requested,
        // and rejects swapped folder cleanly.
        let state = AppBackendState::new(StartupSource::default());
        state.set_active_workspace_dirs(Some(&src), Some(vec![dst.clone()]));
        let src_old_id = dir_identity_from_path(&src).unwrap();
        let dst_old_id = dir_identity_from_path(&dst).unwrap();
        let src_swapped = tmp.path().join("src_swapped_away");
        fs::rename(&src, &src_swapped).unwrap();
        fs::create_dir_all(&src).unwrap();
        let src_new_id = dir_identity_from_path(&src).unwrap();
        state.sync_active_workspace_dirs(Some(&src), Some(vec![dst.clone()]), false, &[]);
        assert!(state.is_video_dir_identity_allowed(&src_old_id));
        assert!(!state.is_video_dir_identity_allowed(&src_new_id));
        // Pin check detects swapped source/dest folders without re-approving them:
        assert_eq!(state.pinned_source_dir_identity(&src).unwrap(), src_old_id);
        let dst_swapped = tmp.path().join("dst_swapped_away");
        fs::rename(&dst, &dst_swapped).unwrap();
        fs::create_dir_all(&dst).unwrap();
        let dst_new_id = dir_identity_from_path(&dst).unwrap();
        assert_eq!(state.pinned_dest_dir_identity(&dst).unwrap(), dst_old_id);
        assert_ne!(dst_new_id, dst_old_id);
        assert!(!state.is_video_dir_identity_allowed(&dst_new_id));

        // Opaque preview token preserves exact odd 64-bit FILETIME > MAX_SAFE_INTEGER and binds RenderedPhoto bytes!
        let odd_mtime: u64 = 134_411_059_654_402_161;
        let odd_id = FileIdentity {
            volume_serial: 7,
            file_index_high: 1,
            file_index_low: 2,
            file_size: 42,
            mtime_ticks: odd_mtime,
            volume_serial_64: Some(u64::MAX - 3),
            file_id_128: Some([5u8; 16]),
        };
        let bound_path = tmp.path().join("bound.png");
        let rendered = Arc::new(RenderedPhoto {
            bytes: vec![1, 2, 3, 4],
            mime: "image/png".to_string(),
            width: 10,
            height: 10,
            file_identity: odd_id.clone(),
        });
        let tok = state.issue_preview_token(&bound_path, odd_id.clone(), Some(Arc::clone(&rendered)));
        let token_entry = state.get_preview_token(&tok).unwrap();
        assert_eq!(token_entry.identity.mtime_ticks, odd_mtime);
        assert_eq!(token_entry.identity.volume_serial_64, Some(u64::MAX - 3));
        let taken = state.take_preview_bytes(&tok, &bound_path).unwrap();
        assert_eq!(taken.bytes, vec![1, 2, 3, 4]);
        assert!(state.take_preview_bytes(&tok, &bound_path).is_err());

        // Pass 5 P1 regression: stale PhotoCacheState hit after cross-volume Undo / same mtime+size replacement!
        let png_src_dir = tmp.path().join("png_src");
        let png_dst_dir = tmp.path().join("png_dst");
        fs::create_dir_all(&png_src_dir).unwrap();
        fs::create_dir_all(&png_dst_dir).unwrap();
        let photo_p = png_src_dir.join("sample.png");
        let dst_p = png_dst_dir.join("sample.png");
        {
            let img = image::DynamicImage::new_rgba8(2, 2);
            img.save(&photo_p).unwrap();
        }
        let r_before = state.photo_cache.get_or_load(&photo_p).unwrap();
        let orig_bytes = fs::read(&photo_p).unwrap();
        let orig_meta = fs::metadata(&photo_p).unwrap();
        let orig_mtime = orig_meta.modified().unwrap();
        // Replace file at same path preserving size + mtime (simulates cross-volume Undo new inode with identical mtime).
        // Create replacement BEFORE deleting old file so NTFS assigns a strictly distinct file identity.
        let photo_p_new = png_src_dir.join("sample_new.png");
        fs::write(&photo_p_new, &orig_bytes).unwrap();
        let _ = fs::remove_file(&photo_p);
        fs::rename(&photo_p_new, &photo_p).unwrap();
        {
            let f_time = fs::File::options().write(true).open(&photo_p).unwrap();
            f_time.set_modified(orig_mtime).unwrap();
        }
        let live_id = file_identity_from_path_no_follow(&photo_p).unwrap();
        assert_ne!(
            r_before.file_identity, live_id,
            "simulated cross-volume Undo must produce a distinct FileIdentity"
        );
        // Without clear(), CacheKey { path_norm, identity } + invalidate_paths guarantees fresh FileIdentity!
        let r_after = state.photo_cache.get_or_load(&photo_p).unwrap();
        assert_eq!(r_after.file_identity, live_id);
        let tok2 = state.issue_preview_token(&photo_p, r_after.file_identity.clone(), Some(r_after));
        let tok2_entry = state.get_preview_token(&tok2).unwrap();
        crate::fs_ops::move_without_overwrite_checked(
            &photo_p,
            &dst_p,
            Some(&tok2_entry.identity),
            true,
            None,
            None,
        )
        .unwrap();
        assert!(!photo_p.exists());
        assert!(dst_p.exists());
        let _ = r_before;

        // P2 #1: acknowledging top manual_recovery_only unblocks earlier normal MoveRecord!
        let normal_a = MoveRecord {
            source_path: clean_path_string(&png_src_dir.join("A.jpg")),
            dest_path: clean_path_string(&png_dst_dir.join("A.jpg")),
            filename: "A.jpg".to_string(),
            dest_folder: clean_path_string(&png_dst_dir),
            sidecars: vec![],
            sidecar_names: vec![],
            items: vec![],
            dir_identities: vec![],
            is_partial_recovery: false,
            restored_primary: false,
            has_manual_recovery: false,
        };
        let manual_b = MoveRecord {
            source_path: clean_path_string(&png_src_dir.join("B.jpg")),
            dest_path: clean_path_string(&png_dst_dir.join("B.jpg")),
            filename: "B.jpg".to_string(),
            dest_folder: clean_path_string(&png_dst_dir),
            sidecars: vec![],
            sidecar_names: vec![],
            items: vec![MovedFileItem {
                source_path: clean_path_string(&png_src_dir.join("B.jpg")),
                dest_path: clean_path_string(&png_dst_dir.join("B.jpg")),
                identity: FileIdentity::default(),
                is_primary: true,
                orphaned_copy: false,
                preserved_source_identity: None,
                source_dir_identity: None,
                dest_dir_identity: None,
                manual_recovery_only: true,
            }],
            dir_identities: vec![],
            is_partial_recovery: true,
            restored_primary: false,
            has_manual_recovery: true,
        };
        {
            let mut hist = state.move_history.lock().unwrap();
            hist.push(normal_a);
            hist.push(manual_b);
        }
        assert!(execute_undo_items_blocking(&state.move_history.lock().unwrap().last().unwrap().items).is_err());
        let after_ack = acknowledge_manual_recovery_inner(&state).unwrap();
        assert_eq!(after_ack, 1);
        assert_eq!(state.move_history.lock().unwrap().last().unwrap().filename, "A.jpg");

        // P2 #3: orphan copy deletion refuses if orphan parent folder was swapped!
        let orp_src_dir = tmp.path().join("orp_src");
        let orp_dst_dir = tmp.path().join("orp_dst");
        fs::create_dir_all(&orp_src_dir).unwrap();
        fs::create_dir_all(&orp_dst_dir).unwrap();
        let orp_src = orp_src_dir.join("O.jpg");
        let orp_dst = orp_dst_dir.join("O.jpg");
        fs::write(&orp_src, b"orig").unwrap();
        fs::write(&orp_dst, b"dup").unwrap();
        let orp_src_dir_id = dir_identity_from_path(&orp_src_dir).unwrap();
        let orp_dst_dir_id = dir_identity_from_path(&orp_dst_dir).unwrap();
        let orp_src_id = file_identity_from_path_no_follow(&orp_src).unwrap();
        let orp_dst_id = file_identity_from_path_no_follow(&orp_dst).unwrap();
        // Swap orphan dest parent away and recreate empty folder with another dup inside
        let orp_dst_swapped = tmp.path().join("orp_dst_swapped");
        fs::rename(&orp_dst_dir, &orp_dst_swapped).unwrap();
        fs::create_dir_all(&orp_dst_dir).unwrap();
        let orp_err = execute_undo_items_blocking(&[MovedFileItem {
            source_path: clean_path_string(&orp_src),
            dest_path: clean_path_string(&orp_dst),
            identity: orp_dst_id,
            is_primary: true,
            orphaned_copy: true,
            preserved_source_identity: Some(orp_src_id),
            source_dir_identity: Some(orp_src_dir_id),
            dest_dir_identity: Some(orp_dst_dir_id),
            manual_recovery_only: false,
        }])
        .unwrap_err()
        .0;
        assert!(orp_err.contains("다른 폴더로 교체"));

        // P2 #1 real-Undo regression: B fails post-rename during Undo -> single manual_recovery_only item (no stale normal duplicate) -> acknowledge -> real Undo of A succeeds!
        let p2_1_src = tmp.path().join("p2_1_src");
        let p2_1_dst = tmp.path().join("p2_1_dst");
        fs::create_dir_all(&p2_1_src).unwrap();
        fs::create_dir_all(&p2_1_dst).unwrap();
        let a_src = p2_1_src.join("A.jpg");
        let a_dst = p2_1_dst.join("A.jpg");
        let b_src = p2_1_src.join("B.jpg");
        let b_dst = p2_1_dst.join("B.jpg");
        fs::write(&a_src, b"photo-A").unwrap();
        fs::write(&b_src, b"photo-B").unwrap();
        let p2_1_src_id = dir_identity_from_path(&p2_1_src).unwrap();
        let p2_1_dst_id = dir_identity_from_path(&p2_1_dst).unwrap();
        let a_moved_id = move_without_overwrite_checked(
            &a_src,
            &a_dst,
            None,
            true,
            Some(&p2_1_src_id),
            Some(&p2_1_dst_id),
        )
        .unwrap();
        let b_moved_id = move_without_overwrite_checked(
            &b_src,
            &b_dst,
            None,
            true,
            Some(&p2_1_src_id),
            Some(&p2_1_dst_id),
        )
        .unwrap();
        let item_a = MovedFileItem {
            source_path: clean_path_string(&a_src),
            dest_path: clean_path_string(&a_dst),
            identity: a_moved_id,
            is_primary: true,
            orphaned_copy: false,
            preserved_source_identity: None,
            source_dir_identity: Some(p2_1_src_id.clone()),
            dest_dir_identity: Some(p2_1_dst_id.clone()),
            manual_recovery_only: false,
        };
        let item_b = MovedFileItem {
            source_path: clean_path_string(&b_src),
            dest_path: clean_path_string(&b_dst),
            identity: b_moved_id,
            is_primary: true,
            orphaned_copy: false,
            preserved_source_identity: None,
            source_dir_identity: Some(p2_1_src_id.clone()),
            dest_dir_identity: Some(p2_1_dst_id.clone()),
            manual_recovery_only: false,
        };
        {
            let mut hist = state.move_history.lock().unwrap();
            hist.clear();
            hist.push(MoveRecord {
                source_path: clean_path_string(&a_src),
                dest_path: clean_path_string(&a_dst),
                filename: "A.jpg".to_string(),
                dest_folder: clean_path_string(&p2_1_dst),
                sidecars: vec![],
                sidecar_names: vec![],
                items: vec![item_a.clone()],
                dir_identities: vec![p2_1_src_id.clone(), p2_1_dst_id.clone()],
                is_partial_recovery: false,
                restored_primary: false,
                has_manual_recovery: false,
            });
            hist.push(MoveRecord {
                source_path: clean_path_string(&b_src),
                dest_path: clean_path_string(&b_dst),
                filename: "B.jpg".to_string(),
                dest_folder: clean_path_string(&p2_1_dst),
                sidecars: vec![],
                sidecar_names: vec![],
                items: vec![item_b.clone()],
                dir_identities: vec![p2_1_src_id.clone(), p2_1_dst_id.clone()],
                is_partial_recovery: false,
                restored_primary: false,
                has_manual_recovery: false,
            });
        }
        let (_b_err, b_rem) = execute_undo_items_blocking_with_mover(
            std::slice::from_ref(&item_b),
            |src_p, dst_p, _exp_id, is_primary, src_did, dst_did| {
                fs::rename(src_p, dst_p).unwrap();
                Err(SingleMoveError {
                    message: "injected post-rename ID lookup & reverse rollback failure".to_string(),
                    orphaned_dest: Some(MovedFileItem {
                        source_path: clean_path_string(src_p),
                        dest_path: clean_path_string(dst_p),
                        identity: FileIdentity::default(),
                        is_primary,
                        orphaned_copy: false,
                        preserved_source_identity: None,
                        source_dir_identity: src_did.cloned(),
                        dest_dir_identity: dst_did.cloned(),
                        manual_recovery_only: true,
                    }),
                })
            },
        )
        .unwrap_err();
        assert_eq!(b_rem.len(), 1, "B must not keep a duplicate non-manual entry");
        assert!(b_rem[0].manual_recovery_only);
        assert_eq!(b_rem[0].dest_path, clean_path_string(&b_src));
        {
            let mut hist = state.move_history.lock().unwrap();
            let top = hist.last_mut().unwrap();
            top.items = b_rem;
            top.has_manual_recovery = true;
            top.is_partial_recovery = true;
        }
        let ack_len = acknowledge_manual_recovery_inner(&state).unwrap();
        assert_eq!(ack_len, 1);
        let a_items = state.move_history.lock().unwrap().pop().unwrap().items;
        execute_undo_items_blocking(&a_items).unwrap();
        assert!(a_src.exists());
        assert!(!a_dst.exists());
        assert_eq!(fs::read(&a_src).unwrap(), b"photo-A");

        // P2 #2 regression: swapped source dir rejects BOTH pinned scan and pinned unopened photo open!
        let pin_src = tmp.path().join("pin_src");
        fs::create_dir_all(&pin_src).unwrap();
        let pin_src_id = dir_identity_from_path(&pin_src).unwrap();
        let pin_swapped = tmp.path().join("pin_src_swapped");
        fs::rename(&pin_src, &pin_swapped).unwrap();
        fs::create_dir_all(&pin_src).unwrap();
        let unopened_photo = pin_src.join("unopened.png");
        image::DynamicImage::new_rgba8(2, 2)
            .save(&unopened_photo)
            .unwrap();

        let pin_scan_err = scan_sorted_photos_pinned(
            pin_src.to_str().unwrap(),
            "파일 이름 오름차순",
            None,
            Some(&pin_src_id),
            false,
        )
        .unwrap_err();
        assert!(pin_scan_err.contains("다른 폴더로 교체"));

        let pin_load_err = state
            .photo_cache
            .get_or_load_pinned(&unopened_photo, Some(&pin_src_id))
            .unwrap_err();
        assert!(pin_load_err.contains("다른 폴더로 교체"));

        // P2 #3 regression: scan_dir_token binds the scanned folder's DirIdentity across subsequent swap before save!
        let tok_dir = tmp.path().join("tok_src");
        fs::create_dir_all(&tok_dir).unwrap();
        let (scanned, _, _, _, captured_id) = scan_sorted_photos_pinned(
            tok_dir.to_str().unwrap(),
            "파일 이름 오름차순",
            None,
            None,
            true,
        )
        .unwrap();
        assert!(scanned.is_empty());
        let scan_tok = state.issue_scan_dir_token(&tok_dir, captured_id.unwrap());
        let tok_swapped = tmp.path().join("tok_src_swapped");
        fs::rename(&tok_dir, &tok_swapped).unwrap();
        fs::create_dir_all(&tok_dir).unwrap();
        fs::write(tok_dir.join("evil.png"), b"decoy").unwrap();
        let bound_id = state.get_scan_dir_identity(&scan_tok, &tok_dir).unwrap();
        state.set_active_source_dir_with_identity(&tok_dir, Some(bound_id));
        let pinned_after_swap = state.pinned_source_dir_identity(&tok_dir).unwrap();
        let follow_err = scan_sorted_photos_pinned(
            tok_dir.to_str().unwrap(),
            "파일 이름 오름차순",
            None,
            Some(&pinned_after_swap),
            false,
        )
        .unwrap_err();
        assert!(follow_err.contains("다른 폴더로 교체"));

        // v2.2.2 F1: Offline (initially None) source & dest slots recover lazily once connected,
        // while already-resolved DirIdentity stays pinned and still rejects folder swaps!
        let offline_src = tmp.path().join("later_src");
        let offline_dst = tmp.path().join("later_dst");
        state.set_active_workspace_dirs(Some(&offline_src), Some(vec![offline_dst.clone()]));
        assert!(state.pinned_source_dir_identity(&offline_src).is_err());
        assert!(state.pinned_dest_dir_identity(&offline_dst).is_err());

        fs::create_dir_all(&offline_src).unwrap();
        fs::create_dir_all(&offline_dst).unwrap();
        let src_lazy_id = state.pinned_source_dir_identity(&offline_src).unwrap();
        let dst_lazy_id = state.pinned_dest_dir_identity(&offline_dst).unwrap();
        let via_parent = state
            .expected_parent_dir_identity_for_path(&offline_dst.join("a.jpg"))
            .unwrap()
            .unwrap();
        assert_eq!(via_parent, dst_lazy_id);
        assert_eq!(src_lazy_id, dir_identity_from_path(&offline_src).unwrap());

        // Offline slots registered as None are also refreshed by sync_active_workspace_dirs even without refresh flags.
        let offline_dst2 = tmp.path().join("later_dst2");
        state.sync_active_workspace_dirs(
            Some(&offline_src),
            Some(vec![offline_dst2.clone()]),
            false,
            &[],
        );
        assert!(state
            .expected_parent_dir_identity_for_path(&offline_dst2.join("b.jpg"))
            .is_err());
        fs::create_dir_all(&offline_dst2).unwrap();
        state.sync_active_workspace_dirs(
            Some(&offline_src),
            Some(vec![offline_dst2.clone()]),
            false,
            &[],
        );
        assert!(state
            .expected_parent_dir_identity_for_path(&offline_dst2.join("b.jpg"))
            .unwrap()
            .is_some());

        // v2.2.2 F5: execute_undo_items_blocking restores moved photo even after in-place modification (size/mtime changed).
        let undo_src_dir = tmp.path().join("undo_f5_src");
        let undo_dst_dir = tmp.path().join("undo_f5_dst");
        fs::create_dir_all(&undo_src_dir).unwrap();
        fs::create_dir_all(&undo_dst_dir).unwrap();
        let f5_src = undo_src_dir.join("rotate_after_move.jpg");
        let f5_dst = undo_dst_dir.join("rotate_after_move.jpg");
        fs::write(&f5_src, b"before-edit").unwrap();
        let f5_src_did = dir_identity_from_path(&undo_src_dir).unwrap();
        let f5_dst_did = dir_identity_from_path(&undo_dst_dir).unwrap();
        let f5_moved_id = crate::fs_ops::move_without_overwrite_checked(
            &f5_src,
            &f5_dst,
            None,
            true,
            Some(&f5_src_did),
            Some(&f5_dst_did),
        )
        .unwrap();
        fs::write(&f5_dst, b"after-in-place-exif-rotation-longer").unwrap();
        let undo_item = MovedFileItem {
            source_path: clean_path_string(&f5_src),
            dest_path: clean_path_string(&f5_dst),
            identity: f5_moved_id,
            is_primary: true,
            orphaned_copy: false,
            preserved_source_identity: None,
            source_dir_identity: Some(f5_src_did),
            dest_dir_identity: Some(f5_dst_did),
            manual_recovery_only: false,
        };
        execute_undo_items_blocking(&[undo_item]).unwrap();
        assert!(f5_src.exists());
        assert!(!f5_dst.exists());
        assert_eq!(
            fs::read(&f5_src).unwrap(),
            b"after-in-place-exif-rotation-longer"
        );
    }
}
