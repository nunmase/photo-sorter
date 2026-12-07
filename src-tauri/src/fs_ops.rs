use crate::cli::{absolute_clean_path, clean_path_string};
use rayon::prelude::*;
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

pub fn find_photo_sidecars(source_folder: &Path, photo_filename: &str) -> Vec<String> {
    if photo_filename.is_empty() {
        return Vec::new();
    }
    let Some(target_stem) = Path::new(photo_filename)
        .file_stem()
        .and_then(|s| s.to_str())
    else {
        return Vec::new();
    };
    if target_stem.is_empty() {
        return Vec::new();
    }
    let Ok(entries) = fs::read_dir(source_folder) else {
        return Vec::new();
    };

    let primary_is_video = is_video_extension(photo_filename);
    let mut matches = Vec::new();
    for entry in entries.flatten() {
        let Ok(file_type) = entry.file_type() else {
            continue;
        };
        if !file_type.is_file() {
            continue;
        }
        let name = entry.file_name().to_string_lossy().into_owned();
        if name.starts_with('.') || name.eq_ignore_ascii_case(photo_filename) {
            continue;
        }
        let Some(stem) = Path::new(&name).file_stem().and_then(|s| s.to_str()) else {
            continue;
        };
        if !stem.eq_ignore_ascii_case(target_stem)
            && stem.to_lowercase() != target_stem.to_lowercase()
        {
            continue;
        }
        let is_sidecar = match lower_extension(&name).as_deref() {
            Some("aae") => true,
            Some("mov") => !primary_is_video && SIDECAR_EXTENSIONS.contains(&"mov"),
            _ => false,
        };
        if is_sidecar {
            matches.push(name);
        }
    }
    matches.sort_by_cached_key(|n| natural_sort_key(n));
    matches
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
    for entry in entries.flatten() {
        let Ok(file_type) = entry.file_type() else {
            continue;
        };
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
            let mut keyed: Vec<(i64, NaturalSortKey, String)> = photo_files
                .into_par_iter()
                .map(|name| {
                    let ts = taken_date_fn(&source_folder.join(&name)).unwrap_or(i64::MIN);
                    let nkey = natural_sort_key(&name);
                    (ts, nkey, name)
                })
                .collect();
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

fn clear_readonly_if_needed(path: &Path) {
    if let Ok(meta) = fs::symlink_metadata(path) {
        let mut perms = meta.permissions();
        if perms.readonly() {
            perms.set_readonly(false);
            let _ = fs::set_permissions(path, perms);
        }
    }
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
    Ok(())
}

pub(crate) fn move_via_staging(source_path: &Path, destination_path: &Path) -> Result<(), String> {
    validate_move_endpoints(source_path, destination_path)?;

    let dest_folder = destination_path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    let temp_dir = Builder::new()
        .prefix(".ps_tmp_")
        .tempdir_in(dest_folder)
        .map_err(|e| format!("임시 스테이징 폴더를 만들 수 없습니다: {}", e))?;
    let staged_path = temp_dir.path().join("photo");

    if let Err(err) = fs::copy(source_path, &staged_path) {
        clear_readonly_if_needed(&staged_path);
        return Err(format!("파일 복사 중 오류가 발생했습니다: {}", err));
    }

    if fs::symlink_metadata(destination_path).is_ok() {
        clear_readonly_if_needed(&staged_path);
        return Err(format!(
            "같은 이름의 파일 또는 폴더가 있습니다.\n{}",
            destination_path.display()
        ));
    }

    if let Err(err) = fs::rename(&staged_path, destination_path) {
        clear_readonly_if_needed(&staged_path);
        return Err(format!("대상 파일 확정 중 오류가 발생했습니다: {}", err));
    }

    if let Err(err) = fs::remove_file(source_path) {
        clear_readonly_if_needed(destination_path);
        let _ = fs::remove_file(destination_path);
        return Err(format!("원본 파일 정리 중 오류가 발생했습니다: {}", err));
    }

    Ok(())
}

pub fn move_without_overwrite(source_path: &Path, destination_path: &Path) -> Result<(), String> {
    validate_move_endpoints(source_path, destination_path)?;

    let mut last_err: Option<std::io::Error> = None;
    for attempt in 0..6 {
        match fs::rename(source_path, destination_path) {
            Ok(()) => return Ok(()),
            Err(err) => {
                let raw = err.raw_os_error();
                let is_cross_device = err.kind() == std::io::ErrorKind::CrossesDevices
                    || raw == Some(17)
                    || raw == Some(18);
                if is_cross_device {
                    return move_via_staging(source_path, destination_path);
                }
                #[cfg(windows)]
                if raw == Some(32) && attempt < 5 {
                    last_err = Some(err);
                    std::thread::sleep(std::time::Duration::from_millis(30));
                    continue;
                }
                return Err(format!("파일 이동 중 오류가 발생했습니다: {}", err));
            }
        }
    }

    Err(format!(
        "파일 이동 중 오류가 발생했습니다: {}",
        last_err.map(|e| e.to_string()).unwrap_or_default()
    ))
}

pub fn move_bundle_without_overwrite(pairs: &[(PathBuf, PathBuf)]) -> Result<(), String> {
    if pairs.is_empty() {
        return Ok(());
    }

    let mut seen_dests = HashSet::new();
    for (source_path, destination_path) in pairs {
        if fs::symlink_metadata(source_path).is_err() {
            return Err(format!(
                "원본 파일을 찾을 수 없습니다.\n{}",
                source_path.display()
            ));
        }
        let abs_dest = clean_path_string(&absolute_clean_path(destination_path));
        let norm_dest = if cfg!(windows) {
            abs_dest.to_ascii_lowercase()
        } else {
            abs_dest
        };
        if !seen_dests.insert(norm_dest) || fs::symlink_metadata(destination_path).is_ok() {
            return Err(format!(
                "같은 이름의 파일 또는 폴더가 있습니다.\n{}",
                destination_path.display()
            ));
        }
    }

    let mut moved: Vec<(&Path, &Path)> = Vec::with_capacity(pairs.len());
    for (source_path, destination_path) in pairs {
        if let Err(err) = move_without_overwrite(source_path, destination_path) {
            for (orig_src, orig_dst) in moved.into_iter().rev() {
                let _ = move_without_overwrite(orig_dst, orig_src);
            }
            return Err(err);
        }
        moved.push((source_path.as_path(), destination_path.as_path()));
    }
    Ok(())
}

pub fn apply_preset_subfolders(
    source_folder: &Path,
    folder_names: &[String],
) -> Result<(HashMap<u8, String>, usize, usize), String> {
    if !source_folder.is_dir() {
        return Err("유효한 원본 폴더가 없습니다.".to_string());
    }
    let mut slots = HashMap::new();
    let mut created = 0usize;
    let mut reused = 0usize;

    for (idx, raw_name) in folder_names.iter().take(9).enumerate() {
        let name = validate_folder_name(raw_name)?;
        let target = source_folder.join(&name);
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

        fs::remove_file(&dst_file).unwrap();
        move_without_overwrite(&src_file, &dst_file).unwrap();
        assert!(!src_file.exists());
        assert_eq!(fs::read(&dst_file).unwrap(), b"original");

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

        // Standalone .MOV is listed, while Live Photo .mov paired with IMG_1234.HEIC is not double-listed
        let listed = list_photo_files(&src).unwrap();
        assert_eq!(listed, vec!["IMG_1234.HEIC", "CLIP_9999.MOV"]);

        let sidecars = find_photo_sidecars(&src, "IMG_1234.HEIC");
        assert_eq!(sidecars, vec!["IMG_1234.AAE", "img_1234.mov"]);
        assert!(find_photo_sidecars(&src, "CLIP_9999.MOV").is_empty());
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
        move_bundle_without_overwrite(&pairs).unwrap();
        assert!(!main_heic.exists());
        assert!(!sc_mov.exists());
        assert!(!sc_aae.exists());
        assert!(dst.join("IMG_1234.HEIC").exists());
        assert!(dst.join("img_1234.mov").exists());
        assert!(dst.join("IMG_1234.AAE").exists());
        assert!(solo_mov.exists());
    }

    #[test]
    fn standalone_videos_coexist_with_live_photos() {
        let tmp = tempdir().unwrap();
        let src = tmp.path().join("src");
        fs::create_dir_all(&src).unwrap();

        fs::write(src.join("LIVE_100.HEIC"), b"heic").unwrap();
        fs::write(src.join("LIVE_100.MOV"), b"live-mov").unwrap();
        fs::write(src.join("LIVE_100.AAE"), b"live-aae").unwrap();
        fs::write(src.join("CLIP_200.mp4"), b"mp4").unwrap();
        fs::write(src.join("CLIP_200.mov"), b"mov-same-stem-as-video").unwrap();
        fs::write(src.join("CLIP_300.m4v"), b"m4v").unwrap();
        fs::write(src.join("CLIP_400.webm"), b"webm").unwrap();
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
            ]
        );
        assert!(find_photo_sidecars(&src, "CLIP_200.mp4").is_empty());
        assert!(find_photo_sidecars(&src, "CLIP_200.mov").is_empty());
        assert_eq!(format_photo_badge_tags("CLIP_400.webm", &[]), " [VIDEO]");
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
    fn readonly_source_staging_rollback_cleans_destination() {
        use std::os::windows::fs::OpenOptionsExt;

        let tmp = tempdir().unwrap();
        let src_dir = tmp.path().join("src");
        let dst_dir = tmp.path().join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();

        let src = src_dir.join("locked.jpg");
        let dst = dst_dir.join("locked.jpg");
        fs::write(&src, b"precious-photo").unwrap();

        // Mark source read-only so the staged destination inherits read-only,
        // and open with FILE_SHARE_READ only (share_mode = 1, omitting FILE_SHARE_DELETE)
        // so fs::copy can read it while fs::remove_file fails with sharing violation.
        let mut perms = fs::metadata(&src).unwrap().permissions();
        perms.set_readonly(true);
        fs::set_permissions(&src, perms).unwrap();
        let held_handle = fs::OpenOptions::new()
            .read(true)
            .share_mode(1)
            .open(&src)
            .unwrap();

        let err = move_via_staging(&src, &dst).unwrap_err();
        assert!(err.contains("정리"), "unexpected error: {}", err);
        assert!(src.exists());
        assert_eq!(fs::read(&src).unwrap(), b"precious-photo");
        assert!(
            fs::symlink_metadata(&dst).is_err(),
            "destination must be rolled back cleanly even when readonly"
        );
        let leftovers: Vec<_> = fs::read_dir(&dst_dir)
            .unwrap()
            .flatten()
            .filter(|e| e.file_name().to_string_lossy().starts_with(".ps_tmp_"))
            .collect();
        assert!(leftovers.is_empty(), "Expected no .ps_tmp_* leftovers");

        drop(held_handle);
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

        // Directory at destination must fail cleanly without nesting src into dst/p1.jpg/p1.jpg
        let src_file = src_dir.join("p1.jpg");
        let dst_conflict_dir = dst_dir.join("p1.jpg");
        fs::write(&src_file, b"photo").unwrap();
        fs::create_dir_all(&dst_conflict_dir).unwrap();
        assert!(move_without_overwrite(&src_file, &dst_conflict_dir).is_err());
        assert!(src_file.exists());
        assert!(!dst_conflict_dir.join("p1.jpg").exists());

        // Moving a directory as source must be rejected
        let src_folder = src_dir.join("sub");
        fs::create_dir_all(&src_folder).unwrap();
        assert!(move_without_overwrite(&src_folder, &dst_dir.join("sub")).is_err());

        // Symlink collision test when host permits creating symlinks (e.g., Developer Mode / Unix)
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
}
