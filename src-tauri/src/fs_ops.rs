use crate::cli::{absolute_clean_path, absolute_lexical_path, clean_path_string};
use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use std::cmp::Ordering;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use tempfile::Builder;

pub const STANDARD_IMAGE_EXTENSIONS: &[&str] = &[
    "jpg", "jpeg", "jfif", "png", "gif", "bmp", "tif", "tiff", "webp",
];

pub const HEIF_EXTENSIONS: &[&str] = &["heic", "heif"];

pub const RAW_EXTENSIONS: &[&str] = &[
    "dng", "cr2", "cr3", "nef", "arw", "raf", "orf", "rw2", "pef", "srw",
];

pub const VIDEO_EXTENSIONS: &[&str] = &["mp4", "mov", "m4v", "webm"];

pub const SUPPORTED_EXTENSIONS: &[&str] = &[
    "jpg", "jpeg", "jfif", "png", "gif", "bmp", "tif", "tiff", "webp",
    "heic", "heif",
    "dng", "cr2", "cr3", "nef", "arw", "raf", "orf", "rw2", "pef", "srw",
];

pub const SIDECAR_EXTENSIONS: &[&str] = &["mov", "aae"];

pub const MAX_PRESETS: usize = 9;

pub const SORT_OPTIONS: &[&str] = &[
    "파일 이름 오름차순",
    "파일 이름 내림차순",
    "수정 날짜 오름차순",
    "수정 날짜 내림차순",
    "촬영 날짜 오름차순",
    "촬영 날짜 내림차순",
];

const WINDOWS_RESERVED_NAMES: &[&str] = &[
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
];

#[derive(Debug, Clone, PartialEq, Eq)]
enum NaturalChunk {
    Number { stripped: String, orig_len: usize },
    Text(String),
}

impl Ord for NaturalChunk {
    fn cmp(&self, other: &Self) -> Ordering {
        match (self, other) {
            (
                NaturalChunk::Number { stripped: a, orig_len: al },
                NaturalChunk::Number { stripped: b, orig_len: bl },
            ) => a.len().cmp(&b.len()).then_with(|| a.cmp(b)).then_with(|| al.cmp(bl)),
            (NaturalChunk::Number { .. }, NaturalChunk::Text(_)) => Ordering::Less,
            (NaturalChunk::Text(_), NaturalChunk::Number { .. }) => Ordering::Greater,
            (NaturalChunk::Text(a), NaturalChunk::Text(b)) => a.cmp(b),
        }
    }
}

impl PartialOrd for NaturalChunk {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NaturalSortKey {
    chunks: Vec<NaturalChunk>,
    raw: String,
}

impl Ord for NaturalSortKey {
    fn cmp(&self, other: &Self) -> Ordering {
        self.chunks.cmp(&other.chunks).then_with(|| self.raw.cmp(&other.raw))
    }
}

impl PartialOrd for NaturalSortKey {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

pub fn natural_sort_key(text: &str) -> NaturalSortKey {
    let mut chunks = Vec::new();
    let mut current_start = 0usize;
    let mut in_digits: Option<bool> = None;

    for (idx, ch) in text.char_indices() {
        let is_digit = ch.is_ascii_digit();
        match in_digits {
            Some(prev) if prev == is_digit => {}
            Some(prev) => {
                let slice = &text[current_start..idx];
                push_chunk(&mut chunks, slice, prev);
                current_start = idx;
                in_digits = Some(is_digit);
            }
            None => {
                current_start = idx;
                in_digits = Some(is_digit);
            }
        }
    }
    if let Some(last_is_digit) = in_digits {
        push_chunk(&mut chunks, &text[current_start..], last_is_digit);
    }

    NaturalSortKey {
        chunks,
        raw: text.to_string(),
    }
}

fn push_chunk(out: &mut Vec<NaturalChunk>, slice: &str, is_digit: bool) {
    if slice.is_empty() {
        return;
    }
    if is_digit {
        let stripped = slice.trim_start_matches('0');
        out.push(NaturalChunk::Number {
            stripped: stripped.to_string(),
            orig_len: slice.len(),
        });
    } else {
        out.push(NaturalChunk::Text(slice.to_lowercase()));
    }
}

pub fn is_same_path(path_a: &str, path_b: &str) -> bool {
    if path_a.trim().is_empty() || path_b.trim().is_empty() {
        return false;
    }
    let a = clean_path_string(&absolute_clean_path(Path::new(path_a)));
    let b = clean_path_string(&absolute_clean_path(Path::new(path_b)));
    if cfg!(windows) {
        a.eq_ignore_ascii_case(&b)
    } else {
        a == b
    }
}

pub fn validate_folder_name(raw_name: &str) -> Result<String, String> {
    let clean = raw_name.trim();
    if clean.is_empty() {
        return Err("폴더 이름이 비어 있습니다.".to_string());
    }
    if clean == "." || clean == ".." {
        return Err(format!("사용할 수 없는 폴더 이름입니다: {}", clean));
    }
    if clean.ends_with('.') || clean.ends_with(' ') {
        return Err(format!("폴더 이름 끝에는 마침표나 공백을 쓸 수 없습니다: {}", clean));
    }
    if clean.chars().any(|c| (c as u32) < 32 || "<>:\"/\\|?*".contains(c)) {
        return Err(format!("폴더 이름에 사용할 수 없는 문자가 있습니다: {}", clean));
    }
    let upper = clean.to_ascii_uppercase();
    let base_upper = upper.split('.').next().unwrap_or("");
    if WINDOWS_RESERVED_NAMES.contains(&upper.as_str())
        || WINDOWS_RESERVED_NAMES.contains(&base_upper)
    {
        return Err(format!("Windows 예약 이름은 사용할 수 없습니다: {}", clean));
    }
    Ok(clean.to_string())
}

pub fn parse_preset_folder_names(raw_text: &str) -> Result<Vec<String>, String> {
    let mut cleaned = Vec::new();
    let mut seen = HashSet::new();

    for line in raw_text.replace("\r\n", "\n").split('\n') {
        for part in line.split(',') {
            let trimmed = part.trim();
            if trimmed.is_empty() {
                continue;
            }
            let valid = validate_folder_name(trimmed)?;
            let norm = valid.to_lowercase();
            if !seen.insert(norm) {
                return Err(format!("중복된 폴더 이름이 있습니다: {}", valid));
            }
            cleaned.push(valid);
        }
    }

    if cleaned.is_empty() {
        return Err("하위 폴더 이름을 1개 이상 입력하세요.".to_string());
    }
    if cleaned.len() > 9 {
        return Err("하위 폴더는 최대 9개까지 지정할 수 있습니다.".to_string());
    }
    Ok(cleaned)
}

fn lower_extension(name: &str) -> Option<String> {
    Path::new(name)
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
}

pub fn is_raw_extension(name: &str) -> bool {
    lower_extension(name)
        .map(|ext| RAW_EXTENSIONS.contains(&ext.as_str()))
        .unwrap_or(false)
}

pub fn is_heif_extension(name: &str) -> bool {
    lower_extension(name)
        .map(|ext| HEIF_EXTENSIONS.contains(&ext.as_str()))
        .unwrap_or(false)
}

pub fn is_video_extension(name: &str) -> bool {
    lower_extension(name)
        .map(|ext| VIDEO_EXTENSIONS.contains(&ext.as_str()))
        .unwrap_or(false)
}

pub fn video_mime_for_filename(name: &str) -> &'static str {
    match lower_extension(name).as_deref() {
        Some("webm") => "video/webm",
        _ => "video/mp4",
    }
}

pub fn is_supported_photo_filename(name: &str) -> bool {
    if name.starts_with('.') {
        return false;
    }
    lower_extension(name)
        .map(|ext| SUPPORTED_EXTENSIONS.contains(&ext.as_str()))
        .unwrap_or(false)
}

pub fn is_supported_video_filename(name: &str) -> bool {
    if name.starts_with('.') {
        return false;
    }
    is_video_extension(name)
}

fn stem_matches(name: &str, target_stem: &str) -> bool {
    let Some(stem) = Path::new(name).file_stem().and_then(|s| s.to_str()) else {
        return false;
    };
    stem.eq_ignore_ascii_case(target_stem) || stem.to_lowercase() == target_stem.to_lowercase()
}

pub fn resolve_sidecar_owner(entries: &[String], sidecar_filename: &str) -> Option<String> {
    let ext = lower_extension(sidecar_filename)?;
    if !SIDECAR_EXTENSIONS.contains(&ext.as_str()) {
        return None;
    }
    let target_stem = Path::new(sidecar_filename)
        .file_stem()
        .and_then(|s| s.to_str())?;
    if target_stem.is_empty() {
        return None;
    }

    let mut sibling_photos: Vec<String> = entries
        .iter()
        .filter(|n| !n.starts_with('.') && stem_matches(n, target_stem) && is_supported_photo_filename(n))
        .cloned()
        .collect();
    if !sibling_photos.is_empty() {
        sibling_photos.sort_by_cached_key(|n| natural_sort_key(n));
        return sibling_photos.into_iter().next();
    }

    if ext == "aae" {
        let mut sibling_videos: Vec<String> = entries
            .iter()
            .filter(|n| {
                !n.starts_with('.') && stem_matches(n, target_stem) && is_supported_video_filename(n)
            })
            .cloned()
            .collect();
        if !sibling_videos.is_empty() {
            sibling_videos.sort_by_cached_key(|n| natural_sort_key(n));
            return sibling_videos.into_iter().next();
        }
    }

    None
}

pub fn find_photo_sidecars(source_folder: &Path, photo_filename: &str) -> Result<Vec<String>, String> {
    if photo_filename.is_empty() {
        return Ok(Vec::new());
    }
    let Some(target_stem) = Path::new(photo_filename)
        .file_stem()
        .and_then(|s| s.to_str())
    else {
        return Ok(Vec::new());
    };
    if target_stem.is_empty() {
        return Ok(Vec::new());
    }
    let entries = fs::read_dir(source_folder)
        .map_err(|e| format!("동반 파일 목록을 읽지 못했습니다: {}", e))?;

    let mut matching_names: Vec<String> = Vec::new();
    let mut candidate_sidecars: Vec<String> = Vec::new();

    for entry_res in entries {
        let entry = entry_res.map_err(|e| format!("동반 파일 항목을 읽지 못했습니다: {}", e))?;
        let file_type = entry
            .file_type()
            .map_err(|e| format!("항목 유형을 확인하지 못했습니다 ({}): {}", entry.path().display(), e))?;
        if !file_type.is_file() {
            continue;
        }
        let name = entry.file_name().to_string_lossy().into_owned();
        if name.starts_with('.') || !stem_matches(&name, target_stem) {
            continue;
        }
        if !name.eq_ignore_ascii_case(photo_filename) {
            if let Some(ext) = lower_extension(&name) {
                if SIDECAR_EXTENSIONS.contains(&ext.as_str()) {
                    candidate_sidecars.push(name.clone());
                }
            }
        }
        matching_names.push(name);
    }

    let mut matches: Vec<String> = candidate_sidecars
        .into_iter()
        .filter(|sc| {
            resolve_sidecar_owner(&matching_names, sc)
                .is_some_and(|owner| owner.eq_ignore_ascii_case(photo_filename))
        })
        .collect();

    matches.sort_by_cached_key(|n| natural_sort_key(n));
    Ok(matches)
}

pub fn format_photo_badge_tags(photo_filename: &str, sidecar_names: &[String]) -> String {
    let mut tags: Vec<&'static str> = Vec::new();
    let is_video = is_video_extension(photo_filename);
    if is_video {
        tags.push("VIDEO");
    } else if is_raw_extension(photo_filename) {
        tags.push("RAW");
    }
    let has_mov = !is_video
        && sidecar_names
            .iter()
            .any(|s| s.to_ascii_lowercase().ends_with(".mov"));
    let has_aae = sidecar_names
        .iter()
        .any(|s| s.to_ascii_lowercase().ends_with(".aae"));
    if has_mov && has_aae {
        tags.push("LIVE+AAE");
    } else if has_mov {
        tags.push("LIVE");
    } else if has_aae {
        tags.push("AAE");
    }
    if tags.is_empty() {
        String::new()
    } else {
        format!(" [{}]", tags.join(" · "))
    }
}

pub fn list_photo_files(folder_path: &Path) -> Result<Vec<String>, String> {
    let entries = fs::read_dir(folder_path)
        .map_err(|e| format!("폴더를 읽지 못했습니다: {}", e))?;
    let mut photos = Vec::new();
    let mut videos = Vec::new();
    for entry_res in entries {
        let entry = entry_res.map_err(|e| format!("폴더 항목을 읽지 못했습니다: {}", e))?;
        let file_type = entry
            .file_type()
            .map_err(|e| format!("항목 유형을 확인하지 못했습니다 ({}): {}", entry.path().display(), e))?;
        if !file_type.is_file() {
            continue;
        }
        let name = entry.file_name().to_string_lossy().into_owned();
        if is_supported_photo_filename(&name) {
            photos.push(name);
        } else if is_supported_video_filename(&name) {
            videos.push(name);
        }
    }

    let photo_stems: HashSet<String> = photos
        .iter()
        .filter_map(|p| {
            Path::new(p)
                .file_stem()
                .and_then(|s| s.to_str())
                .map(|s| s.to_lowercase())
        })
        .filter(|s| !s.is_empty())
        .collect();

    let mut result = photos;
    for vid in videos {
        let is_live_mov = lower_extension(&vid).as_deref() == Some("mov")
            && Path::new(&vid)
                .file_stem()
                .and_then(|s| s.to_str())
                .map(|s| s.to_lowercase())
                .is_some_and(|stem| photo_stems.contains(&stem));
        if !is_live_mov {
            result.push(vid);
        }
    }
    Ok(result)
}

pub fn count_photos_in_folder(folder_path: &Path) -> usize {
    if !folder_path.is_dir() {
        return 0;
    }
    list_photo_files(folder_path).map(|v| v.len()).unwrap_or(0)
}

fn safe_mtime_nanos(path: &Path) -> u128 {
    fs::metadata(path)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0)
}

pub fn sort_photo_files<F>(
    source_folder: &Path,
    mut photo_files: Vec<String>,
    sort_option: &str,
    taken_date_fn: F,
) -> Vec<String>
where
    F: Fn(&Path) -> Option<i64> + Sync + Send,
{
    match sort_option {
        "파일 이름 내림차순" => {
            photo_files.sort_by_cached_key(|name| natural_sort_key(name));
            photo_files.reverse();
            photo_files
        }
        "수정 날짜 오름차순" => {
            let mut keyed: Vec<(u128, NaturalSortKey, String)> = photo_files
                .into_par_iter()
                .map(|name| {
                    let mtime = safe_mtime_nanos(&source_folder.join(&name));
                    let nkey = natural_sort_key(&name);
                    (mtime, nkey, name)
                })
                .collect();
            keyed.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
            keyed.into_iter().map(|x| x.2).collect()
        }
        "수정 날짜 내림차순" => {
            let mut keyed: Vec<(u128, NaturalSortKey, String)> = photo_files
                .into_par_iter()
                .map(|name| {
                    let mtime = safe_mtime_nanos(&source_folder.join(&name));
                    let nkey = natural_sort_key(&name);
                    (mtime, nkey, name)
                })
                .collect();
            keyed.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| b.1.cmp(&a.1)));
            keyed.into_iter().map(|x| x.2).collect()
        }
        "촬영 날짜 오름차순" | "촬영 날짜 내림차순" => {
            let reverse = sort_option == "촬영 날짜 내림차순";
            let compute_keyed = || -> Vec<(i64, NaturalSortKey, String)> {
                photo_files
                    .par_iter()
                    .map(|name| {
                        let ts = taken_date_fn(&source_folder.join(name)).unwrap_or(i64::MIN);
                        let nkey = natural_sort_key(name);
                        (ts, nkey, name.clone())
                    })
                    .collect()
            };
            let mut keyed: Vec<(i64, NaturalSortKey, String)> = match rayon::ThreadPoolBuilder::new()
                .num_threads(4)
                .build()
            {
                Ok(pool) => pool.install(compute_keyed),
                Err(_) => compute_keyed(),
            };
            if reverse {
                keyed.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| b.1.cmp(&a.1)));
            } else {
                keyed.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
            }
            keyed.into_iter().map(|x| x.2).collect()
        }
        _ => {
            photo_files.sort_by_cached_key(|name| natural_sort_key(name));
            photo_files
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct FileIdentity {
    pub volume_serial: u32,
    pub file_index_high: u32,
    pub file_index_low: u32,
    pub file_size: u64,
    pub mtime_ticks: u64,
    #[serde(default)]
    pub volume_serial_64: Option<u64>,
    #[serde(default)]
    pub file_id_128: Option<[u8; 16]>,
}

impl FileIdentity {
    pub fn same_file_object(&self, other: &Self) -> bool {
        if self.file_id_128.is_some() || other.file_id_128.is_some() {
            return self.volume_serial_64.is_some()
                && self.volume_serial_64 == other.volume_serial_64
                && self.file_id_128 == other.file_id_128;
        }
        self.volume_serial == other.volume_serial
            && self.file_index_high == other.file_index_high
            && self.file_index_low == other.file_index_low
    }

    pub fn matches_expected(&self, expected: &Self, object_id_only: bool) -> bool {
        if object_id_only {
            self.same_file_object(expected)
        } else {
            self == expected
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct DirIdentity {
    pub volume_serial: u32,
    pub file_index_high: u32,
    pub file_index_low: u32,
    #[serde(default)]
    pub volume_serial_64: Option<u64>,
    #[serde(default)]
    pub file_id_128: Option<[u8; 16]>,
}

impl DirIdentity {
    pub fn same_dir_object(&self, other: &Self) -> bool {
        if self.file_id_128.is_some() || other.file_id_128.is_some() {
            return self.volume_serial_64.is_some()
                && self.volume_serial_64 == other.volume_serial_64
                && self.file_id_128 == other.file_id_128;
        }
        self.volume_serial == other.volume_serial
            && self.file_index_high == other.file_index_high
            && self.file_index_low == other.file_index_low
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct MovedFileItem {
    pub source_path: String,
    pub dest_path: String,
    pub identity: FileIdentity,
    #[serde(default)]
    pub is_primary: bool,
    #[serde(default)]
    pub orphaned_copy: bool,
    #[serde(default)]
    pub preserved_source_identity: Option<FileIdentity>,
    #[serde(default)]
    pub source_dir_identity: Option<DirIdentity>,
    #[serde(default)]
    pub dest_dir_identity: Option<DirIdentity>,
    #[serde(default)]
    pub manual_recovery_only: bool,
}

#[derive(Debug, Clone)]
pub struct BundleMoveEntry {
    pub source_path: PathBuf,
    pub dest_path: PathBuf,
    pub expected_identity: Option<FileIdentity>,
    pub is_primary: bool,
    pub expected_source_dir_identity: Option<DirIdentity>,
    pub expected_dest_dir_identity: Option<DirIdentity>,
    pub match_object_id_only: bool,
}

#[derive(Debug, Clone)]
pub struct SingleMoveError {
    pub message: String,
    pub orphaned_dest: Option<MovedFileItem>,
}

impl SingleMoveError {
    fn plain(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            orphaned_dest: None,
        }
    }
}

#[derive(Debug, Clone)]
pub struct BundleMoveError {
    pub message: String,
    pub unrecovered_items: Vec<MovedFileItem>,
    pub rolled_back_items: Vec<MovedFileItem>,
    pub failed_entry: Option<BundleMoveEntry>,
    pub unattempted_entries: Vec<BundleMoveEntry>,
}

fn clear_readonly_if_needed(path: &Path) {
    if let Ok(meta) = fs::symlink_metadata(path) {
        let mut perms = meta.permissions();
        if perms.readonly() {
            perms.set_readonly(false);
            let _ = fs::set_permissions(path, perms);
        }
    }
}

struct StagedTempFileGuard {
    path: PathBuf,
    active: bool,
}

impl StagedTempFileGuard {
    fn new(path: PathBuf) -> Self {
        Self { path, active: true }
    }

    fn disarm(&mut self) {
        self.active = false;
    }
}

impl Drop for StagedTempFileGuard {
    fn drop(&mut self) {
        if self.active {
            clear_readonly_if_needed(&self.path);
            let _ = fs::remove_file(&self.path);
        }
    }
}

#[cfg(windows)]
fn io_error_from_win_err(err: windows::core::Error) -> std::io::Error {
    let hresult = err.code().0 as u32;
    if (hresult & 0xFFFF_0000) == 0x8007_0000 {
        std::io::Error::from_raw_os_error((hresult & 0xFFFF) as i32)
    } else {
        std::io::Error::other(err.to_string())
    }
}

#[cfg(windows)]
pub(crate) fn is_blocked_link_reparse_tag(tag: u32) -> bool {
    use windows::Win32::System::SystemServices::{
        IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK,
    };

    const IO_REPARSE_TAG_LX_SYMLINK: u32 = 0xA000_001D;
    matches!(
        tag,
        IO_REPARSE_TAG_SYMLINK | IO_REPARSE_TAG_MOUNT_POINT | IO_REPARSE_TAG_LX_SYMLINK
    )
}

#[cfg(windows)]
fn win_file_info_from_handle(
    file: &fs::File,
) -> Result<windows::Win32::Storage::FileSystem::BY_HANDLE_FILE_INFORMATION, String> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION,
    };

    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    unsafe {
        GetFileInformationByHandle(HANDLE(file.as_raw_handle()), &mut info)
            .map_err(|e| format!("파일 정보 조회 실패: {}", io_error_from_win_err(e)))?;
    }
    Ok(info)
}

#[cfg(windows)]
fn inspect_regular_handle_reparse(
    file: &fs::File,
) -> Result<(windows::Win32::Storage::FileSystem::BY_HANDLE_FILE_INFORMATION, bool), String> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        FileAttributeTagInfo, GetFileInformationByHandleEx, FILE_ATTRIBUTE_DIRECTORY,
        FILE_ATTRIBUTE_REPARSE_POINT, FILE_ATTRIBUTE_TAG_INFO,
    };

    let info = win_file_info_from_handle(file)?;
    if (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY.0) != 0 {
        return Err("폴더는 일반 파일로 처리할 수 없습니다.".to_string());
    }
    if (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT.0) == 0 {
        return Ok((info, false));
    }

    let mut tag_info = FILE_ATTRIBUTE_TAG_INFO::default();
    unsafe {
        GetFileInformationByHandleEx(
            HANDLE(file.as_raw_handle()),
            FileAttributeTagInfo,
            &mut tag_info as *mut FILE_ATTRIBUTE_TAG_INFO as *mut core::ffi::c_void,
            std::mem::size_of::<FILE_ATTRIBUTE_TAG_INFO>() as u32,
        )
        .map_err(|e| format!("리파스 포인트 태그 조회 실패: {}", io_error_from_win_err(e)))?;
    }
    if is_blocked_link_reparse_tag(tag_info.ReparseTag) {
        return Err("심볼릭 링크나 정션은 이동하거나 열 수 없습니다.".to_string());
    }
    Ok((info, true))
}

#[cfg(all(windows, test))]
fn volume_supports_hard_links(file: &fs::File) -> Result<bool, String> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::GetVolumeInformationByHandleW;

    const FILE_SUPPORTS_HARD_LINKS: u32 = 0x0040_0000;
    let mut fs_flags: u32 = 0;
    unsafe {
        GetVolumeInformationByHandleW(
            HANDLE(file.as_raw_handle()),
            None,
            None,
            None,
            Some(&mut fs_flags),
            None,
        )
        .map_err(|e| format!("볼륨 기능 조회 실패: {}", io_error_from_win_err(e)))?;
    }
    Ok((fs_flags & FILE_SUPPORTS_HARD_LINKS) != 0)
}

