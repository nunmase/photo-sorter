use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct StartupSource {
    pub folder: Option<String>,
    pub initial_filename: Option<String>,
    pub error: Option<String>,
}

pub fn clean_path_string(path: &Path) -> String {
    let raw = path.to_string_lossy();
    #[cfg(windows)]
    {
        if let Some(rest) = raw.strip_prefix(r"\\?\UNC\") {
            return format!(r"\\{}", rest);
        }
        if let Some(rest) = raw.strip_prefix(r"\\?\") {
            return rest.to_string();
        }
    }
    raw.into_owned()
}

pub fn absolute_lexical_path(path: &Path) -> PathBuf {
    let joined = if path.is_absolute() {
        path.to_path_buf()
    } else if let Ok(cwd) = std::env::current_dir() {
        cwd.join(path)
    } else {
        path.to_path_buf()
    };
    let abs = std::path::absolute(&joined).unwrap_or(joined);
    PathBuf::from(clean_path_string(&abs))
}

pub fn absolute_clean_path(path: &Path) -> PathBuf {
    let joined = if path.is_absolute() {
        path.to_path_buf()
    } else if let Ok(cwd) = std::env::current_dir() {
        cwd.join(path)
    } else {
        path.to_path_buf()
    };
    if let Ok(canon) = std::fs::canonicalize(&joined) {
        return PathBuf::from(clean_path_string(&canon));
    }
    std::path::absolute(&joined).unwrap_or(joined)
}

pub fn normalize_cli_path(raw: &str) -> Option<String> {
    let cleaned = raw.trim().trim_matches('"').trim();
    if cleaned.is_empty() {
        return None;
    }

    let mut adjusted = cleaned.to_string();
    #[cfg(windows)]
    {
        if adjusted.len() == 3
            && adjusted.as_bytes()[0].is_ascii_alphabetic()
            && adjusted.as_bytes()[1] == b':'
            && adjusted.as_bytes()[2] == b'"'
        {
            adjusted.truncate(2);
            adjusted.push('\\');
        } else if adjusted.len() == 2
            && adjusted.as_bytes()[0].is_ascii_alphabetic()
            && adjusted.as_bytes()[1] == b':'
        {
            adjusted.push('\\');
        }
    }

    let candidate = absolute_lexical_path(Path::new(&adjusted));
    Some(clean_path_string(&candidate))
}

pub fn resolve_startup_source(args: &[String]) -> StartupSource {
    let target = args.iter().map(|s| s.trim()).find(|s| !s.is_empty());
    let Some(first) = target else {
        return StartupSource::default();
    };
    let Some(norm_str) = normalize_cli_path(first) else {
        return StartupSource::default();
    };

    let norm_path = Path::new(&norm_str);
    let sym_meta = match std::fs::symlink_metadata(norm_path) {
        Ok(meta) => meta,
        Err(_) => {
            return StartupSource {
                folder: None,
                initial_filename: None,
                error: Some(format!("실행 인자 경로를 찾을 수 없습니다: {}", norm_str)),
            };
        }
    };

    if sym_meta.file_type().is_symlink() {
        return StartupSource {
            folder: None,
            initial_filename: None,
            error: Some(format!("심볼릭 링크는 직접 열 수 없습니다: {}", norm_str)),
        };
    }

    if sym_meta.is_dir() {
        return StartupSource {
            folder: Some(norm_str),
            initial_filename: None,
            error: None,
        };
    }

    if sym_meta.is_file() {
        if let Err(err) = crate::fs_ops::file_identity_from_path_no_follow(norm_path) {
            return StartupSource {
                folder: None,
                initial_filename: None,
                error: Some(err),
            };
        }
        let folder = norm_path.parent().map(clean_path_string);
        let filename = norm_path.file_name().map(|n| n.to_string_lossy().into_owned());
        return StartupSource {
            folder,
            initial_filename: filename,
            error: None,
        };
    }

    StartupSource {
        folder: None,
        initial_filename: None,
        error: Some(format!("실행 인자 경로를 찾을 수 없습니다: {}", norm_str)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn resolves_dir_file_quotes_and_missing() {
        let tmp = tempdir().unwrap();
        let sub = tmp.path().join("행사 사진");
        std::fs::create_dir_all(&sub).unwrap();
        let file = sub.join("IMG_002.jpg");
        std::fs::write(&file, b"stub").unwrap();

        let r_dir = resolve_startup_source(&[sub.to_string_lossy().into_owned()]);
        assert_eq!(r_dir.folder.as_deref(), Some(clean_path_string(&absolute_clean_path(&sub)).as_str()));
        assert_eq!(r_dir.initial_filename, None);
        assert_eq!(r_dir.error, None);

        let quoted = format!("\"{}\"", sub.display());
        let r_quoted = resolve_startup_source(&[quoted]);
        assert!(r_quoted.folder.is_some());
        assert_eq!(r_quoted.error, None);

        let r_file = resolve_startup_source(&[file.to_string_lossy().into_owned()]);
        assert_eq!(r_file.initial_filename.as_deref(), Some("IMG_002.jpg"));
        assert!(r_file.folder.is_some());

        let missing = tmp.path().join("does_not_exist_987");
        let r_missing = resolve_startup_source(&[missing.to_string_lossy().into_owned()]);
        assert_eq!(r_missing.folder, None);
        assert!(r_missing.error.unwrap().contains("찾을 수 없습니다"));

        assert_eq!(resolve_startup_source(&[]), StartupSource::default());
        assert_eq!(resolve_startup_source(&["   ".into()]), StartupSource::default());
    }

    #[cfg(windows)]
    #[test]
    fn handles_windows_drive_edge_cases_and_rejects_symlink_targets() {
        assert_eq!(normalize_cli_path("  \"D:\\\"  ").as_deref(), Some("D:\\"));
        assert_eq!(normalize_cli_path("D:\"").as_deref(), Some("D:\\"));
        assert_eq!(normalize_cli_path("D:").as_deref(), Some("D:\\"));

        let tmp = tempdir().unwrap();
        let target = tmp.path().join("real.jpg");
        std::fs::write(&target, b"real").unwrap();
        let link = tmp.path().join("link.jpg");
        if std::os::windows::fs::symlink_file(&target, &link).is_ok() {
            let lex = absolute_lexical_path(&link);
            assert_eq!(lex.file_name().and_then(|n| n.to_str()), Some("link.jpg"));
            let res = resolve_startup_source(&[link.to_string_lossy().into_owned()]);
            assert!(res.folder.is_none());
            assert!(res.error.is_some());
        }
    }
}
