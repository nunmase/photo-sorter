use crate::fs_ops::{is_same_path, validate_folder_name, MAX_PRESETS, SORT_OPTIONS};
use chrono::Local;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use tempfile::NamedTempFile;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct FolderPreset {
    pub name: String,
    pub folders: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct AppSettings {
    pub source_folder: String,
    pub destination_folders: HashMap<String, String>,
    pub folder_presets: Vec<FolderPreset>,
    pub shortcuts: HashMap<String, Option<String>>,
    pub selected_sort_option: String,
    pub window_geometry: Option<String>,
    pub window_state: Option<String>,
}

impl Default for AppSettings {
    fn default() -> Self {
        Self {
            source_folder: String::new(),
            destination_folders: HashMap::new(),
            folder_presets: Vec::new(),
            shortcuts: default_shortcuts_map(),
            selected_sort_option: SORT_OPTIONS[0].to_string(),
            window_geometry: None,
            window_state: None,
        }
    }
}

pub fn default_shortcuts_map() -> HashMap<String, Option<String>> {
    let keys = [
        "select_source_folder",
        "select_all_destination_folders",
        "select_specific_destination_folders",
        "resort_folder",
        "set_shortcuts",
        "toggle_sorting_mode",
        "undo_move",
        "peek_prev",
        "peek_next",
    ];
    keys.into_iter().map(|k| (k.to_string(), None)).collect()
}

pub fn get_settings_path() -> PathBuf {
    let dir = if cfg!(windows) {
        let base = std::env::var_os("APPDATA")
            .map(PathBuf::from)
            .or_else(|| std::env::var_os("USERPROFILE").map(PathBuf::from))
            .unwrap_or_else(|| PathBuf::from("."));
        base.join("PhotoSorter")
    } else if cfg!(target_os = "macos") {
        let home = std::env::var_os("HOME")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("."));
        home.join("Library")
            .join("Application Support")
            .join("PhotoSorter")
    } else {
        let home = std::env::var_os("HOME")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("."));
        home.join(".config").join("PhotoSorter")
    };
    let _ = fs::create_dir_all(&dir);
    dir.join("settings.json")
}

pub fn save_settings_atomic(settings_path: &Path, payload: &AppSettings) -> Result<(), String> {
    let dir = settings_path
        .parent()
        .ok_or_else(|| "설정 폴더 경로가 올바르지 않습니다.".to_string())?;
    fs::create_dir_all(dir).map_err(|e| format!("설정 폴더 생성 실패: {}", e))?;

    let mut tmp = NamedTempFile::new_in(dir)
        .map_err(|e| format!("임시 설정 파일 생성 실패: {}", e))?;
    let json_text = serde_json::to_string_pretty(payload)
        .map_err(|e| format!("설정 직렬화 실패: {}", e))?;
    tmp.write_all(json_text.as_bytes())
        .map_err(|e| format!("임시 설정 쓰기 실패: {}", e))?;
    tmp.as_file()
        .sync_all()
        .map_err(|e| format!("설정 파일 동기화 실패: {}", e))?;
    tmp.persist(settings_path)
        .map_err(|e| format!("설정 파일 저장 실패: {}", e.error))?;
    Ok(())
}

#[derive(Debug)]
pub enum SettingsLoadStatus {
    Loaded(AppSettings),
    Missing,
    CorruptRecovered { backup_path: String },
    CorruptBackupFailed { error: String },
    ReadError { error: String },
}

pub fn load_settings_raw(settings_path: &Path) -> SettingsLoadStatus {
    let raw_bytes = match fs::read(settings_path) {
        Ok(b) => b,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
            return SettingsLoadStatus::Missing;
        }
        Err(err) => {
            return SettingsLoadStatus::ReadError {
                error: err.to_string(),
            };
        }
    };

    let bytes = raw_bytes.strip_prefix(&[0xEF, 0xBB, 0xBF]).unwrap_or(&raw_bytes);
    match serde_json::from_slice::<AppSettings>(bytes) {
        Ok(parsed) => SettingsLoadStatus::Loaded(parsed),
        Err(_) => {
            let stamp = Local::now().format("%Y%m%d_%H%M%S");
            let backup = format!("{}.corrupt.{}.bak", settings_path.display(), stamp);
            if fs::copy(settings_path, &backup).is_ok()
                || fs::rename(settings_path, &backup).is_ok()
            {
                SettingsLoadStatus::CorruptRecovered { backup_path: backup }
            } else {
                SettingsLoadStatus::CorruptBackupFailed {
                    error: "손상된 설정 파일 백업에 실패했습니다.".to_string(),
                }
            }
        }
    }
}