#[cfg(windows)]
fn query_file_id_128(file: &fs::File) -> Result<Option<(u64, [u8; 16])>, String> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        FileIdInfo, GetFileInformationByHandleEx, FILE_ID_INFO,
    };

    let mut id_info = FILE_ID_INFO::default();
    let res = unsafe {
        GetFileInformationByHandleEx(
            HANDLE(file.as_raw_handle()),
            FileIdInfo,
            &mut id_info as *mut FILE_ID_INFO as *mut core::ffi::c_void,
            std::mem::size_of::<FILE_ID_INFO>() as u32,
        )
    };
    match res {
        Ok(()) => Ok(Some((id_info.VolumeSerialNumber, id_info.FileId.Identifier))),
        Err(_) => Ok(None),
    }
}

#[cfg(windows)]
fn file_identity_from_win_info(
    info: &windows::Win32::Storage::FileSystem::BY_HANDLE_FILE_INFORMATION,
    id_128: Option<(u64, [u8; 16])>,
) -> FileIdentity {
    FileIdentity {
        volume_serial: info.dwVolumeSerialNumber,
        file_index_high: info.nFileIndexHigh,
        file_index_low: info.nFileIndexLow,
        file_size: ((info.nFileSizeHigh as u64) << 32) | (info.nFileSizeLow as u64),
        mtime_ticks: ((info.ftLastWriteTime.dwHighDateTime as u64) << 32)
            | (info.ftLastWriteTime.dwLowDateTime as u64),
        volume_serial_64: id_128.map(|(v, _)| v),
        file_id_128: id_128.map(|(_, id)| id),
    }
}

pub fn file_identity_from_handle(file: &fs::File) -> Result<FileIdentity, String> {
    #[cfg(windows)]
    {
        let (info, _) = inspect_regular_handle_reparse(file)?;
        let id_128 = query_file_id_128(file)?;
        Ok(file_identity_from_win_info(&info, id_128))
    }
    #[cfg(not(windows))]
    {
        let meta = file
            .metadata()
            .map_err(|e| format!("파일 정보 조회 실패: {}", e))?;
        if meta.is_dir() {
            return Err("폴더는 일반 파일로 처리할 수 없습니다.".to_string());
        }
        let mtime_ticks = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
            .map(|d| d.as_nanos() as u64)
            .unwrap_or(0);
        Ok(FileIdentity {
            volume_serial: 0,
            file_index_high: 0,
            file_index_low: 0,
            file_size: meta.len(),
            mtime_ticks,
            volume_serial_64: None,
            file_id_128: None,
        })
    }
}

#[cfg(windows)]
fn upgrade_probe_handle(
    probe: fs::File,
    probe_id: &FileIdentity,
    is_cloud: bool,
    access_mode: u32,
    share_mode: u32,
) -> Result<(fs::File, FileIdentity), std::io::Error> {
    use std::os::windows::io::{AsRawHandle, FromRawHandle};
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        ReOpenFile, FILE_FLAGS_AND_ATTRIBUTES, FILE_FLAG_OPEN_REPARSE_POINT, FILE_READ_DATA,
        FILE_SHARE_MODE,
    };

    const FILE_READ_ATTRIBUTES_FLAG: u32 = 0x80;
    const ALL_SHARE: u32 = 1 | 2 | 4;
    if access_mode == FILE_READ_ATTRIBUTES_FLAG && share_mode == ALL_SHARE {
        return Ok((probe, probe_id.clone()));
    }

    let reopen_flags = if is_cloud && (access_mode & FILE_READ_DATA.0) != 0 {
        FILE_FLAGS_AND_ATTRIBUTES(0)
    } else {
        FILE_FLAG_OPEN_REPARSE_POINT
    };

    let reopened_raw = unsafe {
        ReOpenFile(
            HANDLE(probe.as_raw_handle()),
            access_mode,
            FILE_SHARE_MODE(share_mode),
            reopen_flags,
        )
        .map_err(io_error_from_win_err)?
    };
    let reopened = unsafe { fs::File::from_raw_handle(reopened_raw.0) };
    drop(probe);

    let final_id = file_identity_from_handle(&reopened)
        .map_err(|msg| std::io::Error::new(std::io::ErrorKind::InvalidInput, msg))?;
    if !final_id.same_file_object(probe_id) {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            "파일 핸들 재열기 검증에 실패했습니다.",
        ));
    }
    Ok((reopened, final_id))
}

pub fn open_regular_file_no_follow(
    path: &Path,
    access_mode: u32,
    share_mode: u32,
) -> Result<(fs::File, FileIdentity), std::io::Error> {
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows::Win32::Storage::FileSystem::FILE_FLAG_OPEN_REPARSE_POINT;

        const FILE_READ_ATTRIBUTES_FLAG: u32 = 0x80;
        const ALL_SHARE: u32 = 1 | 2 | 4;

        let probe = fs::OpenOptions::new()
            .access_mode(FILE_READ_ATTRIBUTES_FLAG)
            .share_mode(ALL_SHARE)
            .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT.0)
            .open(path)?;
        let (probe_info, is_cloud) = inspect_regular_handle_reparse(&probe)
            .map_err(|msg| std::io::Error::new(std::io::ErrorKind::InvalidInput, msg))?;
        let id_128 = query_file_id_128(&probe).map_err(std::io::Error::other)?;
        let probe_id = file_identity_from_win_info(&probe_info, id_128);
        upgrade_probe_handle(probe, &probe_id, is_cloud, access_mode, share_mode)
    }
    #[cfg(not(windows))]
    {
        let _ = (access_mode, share_mode);
        let sym = fs::symlink_metadata(path)?;
        if sym.file_type().is_symlink() || sym.is_dir() {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidInput,
                "심볼릭 링크나 폴더는 열 수 없습니다.",
            ));
        }
        let file = fs::File::open(path)?;
        let identity = file_identity_from_handle(&file)
            .map_err(|msg| std::io::Error::new(std::io::ErrorKind::InvalidInput, msg))?;
        Ok((file, identity))
    }
}

pub fn file_identity_from_path_no_follow(path: &Path) -> Result<FileIdentity, String> {
    #[cfg(windows)]
    {
        const FILE_READ_ATTRIBUTES_FLAG: u32 = 0x80;
        const ALL_SHARE: u32 = 1 | 2 | 4;
        let (_file, identity) =
            open_regular_file_no_follow(path, FILE_READ_ATTRIBUTES_FLAG, ALL_SHARE).map_err(
                |e| {
                    if e.kind() == std::io::ErrorKind::NotFound {
                        format!("원본 파일을 찾을 수 없습니다.\n{}", path.display())
                    } else if e.kind() == std::io::ErrorKind::InvalidInput {
                        format!("{}\n{}", e, path.display())
                    } else {
                        format!("파일 접근 실패 ({}): {}", e, path.display())
                    }
                },
            )?;
        Ok(identity)
    }
    #[cfg(not(windows))]
    {
        let (_file, identity) =
            open_regular_file_no_follow(path, 0, 0).map_err(|e| e.to_string())?;
        Ok(identity)
    }
}

#[cfg(windows)]
fn open_dir_handle_with_share(dir: &Path, share_mode: u32) -> Result<(fs::File, DirIdentity), String> {
    use std::os::windows::fs::OpenOptionsExt;
    use windows::Win32::Storage::FileSystem::{
        FILE_ATTRIBUTE_DIRECTORY, FILE_FLAG_BACKUP_SEMANTICS, FILE_LIST_DIRECTORY,
        FILE_READ_ATTRIBUTES,
    };

    let handle = fs::OpenOptions::new()
        .access_mode(FILE_LIST_DIRECTORY.0 | FILE_READ_ATTRIBUTES.0)
        .share_mode(share_mode)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS.0)
        .open(dir)
        .map_err(|e| format!("폴더를 열지 못했습니다 ({}): {}", e, dir.display()))?;
    let info = win_file_info_from_handle(&handle)?;
    if (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY.0) == 0 {
        return Err(format!("디렉터리가 아닙니다: {}", dir.display()));
    }
    let id_128 = query_file_id_128(&handle)?;
    Ok((
        handle,
        DirIdentity {
            volume_serial: info.dwVolumeSerialNumber,
            file_index_high: info.nFileIndexHigh,
            file_index_low: info.nFileIndexLow,
            volume_serial_64: id_128.map(|(v, _)| v),
            file_id_128: id_128.map(|(_, id)| id),
        },
    ))
}

pub fn open_dir_handle(dir: &Path) -> Result<(fs::File, DirIdentity), String> {
    #[cfg(windows)]
    {
        const ALL_SHARE: u32 = 1 | 2 | 4;
        open_dir_handle_with_share(dir, ALL_SHARE)
    }
    #[cfg(not(windows))]
    {
        if !dir.is_dir() {
            return Err(format!("디렉터리가 아닙니다: {}", dir.display()));
        }
        let handle = fs::File::open(dir)
            .map_err(|e| format!("폴더를 열지 못했습니다 ({}): {}", e, dir.display()))?;
        Ok((
            handle,
            DirIdentity {
                volume_serial: 0,
                file_index_high: 0,
                file_index_low: 0,
                volume_serial_64: None,
                file_id_128: None,
            },
        ))
    }
}

pub fn pin_verified_dir(
    dir: &Path,
    expected_dir_id: &DirIdentity,
) -> Result<(fs::File, PathBuf), String> {
    #[cfg(windows)]
    let (handle, actual_id) = open_dir_handle_with_share(dir, 1 | 2)?; // Read+Write share, deny Delete/Rename
    #[cfg(not(windows))]
    let (handle, actual_id) = open_dir_handle(dir)?;

    if !actual_id.same_dir_object(expected_dir_id) {
        return Err(format!(
            "원래 폴더가 삭제되었거나 다른 폴더로 교체되어 작업을 중단했습니다.\n{}",
            dir.display()
        ));
    }
    #[cfg(windows)]
    let pinned_dir = final_path_from_handle(&handle).unwrap_or_else(|_| dir.to_path_buf());
    #[cfg(not(windows))]
    let pinned_dir = dir.to_path_buf();

    Ok((handle, pinned_dir))
}

pub fn open_pinned_dir_for_scan(dir: &Path) -> Result<(fs::File, PathBuf, DirIdentity), String> {
    #[cfg(windows)]
    let (handle, actual_id) = open_dir_handle_with_share(dir, 1 | 2)?;
    #[cfg(not(windows))]
    let (handle, actual_id) = open_dir_handle(dir)?;

    #[cfg(windows)]
    let pinned_dir = final_path_from_handle(&handle).unwrap_or_else(|_| dir.to_path_buf());
    #[cfg(not(windows))]
    let pinned_dir = dir.to_path_buf();

    Ok((handle, pinned_dir, actual_id))
}

pub fn pin_verified_parent(
    child_path: &Path,
    expected_dir_id: &DirIdentity,
) -> Result<(fs::File, PathBuf), String> {
    let parent = child_path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .ok_or_else(|| "대상 상위 폴더가 없습니다.".to_string())?;
    let file_name = child_path
        .file_name()
        .ok_or_else(|| "대상 파일 이름이 올바르지 않습니다.".to_string())?;

    let (handle, pinned_parent) = pin_verified_dir(parent, expected_dir_id)?;
    Ok((handle, pinned_parent.join(file_name)))
}

pub fn pin_verified_dest_parent(
    dest_path: &Path,
    expected_dir_id: &DirIdentity,
) -> Result<(fs::File, PathBuf), String> {
    pin_verified_parent(dest_path, expected_dir_id)
}

pub fn dir_identity_from_path(dir: &Path) -> Result<DirIdentity, String> {
    open_dir_handle(dir).map(|(_, id)| id)
}

#[cfg(windows)]
fn map_ntstatus_to_io_error(status: windows::Win32::Foundation::NTSTATUS) -> std::io::Error {
    let code = status.0 as u32;
    match code {
        0xC000_0034 | 0xC000_003A => {
            std::io::Error::new(std::io::ErrorKind::NotFound, format!("NTSTATUS 0x{:08X}", code))
        }
        0xC000_0022 => std::io::Error::new(
            std::io::ErrorKind::PermissionDenied,
            format!("NTSTATUS 0x{:08X}", code),
        ),
        0xC000_0033 | 0xC000_003B | 0xC000_00BA => std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            format!("NTSTATUS 0x{:08X}", code),
        ),
        0xC000_0043 => std::io::Error::from_raw_os_error(32),
        _ => std::io::Error::other(format!("NTSTATUS 0x{:08X}", code)),
    }
}

#[cfg(windows)]
pub fn open_child_file_relative_no_follow(
    dir_handle: &fs::File,
    child_name: &str,
    access_mode: u32,
    share_mode: u32,
) -> Result<(fs::File, FileIdentity), std::io::Error> {
    use std::os::windows::ffi::OsStrExt;
    use std::os::windows::io::{AsRawHandle, FromRawHandle};
    use windows::core::PWSTR;
    use windows::Wdk::Foundation::OBJECT_ATTRIBUTES;
    use windows::Wdk::Storage::FileSystem::{
        NtCreateFile, FILE_NON_DIRECTORY_FILE, FILE_OPEN, FILE_OPEN_REPARSE_POINT,
        FILE_SYNCHRONOUS_IO_NONALERT,
    };
    use windows::Win32::Foundation::{HANDLE, OBJ_CASE_INSENSITIVE, UNICODE_STRING};
    use windows::Win32::Storage::FileSystem::{
        FILE_ACCESS_RIGHTS, FILE_FLAGS_AND_ATTRIBUTES, FILE_READ_ATTRIBUTES, FILE_SHARE_MODE,
        SYNCHRONIZE,
    };
    use windows::Win32::System::IO::IO_STATUS_BLOCK;

    if child_name.is_empty()
        || child_name == "."
        || child_name == ".."
        || child_name.contains(['/', '\\', ':', '\0'])
    {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            "허용되지 않는 파일 이름입니다.",
        ));
    }

    let mut utf16_name: Vec<u16> = std::ffi::OsStr::new(child_name).encode_wide().collect();
    let byte_len = utf16_name.len().checked_mul(2).ok_or_else(|| {
        std::io::Error::new(std::io::ErrorKind::InvalidInput, "파일 이름이 너무 깁니다.")
    })?;
    let u16_len = u16::try_from(byte_len).map_err(|_| {
        std::io::Error::new(std::io::ErrorKind::InvalidInput, "파일 이름이 너무 깁니다.")
    })?;

    let ustr = UNICODE_STRING {
        Length: u16_len,
        MaximumLength: u16_len,
        Buffer: PWSTR(utf16_name.as_mut_ptr()),
    };
    let obj_attr = OBJECT_ATTRIBUTES {
        Length: std::mem::size_of::<OBJECT_ATTRIBUTES>() as u32,
        RootDirectory: HANDLE(dir_handle.as_raw_handle()),
        ObjectName: &ustr,
        Attributes: OBJ_CASE_INSENSITIVE,
        SecurityDescriptor: std::ptr::null(),
        SecurityQualityOfService: std::ptr::null(),
    };

    let mut raw_handle = HANDLE::default();
    let mut io_status = IO_STATUS_BLOCK::default();
    const ALL_SHARE: u32 = 1 | 2 | 4;

    let status = unsafe {
        NtCreateFile(
            &mut raw_handle,
            FILE_ACCESS_RIGHTS(FILE_READ_ATTRIBUTES.0 | SYNCHRONIZE.0),
            &obj_attr,
            &mut io_status,
            None,
            FILE_FLAGS_AND_ATTRIBUTES(0),
            FILE_SHARE_MODE(ALL_SHARE),
            FILE_OPEN,
            FILE_NON_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT | FILE_SYNCHRONOUS_IO_NONALERT,
            None,
            0,
        )
    };
    if status.is_err() {
        return Err(map_ntstatus_to_io_error(status));
    }

    let probe = unsafe { fs::File::from_raw_handle(raw_handle.0) };
    let (probe_info, is_cloud) = inspect_regular_handle_reparse(&probe)
        .map_err(|msg| std::io::Error::new(std::io::ErrorKind::InvalidInput, msg))?;
    let id_128 = query_file_id_128(&probe).map_err(std::io::Error::other)?;
    let probe_id = file_identity_from_win_info(&probe_info, id_128);
    upgrade_probe_handle(probe, &probe_id, is_cloud, access_mode, share_mode)
}