pub fn sanitize_settings(raw: AppSettings) -> AppSettings {
    let source_folder = raw.source_folder.trim().to_string();

    let mut dests = HashMap::new();
    for (k, v) in raw.destination_folders {
        let Ok(slot) = k.trim().parse::<u8>() else {
            continue;
        };
        if (1..=9).contains(&slot)
            && !v.trim().is_empty()
            && !is_same_path(&v, &source_folder)
        {
            dests.insert(slot.to_string(), v);
        }
    }

    let mut presets = Vec::new();
    for entry in raw.folder_presets {
        if presets.len() >= MAX_PRESETS {
            break;
        }
        let name = entry.name.trim().to_string();
        if name.is_empty() {
            continue;
        }
        let mut valid_folders = Vec::new();
        let mut seen = HashSet::new();
        let mut ok = true;
        for f in entry.folders {
            let Ok(clean) = validate_folder_name(&f) else {
                ok = false;
                break;
            };
            if seen.insert(clean.to_lowercase()) {
                valid_folders.push(clean);
                if valid_folders.len() >= 9 {
                    break;
                }
            }
        }
        if ok && !valid_folders.is_empty() {
            presets.push(FolderPreset {
                name,
                folders: valid_folders,
            });
        }
    }

    let mut shortcuts = default_shortcuts_map();
    for (k, v) in raw.shortcuts {
        if shortcuts.contains_key(&k) {
            let cleaned = v.and_then(|s| {
                let t = s.trim().to_string();
                if t.is_empty() || t == "??" { None } else { Some(t) }
            });
            shortcuts.insert(k, cleaned);
        }
    }

    let selected_sort_option = if SORT_OPTIONS.contains(&raw.selected_sort_option.as_str()) {
        raw.selected_sort_option
    } else {
        SORT_OPTIONS[0].to_string()
    };

    AppSettings {
        source_folder,
        destination_folders: dests,
        folder_presets: presets,
        shortcuts,
        selected_sort_option,
        window_geometry: raw.window_geometry,
        window_state: raw.window_state,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn saves_loads_recovers_and_preserves_offline_slots() {
        let tmp = tempdir().unwrap();
        let path = tmp.path().join("settings.json");

        assert!(matches!(load_settings_raw(&path), SettingsLoadStatus::Missing));

        let mut cfg = AppSettings::default();
        cfg.selected_sort_option = SORT_OPTIONS[2].to_string();
        let offline_source = r"Z:\OfflineExternalDrive\Camera";
        let offline_drive = r"Z:\OfflineExternalDrive\Photos";
        cfg.source_folder = offline_source.to_string();
        cfg.destination_folders
            .insert("1".to_string(), offline_drive.to_string());
        save_settings_atomic(&path, &cfg).unwrap();

        let loaded = match load_settings_raw(&path) {
            SettingsLoadStatus::Loaded(s) => s,
            other => panic!("expected Loaded, got {:?}", other),
        };
        assert_eq!(loaded.selected_sort_option, SORT_OPTIONS[2]);

        let sanitized = sanitize_settings(loaded);
        assert_eq!(sanitized.source_folder, offline_source);
        assert_eq!(
            sanitized.destination_folders.get("1").map(String::as_str),
            Some(offline_drive)
        );

        // Passing a directory as settings path yields ReadError, NOT CorruptRecovered
        let dir_as_file = tmp.path().join("dir_settings");
        fs::create_dir_all(&dir_as_file).unwrap();
        assert!(matches!(
            load_settings_raw(&dir_as_file),
            SettingsLoadStatus::ReadError { .. }
        ));

        fs::write(&path, "{bad json").unwrap();
        match load_settings_raw(&path) {
            SettingsLoadStatus::CorruptRecovered { backup_path } => {
                assert!(Path::new(&backup_path).exists());
            }
            other => panic!("expected CorruptRecovered, got {:?}", other),
        }

        // Non-UTF-8 garbage bytes must ALSO trigger CorruptRecovered and preserve exact backup bytes.
        let non_utf8 = &[0xFF, 0xFE, 0x00, 0x80];
        fs::write(&path, non_utf8).unwrap();
        match load_settings_raw(&path) {
            SettingsLoadStatus::CorruptRecovered { backup_path } => {
                assert_eq!(fs::read(&backup_path).unwrap(), non_utf8);
            }
            other => panic!("expected CorruptRecovered for non-UTF-8 bytes, got {:?}", other),
        }
    }
}