#[cfg(windows)]
fn raw_final_path_from_handle(file: &fs::File) -> Result<String, String> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{GetFinalPathNameByHandleW, FILE_NAME_NORMALIZED};

    let mut buf = vec![0u16; 512];
    loop {
        let written = unsafe {
            GetFinalPathNameByHandleW(
                HANDLE(file.as_raw_handle()),
                &mut buf,
                FILE_NAME_NORMALIZED,
            )
        };
        if written == 0 {
            return Err(format!(
                "최종 경로 조회 실패: {}",
                std::io::Error::last_os_error()
            ));
        }
        let needed = written as usize;
        if needed < buf.len() {
            return Ok(String::from_utf16_lossy(&buf[..needed]));
        }
        buf.resize(needed + 1, 0);
    }
}

pub fn final_path_from_handle(file: &fs::File) -> Result<PathBuf, String> {
    #[cfg(windows)]
    {
        let raw = raw_final_path_from_handle(file)?;
        Ok(PathBuf::from(clean_path_string(Path::new(&raw))))
    }
    #[cfg(not(windows))]
    {
        let _ = file;
        Err("final_path_from_handle is Windows-only".to_string())
    }
}

fn is_overwrite_collision_error(err: &std::io::Error) -> bool {
    err.kind() == std::io::ErrorKind::AlreadyExists
        || matches!(err.raw_os_error(), Some(80) | Some(183))
}

#[cfg(windows)]
fn to_win32_rename_path(path: &Path) -> String {
    let lex = absolute_lexical_path(path);
    let s = clean_path_string(&lex).replace('/', "\\");
    if s.starts_with(r"\\?\") {
        s
    } else if let Some(unc) = s.strip_prefix(r"\\") {
        format!(r"\\?\UNC\{}", unc)
    } else {
        format!(r"\\?\{}", s)
    }
}

#[cfg(windows)]
fn rename_handle_no_overwrite(file: &fs::File, destination_path: &Path) -> std::io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        FileRenameInfo, SetFileInformationByHandle, FILE_RENAME_INFO, FILE_RENAME_INFO_0,
    };

    let full_dest = to_win32_rename_path(destination_path);
    let name_u16: Vec<u16> = std::ffi::OsStr::new(&full_dest).encode_wide().collect();
    let byte_len = name_u16.len().checked_mul(2).ok_or_else(|| {
        std::io::Error::new(std::io::ErrorKind::InvalidInput, "대상 경로가 너무 깁니다.")
    })?;
    let name_bytes_u32 = u32::try_from(byte_len).map_err(|_| {
        std::io::Error::new(std::io::ErrorKind::InvalidInput, "대상 경로가 너무 깁니다.")
    })?;

    let header_offset = std::mem::offset_of!(FILE_RENAME_INFO, FileName);
    let total_bytes = header_offset + (name_u16.len() + 1) * 2;
    let total_u32 = u32::try_from(total_bytes).map_err(|_| {
        std::io::Error::new(std::io::ErrorKind::InvalidInput, "대상 경로가 너무 깁니다.")
    })?;

    let mut aligned_buf = vec![0u64; total_bytes.div_ceil(8)];
    let base_ptr = aligned_buf.as_mut_ptr() as *mut u8;
    unsafe {
        let info_ptr = base_ptr as *mut FILE_RENAME_INFO;
        (*info_ptr).Anonymous = FILE_RENAME_INFO_0 {
            ReplaceIfExists: false,
        };
        (*info_ptr).RootDirectory = HANDLE(std::ptr::null_mut());
        (*info_ptr).FileNameLength = name_bytes_u32;

        let dst_chars = base_ptr.add(header_offset) as *mut u16;
        std::ptr::copy_nonoverlapping(name_u16.as_ptr(), dst_chars, name_u16.len());
        *dst_chars.add(name_u16.len()) = 0;

        SetFileInformationByHandle(
            HANDLE(file.as_raw_handle()),
            FileRenameInfo,
            base_ptr as *const core::ffi::c_void,
            total_u32,
        )
        .map_err(io_error_from_win_err)
    }
}

#[cfg(not(windows))]
fn rename_no_overwrite(source_path: &Path, destination_path: &Path) -> std::io::Result<()> {
    if fs::symlink_metadata(destination_path).is_ok() {
        return Err(std::io::Error::new(
            std::io::ErrorKind::AlreadyExists,
            "destination already exists",
        ));
    }
    fs::rename(source_path, destination_path)
}

#[cfg(windows)]
fn set_readonly_attr_on_handle(file: &fs::File, file_attributes: u32) -> Result<(), String> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        FileBasicInfo, SetFileInformationByHandle, FILE_BASIC_INFO,
    };

    let basic = FILE_BASIC_INFO {
        CreationTime: 0,
        LastAccessTime: 0,
        LastWriteTime: 0,
        ChangeTime: 0,
        FileAttributes: file_attributes,
    };
    unsafe {
        SetFileInformationByHandle(
            HANDLE(file.as_raw_handle()),
            FileBasicInfo,
            &basic as *const FILE_BASIC_INFO as *const core::ffi::c_void,
            std::mem::size_of::<FILE_BASIC_INFO>() as u32,
        )
        .map_err(|e| format!("파일 속성 설정 실패: {}", io_error_from_win_err(e)))
    }
}

#[cfg(windows)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum DeleteDispositionMode {
    Ex,
    Legacy { cleared_readonly: bool },
}

#[cfg(windows)]
fn delete_via_open_handle_impl(
    file: &fs::File,
    attrs: u32,
    allow_ex: bool,
    _allow_hardlink_volume_legacy_fallback: bool,
) -> Result<DeleteDispositionMode, String> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        FileDispositionInfo, FileDispositionInfoEx, SetFileInformationByHandle,
        FILE_ATTRIBUTE_NORMAL, FILE_ATTRIBUTE_READONLY, FILE_DISPOSITION_FLAG_DELETE,
        FILE_DISPOSITION_FLAG_IGNORE_READONLY_ATTRIBUTE, FILE_DISPOSITION_INFO,
        FILE_DISPOSITION_INFO_EX, FILE_DISPOSITION_INFO_EX_FLAGS,
    };

    let handle = HANDLE(file.as_raw_handle());
    let had_readonly = (attrs & FILE_ATTRIBUTE_READONLY.0) != 0;
    if had_readonly {
        if allow_ex {
            let disp_ex = FILE_DISPOSITION_INFO_EX {
                Flags: FILE_DISPOSITION_INFO_EX_FLAGS(
                    FILE_DISPOSITION_FLAG_DELETE.0
                        | FILE_DISPOSITION_FLAG_IGNORE_READONLY_ATTRIBUTE.0,
                ),
            };
            if unsafe {
                SetFileInformationByHandle(
                    handle,
                    FileDispositionInfoEx,
                    &disp_ex as *const FILE_DISPOSITION_INFO_EX as *const core::ffi::c_void,
                    std::mem::size_of::<FILE_DISPOSITION_INFO_EX>() as u32,
                )
            }
            .is_ok()
            {
                return Ok(DeleteDispositionMode::Ex);
            }
        }

        let cleared = attrs & !FILE_ATTRIBUTE_READONLY.0;
        let next_attrs = if cleared == 0 {
            FILE_ATTRIBUTE_NORMAL.0
        } else {
            cleared
        };
        set_readonly_attr_on_handle(file, next_attrs)
            .map_err(|e| format!("읽기 전용 속성 해제 실패: {}", e))?;
    }
    let disp = FILE_DISPOSITION_INFO { DeleteFile: true };
    let res = unsafe {
        SetFileInformationByHandle(
            handle,
            FileDispositionInfo,
            &disp as *const FILE_DISPOSITION_INFO as *const core::ffi::c_void,
            std::mem::size_of::<FILE_DISPOSITION_INFO>() as u32,
        )
    };
    if let Err(e) = res {
        if had_readonly {
            if let Err(restore_err) = set_readonly_attr_on_handle(file, attrs) {
                return Err(format!(
                    "파일 삭제 표시 실패 ({}) 및 읽기 전용 속성 복원 실패 ({})",
                    io_error_from_win_err(e),
                    restore_err
                ));
            }
        }
        return Err(format!("파일 삭제 표시 실패: {}", io_error_from_win_err(e)));
    }
    Ok(DeleteDispositionMode::Legacy {
        cleared_readonly: had_readonly,
    })
}

#[cfg(windows)]
fn delete_via_open_handle(
    file: &fs::File,
    attrs: u32,
    allow_hardlink_volume_legacy_fallback: bool,
) -> Result<DeleteDispositionMode, String> {
    delete_via_open_handle_impl(file, attrs, true, allow_hardlink_volume_legacy_fallback)
}

#[cfg(windows)]
fn cancel_delete_via_open_handle(
    file: &fs::File,
    mode: DeleteDispositionMode,
    orig_attrs: u32,
) -> Result<(), String> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        FileDispositionInfo, FileDispositionInfoEx, SetFileInformationByHandle,
        FILE_ATTRIBUTE_READONLY, FILE_DISPOSITION_FLAG_DO_NOT_DELETE, FILE_DISPOSITION_INFO,
        FILE_DISPOSITION_INFO_EX,
    };

    match mode {
        DeleteDispositionMode::Ex => {
            let disp_ex = FILE_DISPOSITION_INFO_EX {
                Flags: FILE_DISPOSITION_FLAG_DO_NOT_DELETE,
            };
            unsafe {
                SetFileInformationByHandle(
                    HANDLE(file.as_raw_handle()),
                    FileDispositionInfoEx,
                    &disp_ex as *const FILE_DISPOSITION_INFO_EX as *const core::ffi::c_void,
                    std::mem::size_of::<FILE_DISPOSITION_INFO_EX>() as u32,
                )
                .map_err(|e| format!("파일 삭제 취소 실패: {}", io_error_from_win_err(e)))?;
            }
        }
        DeleteDispositionMode::Legacy { cleared_readonly } => {
            let disp = FILE_DISPOSITION_INFO { DeleteFile: false };
            unsafe {
                SetFileInformationByHandle(
                    HANDLE(file.as_raw_handle()),
                    FileDispositionInfo,
                    &disp as *const FILE_DISPOSITION_INFO as *const core::ffi::c_void,
                    std::mem::size_of::<FILE_DISPOSITION_INFO>() as u32,
                )
                .map_err(|e| format!("파일 삭제 취소 실패: {}", io_error_from_win_err(e)))?;
            }
            if cleared_readonly && (orig_attrs & FILE_ATTRIBUTE_READONLY.0) != 0 {
                set_readonly_attr_on_handle(file, orig_attrs)
                    .map_err(|e| format!("읽기 전용 속성 복원 실패: {}", e))?;
            }
        }
    }
    Ok(())
}

#[cfg(windows)]
pub fn delete_orphaned_copy_with_verified_source(
    source_path: &Path,
    expected_source_identity: &FileIdentity,
    orphan_path: &Path,
    expected_orphan_identity: &FileIdentity,
    expected_source_dir_identity: Option<&DirIdentity>,
    expected_orphan_dir_identity: Option<&DirIdentity>,
) -> Result<(), String> {
    use windows::Win32::Storage::FileSystem::{
        DELETE, FILE_READ_DATA, FILE_SHARE_READ, FILE_WRITE_ATTRIBUTES,
    };

    const FILE_READ_ATTRIBUTES_FLAG: u32 = 0x80;

    let (_src_parent_guard, effective_src) = match expected_source_dir_identity {
        Some(dir_id) => {
            let (g, p) = pin_verified_parent(source_path, dir_id)?;
            (Some(g), p)
        }
        None => (None, source_path.to_path_buf()),
    };
    let (_orphan_parent_guard, effective_orphan) = match expected_orphan_dir_identity {
        Some(dir_id) => {
            let (g, p) = pin_verified_parent(orphan_path, dir_id)?;
            (Some(g), p)
        }
        None => (None, orphan_path.to_path_buf()),
    };

    // Step 1: Lock & verify the preserved original file FIRST before touching the orphan copy.
    let (src_guard, src_id) = open_regular_file_no_follow(
        &effective_src,
        FILE_READ_DATA.0 | FILE_READ_ATTRIBUTES_FLAG,
        FILE_SHARE_READ.0,
    )
    .map_err(|e| format!("보존 원본 파일 검증 실패: {}", e))?;

    if !src_id.same_file_object(expected_source_identity) || src_id != *expected_source_identity {
        return Err(format!(
            "보존되어야 할 원본 파일이 없거나 변경되어 잔여 복사본 삭제를 중단했습니다.\n{}",
            effective_src.display()
        ));
    }

    // Step 2: Lock & verify the orphan copy while still holding src_guard and both parent guards.
    let (orphan_file, orphan_id) = match open_regular_file_no_follow(
        &effective_orphan,
        DELETE.0 | FILE_WRITE_ATTRIBUTES.0 | FILE_READ_ATTRIBUTES_FLAG,
        FILE_SHARE_READ.0,
    ) {
        Ok(pair) => pair,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
            drop(src_guard);
            return Ok(());
        }
        Err(err) if err.kind() == std::io::ErrorKind::PermissionDenied => {
            match open_regular_file_no_follow(
                &effective_orphan,
                DELETE.0 | FILE_READ_ATTRIBUTES_FLAG,
                FILE_SHARE_READ.0,
            ) {
                Ok(pair) => pair,
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                    drop(src_guard);
                    return Ok(());
                }
                Err(e) => return Err(format!("잔여 복사본 열기 실패: {}", e)),
            }
        }
        Err(e) => return Err(format!("잔여 복사본 열기 실패: {}", e)),
    };

    if orphan_id.same_file_object(&src_id) {
        return Err("원본과 잔여 복사본이 같은 파일 객체를 가리켜 삭제를 중단했습니다.".to_string());
    }
    if !orphan_id.same_file_object(expected_orphan_identity) || orphan_id != *expected_orphan_identity {
        return Err("잔여 복사본이 외부에서 변경되어 자동 삭제를 중단했습니다.".to_string());
    }
    let info = win_file_info_from_handle(&orphan_file)?;
    delete_via_open_handle(&orphan_file, info.dwFileAttributes, false)?;
    drop(orphan_file);
    drop(src_guard);
    Ok(())
}

#[cfg(not(windows))]
pub fn delete_orphaned_copy_with_verified_source(
    source_path: &Path,
    expected_source_identity: &FileIdentity,
    orphan_path: &Path,
    expected_orphan_identity: &FileIdentity,
    expected_source_dir_identity: Option<&DirIdentity>,
    expected_orphan_dir_identity: Option<&DirIdentity>,
) -> Result<(), String> {
    let (_src_parent_guard, effective_src) = match expected_source_dir_identity {
        Some(dir_id) => {
            let (g, p) = pin_verified_parent(source_path, dir_id)?;
            (Some(g), p)
        }
        None => (None, source_path.to_path_buf()),
    };
    let (_orphan_parent_guard, effective_orphan) = match expected_orphan_dir_identity {
        Some(dir_id) => {
            let (g, p) = pin_verified_parent(orphan_path, dir_id)?;
            (Some(g), p)
        }
        None => (None, orphan_path.to_path_buf()),
    };
    let src_id = file_identity_from_path_no_follow(&effective_src)?;
    if src_id != *expected_source_identity {
        return Err("보존되어야 할 원본 파일이 없거나 변경되어 잔여 복사본 삭제를 중단했습니다.".to_string());
    }
    let cur = match file_identity_from_path_no_follow(&effective_orphan) {
        Ok(id) => id,
        Err(e) => match fs::symlink_metadata(&effective_orphan) {
            Err(meta_err) if meta_err.kind() == std::io::ErrorKind::NotFound => return Ok(()),
            _ => return Err(e),
        },
    };
    if cur != *expected_orphan_identity {
        return Err("잔여 복사본이 외부에서 변경되어 자동 삭제를 중단했습니다.".to_string());
    }
    clear_readonly_if_needed(&effective_orphan);
    fs::remove_file(&effective_orphan).map_err(|e| format!("잔여 복사본 삭제 실패: {}", e))
}

#[cfg(windows)]
fn file_ea_size(file: &fs::File) -> Result<u32, String> {
    use std::os::windows::io::AsRawHandle;
    use windows::Wdk::Storage::FileSystem::{
        FileEaInformation, NtQueryInformationFile, FILE_EA_INFORMATION,
    };
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::System::IO::IO_STATUS_BLOCK;

    let mut io_status = IO_STATUS_BLOCK::default();
    let mut ea_info = FILE_EA_INFORMATION::default();
    let status = unsafe {
        NtQueryInformationFile(
            HANDLE(file.as_raw_handle()),
            &mut io_status,
            &mut ea_info as *mut FILE_EA_INFORMATION as *mut core::ffi::c_void,
            std::mem::size_of::<FILE_EA_INFORMATION>() as u32,
            FileEaInformation,
        )
    };
    if status.is_ok() {
        return Ok(ea_info.EaSize);
    }
    let code = status.0 as u32;
    if matches!(code, 0xC000_0010 | 0xC000_004F | 0xC000_00BB) {
        return Ok(0);
    }
    Err(format!("확장 특성(EA) 조회 실패: NTSTATUS 0x{:08X}", code))
}

#[cfg(windows)]
fn volume_supports_named_streams(file: &fs::File) -> Result<bool, String> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::GetVolumeInformationByHandleW;
    use windows::Win32::System::SystemServices::FILE_NAMED_STREAMS;

    let mut flags = 0u32;
    unsafe {
        GetVolumeInformationByHandleW(
            HANDLE(file.as_raw_handle()),
            None,
            None,
            None,
            Some(&mut flags),
            None,
        )
        .map_err(|e| format!("볼륨 정보 조회 실패: {}", io_error_from_win_err(e)))?;
    }
    Ok((flags & FILE_NAMED_STREAMS) != 0)
}

#[cfg(windows)]
fn list_alternate_data_streams(file: &fs::File) -> Result<Vec<(String, i64)>, String> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        FileStreamInfo, GetFileInformationByHandleEx, FILE_STREAM_INFO,
    };

    if !volume_supports_named_streams(file)? {
        return Ok(Vec::new());
    }

    let mut buf_bytes = 4096usize;
    let buf = loop {
        let mut aligned = vec![0u64; buf_bytes.div_ceil(8)];
        let res = unsafe {
            GetFileInformationByHandleEx(
                HANDLE(file.as_raw_handle()),
                FileStreamInfo,
                aligned.as_mut_ptr() as *mut core::ffi::c_void,
                buf_bytes as u32,
            )
        };
        match res {
            Ok(()) => break aligned,
            Err(err) => {
                let io_err = io_error_from_win_err(err);
                match io_err.raw_os_error() {
                    Some(38) => return Ok(Vec::new()), // ERROR_HANDLE_EOF
                    Some(234) => {
                        if buf_bytes >= 4 * 1024 * 1024 {
                            return Err("대체 데이터 스트림(ADS) 목록이 허용 한도를 초과했습니다.".to_string());
                        }
                        buf_bytes *= 2;
                    }
                    _ => return Err(format!("대체 데이터 스트림 조회 실패: {}", io_err)),
                }
            }
        }
    };

    let base_ptr = buf.as_ptr() as *const u8;
    let total_bytes = buf.len() * 8;
    let mut offset = 0usize;
    let mut streams: Vec<(String, i64)> = Vec::new();
    let name_field_off = std::mem::offset_of!(FILE_STREAM_INFO, StreamName);

    while offset + name_field_off <= total_bytes {
        let entry = unsafe { &*(base_ptr.add(offset) as *const FILE_STREAM_INFO) };
        let name_bytes = entry.StreamNameLength as usize;
        if name_bytes == 0 && entry.NextEntryOffset == 0 {
            break;
        }
        if offset + name_field_off + name_bytes > total_bytes {
            return Err("대체 데이터 스트림 정보가 손상되었습니다.".to_string());
        }
        let u16_slice = unsafe {
            std::slice::from_raw_parts(
                base_ptr.add(offset + name_field_off) as *const u16,
                name_bytes / 2,
            )
        };
        let stream_name = String::from_utf16_lossy(u16_slice);
        if !stream_name.is_empty() && !stream_name.eq_ignore_ascii_case("::$DATA") {
            streams.push((stream_name, entry.StreamSize));
        }
        if entry.NextEntryOffset == 0 {
            break;
        }
        offset += entry.NextEntryOffset as usize;
    }

    streams.sort_by(|a, b| {
        a.0.to_ascii_lowercase()
            .cmp(&b.0.to_ascii_lowercase())
            .then_with(|| a.1.cmp(&b.1))
    });
    Ok(streams)
}

#[cfg(windows)]
fn copy_alternate_data_streams_with_target_support(
    src_file: &fs::File,
    src_id: &FileIdentity,
    staged_file: &fs::File,
    streams: &[(String, i64)],
    target_supports_named_streams: bool,
) -> Result<Vec<fs::File>, String> {
    use std::os::windows::fs::OpenOptionsExt;
    use windows::Win32::Storage::FileSystem::{
        FILE_READ_ATTRIBUTES, FILE_READ_DATA, FILE_SHARE_DELETE, FILE_SHARE_READ, FILE_WRITE_DATA,
    };

    if streams.is_empty() || !target_supports_named_streams {
        return Ok(Vec::new());
    }

    let Ok(src_base) = raw_final_path_from_handle(src_file) else {
        return Ok(Vec::new());
    };
    let Ok(dst_base) = raw_final_path_from_handle(staged_file) else {
        return Ok(Vec::new());
    };
    const ALL_SHARE: u32 = 1 | 2 | 4;
    let src_ads_share = FILE_SHARE_READ.0 | FILE_SHARE_DELETE.0; // Deny external writers while open!
    let mut held_src_handles = Vec::with_capacity(streams.len());

    for (stream_name, expected_size) in streams {
        if !stream_name.starts_with(':') || !stream_name.to_ascii_lowercase().ends_with(":$data") {
            return Err(format!(
                "보존할 수 없는 파일 스트림({})이 포함되어 있어 다른 볼륨 이동을 중단했습니다.",
                stream_name
            ));
        }
        let src_stream_path = format!("{}{}", src_base, stream_name);
        let dst_stream_path = format!("{}{}", dst_base, stream_name);

        let mut src_stream = fs::OpenOptions::new()
            .access_mode(FILE_READ_DATA.0 | FILE_READ_ATTRIBUTES.0)
            .share_mode(src_ads_share)
            .open(&src_stream_path)
            .map_err(|e| format!("대체 데이터 스트림({}) 읽기 잠금 실패: {}", stream_name, e))?;
        let stream_file_id = file_identity_from_handle(&src_stream)
            .map_err(|e| format!("대체 데이터 스트림({}) 식별 실패: {}", stream_name, e))?;
        if !stream_file_id.same_file_object(src_id) {
            return Err(format!(
                "이동 중 원본 파일이 변경되어 대체 데이터 스트림({}) 복사를 중단했습니다.",
                stream_name
            ));
        }
        let mut dst_stream = fs::OpenOptions::new()
            .write(true)
            .access_mode(FILE_WRITE_DATA.0)
            .share_mode(ALL_SHARE)
            .create_new(true)
            .open(&dst_stream_path)
            .map_err(|e| format!("대체 데이터 스트림({}) 쓰기 생성 실패: {}", stream_name, e))?;

        let copied = std::io::copy(&mut src_stream, &mut dst_stream)
            .map_err(|e| format!("대체 데이터 스트림({}) 복사 실패: {}", stream_name, e))?;
        if *expected_size >= 0 && copied != *expected_size as u64 {
            return Err(format!(
                "대체 데이터 스트림({}) 크기가 복사 중 변경되어 이동을 중단했습니다.",
                stream_name
            ));
        }
        dst_stream
            .sync_all()
            .map_err(|e| format!("대체 데이터 스트림({}) 동기화 실패: {}", stream_name, e))?;
        drop(dst_stream);
        held_src_handles.push(src_stream);
    }

    Ok(held_src_handles)
}

fn validate_move_endpoints(source_path: &Path, destination_path: &Path) -> Result<(), String> {
    if fs::symlink_metadata(destination_path).is_ok() {
        return Err(format!(
            "같은 이름의 파일 또는 폴더가 있습니다.\n{}",
            destination_path.display()
        ));
    }
    let src_meta = fs::symlink_metadata(source_path).map_err(|_| {
        format!(
            "원본 파일을 찾을 수 없습니다.\n{}",
            source_path.display()
        )
    })?;
    if src_meta.is_dir() {
        return Err(format!(
            "폴더는 이동할 수 없습니다.\n{}",
            source_path.display()
        ));
    }
    if src_meta.file_type().is_symlink() {
        return Err(format!(
            "심볼릭 링크는 이동할 수 없습니다.\n{}",
            source_path.display()
        ));
    }
    Ok(())
}

#[cfg(windows)]
fn open_locked_source_for_same_volume_move_with_mode(
    source_path: &Path,
    expected_identity: Option<&FileIdentity>,
    match_object_id_only: bool,
) -> Result<(fs::File, windows::Win32::Storage::FileSystem::BY_HANDLE_FILE_INFORMATION, FileIdentity), String> {
    use windows::Win32::Storage::FileSystem::{DELETE, FILE_SHARE_READ, FILE_SHARE_WRITE};

    const FILE_READ_ATTRIBUTES_FLAG: u32 = 0x80;
    const SAME_VOLUME_RETRY_ATTEMPTS: usize = 25;
    const RETRY_DELAY_MS: u64 = 50;
    let desired_access = DELETE.0 | FILE_READ_ATTRIBUTES_FLAG;
    let share_mode = FILE_SHARE_READ.0 | FILE_SHARE_WRITE.0;

    let mut src_file_opt: Option<(fs::File, FileIdentity)> = None;
    let mut last_open_err: Option<std::io::Error> = None;
    for attempt in 0..SAME_VOLUME_RETRY_ATTEMPTS {
        match open_regular_file_no_follow(source_path, desired_access, share_mode) {
            Ok(pair) => {
                src_file_opt = Some(pair);
                break;
            }
            Err(err) => {
                if err.raw_os_error() == Some(32) && attempt + 1 < SAME_VOLUME_RETRY_ATTEMPTS {
                    last_open_err = Some(err);
                    std::thread::sleep(std::time::Duration::from_millis(RETRY_DELAY_MS));
                    continue;
                }
                if err.raw_os_error() == Some(32) {
                    return Err(format!(
                        "원본 파일이 다른 프로그램에서 사용 중이라 이동/정리할 수 없습니다: {}",
                        err
                    ));
                }
                return Err(format!("원본 파일을 열 수 없습니다: {}", err));
            }
        }
    }
    let (src_file, src_id) = src_file_opt.ok_or_else(|| {
        format!(
            "원본 파일이 다른 프로그램에서 사용 중이라 이동/정리할 수 없습니다: {}",
            last_open_err.map(|e| e.to_string()).unwrap_or_default()
        )
    })?;

    if let Some(exp) = expected_identity {
        if !src_id.matches_expected(exp, match_object_id_only) {
            return Err(format!(
                "대상 파일이 외부에서 변경되었거나 다른 파일로 교체되었습니다.\n{}",
                source_path.display()
            ));
        }
    }

    let src_info = win_file_info_from_handle(&src_file)?;
    Ok((src_file, src_info, src_id))
}

#[cfg(all(windows, test))]
fn open_locked_source_for_same_volume_move(
    source_path: &Path,
    expected_identity: Option<&FileIdentity>,
) -> Result<(fs::File, windows::Win32::Storage::FileSystem::BY_HANDLE_FILE_INFORMATION, FileIdentity), String> {
    open_locked_source_for_same_volume_move_with_mode(source_path, expected_identity, false)
}

#[cfg(windows)]
fn upgrade_handle_for_cross_volume_with_hook<F>(
    src_file: fs::File,
    effective_src: &Path,
    expected_id: &FileIdentity,
    after_drop_hook: F,
) -> Result<(fs::File, windows::Win32::Storage::FileSystem::BY_HANDLE_FILE_INFORMATION, FileIdentity), String>
where
    F: FnOnce() -> Result<(), String>,
{
    use std::os::windows::io::{AsRawHandle, FromRawHandle};
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        ReOpenFile, DELETE, FILE_FLAG_OPEN_REPARSE_POINT, FILE_READ_DATA, FILE_READ_EA,
        FILE_SHARE_MODE, FILE_SHARE_READ, FILE_WRITE_ATTRIBUTES,
    };

    const FILE_READ_ATTRIBUTES_FLAG: u32 = 0x80;
    const ALL_SHARE: u32 = 1 | 2 | 4;

    let anchor_raw = unsafe {
        ReOpenFile(
            HANDLE(src_file.as_raw_handle()),
            FILE_READ_ATTRIBUTES_FLAG,
            FILE_SHARE_MODE(ALL_SHARE),
            FILE_FLAG_OPEN_REPARSE_POINT,
        )
        .map_err(|e| format!("교차 볼륨 복사를 위한 파일 고정 핸들 열기 실패: {}", io_error_from_win_err(e)))?
    };
    let anchor = unsafe { fs::File::from_raw_handle(anchor_raw.0) };
    let _ = inspect_regular_handle_reparse(&anchor)?;
    drop(src_file);
    after_drop_hook()?;

    let full_access = FILE_READ_DATA.0
        | FILE_READ_EA.0
        | DELETE.0
        | FILE_READ_ATTRIBUTES_FLAG
        | FILE_WRITE_ATTRIBUTES.0;
    let min_access = FILE_READ_DATA.0 | FILE_READ_EA.0 | DELETE.0 | FILE_READ_ATTRIBUTES_FLAG;

    const CROSS_VOLUME_RETRY_ATTEMPTS: usize = 25;
    const CROSS_VOLUME_RETRY_DELAY_MS: u64 = 50;
    let mut upgraded_opt: Option<(fs::File, FileIdentity)> = None;
    let mut last_err: Option<std::io::Error> = None;
    for attempt in 0..CROSS_VOLUME_RETRY_ATTEMPTS {
        let attempt_res = open_regular_file_no_follow(effective_src, full_access, FILE_SHARE_READ.0)
            .or_else(|err| {
                if err.kind() == std::io::ErrorKind::PermissionDenied {
                    open_regular_file_no_follow(effective_src, min_access, FILE_SHARE_READ.0)
                } else {
                    Err(err)
                }
            });

        match attempt_res {
            Ok(pair) => {
                upgraded_opt = Some(pair);
                break;
            }
            Err(err) => {
                if err.raw_os_error() == Some(32) && attempt + 1 < CROSS_VOLUME_RETRY_ATTEMPTS {
                    last_err = Some(err);
                    std::thread::sleep(std::time::Duration::from_millis(CROSS_VOLUME_RETRY_DELAY_MS));
                    continue;
                }
                if err.raw_os_error() == Some(32) {
                    return Err(format!(
                        "원본 파일이 다른 프로그램에서 사용 중이라 이동/정리할 수 없습니다: {}",
                        err
                    ));
                }
                if err.kind() == std::io::ErrorKind::NotFound {
                    return Err(format!(
                        "대상 파일이 외부에서 변경되었거나 다른 파일로 교체되었습니다.\n{}",
                        effective_src.display()
                    ));
                }
                return Err(format!("원본 파일 읽기/삭제 권한 확보 실패: {}", err));
            }
        }
    }
    let (upgraded, upgraded_id) = upgraded_opt.ok_or_else(|| {
        format!(
            "원본 파일이 다른 프로그램에서 사용 중이라 이동/정리할 수 없습니다: {}",
            last_err.map(|e| e.to_string()).unwrap_or_default()
        )
    })?;

    if !upgraded_id.same_file_object(expected_id) || upgraded_id != *expected_id {
        return Err("대상 파일이 외부에서 변경되었거나 다른 파일로 교체되었습니다.".to_string());
    }
    drop(anchor);
    let upgraded_info = win_file_info_from_handle(&upgraded)?;
    Ok((upgraded, upgraded_info, upgraded_id))
}

#[cfg(windows)]
fn upgrade_handle_for_cross_volume(
    src_file: fs::File,
    effective_src: &Path,
    expected_id: &FileIdentity,
) -> Result<(fs::File, windows::Win32::Storage::FileSystem::BY_HANDLE_FILE_INFORMATION, FileIdentity), String> {
    upgrade_handle_for_cross_volume_with_hook(src_file, effective_src, expected_id, || Ok(()))
}

#[cfg(windows)]
fn move_via_staging_from_open_handle<FDel, FPreRb, FCancel>(
    mut src_file: fs::File,
    src_info: windows::Win32::Storage::FileSystem::BY_HANDLE_FILE_INFORMATION,
    src_id: FileIdentity,
    source_path: &Path,
    destination_path: &Path,
    expected_source_dir_identity: Option<&DirIdentity>,
    expected_dest_dir_identity: Option<&DirIdentity>,
    is_primary: bool,
    delete_hook: FDel,
    pre_rollback_hook: FPreRb,
    cancel_hook: FCancel,
) -> Result<FileIdentity, SingleMoveError>
where
    FDel: FnOnce() -> Result<(), String>,
    FPreRb: FnOnce(&Path),
    FCancel: FnOnce() -> Result<(), String>,
{
    use std::os::windows::fs::OpenOptionsExt;
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Storage::FileSystem::{
        SetFileTime, DELETE, FILE_ATTRIBUTE_ARCHIVE, FILE_ATTRIBUTE_ENCRYPTED,
        FILE_ATTRIBUTE_HIDDEN, FILE_ATTRIBUTE_NORMAL, FILE_ATTRIBUTE_READONLY,
        FILE_ATTRIBUTE_SYSTEM, FILE_SHARE_READ, FILE_WRITE_ATTRIBUTES, FILE_WRITE_DATA,
    };

    if (src_info.dwFileAttributes & FILE_ATTRIBUTE_ENCRYPTED.0) != 0 {
        return Err(SingleMoveError::plain(format!(
            "EFS 암호화 파일은 다른 볼륨으로 이동할 때 암호화 속성을 보존할 수 없어 이동을 중단했습니다.\n{}",
            source_path.display()
        )));
    }

    let initial_ea = file_ea_size(&src_file).map_err(SingleMoveError::plain)?;
    if initial_ea > 0 {
        return Err(SingleMoveError::plain(format!(
            "원본 파일에 NTFS 확장 특성(EA)이 포함되어 있어 다른 볼륨 이동을 중단했습니다.\n{}",
            source_path.display()
        )));
    }

    let dest_folder = destination_path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));

    const FILE_READ_ATTRIBUTES_FLAG: u32 = 0x80;
    let staged_access =
        FILE_WRITE_DATA.0 | DELETE.0 | FILE_WRITE_ATTRIBUTES.0 | FILE_READ_ATTRIBUTES_FLAG;

    let named_staged = Builder::new()
        .prefix(".ps_tmp_")
        .suffix(".tmp")
        .rand_bytes(10)
        .disable_cleanup(true)
        .make_in(dest_folder, |path| {
            fs::OpenOptions::new()
                .write(true)
                .access_mode(staged_access)
                .share_mode(FILE_SHARE_READ.0)
                .create_new(true)
                .open(path)
        })
        .map_err(|e| SingleMoveError::plain(format!("임시 스테이징 파일 생성 실패: {}", e)))?;
    let (mut staged_file, staged_temp_path) = named_staged.into_parts();
    let staged_path = staged_temp_path.to_path_buf();
    drop(staged_temp_path);
    let mut staged_guard = StagedTempFileGuard::new(staged_path.clone());

    let target_supports_ads = volume_supports_named_streams(&staged_file).unwrap_or(false);
    let ads_streams = if target_supports_ads {
        match list_alternate_data_streams(&src_file) {
            Ok(streams) => streams,
            Err(err) => {
                drop(staged_file);
                return Err(SingleMoveError::plain(err));
            }
        }
    } else {
        Vec::new()
    };

    if let Err(err) = std::io::copy(&mut src_file, &mut staged_file) {
        drop(staged_file);
        return Err(SingleMoveError::plain(format!(
            "파일 복사 중 오류가 발생했습니다: {}",
            err
        )));
    }

    let held_src_ads = match copy_alternate_data_streams_with_target_support(
        &src_file,
        &src_id,
        &staged_file,
        &ads_streams,
        target_supports_ads,
    ) {
        Ok(handles) => handles,
        Err(err) => {
            drop(staged_file);
            return Err(SingleMoveError::plain(err));
        }
    };

    if let Err(err) = staged_file.sync_all() {
        drop(held_src_ads);
        drop(staged_file);
        return Err(SingleMoveError::plain(format!(
            "임시 파일 디스크 동기화 실패: {}",
            err
        )));
    }

    if let Err(time_err) = unsafe {
        SetFileTime(
            HANDLE(staged_file.as_raw_handle()),
            Some(&src_info.ftCreationTime),
            Some(&src_info.ftLastAccessTime),
            Some(&src_info.ftLastWriteTime),
        )
    } {
        drop(held_src_ads);
        drop(staged_file);
        return Err(SingleMoveError::plain(format!(
            "대상 파일 시각 보존 실패로 이동을 중단했습니다: {}",
            io_error_from_win_err(time_err)
        )));
    }

    // Commit to final destination using the STILL-OPEN handle (non-overwriting).
    if let Err(err) = rename_handle_no_overwrite(&staged_file, destination_path) {
        drop(held_src_ads);
        drop(staged_file);
        if is_overwrite_collision_error(&err) {
            return Err(SingleMoveError::plain(format!(
                "같은 이름의 파일 또는 폴더가 있습니다.\n{}",
                destination_path.display()
            )));
        }
        return Err(SingleMoveError::plain(format!(
            "대상 파일 확정 중 오류가 발생했습니다: {}",
            err
        )));
    }
    staged_guard.disarm();

    let full_preservable = src_info.dwFileAttributes
        & (FILE_ATTRIBUTE_READONLY.0
            | FILE_ATTRIBUTE_HIDDEN.0
            | FILE_ATTRIBUTE_SYSTEM.0
            | FILE_ATTRIBUTE_ARCHIVE.0);
    let final_attrs = if full_preservable == 0 {
        FILE_ATTRIBUTE_NORMAL.0
    } else {
        full_preservable
    };
    if let Err(attr_err) = set_readonly_attr_on_handle(&staged_file, final_attrs) {
        drop(held_src_ads);
        let rb_res = delete_via_open_handle(&staged_file, 0, true);
        drop(staged_file);
        return match rb_res {
            Ok(_) => Err(SingleMoveError::plain(format!(
                "대상 파일 속성 보존 실패로 이동을 중단했습니다: {}",
                attr_err
            ))),
            Err(rb_err) => Err(SingleMoveError {
                message: format!(
                    "대상 파일 속성 보존 실패 ({}) 및 대상 복사본 롤백 실패 ({}): {}",
                    attr_err,
                    rb_err,
                    destination_path.display()
                ),
                orphaned_dest: Some(MovedFileItem {
                    source_path: clean_path_string(source_path),
                    dest_path: clean_path_string(destination_path),
                    identity: FileIdentity::default(),
                    is_primary,
                    orphaned_copy: true,
                    preserved_source_identity: Some(src_id.clone()),
                    source_dir_identity: expected_source_dir_identity.cloned(),
                    dest_dir_identity: expected_dest_dir_identity.cloned(),
                    manual_recovery_only: true,
                }),
            }),
        };
    }

    let pre_ro_identity = match file_identity_from_handle(&staged_file) {
        Ok(id) => id,
        Err(id_err) => {
            drop(held_src_ads);
            return match delete_via_open_handle(&staged_file, final_attrs, true) {
                Ok(_) => {
                    drop(staged_file);
                    Err(SingleMoveError::plain(format!(
                        "이동된 대상 파일의 ID 확인에 실패해 이동을 취소했습니다: {}",
                        id_err
                    )))
                }
                Err(rb_err) => {
                    drop(staged_file);
                    Err(SingleMoveError {
                        message: format!(
                            "대상 파일 ID 확인 실패 ({}) 및 대상 복사본 롤백 실패 ({}): {}",
                            id_err,
                            rb_err,
                            destination_path.display()
                        ),
                        orphaned_dest: Some(MovedFileItem {
                            source_path: clean_path_string(source_path),
                            dest_path: clean_path_string(destination_path),
                            identity: FileIdentity::default(),
                            is_primary,
                            orphaned_copy: true,
                            preserved_source_identity: Some(src_id.clone()),
                            source_dir_identity: expected_source_dir_identity.cloned(),
                            dest_dir_identity: expected_dest_dir_identity.cloned(),
                            manual_recovery_only: true,
                        }),
                    })
                }
            };
        }
    };

    // Pre-DeletePending ADS/EA check before marking source for deletion.
    let pre_ea = file_ea_size(&src_file);
    let pre_streams_changed = if target_supports_ads {
        list_alternate_data_streams(&src_file)
            .as_ref()
            .map(|v| v != &ads_streams)
            .unwrap_or(true)
    } else {
        false
    };
    let pre_metadata_changed = pre_streams_changed || pre_ea.map(|sz| sz > 0).unwrap_or(true);
    if pre_metadata_changed {
        drop(held_src_ads);
        return match delete_via_open_handle(&staged_file, final_attrs, true) {
            Ok(_) => {
                drop(staged_file);
                Err(SingleMoveError::plain(
                    "이동 중 원본 파일의 대체 데이터 스트림 또는 확장 특성이 변경되어 이동을 중단했습니다."
                        .to_string(),
                ))
            }
            Err(rb_err) => {
                drop(staged_file);
                Err(SingleMoveError {
                    message: format!(
                        "이동 중 원본 파일 메타데이터 변경으로 중단했으나 대상 복사본 롤백에 실패했습니다 ({}): {}",
                        rb_err,
                        destination_path.display()
                    ),
                    orphaned_dest: Some(MovedFileItem {
                        source_path: clean_path_string(source_path),
                        dest_path: clean_path_string(destination_path),
                        identity: pre_ro_identity,
                        is_primary,
                        orphaned_copy: true,
                        preserved_source_identity: Some(src_id.clone()),
                        source_dir_identity: expected_source_dir_identity.cloned(),
                        dest_dir_identity: expected_dest_dir_identity.cloned(),
                        manual_recovery_only: false,
                    }),
                })
            }
        };
    }

    // Mark source deleted while keeping `staged_file` + `held_src_ads` open.
    let delete_res = delete_hook().and_then(|()| {
        delete_via_open_handle(&src_file, src_info.dwFileAttributes, false)
    });
    let delete_mode = match delete_res {
        Ok(mode) => mode,
        Err(src_err) => {
            pre_rollback_hook(destination_path);
            drop(held_src_ads);
            return match delete_via_open_handle(&staged_file, final_attrs, true) {
                Ok(_) => {
                    drop(staged_file);
                    Err(SingleMoveError::plain(format!(
                        "원본 파일 정리 중 오류가 발생했습니다: {}",
                        src_err
                    )))
                }
                Err(rb_err) => {
                    drop(staged_file);
                    Err(SingleMoveError {
                        message: format!(
                            "원본 파일 정리 실패 ({}) 및 대상 복사본 롤백 실패 ({}): {}",
                            src_err,
                            rb_err,
                            destination_path.display()
                        ),
                        orphaned_dest: Some(MovedFileItem {
                            source_path: clean_path_string(source_path),
                            dest_path: clean_path_string(destination_path),
                            identity: pre_ro_identity,
                            is_primary,
                            orphaned_copy: true,
                            preserved_source_identity: Some(src_id),
                            source_dir_identity: expected_source_dir_identity.cloned(),
                            dest_dir_identity: expected_dest_dir_identity.cloned(),
                            manual_recovery_only: false,
                        }),
                    })
                }
            };
        }
    };

    // Re-verify ADS/EA AFTER DeletePending so no writer could have added/modified streams before unlink lock took effect.
    let ea_after = file_ea_size(&src_file);
    let streams_changed = if target_supports_ads {
        list_alternate_data_streams(&src_file)
            .as_ref()
            .map(|v| v != &ads_streams)
            .unwrap_or(true)
    } else {
        false
    };
    let metadata_changed = streams_changed || ea_after.map(|sz| sz > 0).unwrap_or(true);
    if metadata_changed {
        let cancel_res = cancel_hook()
            .and_then(|()| cancel_delete_via_open_handle(&src_file, delete_mode, src_info.dwFileAttributes));
        match cancel_res {
            Ok(()) => {
                drop(held_src_ads);
                let rb_res = delete_via_open_handle(&staged_file, final_attrs, true);
                drop(staged_file);
                let (reason, orphaned_dest) = match rb_res {
                    Ok(_) => (
                        "이동 중 원본 파일의 대체 데이터 스트림 또는 확장 특성이 변경되어 이동을 중단했습니다."
                            .to_string(),
                        None,
                    ),
                    Err(rb_err) => (
                        format!(
                            "이동 중 원본 파일 메타데이터가 변경되어 중단했으나 대상 복사본 롤백에 실패했습니다 ({}): {}",
                            rb_err,
                            destination_path.display()
                        ),
                        Some(MovedFileItem {
                            source_path: clean_path_string(source_path),
                            dest_path: clean_path_string(destination_path),
                            identity: pre_ro_identity,
                            is_primary,
                            orphaned_copy: true,
                            preserved_source_identity: Some(src_id),
                            source_dir_identity: expected_source_dir_identity.cloned(),
                            dest_dir_identity: expected_dest_dir_identity.cloned(),
                            manual_recovery_only: false,
                        }),
                    ),
                };
                return Err(SingleMoveError {
                    message: reason,
                    orphaned_dest,
                });
            }
            Err(cancel_err) => {
                // Keep staged_file alive when source remains DeletePending so neither copy is destroyed;
                // never report Ok or allow automatic deletion without explicit user review.
                drop(held_src_ads);
                drop(src_file);
                drop(staged_file);
                return Err(SingleMoveError {
                    message: format!(
                        "이동 중 원본 파일 메타데이터(ADS/EA)가 변경되어 삭제 취소를 시도했으나 실패했습니다 ({}). 데이터 유실 방지를 위해 대상 복사본을 보존했으나 늦게 추가된 메타데이터가 누락되었을 수 있습니다: {}",
                        cancel_err,
                        destination_path.display()
                    ),
                    orphaned_dest: Some(MovedFileItem {
                        source_path: clean_path_string(source_path),
                        dest_path: clean_path_string(destination_path),
                        identity: pre_ro_identity,
                        is_primary,
                        orphaned_copy: false,
                        preserved_source_identity: None,
                        source_dir_identity: expected_source_dir_identity.cloned(),
                        dest_dir_identity: expected_dest_dir_identity.cloned(),
                        manual_recovery_only: true,
                    }),
                });
            }
        }
    }

    // Finalize source unlink FIRST while `staged_file` still guards destination.
    drop(held_src_ads);
    drop(src_file);
    drop(staged_file);
    Ok(pre_ro_identity)
}

#[cfg(test)]
pub(crate) fn move_via_staging_with_all_hooks_checked<FDel, FPreRb, FCancel>(
    source_path: &Path,
    destination_path: &Path,
    expected_identity: Option<&FileIdentity>,
    is_primary: bool,
    delete_hook: FDel,
    pre_rollback_hook: FPreRb,
    cancel_hook: FCancel,
) -> Result<FileIdentity, SingleMoveError>
where
    FDel: FnOnce() -> Result<(), String>,
    FPreRb: FnOnce(&Path),
    FCancel: FnOnce() -> Result<(), String>,
{
    validate_move_endpoints(source_path, destination_path).map_err(SingleMoveError::plain)?;

    #[cfg(windows)]
    {
        let (locked_src, _locked_info, locked_id) =
            open_locked_source_for_same_volume_move(source_path, expected_identity)
                .map_err(SingleMoveError::plain)?;
        let (src_file, src_info, src_id) =
            upgrade_handle_for_cross_volume(locked_src, source_path, &locked_id)
                .map_err(SingleMoveError::plain)?;
        move_via_staging_from_open_handle(
            src_file,
            src_info,
            src_id,
            source_path,
            destination_path,
            None,
            None,
            is_primary,
            delete_hook,
            pre_rollback_hook,
            cancel_hook,
        )
    }

    #[cfg(not(windows))]
    {
        let _ = (delete_hook, pre_rollback_hook, cancel_hook);
        let src_id =
            file_identity_from_path_no_follow(source_path).map_err(SingleMoveError::plain)?;
        if let Some(exp) = expected_identity {
            if src_id != *exp {
                return Err(SingleMoveError::plain(format!(
                    "대상 파일이 외부에서 변경되었거나 다른 파일로 교체되었습니다.\n{}",
                    source_path.display()
                )));
            }
        }
        let dest_folder = destination_path
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or_else(|| Path::new("."));
        let named_staged = Builder::new()
            .prefix(".ps_tmp_")
            .suffix(".tmp")
            .rand_bytes(10)
            .disable_cleanup(true)
            .make_in(dest_folder, |path| {
                fs::OpenOptions::new()
                    .write(true)
                    .create_new(true)
                    .open(path)
            })
            .map_err(|e| SingleMoveError::plain(format!("임시 스테이징 파일 생성 실패: {}", e)))?;
        let (staged_handle, staged_temp_path) = named_staged.into_parts();
        drop(staged_handle);
        let staged_path = staged_temp_path.to_path_buf();
        drop(staged_temp_path);
        let mut staged_guard = StagedTempFileGuard::new(staged_path.clone());

        if let Err(err) = fs::copy(source_path, &staged_path) {
            return Err(SingleMoveError::plain(format!(
                "파일 복사 중 오류가 발생했습니다: {}",
                err
            )));
        }
        if let Err(err) = rename_no_overwrite(&staged_path, destination_path) {
            if is_overwrite_collision_error(&err) {
                return Err(SingleMoveError::plain(format!(
                    "같은 이름의 파일 또는 폴더가 있습니다.\n{}",
                    destination_path.display()
                )));
            }
            return Err(SingleMoveError::plain(format!(
                "대상 파일 확정 중 오류가 발생했습니다: {}",
                err
            )));
        }
        staged_guard.disarm();
        let staged_identity =
            file_identity_from_path_no_follow(destination_path).map_err(SingleMoveError::plain)?;
        if let Err(err) = fs::remove_file(source_path) {
            clear_readonly_if_needed(destination_path);
            let rb = fs::remove_file(destination_path);
            return match rb {
                Ok(()) => Err(SingleMoveError::plain(format!(
                    "원본 파일 정리 중 오류가 발생했습니다: {}",
                    err
                ))),
                Err(rb_err) => Err(SingleMoveError {
                    message: format!(
                        "원본 파일 정리 실패 ({}) 및 대상 복사본 롤백 실패 ({})",
                        err, rb_err
                    ),
                    orphaned_dest: Some(MovedFileItem {
                        source_path: clean_path_string(source_path),
                        dest_path: clean_path_string(destination_path),
                        identity: staged_identity,
                        is_primary,
                        orphaned_copy: true,
                        preserved_source_identity: Some(src_id),
                        source_dir_identity: None,
                        dest_dir_identity: None,
                        manual_recovery_only: false,
                    }),
                }),
            };
        }
        Ok(staged_identity)
    }
}

#[cfg(test)]
pub(crate) fn move_via_staging_with_hooks_checked<FDel, FPreRb>(
    source_path: &Path,
    destination_path: &Path,
    expected_identity: Option<&FileIdentity>,
    is_primary: bool,
    delete_hook: FDel,
    pre_rollback_hook: FPreRb,
) -> Result<FileIdentity, SingleMoveError>
where
    FDel: FnOnce() -> Result<(), String>,
    FPreRb: FnOnce(&Path),
{
    move_via_staging_with_all_hooks_checked(
        source_path,
        destination_path,
        expected_identity,
        is_primary,
        delete_hook,
        pre_rollback_hook,
        || Ok(()),
    )
}

#[cfg(test)]
pub(crate) fn move_via_staging_with_hooks<FDel, FPreRb>(
    source_path: &Path,
    destination_path: &Path,
    delete_hook: FDel,
    pre_rollback_hook: FPreRb,
) -> Result<FileIdentity, String>
where
    FDel: FnOnce() -> Result<(), String>,
    FPreRb: FnOnce(&Path),
{
    move_via_staging_with_hooks_checked(
        source_path,
        destination_path,
        None,
        true,
        delete_hook,
        pre_rollback_hook,
    )
    .map_err(|e| e.message)
}

#[cfg(test)]
pub(crate) fn move_via_staging(
    source_path: &Path,
    destination_path: &Path,
) -> Result<FileIdentity, String> {
    move_via_staging_with_hooks(source_path, destination_path, || Ok(()), |_| {})
}

pub fn move_without_overwrite_with_match_mode(
    source_path: &Path,
    destination_path: &Path,
    expected_identity: Option<&FileIdentity>,
    is_primary: bool,
    expected_source_dir_identity: Option<&DirIdentity>,
    expected_dest_dir_identity: Option<&DirIdentity>,
    match_object_id_only: bool,
) -> Result<FileIdentity, SingleMoveError> {
    let (_pinned_src_guard, effective_src) = match expected_source_dir_identity {
        Some(dir_id) => {
            let (guard, pinned_path) =
                pin_verified_parent(source_path, dir_id).map_err(SingleMoveError::plain)?;
            (Some(guard), pinned_path)
        }
        None => (None, source_path.to_path_buf()),
    };
    let (_pinned_dest_guard, effective_dest) = match expected_dest_dir_identity {
        Some(dir_id) => {
            let (guard, pinned_path) =
                pin_verified_parent(destination_path, dir_id).map_err(SingleMoveError::plain)?;
            (Some(guard), pinned_path)
        }
        None => (None, destination_path.to_path_buf()),
    };

    validate_move_endpoints(&effective_src, &effective_dest).map_err(SingleMoveError::plain)?;

    #[cfg(windows)]
    {
        let (src_file, _src_info, src_id) = open_locked_source_for_same_volume_move_with_mode(
            &effective_src,
            expected_identity,
            match_object_id_only,
        )
        .map_err(SingleMoveError::plain)?;

        match rename_handle_no_overwrite(&src_file, &effective_dest) {
            Ok(()) => {
                let final_id = match file_identity_from_handle(&src_file) {
                    Ok(id) => id,
                    Err(id_err) => {
                        let rb_res = rename_handle_no_overwrite(&src_file, &effective_src);
                        drop(src_file);
                        return match rb_res {
                            Ok(()) => Err(SingleMoveError::plain(format!(
                                "이동 후 파일 ID 확인에 실패해 이동을 취소했습니다: {}",
                                id_err
                            ))),
                            Err(rb_err) => Err(SingleMoveError {
                                message: format!(
                                    "이동 후 파일 ID 확인 실패 ({}) 및 원위치 복구 실패 ({}): {}",
                                    id_err,
                                    rb_err,
                                    effective_dest.display()
                                ),
                                orphaned_dest: Some(MovedFileItem {
                                    source_path: clean_path_string(&effective_src),
                                    dest_path: clean_path_string(&effective_dest),
                                    identity: FileIdentity::default(),
                                    is_primary,
                                    orphaned_copy: false,
                                    preserved_source_identity: None,
                                    source_dir_identity: expected_source_dir_identity.cloned(),
                                    dest_dir_identity: expected_dest_dir_identity.cloned(),
                                    manual_recovery_only: true,
                                }),
                            }),
                        };
                    }
                };
                drop(src_file);
                Ok(final_id)
            }
            Err(err) => {
                if is_overwrite_collision_error(&err) {
                    return Err(SingleMoveError::plain(format!(
                        "같은 이름의 파일 또는 폴더가 있습니다.\n{}",
                        effective_dest.display()
                    )));
                }
                let raw = err.raw_os_error();
                let is_cross_device = err.kind() == std::io::ErrorKind::CrossesDevices
                    || raw == Some(17)
                    || raw == Some(18);
                if is_cross_device {
                    let (upgraded_file, upgraded_info, upgraded_id) =
                        upgrade_handle_for_cross_volume(src_file, &effective_src, &src_id)
                            .map_err(SingleMoveError::plain)?;
                    return move_via_staging_from_open_handle(
                        upgraded_file,
                        upgraded_info,
                        upgraded_id,
                        &effective_src,
                        &effective_dest,
                        expected_source_dir_identity,
                        expected_dest_dir_identity,
                        is_primary,
                        || Ok(()),
                        |_| {},
                        || Ok(()),
                    );
                }
                Err(SingleMoveError::plain(format!(
                    "파일 이동 중 오류가 발생했습니다: {}",
                    err
                )))
            }
        }
    }

    #[cfg(not(windows))]
    {
        let pre_identity =
            file_identity_from_path_no_follow(&effective_src).map_err(SingleMoveError::plain)?;
        if let Some(exp) = expected_identity {
            if !pre_identity.matches_expected(exp, match_object_id_only) {
                return Err(SingleMoveError::plain(format!(
                    "대상 파일이 외부에서 변경되었거나 다른 파일로 교체되었습니다.\n{}",
                    effective_src.display()
                )));
            }
        }
        match rename_no_overwrite(&effective_src, &effective_dest) {
            Ok(()) => Ok(file_identity_from_path_no_follow(&effective_dest).unwrap_or(pre_identity)),
            Err(err) => {
                if is_overwrite_collision_error(&err) {
                    return Err(SingleMoveError::plain(format!(
                        "같은 이름의 파일 또는 폴더가 있습니다.\n{}",
                        effective_dest.display()
                    )));
                }
                let raw = err.raw_os_error();
                let is_cross_device = err.kind() == std::io::ErrorKind::CrossesDevices
                    || raw == Some(17)
                    || raw == Some(18);
                if is_cross_device {
                    return move_via_staging_with_hooks_checked(
                        &effective_src,
                        &effective_dest,
                        expected_identity,
                        is_primary,
                        || Ok(()),
                        |_| {},
                    );
                }
                Err(SingleMoveError::plain(format!(
                    "파일 이동 중 오류가 발생했습니다: {}",
                    err
                )))
            }
        }
    }
}

pub fn move_without_overwrite_checked(
    source_path: &Path,
    destination_path: &Path,
    expected_identity: Option<&FileIdentity>,
    is_primary: bool,
    expected_source_dir_identity: Option<&DirIdentity>,
    expected_dest_dir_identity: Option<&DirIdentity>,
) -> Result<FileIdentity, SingleMoveError> {
    move_without_overwrite_with_match_mode(
        source_path,
        destination_path,
        expected_identity,
        is_primary,
        expected_source_dir_identity,
        expected_dest_dir_identity,
        false,
    )
}

pub fn move_without_overwrite_for_undo(
    source_path: &Path,
    destination_path: &Path,
    expected_identity: Option<&FileIdentity>,
    is_primary: bool,
    expected_source_dir_identity: Option<&DirIdentity>,
    expected_dest_dir_identity: Option<&DirIdentity>,
) -> Result<FileIdentity, SingleMoveError> {
    move_without_overwrite_with_match_mode(
        source_path,
        destination_path,
        expected_identity,
        is_primary,
        expected_source_dir_identity,
        expected_dest_dir_identity,
        true,
    )
}

pub fn move_without_overwrite(
    source_path: &Path,
    destination_path: &Path,
) -> Result<FileIdentity, String> {
    move_without_overwrite_checked(source_path, destination_path, None, true, None, None)
        .map_err(|e| e.message)
}

pub(crate) fn move_bundle_entries_with_mover<F>(
    entries: &[BundleMoveEntry],
    mut mover: F,
) -> Result<Vec<MovedFileItem>, BundleMoveError>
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
    if entries.is_empty() {
        return Ok(Vec::new());
    }

    let mut seen_dests = HashSet::new();
    for entry in entries {
        match file_identity_from_path_no_follow(&entry.source_path) {
            Ok(cur_id) => {
                if let Some(ref exp) = entry.expected_identity {
                    if !cur_id.matches_expected(exp, entry.match_object_id_only) {
                        return Err(BundleMoveError {
                            message: format!(
                                "대상 파일이 외부에서 변경되었거나 다른 파일로 교체되었습니다.\n{}",
                                entry.source_path.display()
                            ),
                            unrecovered_items: Vec::new(),
                            rolled_back_items: Vec::new(),
                            failed_entry: None,
                            unattempted_entries: entries.to_vec(),
                        });
                    }
                }
            }
            Err(err) => {
                return Err(BundleMoveError {
                    message: err,
                    unrecovered_items: Vec::new(),
                    rolled_back_items: Vec::new(),
                    failed_entry: None,
                    unattempted_entries: entries.to_vec(),
                });
            }
        }

        if let Some(ref exp_src_dir) = entry.expected_source_dir_identity {
            let Some(parent) = entry.source_path.parent() else {
                return Err(BundleMoveError {
                    message: "원본 상위 폴더가 없습니다.".to_string(),
                    unrecovered_items: Vec::new(),
                    rolled_back_items: Vec::new(),
                    failed_entry: None,
                    unattempted_entries: entries.to_vec(),
                });
            };
            match dir_identity_from_path(parent) {
                Ok(cur_dir) if cur_dir.same_dir_object(exp_src_dir) => {}
                Ok(_) => {
                    return Err(BundleMoveError {
                        message: format!(
                            "원래 폴더가 삭제되었거나 다른 폴더로 교체되어 작업을 중단했습니다.\n{}",
                            parent.display()
                        ),
                        unrecovered_items: Vec::new(),
                        rolled_back_items: Vec::new(),
                        failed_entry: None,
                        unattempted_entries: entries.to_vec(),
                    });
                }
                Err(dir_err) => {
                    return Err(BundleMoveError {
                        message: dir_err,
                        unrecovered_items: Vec::new(),
                        rolled_back_items: Vec::new(),
                        failed_entry: None,
                        unattempted_entries: entries.to_vec(),
                    });
                }
            }
        }

        if let Some(ref exp_dir) = entry.expected_dest_dir_identity {
            let Some(parent) = entry.dest_path.parent() else {
                return Err(BundleMoveError {
                    message: "복원할 대상 상위 폴더가 없습니다.".to_string(),
                    unrecovered_items: Vec::new(),
                    rolled_back_items: Vec::new(),
                    failed_entry: None,
                    unattempted_entries: entries.to_vec(),
                });
            };
            match dir_identity_from_path(parent) {
                Ok(cur_dir) if cur_dir.same_dir_object(exp_dir) => {}
                Ok(_) => {
                    return Err(BundleMoveError {
                        message: format!(
                            "원래 폴더가 삭제되었거나 다른 폴더로 교체되어 작업을 중단했습니다.\n{}",
                            parent.display()
                        ),
                        unrecovered_items: Vec::new(),
                        rolled_back_items: Vec::new(),
                        failed_entry: None,
                        unattempted_entries: entries.to_vec(),
                    });
                }
                Err(dir_err) => {
                    return Err(BundleMoveError {
                        message: dir_err,
                        unrecovered_items: Vec::new(),
                        rolled_back_items: Vec::new(),
                        failed_entry: None,
                        unattempted_entries: entries.to_vec(),
                    });
                }
            }
        }

        let abs_dest = clean_path_string(&absolute_lexical_path(&entry.dest_path));
        let norm_dest = if cfg!(windows) {
            abs_dest.to_ascii_lowercase()
        } else {
            abs_dest
        };
        if !seen_dests.insert(norm_dest) || fs::symlink_metadata(&entry.dest_path).is_ok() {
            return Err(BundleMoveError {
                message: format!(
                    "같은 이름의 파일 또는 폴더가 있습니다.\n{}",
                    entry.dest_path.display()
                ),
                unrecovered_items: Vec::new(),
                rolled_back_items: Vec::new(),
                failed_entry: None,
                unattempted_entries: entries.to_vec(),
            });
        }
    }

    let mut moved: Vec<MovedFileItem> = Vec::with_capacity(entries.len());
    for (idx, entry) in entries.iter().enumerate() {
        match mover(
            &entry.source_path,
            &entry.dest_path,
            entry.expected_identity.as_ref(),
            entry.is_primary,
            entry.expected_source_dir_identity.as_ref(),
            entry.expected_dest_dir_identity.as_ref(),
        ) {
            Ok(identity) => {
                moved.push(MovedFileItem {
                    source_path: clean_path_string(&entry.source_path),
                    dest_path: clean_path_string(&entry.dest_path),
                    identity,
                    is_primary: entry.is_primary,
                    orphaned_copy: false,
                    preserved_source_identity: None,
                    source_dir_identity: entry.expected_source_dir_identity.clone(),
                    dest_dir_identity: entry.expected_dest_dir_identity.clone(),
                    manual_recovery_only: false,
                });
            }
            Err(single_err) => {
                let mut unrecovered_items = Vec::new();
                let mut rolled_back_items = Vec::new();
                let mut rollback_errors = Vec::new();
                let mut failed_moved_to_manual = false;
                if let Some(mut orphan) = single_err.orphaned_dest {
                    if orphan.source_dir_identity.is_none() {
                        orphan.source_dir_identity = entry.expected_source_dir_identity.clone();
                    }
                    if orphan.dest_dir_identity.is_none() {
                        orphan.dest_dir_identity = entry.expected_dest_dir_identity.clone();
                    }
                    if orphan.manual_recovery_only {
                        failed_moved_to_manual = true;
                    }
                    unrecovered_items.push(orphan);
                }
                for item in moved.into_iter().rev() {
                    let dst_p = Path::new(&item.dest_path);
                    let src_p = Path::new(&item.source_path);
                    match mover(
                        dst_p,
                        src_p,
                        Some(&item.identity),
                        item.is_primary,
                        item.dest_dir_identity.as_ref(),
                        item.source_dir_identity.as_ref(),
                    ) {
                        Ok(rb_new_id) => {
                            rolled_back_items.push(MovedFileItem {
                                source_path: item.dest_path,
                                dest_path: item.source_path,
                                identity: rb_new_id,
                                is_primary: item.is_primary,
                                orphaned_copy: false,
                                preserved_source_identity: None,
                                source_dir_identity: item.dest_dir_identity,
                                dest_dir_identity: item.source_dir_identity,
                                manual_recovery_only: false,
                            });
                        }
                        Err(rb_err) => {
                            rollback_errors.push(format!("{}: {}", item.dest_path, rb_err.message));
                            if let Some(mut rb_orphan) = rb_err.orphaned_dest {
                                if rb_orphan.source_dir_identity.is_none() {
                                    rb_orphan.source_dir_identity = item.dest_dir_identity.clone();
                                }
                                if rb_orphan.dest_dir_identity.is_none() {
                                    rb_orphan.dest_dir_identity = item.source_dir_identity.clone();
                                }
                                if !rb_orphan.manual_recovery_only {
                                    unrecovered_items.push(item);
                                }
                                unrecovered_items.push(rb_orphan);
                            } else {
                                unrecovered_items.push(item);
                            }
                        }
                    }
                }
                let message = if rollback_errors.is_empty() {
                    single_err.message
                } else {
                    format!(
                        "{}\n\n[원상 복구 실패] 일부 이미 이동된 파일이 대상 폴더에 남아 있습니다:\n{}",
                        single_err.message,
                        rollback_errors.join("\n")
                    )
                };
                return Err(BundleMoveError {
                    message,
                    unrecovered_items,
                    rolled_back_items,
                    failed_entry: if failed_moved_to_manual {
                        None
                    } else {
                        Some(entry.clone())
                    },
                    unattempted_entries: entries[idx + 1..].to_vec(),
                });
            }
        }
    }
    Ok(moved)
}

pub fn move_bundle_entries_without_overwrite(
    entries: &[BundleMoveEntry],
) -> Result<Vec<MovedFileItem>, BundleMoveError> {
    move_bundle_entries_with_mover(entries, move_without_overwrite_checked)
}

pub fn move_bundle_without_overwrite(
    pairs: &[(PathBuf, PathBuf)],
) -> Result<Vec<MovedFileItem>, BundleMoveError> {
    let entries: Vec<BundleMoveEntry> = pairs
        .iter()
        .enumerate()
        .map(|(idx, (s, d))| BundleMoveEntry {
            source_path: s.clone(),
            dest_path: d.clone(),
            expected_identity: None,
            is_primary: idx == 0,
            expected_source_dir_identity: None,
            expected_dest_dir_identity: None,
            match_object_id_only: false,
        })
        .collect();
    move_bundle_entries_without_overwrite(&entries)
}

pub fn apply_preset_subfolders_checked(
    source_folder: &Path,
    folder_names: &[String],
    expected_dir_id: Option<&DirIdentity>,
) -> Result<(HashMap<u8, String>, usize, usize), String> {
    let (_pinned_guard, pinned_root) = match expected_dir_id {
        Some(exp_id) => {
            let (guard, root) = pin_verified_dir(source_folder, exp_id)?;
            (Some(guard), root)
        }
        None => {
            if !source_folder.is_dir() {
                return Err("유효한 원본 폴더가 없습니다.".to_string());
            }
            (None, source_folder.to_path_buf())
        }
    };

    let mut slots = HashMap::new();
    let mut created = 0usize;
    let mut reused = 0usize;

    for (idx, raw_name) in folder_names.iter().take(9).enumerate() {
        let name = validate_folder_name(raw_name)?;
        let target = pinned_root.join(&name);
        if target.exists() {
            if !target.is_dir() {
                return Err(format!(
                    "같은 이름의 파일이 있어 폴더를 연결할 수 없습니다: {}",
                    target.display()
                ));
            }
            reused += 1;
        } else {
            fs::create_dir_all(&target)
                .map_err(|e| format!("하위 폴더 생성 실패 ({}): {}", name, e))?;
            created += 1;
        }
        slots.insert((idx + 1) as u8, clean_path_string(&target));
    }

    Ok((slots, created, reused))
}

pub fn apply_preset_subfolders(
    source_folder: &Path,
    folder_names: &[String],
) -> Result<(HashMap<u8, String>, usize, usize), String> {
    apply_preset_subfolders_checked(source_folder, folder_names, None)
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn natural_sort_is_case_insensitive_and_numeric() {
        let mut names = vec![
            "IMG_10.jpg".to_string(),
            "img_2.jpg".to_string(),
            "IMG_1.jpg".to_string(),
            "a_02.jpg".to_string(),
            "A_2.jpg".to_string(),
        ];
        names.sort_by_cached_key(|n| natural_sort_key(n));
        assert_eq!(names, vec!["A_2.jpg", "a_02.jpg", "IMG_1.jpg", "img_2.jpg", "IMG_10.jpg"]);
    }

    #[test]
    fn folder_validation_and_preset_parsing() {
        assert_eq!(validate_folder_name("  베스트  ").unwrap(), "베스트");
        assert!(validate_folder_name("CON").is_err());
        assert!(validate_folder_name("lpt1.txt").is_err());
        assert!(validate_folder_name("bad:name").is_err());
        assert!(validate_folder_name("trailing.").is_err());

        let parsed = parse_preset_folder_names("무대, 인물\n단체").unwrap();
        assert_eq!(parsed, vec!["무대", "인물", "단체"]);
        assert!(parse_preset_folder_names("a, A").is_err());
    }

    #[test]
    fn move_without_overwrite_blocks_collisions_and_restores() {
        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        let src_file = src_dir.join("p1.jpg");
        let dst_file = dst_dir.join("p1.jpg");
        fs::write(&src_file, b"original").unwrap();
        fs::write(&dst_file, b"existing").unwrap();

        assert!(move_without_overwrite(&src_file, &dst_file).is_err());
        assert_eq!(fs::read(&src_file).unwrap(), b"original");
        assert_eq!(fs::read(&dst_file).unwrap(), b"existing");

        // Direct OS no-overwrite rename must fail without clobbering existing destination.
        #[cfg(windows)]
        let direct_err = {
            let (f, _) = open_regular_file_no_follow(&src_file, 0x10080, 1).unwrap();
            rename_handle_no_overwrite(&f, &dst_file).unwrap_err()
        };
        #[cfg(not(windows))]
        let direct_err = rename_no_overwrite(&src_file, &dst_file).unwrap_err();
        assert!(is_overwrite_collision_error(&direct_err));
        assert_eq!(fs::read(&src_file).unwrap(), b"original");
        assert_eq!(fs::read(&dst_file).unwrap(), b"existing");

        fs::remove_file(&dst_file).unwrap();
        let moved_id = move_without_overwrite(&src_file, &dst_file).unwrap();
        assert!(!src_file.exists());
        assert_eq!(fs::read(&dst_file).unwrap(), b"original");
        assert_eq!(moved_id.file_size, b"original".len() as u64);

        move_without_overwrite(&dst_file, &src_file).unwrap();
        assert!(src_file.exists());
        assert!(!dst_file.exists());
    }

    #[test]
    fn live_photo_sidecars_badges_and_atomic_bundle_rollback() {
        let tmp = tempdir().unwrap();
        let src = tmp.path().join("src");
        let dst = tmp.path().join("dst");
        fs::create_dir_all(&src).unwrap();
        fs::create_dir_all(&dst).unwrap();

        let main_heic = src.join("IMG_1234.HEIC");
        let sc_mov = src.join("img_1234.mov");
        let sc_aae = src.join("IMG_1234.AAE");
        let solo_mov = src.join("CLIP_9999.MOV");
        fs::write(&main_heic, b"heic").unwrap();
        fs::write(&sc_mov, b"mov").unwrap();
        fs::write(&sc_aae, b"aae").unwrap();
        fs::write(&solo_mov, b"solo").unwrap();

        let listed = list_photo_files(&src).unwrap();
        assert_eq!(listed, vec!["IMG_1234.HEIC", "CLIP_9999.MOV"]);

        let sidecars = find_photo_sidecars(&src, "IMG_1234.HEIC").unwrap();
        assert_eq!(sidecars, vec!["IMG_1234.AAE", "img_1234.mov"]);
        assert!(find_photo_sidecars(&src, "CLIP_9999.MOV").unwrap().is_empty());
        assert_eq!(format_photo_badge_tags("plain.jpg", &[]), "");
        assert_eq!(format_photo_badge_tags("IMG_1234.HEIC", &sidecars), " [LIVE+AAE]");
        assert_eq!(
            format_photo_badge_tags("RAW_01.dng", &["raw_01.mov".to_string()]),
            " [RAW · LIVE]"
        );
        assert_eq!(format_photo_badge_tags("CLIP_9999.MOV", &[]), " [VIDEO]");

        let pairs = vec![
            (main_heic.clone(), dst.join("IMG_1234.HEIC")),
            (sc_mov.clone(), dst.join("img_1234.mov")),
            (sc_aae.clone(), dst.join("IMG_1234.AAE")),
        ];

        // Sidecar collision aborts BEFORE moving the primary photo
        fs::write(dst.join("img_1234.mov"), b"taken").unwrap();
        assert!(move_bundle_without_overwrite(&pairs).is_err());
        assert!(main_heic.exists());
        assert!(!dst.join("IMG_1234.HEIC").exists());
        fs::remove_file(dst.join("img_1234.mov")).unwrap();

        // Clean bundle move + restore
        let moved_items = move_bundle_without_overwrite(&pairs).unwrap();
        assert_eq!(moved_items.len(), 3);
        assert!(!main_heic.exists());
        assert!(!sc_mov.exists());
        assert!(!sc_aae.exists());
        assert!(dst.join("IMG_1234.HEIC").exists());
        assert!(dst.join("img_1234.mov").exists());
        assert!(dst.join("IMG_1234.AAE").exists());
        assert!(solo_mov.exists());
    }

    #[test]
    fn standalone_video_does_not_steal_photo_aae_and_unreadable_dir_errors() {
        let tmp = tempdir().unwrap();
        let src = tmp.path().join("src");
        fs::create_dir_all(&src).unwrap();

        fs::write(src.join("LIVE_100.HEIC"), b"heic").unwrap();
        fs::write(src.join("LIVE_100.MOV"), b"live-mov").unwrap();
        fs::write(src.join("LIVE_100.AAE"), b"live-aae").unwrap();
        fs::write(src.join("LIVE_100.mp4"), b"separate-mp4").unwrap();
        fs::write(src.join("CLIP_200.mp4"), b"mp4").unwrap();
        fs::write(src.join("CLIP_200.mov"), b"mov-same-stem-as-video").unwrap();
        fs::write(src.join("CLIP_300.m4v"), b"m4v").unwrap();
        fs::write(src.join("CLIP_400.webm"), b"webm").unwrap();
        fs::write(src.join("SOLO_500.mp4"), b"solo-mp4").unwrap();
        fs::write(src.join("SOLO_500.AAE"), b"solo-aae").unwrap();
        fs::write(src.join(".hidden.mp4"), b"dotfile").unwrap();

        let mut listed = list_photo_files(&src).unwrap();
        listed.sort();
        assert_eq!(
            listed,
            vec![
                "CLIP_200.mov",
                "CLIP_200.mp4",
                "CLIP_300.m4v",
                "CLIP_400.webm",
                "LIVE_100.HEIC",
                "LIVE_100.mp4",
                "SOLO_500.mp4",
            ]
        );
        assert_eq!(
            find_photo_sidecars(&src, "LIVE_100.HEIC").unwrap(),
            vec!["LIVE_100.AAE", "LIVE_100.MOV"]
        );
        // Standalone MP4 sharing stem with LIVE_100.HEIC must NEVER claim LIVE_100.AAE or .MOV
        assert!(find_photo_sidecars(&src, "LIVE_100.mp4").unwrap().is_empty());
        // Standalone video with no photo sharing stem claims its own .AAE only
        assert_eq!(
            find_photo_sidecars(&src, "SOLO_500.mp4").unwrap(),
            vec!["SOLO_500.AAE"]
        );
        assert!(find_photo_sidecars(&src, "CLIP_200.mp4").unwrap().is_empty());
        assert!(find_photo_sidecars(&src, "CLIP_200.mov").unwrap().is_empty());
        assert_eq!(format_photo_badge_tags("CLIP_400.webm", &[]), " [VIDEO]");
        assert!(find_photo_sidecars(&tmp.path().join("missing_dir"), "x.jpg").is_err());
    }

    #[test]
    fn bundle_mid_failure_rollback_and_unrecovered_error_tracking() {
        let tmp = tempdir().unwrap();
        let src = tmp.path().join("src");
        let dst = tmp.path().join("dst");
        fs::create_dir_all(&src).unwrap();
        fs::create_dir_all(&dst).unwrap();

        let f1 = src.join("IMG_1.HEIC");
        let f2 = src.join("IMG_1.MOV");
        fs::write(&f1, b"heic-data").unwrap();
        fs::write(&f2, b"mov-data").unwrap();
        let entries = vec![
            BundleMoveEntry {
                source_path: f1.clone(),
                dest_path: dst.join("IMG_1.HEIC"),
                expected_identity: None,
                is_primary: true,
                expected_source_dir_identity: None,
                expected_dest_dir_identity: None,
                match_object_id_only: false,
            },
            BundleMoveEntry {
                source_path: f2.clone(),
                dest_path: dst.join("IMG_1.MOV"),
                expected_identity: None,
                is_primary: false,
                expected_source_dir_identity: None,
                expected_dest_dir_identity: None,
                match_object_id_only: false,
            },
        ];

        // Case 1: Second item fails during move, first item rolls back cleanly.
        let err1 = move_bundle_entries_with_mover(&entries, |s, d, exp, is_p, exp_src, exp_dst| {
            if s.file_name().and_then(|n| n.to_str()) == Some("IMG_1.MOV") {
                return Err(SingleMoveError::plain("injected mov failure"));
            }
            move_without_overwrite_checked(s, d, exp, is_p, exp_src, exp_dst)
        })
        .unwrap_err();
        assert!(err1.unrecovered_items.is_empty());
        assert!(f1.exists());
        assert!(f2.exists());
        assert!(!dst.join("IMG_1.HEIC").exists());

        // Case 2: Second item fails AND reverse rollback of first item fails -> unrecovered_items preserves first item + failed_entry.
        let err2 = move_bundle_entries_with_mover(&entries, |s, d, exp, is_p, exp_src, exp_dst| {
            if s.file_name().and_then(|n| n.to_str()) == Some("IMG_1.MOV") {
                return Err(SingleMoveError::plain("injected mov failure"));
            }
            if s.starts_with(&dst) {
                return Err(SingleMoveError::plain("injected rollback failure"));
            }
            move_without_overwrite_checked(s, d, exp, is_p, exp_src, exp_dst)
        })
        .unwrap_err();
        assert_eq!(err2.unrecovered_items.len(), 1);
        assert_eq!(
            Path::new(&err2.unrecovered_items[0].dest_path),
            dst.join("IMG_1.HEIC")
        );
        assert!(err2.message.contains("원상 복구 실패"));
        assert!(err2.failed_entry.is_some());
        assert!(dst.join("IMG_1.HEIC").exists());
        assert!(f2.exists());

        // Case 3: Rollback succeeds with cross-volume-style NEW identity -> rolled_back_items carries the updated identity!
        let f1_at_dst = dst.join("IMG_1.HEIC");
        let f1_id_at_dst = file_identity_from_path_no_follow(&f1_at_dst).unwrap();
        let src_dir_id = dir_identity_from_path(&src).unwrap();
        let dst_dir_id = dir_identity_from_path(&dst).unwrap();
        let roll_entries = vec![
            BundleMoveEntry {
                source_path: f1_at_dst.clone(),
                dest_path: f1.clone(),
                expected_identity: Some(f1_id_at_dst),
                is_primary: true,
                expected_source_dir_identity: Some(dst_dir_id.clone()),
                expected_dest_dir_identity: Some(src_dir_id.clone()),
                match_object_id_only: false,
            },
            BundleMoveEntry {
                source_path: f2.clone(),
                dest_path: dst.join("IMG_1.MOV"),
                expected_identity: None,
                is_primary: false,
                expected_source_dir_identity: Some(src_dir_id.clone()),
                expected_dest_dir_identity: Some(dst_dir_id.clone()),
                match_object_id_only: false,
            },
        ];
        let mut step = 0usize;
        let err3 = move_bundle_entries_with_mover(&roll_entries, |s, d, exp, is_p, exp_src, exp_dst| {
            step += 1;
            if step == 1 {
                // Simulate cross-volume move to src returning new identity
                return move_without_overwrite_checked(s, d, exp, is_p, exp_src, exp_dst);
            }
            if step == 2 {
                return Err(SingleMoveError::plain("mid-flight failure"));
            }
            // Simulate rollback back to dst producing a brand new FileIdentity (copy+delete semantics)
            let _ = move_without_overwrite_checked(s, d, exp, is_p, exp_src, exp_dst)?;
            let actual_bytes = fs::read(d).unwrap();
            let tmp_copy = d.with_extension("recreated");
            fs::write(&tmp_copy, &actual_bytes).unwrap();
            fs::remove_file(d).unwrap();
            fs::rename(&tmp_copy, d).unwrap();
            Ok(file_identity_from_path_no_follow(d).unwrap())
        })
        .unwrap_err();
        assert_eq!(err3.rolled_back_items.len(), 1);
        let actual_id_after_rb = file_identity_from_path_no_follow(&f1_at_dst).unwrap();
        assert_eq!(err3.rolled_back_items[0].identity, actual_id_after_rb);
        assert_eq!(Path::new(&err3.rolled_back_items[0].dest_path), f1_at_dst);
        assert_eq!(
            err3.rolled_back_items[0].source_dir_identity.as_ref(),
            Some(&src_dir_id)
        );
        assert_eq!(
            err3.rolled_back_items[0].dest_dir_identity.as_ref(),
            Some(&dst_dir_id)
        );
        assert!(err3.failed_entry.is_some());

        // Case 4: Bundle rollback refuses if source directory was replaced mid-flight before rollback runs!
        let f1_id_now = file_identity_from_path_no_follow(&f1_at_dst).unwrap();
        let rb_src_entries = vec![
            BundleMoveEntry {
                source_path: f1_at_dst.clone(),
                dest_path: f1.clone(),
                expected_identity: Some(f1_id_now),
                is_primary: true,
                expected_source_dir_identity: Some(dst_dir_id.clone()),
                expected_dest_dir_identity: Some(src_dir_id.clone()),
                match_object_id_only: false,
            },
            BundleMoveEntry {
                source_path: f2.clone(),
                dest_path: dst.join("IMG_1.MOV"),
                expected_identity: None,
                is_primary: false,
                expected_source_dir_identity: Some(src_dir_id),
                expected_dest_dir_identity: Some(dst_dir_id),
                match_object_id_only: false,
            },
        ];
        let err4 = move_bundle_entries_with_mover(&rb_src_entries, |s, d, exp, is_p, exp_src, exp_dst| {
            if s.starts_with(&dst) && d == f1 {
                let res = move_without_overwrite_checked(s, d, exp, is_p, exp_src, exp_dst);
                if res.is_ok() {
                    // Simulate dst folder being swapped out and recreated before rollback restores back into dst!
                    let swapped_dst = tmp.path().join("dst_swapped");
                    fs::rename(&dst, &swapped_dst).unwrap();
                    fs::create_dir_all(&dst).unwrap();
                }
                return res;
            }
            if d.ends_with("IMG_1.MOV") {
                return Err(SingleMoveError::plain("second item fail"));
            }
            move_without_overwrite_checked(s, d, exp, is_p, exp_src, exp_dst)
        })
        .unwrap_err();
        assert!(err4.message.contains("원상 복구 실패"));
        assert!(err4.message.contains("다른 폴더로 교체"));
        assert!(f1.exists());
    }

    #[test]
    fn cross_device_staging_move_and_collision_cleanup() {
        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        let src = src_dir.join("clip.mp4");
        let dst = dst_dir.join("clip.mp4");
        fs::write(&src, b"video-bytes-12345").unwrap();
        fs::write(&dst, b"existing-target").unwrap();

        assert!(move_via_staging(&src, &dst).is_err());
        assert_eq!(fs::read(&src).unwrap(), b"video-bytes-12345");
        assert_eq!(fs::read(&dst).unwrap(), b"existing-target");

        fs::remove_file(&dst).unwrap();
        move_via_staging(&src, &dst).unwrap();
        assert!(!src.exists());
        assert_eq!(fs::read(&dst).unwrap(), b"video-bytes-12345");

        let leftovers: Vec<_> = fs::read_dir(&dst_dir)
            .unwrap()
            .flatten()
            .filter(|e| e.file_name().to_string_lossy().starts_with(".ps_tmp_"))
            .collect();
        assert!(leftovers.is_empty(), "Expected no .ps_tmp_* leftovers");
        assert!(move_via_staging(&src_dir.join("missing.jpg"), &dst_dir.join("x.jpg")).is_err());
    }

    #[cfg(windows)]
    #[test]
    fn handle_locked_source_rejects_safely_and_post_commit_rollback_checks_identity() {
        use std::os::windows::fs::OpenOptionsExt;

        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        let src = src_dir.join("locked.jpg");
        let dst = dst_dir.join("locked.jpg");
        fs::write(&src, b"precious-photo").unwrap();

        let mut perms = fs::metadata(&src).unwrap().permissions();
        perms.set_readonly(true);
        fs::set_permissions(&src, perms).unwrap();
        let held_handle = fs::OpenOptions::new()
            .read(true)
            .share_mode(1)
            .open(&src)
            .unwrap();

        // With handle-bound source locking (FILE_READ_DATA | DELETE, share_mode = READ),
        // an incompatible external handle rejects BEFORE staging/copying anything.
        let err = move_via_staging(&src, &dst).unwrap_err();
        assert!(err.contains("사용 중"), "unexpected error: {}", err);
        assert!(src.exists());
        assert_eq!(fs::read(&src).unwrap(), b"precious-photo");
        assert!(fs::symlink_metadata(&dst).is_err());

        drop(held_handle);

        // Post-commit cleanup failure rolls back destination cleanly even when readonly.
        let err_rb = move_via_staging_with_hooks(
            &src,
            &dst,
            || Err("injected delete failure".to_string()),
            |_| {},
        )
        .unwrap_err();
        assert!(err_rb.contains("injected delete failure"));
        assert!(src.exists());
        assert!(fs::symlink_metadata(&dst).is_err());

        // Destination stays write/delete-locked while staged handle guards delete+rollback (P0 fix).
        let err_locked_dst = move_via_staging_with_hooks(
            &src,
            &dst,
            || Err("injected delete failure".to_string()),
            |dest_p| {
                // External delete and overwrite MUST fail while staged_file still holds FILE_SHARE_READ.
                assert!(fs::remove_file(dest_p).is_err());
                assert!(fs::OpenOptions::new().write(true).open(dest_p).is_err());
            },
        )
        .unwrap_err();
        assert!(err_locked_dst.contains("injected delete failure"));
        assert!(src.exists());
        assert!(fs::symlink_metadata(&dst).is_err());

        // Verified-source orphaned destination cleanup refuses if source missing/swapped or dest swapped.
        let preserved_src = src_dir.join("preserved_orig.jpg");
        fs::write(&preserved_src, b"precious-photo").unwrap();
        let preserved_src_id = file_identity_from_path_no_follow(&preserved_src).unwrap();
        fs::write(&dst, b"orig-orphan").unwrap();
        let orig_orphan_id = file_identity_from_path_no_follow(&dst).unwrap();

        // Case A: dst externally replaced -> refuse
        fs::remove_file(&dst).unwrap();
        fs::write(&dst, b"externally-replaced-content").unwrap();
        let err_mismatch = delete_orphaned_copy_with_verified_source(
            &preserved_src,
            &preserved_src_id,
            &dst,
            &orig_orphan_id,
            None,
            None,
        )
        .unwrap_err();
        assert!(err_mismatch.contains("외부에서 변경"));
        assert_eq!(fs::read(&dst).unwrap(), b"externally-replaced-content");

        // Case B: preserved_src missing or replaced while orphan dst intact -> REFUSE & keep dst alive!
        fs::remove_file(&dst).unwrap();
        fs::write(&dst, b"orig-orphan").unwrap();
        let orphan_id_b = file_identity_from_path_no_follow(&dst).unwrap();
        fs::write(&preserved_src, b"swapped-source").unwrap();
        let err_src_swapped = delete_orphaned_copy_with_verified_source(
            &preserved_src,
            &preserved_src_id,
            &dst,
            &orphan_id_b,
            None,
            None,
        )
        .unwrap_err();
        assert!(err_src_swapped.contains("보존되어야 할 원본"));
        assert!(dst.exists());

        fs::remove_file(&preserved_src).unwrap();
        let err_src_missing = delete_orphaned_copy_with_verified_source(
            &preserved_src,
            &preserved_src_id,
            &dst,
            &orphan_id_b,
            None,
            None,
        )
        .unwrap_err();
        assert!(err_src_missing.contains("보존 원본"));
        assert!(dst.exists());

        fs::remove_file(&dst).unwrap();
        clear_readonly_if_needed(&src);
        move_via_staging(&src, &dst).unwrap();
        assert!(!src.exists());
        assert_eq!(fs::read(&dst).unwrap(), b"precious-photo");
    }

    #[test]
    fn same_name_directory_and_symlink_collision_safety() {
        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        let src_file = src_dir.join("p1.jpg");
        let dst_conflict_dir = dst_dir.join("p1.jpg");
        fs::write(&src_file, b"photo").unwrap();
        fs::create_dir_all(&dst_conflict_dir).unwrap();
        assert!(move_without_overwrite(&src_file, &dst_conflict_dir).is_err());
        assert!(src_file.exists());
        assert!(!dst_conflict_dir.join("p1.jpg").exists());

        let src_folder = src_dir.join("sub");
        fs::create_dir_all(&src_folder).unwrap();
        assert!(move_without_overwrite(&src_folder, &dst_dir.join("sub")).is_err());

        #[cfg(windows)]
        let sym_res = std::os::windows::fs::symlink_file(
            src_dir.join("nonexistent_target.jpg"),
            dst_dir.join("dangling.jpg"),
        );
        #[cfg(unix)]
        let sym_res = std::os::unix::fs::symlink(
            src_dir.join("nonexistent_target.jpg"),
            dst_dir.join("dangling.jpg"),
        );

        if sym_res.is_ok() {
            let real_src = src_dir.join("dangling.jpg");
            fs::write(&real_src, b"real").unwrap();
            assert!(move_without_overwrite(&real_src, &dst_dir.join("dangling.jpg")).is_err());
            assert!(real_src.exists());
        }
    }

    #[test]
    fn resolves_sidecar_owner_and_preserves_ntfs_ads_and_expected_identity() {
        // Shared sidecar owner resolution favors photo (natural sort order) over video, even when sorted reversed.
        let entries = vec![
            "IMG_10.JPG".to_string(),
            "IMG_10.HEIC".to_string(),
            "IMG_10.mp4".to_string(),
        ];
        assert_eq!(
            resolve_sidecar_owner(&entries, "IMG_10.AAE").as_deref(),
            Some("IMG_10.HEIC")
        );
        assert_eq!(
            resolve_sidecar_owner(&["CLIP_5.mp4".to_string()], "CLIP_5.AAE").as_deref(),
            Some("CLIP_5.mp4")
        );
        assert_eq!(
            resolve_sidecar_owner(&["CLIP_5.mp4".to_string()], "CLIP_5.mov"),
            None
        );

        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        let src = src_dir.join("ads_photo.jpg");
        let dst = dst_dir.join("ads_photo.jpg");
        fs::write(&src, b"main-photo-data").unwrap();
        let src_id = file_identity_from_path_no_follow(&src).unwrap();

        // Wrong expected_identity must reject BEFORE moving.
        let mut wrong_id = src_id.clone();
        wrong_id.file_size += 1;
        assert!(move_without_overwrite_checked(&src, &dst, Some(&wrong_id), true, None, None).is_err());
        assert!(src.exists());
        assert!(!dst.exists());

        // Mismatched expected_dest_dir_identity rejects BEFORE moving.
        let mut wrong_dir_id = dir_identity_from_path(&dst_dir).unwrap();
        wrong_dir_id.file_index_low ^= 0xFFFF;
        if let Some(ref mut id128) = wrong_dir_id.file_id_128 {
            id128[0] ^= 0xFF;
        }
        assert!(
            move_without_overwrite_checked(&src, &dst, None, true, None, Some(&wrong_dir_id)).is_err()
        );
        assert!(src.exists());

        // same_file_object never falls back to 64-bit legacy fields when one side has 128-bit ID and the other has None.
        let id_with_128 = FileIdentity {
            volume_serial: 1,
            file_index_high: 2,
            file_index_low: 3,
            file_size: 10,
            mtime_ticks: 20,
            volume_serial_64: Some(1),
            file_id_128: Some([9u8; 16]),
        };
        let id_without_128 = FileIdentity {
            volume_serial: 1,
            file_index_high: 2,
            file_index_low: 3,
            file_size: 10,
            mtime_ticks: 20,
            volume_serial_64: None,
            file_id_128: None,
        };
        assert!(!id_with_128.same_file_object(&id_without_128));
        assert!(!id_without_128.same_file_object(&id_with_128));

        #[cfg(windows)]
        {
            use windows::Win32::Storage::FileSystem::{FILE_ATTRIBUTE_HIDDEN, FILE_ATTRIBUTE_READONLY};

            // Verify 128-bit ID and EA check on normal NTFS file.
            let (f_src, id_src) = open_regular_file_no_follow(&src, 0x80, 7).unwrap();
            assert!(id_src.file_id_128.is_some());
            assert_eq!(file_ea_size(&f_src).unwrap(), 0);
            drop(f_src);

            // Verify HIDDEN attribute (without gaining READONLY) + ADS preservation across staging move.
            let hidden_src = open_regular_file_no_follow(&src, 0x180, 1).unwrap().0;
            let orig_info = win_file_info_from_handle(&hidden_src).unwrap();
            set_readonly_attr_on_handle(
                &hidden_src,
                (orig_info.dwFileAttributes & !FILE_ATTRIBUTE_READONLY.0) | FILE_ATTRIBUTE_HIDDEN.0,
            )
            .unwrap();
            drop(hidden_src);

            let ads_src = format!("{}:note:$DATA", src.display());
            if fs::write(&ads_src, b"secret-metadata-stream").is_ok() {
                move_via_staging(&src, &dst).unwrap();
                assert!(!src.exists());
                assert_eq!(fs::read(&dst).unwrap(), b"main-photo-data");
                let ads_dst = format!("{}:note:$DATA", dst.display());
                assert_eq!(fs::read(&ads_dst).unwrap(), b"secret-metadata-stream");
                let (dst_h, _) = open_regular_file_no_follow(&dst, 0x80, 7).unwrap();
                let dst_info = win_file_info_from_handle(&dst_h).unwrap();
                assert_ne!(dst_info.dwFileAttributes & FILE_ATTRIBUTE_HIDDEN.0, 0);
                assert_eq!(dst_info.dwFileAttributes & FILE_ATTRIBUTE_READONLY.0, 0);
            }
        }
    }

    #[cfg(windows)]
    #[test]
    fn move_via_staging_aborts_cleanly_on_late_ads_addition() {
        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        let src = src_dir.join("late_ads.jpg");
        let dst = dst_dir.join("late_ads.jpg");
        fs::write(&src, b"photo-bytes").unwrap();
        let init_ads = format!("{}:initial:$DATA", src.display());
        if fs::write(&init_ads, b"v1").is_err() {
            return;
        }

        let src_for_hook = src.clone();
        let err = move_via_staging_with_hooks_checked(
            &src,
            &dst,
            None,
            true,
            move || {
                let late_ads = format!("{}:late_meta:$DATA", src_for_hook.display());
                fs::write(&late_ads, b"added-after-copy")
                    .map_err(|e| format!("hook ads write failed: {}", e))?;
                Ok(())
            },
            |_| {},
        )
        .unwrap_err();

        assert!(
            err.message.contains("대체 데이터 스트림") || err.message.contains("확장 특성"),
            "unexpected error: {}",
            err.message
        );
        assert!(err.orphaned_dest.is_none());
        assert!(!dst.exists(), "staged destination must be rolled back");
        assert!(src.exists(), "original source must remain intact");
        assert_eq!(
            fs::read(format!("{}:late_meta:$DATA", src.display())).unwrap(),
            b"added-after-copy"
        );
    }

    #[cfg(windows)]
    #[test]
    fn move_via_staging_rejects_file_with_ntfs_ea() {
        use std::os::windows::fs::OpenOptionsExt;
        use std::os::windows::io::AsRawHandle;
        use windows::Wdk::Storage::FileSystem::{NtSetEaFile, FILE_FULL_EA_INFORMATION};
        use windows::Win32::Foundation::HANDLE;
        use windows::Win32::Storage::FileSystem::FILE_WRITE_EA;
        use windows::Win32::System::IO::IO_STATUS_BLOCK;

        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        let src = src_dir.join("with_ea.jpg");
        let dst = dst_dir.join("with_ea.jpg");
        fs::write(&src, b"photo-ea").unwrap();

        let ea_handle = fs::OpenOptions::new()
            .access_mode(FILE_WRITE_EA.0 | 0x80)
            .open(&src)
            .unwrap();

        let mut buf = [0u64; 2];
        unsafe {
            let ptr = buf.as_mut_ptr() as *mut u8;
            let ea = ptr as *mut FILE_FULL_EA_INFORMATION;
            (*ea).NextEntryOffset = 0;
            (*ea).Flags = 0;
            (*ea).EaNameLength = 4;
            (*ea).EaValueLength = 3;
            let name_off = std::mem::offset_of!(FILE_FULL_EA_INFORMATION, EaName);
            std::ptr::copy_nonoverlapping(b"TEST\0abc".as_ptr(), ptr.add(name_off), 8);
        }

        let mut io_status = IO_STATUS_BLOCK::default();
        let status = unsafe {
            NtSetEaFile(
                HANDLE(ea_handle.as_raw_handle()),
                &mut io_status,
                buf.as_ptr() as *const core::ffi::c_void,
                16,
            )
        };
        if !status.is_ok() {
            let code = status.0 as u32;
            if matches!(code, 0xC000_004F | 0xC000_00BB) {
                return;
            }
            panic!("NtSetEaFile failed unexpectedly: NTSTATUS 0x{:08X}", code);
        }
        assert!(file_ea_size(&ea_handle).unwrap() > 0);
        drop(ea_handle);

        let err = move_via_staging(&src, &dst).unwrap_err();
        assert!(err.contains("확장 특성(EA)"), "unexpected error: {}", err);
        assert!(src.exists());
        assert!(!dst.exists());
    }

    #[cfg(windows)]
    #[test]
    fn move_via_staging_clears_default_archive_bit_and_guards_cancel_failure() {
        use windows::Win32::Storage::FileSystem::{FILE_ATTRIBUTE_ARCHIVE, FILE_ATTRIBUTE_NORMAL};

        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        // 1. Source with ARCHIVE bit cleared must arrive at destination WITHOUT ARCHIVE bit.
        let src_clean = src_dir.join("no_archive.jpg");
        let dst_clean = dst_dir.join("no_archive.jpg");
        fs::write(&src_clean, b"no-archive-bytes").unwrap();
        let h_clean = open_regular_file_no_follow(&src_clean, 0x180, 1).unwrap().0;
        set_readonly_attr_on_handle(&h_clean, FILE_ATTRIBUTE_NORMAL.0).unwrap();
        drop(h_clean);

        move_via_staging(&src_clean, &dst_clean).unwrap();
        assert!(!src_clean.exists());
        let (dst_clean_h, _) = open_regular_file_no_follow(&dst_clean, 0x80, 7).unwrap();
        let dst_clean_info = win_file_info_from_handle(&dst_clean_h).unwrap();
        assert_eq!(dst_clean_info.dwFileAttributes & FILE_ATTRIBUTE_ARCHIVE.0, 0);
        drop(dst_clean_h);

        // 2. If late ADS triggers rollback AND cancel_delete fails, return Err with manual_recovery_only and keep dst alive.
        let src_race = src_dir.join("late_ads_cancel_fail.jpg");
        let dst_race = dst_dir.join("late_ads_cancel_fail.jpg");
        fs::write(&src_race, b"precious-bytes").unwrap();
        let init_ads = format!("{}:init:$DATA", src_race.display());
        if fs::write(&init_ads, b"v1").is_err() {
            return;
        }
        let src_race_hook = src_race.clone();
        let err = move_via_staging_with_all_hooks_checked(
            &src_race,
            &dst_race,
            None,
            true,
            move || {
                let late_ads = format!("{}:late2:$DATA", src_race_hook.display());
                fs::write(&late_ads, b"added")
                    .map_err(|e| format!("hook ads write failed: {}", e))?;
                Ok(())
            },
            |_| {},
            || Err("injected cancel_delete failure".to_string()),
        )
        .unwrap_err();

        assert!(err.message.contains("삭제 취소를 시도했으나 실패"));
        let item = err.orphaned_dest.expect("must record manual recovery item");
        assert!(item.manual_recovery_only);
        assert!(!item.orphaned_copy);
        assert_eq!(fs::read(&dst_race).unwrap(), b"precious-bytes");
    }

    #[test]
    fn apply_preset_subfolders_checked_refuses_swapped_source_dir() {
        let tmp = tempdir().unwrap();
        let src = tmp.path().join("orig_src");
        fs::create_dir_all(&src).unwrap();
        let expected_id = dir_identity_from_path(&src).unwrap();

        let moved_aside = tmp.path().join("orig_src_moved");
        fs::rename(&src, &moved_aside).unwrap();
        fs::create_dir_all(&src).unwrap();

        let err = apply_preset_subfolders_checked(
            &src,
            &["01_선별".to_string(), "02_보류".to_string()],
            Some(&expected_id),
        )
        .unwrap_err();
        assert!(err.contains("다른 폴더로 교체"));
        assert!(!src.join("01_선별").exists());
        assert!(!src.join("02_보류").exists());
    }

    #[cfg(windows)]
    #[test]
    fn move_via_staging_preserves_readonly_on_remaining_hardlink_and_refuses_unsafe_fallback() {
        use windows::Win32::Storage::FileSystem::FILE_ATTRIBUTE_READONLY;

        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        // 1. Moving read-only hardlink preserves FILE_ATTRIBUTE_READONLY on remaining link & copies it to dest.
        let src_a = src_dir.join("hl_a.jpg");
        let src_b = src_dir.join("hl_b.jpg");
        let dst_a = dst_dir.join("hl_a.jpg");
        fs::write(&src_a, b"hardlink-photo").unwrap();
        let (probe_h, _) = open_regular_file_no_follow(&src_a, 0x80, 7).unwrap();
        if !volume_supports_hard_links(&probe_h).unwrap() {
            return;
        }
        drop(probe_h);
        fs::hard_link(&src_a, &src_b).unwrap();
        let h_a = open_regular_file_no_follow(&src_a, 0x180, 1).unwrap().0;
        let a_attrs = win_file_info_from_handle(&h_a).unwrap().dwFileAttributes;
        set_readonly_attr_on_handle(&h_a, a_attrs | FILE_ATTRIBUTE_READONLY.0).unwrap();
        drop(h_a);

        move_via_staging(&src_a, &dst_a).unwrap();
        assert!(!src_a.exists());
        let (dst_h, _) = open_regular_file_no_follow(&dst_a, 0x80, 7).unwrap();
        let dst_info = win_file_info_from_handle(&dst_h).unwrap();
        assert_ne!(dst_info.dwFileAttributes & FILE_ATTRIBUTE_READONLY.0, 0);
        drop(dst_h);

        let (rem_h, _) = open_regular_file_no_follow(&src_b, 0x80, 7).unwrap();
        let rem_info = win_file_info_from_handle(&rem_h).unwrap();
        assert_ne!(
            rem_info.dwFileAttributes & FILE_ATTRIBUTE_READONLY.0,
            0,
            "remaining hardlink must retain READONLY attribute"
        );
        drop(rem_h);

        // 2. DeleteDispositionMode::Ex cancels cleanly via FILE_DISPOSITION_FLAG_DO_NOT_DELETE without FILE_WRITE_ATTRIBUTES.
        let src_c = src_dir.join("hl_c.jpg");
        let src_d = src_dir.join("hl_d.jpg");
        fs::write(&src_c, b"hardlink-cancel-ex").unwrap();
        fs::hard_link(&src_c, &src_d).unwrap();
        let h_set_c = open_regular_file_no_follow(&src_c, 0x180, 1).unwrap().0;
        let c_attrs = win_file_info_from_handle(&h_set_c).unwrap().dwFileAttributes;
        set_readonly_attr_on_handle(&h_set_c, c_attrs | FILE_ATTRIBUTE_READONLY.0).unwrap();
        drop(h_set_c);

        let (h_c, _) = open_regular_file_no_follow(&src_c, 0x0001_0080, 1).unwrap();
        let c_info = win_file_info_from_handle(&h_c).unwrap();
        assert!(c_info.nNumberOfLinks >= 2);
        let del_mode = delete_via_open_handle(&h_c, c_info.dwFileAttributes, false).unwrap();
        assert_eq!(del_mode, DeleteDispositionMode::Ex);
        cancel_delete_via_open_handle(&h_c, del_mode, c_info.dwFileAttributes).unwrap();
        drop(h_c);
        assert!(src_c.exists());
        assert!(src_d.exists());

        for p in [&src_c, &src_d] {
            let (fh, _) = open_regular_file_no_follow(p, 0x80, 7).unwrap();
            let info = win_file_info_from_handle(&fh).unwrap();
            assert_ne!(info.dwFileAttributes & FILE_ATTRIBUTE_READONLY.0, 0);
        }

        // 3. v2.2.2 F7: When FileDispositionInfoEx is unavailable on hardlink-capable volumes,
        //    fall back cleanly to READONLY clearing + FileDispositionInfo (restoring READONLY on cancel).
        let (h_d, _) = open_regular_file_no_follow(&src_d, 0x0001_0180, 1).unwrap();
        let d_info = win_file_info_from_handle(&h_d).unwrap();
        assert!(d_info.nNumberOfLinks >= 2);
        let fallback_mode =
            delete_via_open_handle_impl(&h_d, d_info.dwFileAttributes, false, false).unwrap();
        assert_eq!(
            fallback_mode,
            DeleteDispositionMode::Legacy {
                cleared_readonly: true
            }
        );
        cancel_delete_via_open_handle(&h_d, fallback_mode, d_info.dwFileAttributes).unwrap();
        let d_after = win_file_info_from_handle(&h_d).unwrap();
        assert_ne!(d_after.dwFileAttributes & FILE_ATTRIBUTE_READONLY.0, 0);
        drop(h_d);

        let src_single = src_dir.join("single_ro.jpg");
        fs::write(&src_single, b"single-ro").unwrap();
        let h_set_s = open_regular_file_no_follow(&src_single, 0x180, 1).unwrap().0;
        let s_attrs = win_file_info_from_handle(&h_set_s).unwrap().dwFileAttributes;
        set_readonly_attr_on_handle(&h_set_s, s_attrs | FILE_ATTRIBUTE_READONLY.0).unwrap();
        drop(h_set_s);
        let (h_single, _) = open_regular_file_no_follow(&src_single, 0x0001_0180, 1).unwrap();
        let single_info = win_file_info_from_handle(&h_single).unwrap();
        assert_eq!(single_info.nNumberOfLinks, 1);
        let single_mode =
            delete_via_open_handle_impl(&h_single, single_info.dwFileAttributes, false, false)
                .unwrap();
        assert_eq!(
            single_mode,
            DeleteDispositionMode::Legacy {
                cleared_readonly: true
            }
        );
        drop(h_single);
        assert!(!src_single.exists());

        // Clear READONLY so tempdir cleanup succeeds cleanly.
        for p in [&dst_a, &src_b, &src_c, &src_d] {
            if let Ok((fh, _)) = open_regular_file_no_follow(p, 0x180, 7) {
                let _ = set_readonly_attr_on_handle(&fh, 0x80);
            }
        }
    }

    #[cfg(windows)]
    #[test]
    fn upgrade_handle_for_cross_volume_rejects_external_rename_during_upgrade() {
        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        fs::create_dir_all(&src_dir).unwrap();
        let src = src_dir.join("race.jpg");
        let moved_away = src_dir.join("moved_away.jpg");
        fs::write(&src, b"precious-bytes").unwrap();

        let (src_file, _info, src_id) =
            open_locked_source_for_same_volume_move(&src, None).unwrap();
        let err = upgrade_handle_for_cross_volume_with_hook(src_file, &src, &src_id, || {
            fs::rename(&src, &moved_away)
                .map_err(|e| format!("external rename failed: {}", e))
        })
        .unwrap_err();

        assert!(err.contains("변경되었거나 다른 파일로 교체"));
        assert!(!src.exists());
        assert!(moved_away.exists());
        assert_eq!(fs::read(&moved_away).unwrap(), b"precious-bytes");
    }

    #[test]
    fn delete_orphaned_copy_succeeds_when_already_removed_and_source_verified() {
        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        let preserved_src = src_dir.join("K.jpg");
        let orphan_dst = dst_dir.join("K.jpg");
        fs::write(&preserved_src, b"orig").unwrap();
        fs::write(&orphan_dst, b"dup").unwrap();

        let src_dir_id = dir_identity_from_path(&src_dir).unwrap();
        let dst_dir_id = dir_identity_from_path(&dst_dir).unwrap();
        let src_id = file_identity_from_path_no_follow(&preserved_src).unwrap();
        let orphan_id = file_identity_from_path_no_follow(&orphan_dst).unwrap();

        // User already manually deleted the orphan copy -> must succeed when source + both parents remain intact.
        fs::remove_file(&orphan_dst).unwrap();
        delete_orphaned_copy_with_verified_source(
            &preserved_src,
            &src_id,
            &orphan_dst,
            &orphan_id,
            Some(&src_dir_id),
            Some(&dst_dir_id),
        )
        .unwrap();

        // If orphan parent folder was swapped, still refuses!
        let swapped_dst = tmp.path().join("dst_swapped");
        fs::rename(&dst_dir, &swapped_dst).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();
        assert!(delete_orphaned_copy_with_verified_source(
            &preserved_src,
            &src_id,
            &orphan_dst,
            &orphan_id,
            Some(&src_dir_id),
            Some(&dst_dir_id),
        )
        .is_err());

        // Restore dst_dir and verify missing preserved source still refuses!
        fs::remove_dir(&dst_dir).unwrap();
        fs::rename(&swapped_dst, &dst_dir).unwrap();
        fs::remove_file(&preserved_src).unwrap();
        assert!(delete_orphaned_copy_with_verified_source(
            &preserved_src,
            &src_id,
            &orphan_dst,
            &orphan_id,
            Some(&src_dir_id),
            Some(&dst_dir_id),
        )
        .is_err());
    }

    #[cfg(windows)]
    #[test]
    fn same_volume_move_succeeds_when_write_attributes_denied() {
        struct IcaclsCleanup(Vec<PathBuf>);
        impl Drop for IcaclsCleanup {
            fn drop(&mut self) {
                for p in &self.0 {
                    if let Some(s) = p.to_str() {
                        let _ = std::process::Command::new("icacls")
                            .args([s, "/remove:d", "*S-1-1-0"])
                            .output();
                    }
                }
            }
        }

        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        let src = src_dir.join("no_wa.jpg");
        let dst = dst_dir.join("no_wa.jpg");
        fs::write(&src, b"same-volume-minimal-access").unwrap();
        let src_id = file_identity_from_path_no_follow(&src).unwrap();

        let _cleanup = IcaclsCleanup(vec![src.clone(), dst.clone()]);
        let deny_out = std::process::Command::new("icacls")
            .args([src.to_str().unwrap(), "/deny", "*S-1-1-0:(WA)"])
            .output()
            .unwrap();
        assert!(
            deny_out.status.success(),
            "icacls /deny failed: {}",
            String::from_utf8_lossy(&deny_out.stderr)
        );

        let wa_err = open_regular_file_no_follow(&src, 0x180, 7).unwrap_err();
        assert_eq!(wa_err.kind(), std::io::ErrorKind::PermissionDenied);

        let moved_id =
            move_without_overwrite_checked(&src, &dst, Some(&src_id), true, None, None).unwrap();
        assert!(!src.exists());
        assert!(dst.exists());
        assert_eq!(fs::read(&dst).unwrap(), b"same-volume-minimal-access");
        assert!(moved_id.same_file_object(&src_id));
    }

    #[cfg(windows)]
    #[test]
    fn blocked_link_reparse_tags_reject_symlinks_and_junctions_while_allowing_wof_and_cloud() {
        use windows::Win32::System::SystemServices::{
            IO_REPARSE_TAG_CLOUD, IO_REPARSE_TAG_CLOUD_1, IO_REPARSE_TAG_DEDUP,
            IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK, IO_REPARSE_TAG_WOF,
        };

        assert!(is_blocked_link_reparse_tag(IO_REPARSE_TAG_SYMLINK));
        assert!(is_blocked_link_reparse_tag(IO_REPARSE_TAG_MOUNT_POINT));
        assert!(is_blocked_link_reparse_tag(0xA000_001D)); // IO_REPARSE_TAG_LX_SYMLINK
        assert!(!is_blocked_link_reparse_tag(IO_REPARSE_TAG_WOF));
        assert!(!is_blocked_link_reparse_tag(IO_REPARSE_TAG_DEDUP));
        assert!(!is_blocked_link_reparse_tag(IO_REPARSE_TAG_CLOUD));
        assert!(!is_blocked_link_reparse_tag(IO_REPARSE_TAG_CLOUD_1));
    }

    #[cfg(windows)]
    #[test]
    fn ads_skipped_gracefully_when_target_volume_lacks_named_streams_and_temp_file_cleans_up_without_dir() {
        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        // F2: Even with Zone.Identifier ADS present, target_supports_named_streams=false drops ADS cleanly without error.
        let src = src_dir.join("downloaded.jpg");
        let staged = dst_dir.join("staged_probe.tmp");
        fs::write(&src, b"jpg-bytes").unwrap();
        fs::write(&staged, b"jpg-bytes").unwrap();
        let zone_ads = format!("{}:Zone.Identifier:$DATA", src.display());
        let _ = fs::write(&zone_ads, b"[ZoneTransfer]\r\nZoneId=3\r\n");
        let (src_h, src_id) = open_regular_file_no_follow(&src, 0x80, 7).unwrap();
        let staged_h = fs::File::open(&staged).unwrap();
        let streams = list_alternate_data_streams(&src_h).unwrap_or_default();
        let held = copy_alternate_data_streams_with_target_support(
            &src_h,
            &src_id,
            &staged_h,
            &streams,
            false,
        )
        .unwrap();
        assert!(held.is_empty());
        drop(held);
        drop(src_h);
        drop(staged_h);

        // Pass 8 P1 (#10): failed staging move uses a single temp file (never a .ps_tmp_* subdir)
        // and leaves unrelated files in dst_dir completely untouched.
        let unrelated = dst_dir.join("unrelated.txt");
        fs::write(&unrelated, b"keep-me").unwrap();
        let dst_collision = dst_dir.join("downloaded.jpg");
        fs::write(&dst_collision, b"existing-target").unwrap();

        let err = move_via_staging(&src, &dst_collision).unwrap_err();
        assert!(err.contains("같은 이름"), "unexpected error: {}", err);
        assert_eq!(fs::read(&unrelated).unwrap(), b"keep-me");
        let leftover_tmp: Vec<_> = fs::read_dir(&dst_dir)
            .unwrap()
            .filter_map(|e| e.ok())
            .filter(|e| {
                e.file_name()
                    .to_string_lossy()
                    .starts_with(".ps_tmp_")
            })
            .collect();
        assert!(
            leftover_tmp.is_empty(),
            "no .ps_tmp_* file or folder may remain: {:?}",
            leftover_tmp
        );
    }

    #[test]
    fn undo_match_mode_allows_in_place_mtime_or_size_change_while_forward_strict_move_rejects() {
        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        let src = src_dir.join("edit_me.jpg");
        let dst = dst_dir.join("edit_me.jpg");
        fs::write(&src, b"original-123").unwrap();
        let orig_id = file_identity_from_path_no_follow(&src).unwrap();

        let moved_id =
            move_without_overwrite_checked(&src, &dst, Some(&orig_id), true, None, None).unwrap();

        // Modify moved file IN PLACE (same file object ID, larger size -> changed FileIdentity).
        fs::write(&dst, b"rotated-and-saved-in-place-123456").unwrap();
        let edited_id = file_identity_from_path_no_follow(&dst).unwrap();
        assert!(edited_id.same_file_object(&moved_id));
        assert_ne!(edited_id, moved_id);

        // Strict forward check rejects mismatch.
        let strict_err =
            move_without_overwrite_checked(&dst, &src, Some(&moved_id), true, None, None)
                .unwrap_err();
        assert!(strict_err.message.contains("외부에서 변경"));
        assert!(dst.exists());
        assert!(!src.exists());

        // Undo check matches by object ID only and succeeds.
        move_without_overwrite_for_undo(&dst, &src, Some(&moved_id), true, None, None).unwrap();
        assert!(src.exists());
        assert!(!dst.exists());
        assert_eq!(fs::read(&src).unwrap(), b"rotated-and-saved-in-place-123456");
    }
}
