use crate::cli::absolute_lexical_path;
use crate::commands::{norm_path_key, AppBackendState};
use crate::fs_ops::{
    is_video_extension, open_dir_handle, video_mime_for_filename, FileIdentity,
};
#[cfg(windows)]
use crate::fs_ops::open_child_file_relative_no_follow;
#[cfg(not(windows))]
use crate::fs_ops::open_regular_file_no_follow;
use std::fs;
use std::io::{ErrorKind, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use tauri::http::{header, Method, Request, Response, StatusCode};
use tauri::{AppHandle, Manager, Runtime, UriSchemeContext, UriSchemeResponder};

const MAX_RANGE_CHUNK_BYTES: u64 = 2 * 1024 * 1024;
const MAX_FULL_RESPONSE_BYTES: u64 = 16 * 1024 * 1024;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ByteRange {
    pub start: u64,
    pub end: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RangeParseResult {
    Satisfied(ByteRange),
    NotSatisfiable,
    Malformed,
}

pub fn percent_decode_utf8(input: &str) -> Result<String, ()> {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i] == b'%' {
            if i + 2 >= bytes.len() {
                return Err(());
            }
            let hi = hex_nibble(bytes[i + 1]).ok_or(())?;
            let lo = hex_nibble(bytes[i + 2]).ok_or(())?;
            out.push((hi << 4) | lo);
            i += 3;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8(out).map_err(|_| ())
}

fn hex_nibble(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

pub fn parse_byte_range(header_value: &str, file_len: u64, max_chunk: u64) -> RangeParseResult {
    let trimmed = header_value.trim();
    let Some(spec) = trimmed.strip_prefix("bytes=") else {
        return RangeParseResult::Malformed;
    };
    let first = spec.split(',').next().unwrap_or("").trim();
    let Some((start_str, end_str)) = first.split_once('-') else {
        return RangeParseResult::Malformed;
    };
    let start_str = start_str.trim();
    let end_str = end_str.trim();

    if file_len == 0 {
        return RangeParseResult::NotSatisfiable;
    }

    if start_str.is_empty() {
        if end_str.is_empty() {
            return RangeParseResult::Malformed;
        }
        let Ok(suffix_len) = end_str.parse::<u64>() else {
            return RangeParseResult::Malformed;
        };
        if suffix_len == 0 {
            return RangeParseResult::NotSatisfiable;
        }
        let take = suffix_len.min(file_len).min(max_chunk.max(1));
        let start = file_len - take;
        return RangeParseResult::Satisfied(ByteRange {
            start,
            end: file_len - 1,
        });
    }

    let Ok(start) = start_str.parse::<u64>() else {
        return RangeParseResult::Malformed;
    };
    if start >= file_len {
        return RangeParseResult::NotSatisfiable;
    }

    let cap_end = start
        .saturating_add(max_chunk.max(1).saturating_sub(1))
        .min(file_len - 1);

    let end = if end_str.is_empty() {
        cap_end
    } else {
        let Ok(req_end) = end_str.parse::<u64>() else {
            return RangeParseResult::Malformed;
        };
        if req_end < start {
            return RangeParseResult::NotSatisfiable;
        }
        req_end.min(cap_end)
    };

    RangeParseResult::Satisfied(ByteRange { start, end })
}

fn empty_status_response(status: StatusCode) -> Response<Vec<u8>> {
    Response::builder()
        .status(status)
        .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
        .header(header::ACCESS_CONTROL_ALLOW_METHODS, "GET, HEAD, OPTIONS")
        .header(header::ACCESS_CONTROL_ALLOW_HEADERS, "Range")
        .header(
            header::ACCESS_CONTROL_EXPOSE_HEADERS,
            "Content-Range, Content-Length, Accept-Ranges",
        )
        .header(header::CACHE_CONTROL, "no-store")
        .body(Vec::new())
        .unwrap_or_else(|_| Response::new(Vec::new()))
}

fn build_video_response_from_file(
    method: &Method,
    range_header: Option<&str>,
    file: &mut fs::File,
    file_len: u64,
    mime: &str,
) -> Response<Vec<u8>> {
    if *method == Method::HEAD {
        return Response::builder()
            .status(StatusCode::OK)
            .header(header::CONTENT_TYPE, mime)
            .header(header::ACCEPT_RANGES, "bytes")
            .header(header::CONTENT_LENGTH, file_len.to_string())
            .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
            .header(
                header::ACCESS_CONTROL_EXPOSE_HEADERS,
                "Content-Range, Content-Length, Accept-Ranges",
            )
            .header(header::CACHE_CONTROL, "no-store")
            .body(Vec::new())
            .unwrap_or_else(|_| empty_status_response(StatusCode::INTERNAL_SERVER_ERROR));
    }

    if let Some(range_val) = range_header {
        let range = match parse_byte_range(range_val, file_len, MAX_RANGE_CHUNK_BYTES) {
            RangeParseResult::Satisfied(r) => r,
            RangeParseResult::NotSatisfiable => {
                return Response::builder()
                    .status(StatusCode::RANGE_NOT_SATISFIABLE)
                    .header(header::CONTENT_RANGE, format!("bytes */{}", file_len))
                    .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
                    .header(header::CACHE_CONTROL, "no-store")
                    .body(Vec::new())
                    .unwrap_or_else(|_| empty_status_response(StatusCode::RANGE_NOT_SATISFIABLE));
            }
            RangeParseResult::Malformed => {
                return empty_status_response(StatusCode::BAD_REQUEST);
            }
        };

        let wanted_len = (range.end - range.start + 1) as usize;
        if file.seek(SeekFrom::Start(range.start)).is_err() {
            return empty_status_response(StatusCode::INTERNAL_SERVER_ERROR);
        }
        let mut chunk = Vec::with_capacity(wanted_len);
        if file.take(wanted_len as u64).read_to_end(&mut chunk).is_err() {
            return empty_status_response(StatusCode::INTERNAL_SERVER_ERROR);
        }
        if chunk.is_empty() {
            return empty_status_response(StatusCode::RANGE_NOT_SATISFIABLE);
        }
        let actual_end = range.start + (chunk.len() as u64) - 1;
        return Response::builder()
            .status(StatusCode::PARTIAL_CONTENT)
            .header(header::CONTENT_TYPE, mime)
            .header(header::ACCEPT_RANGES, "bytes")
            .header(
                header::CONTENT_RANGE,
                format!("bytes {}-{}/{}", range.start, actual_end, file_len),
            )
            .header(header::CONTENT_LENGTH, chunk.len().to_string())
            .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
            .header(
                header::ACCESS_CONTROL_EXPOSE_HEADERS,
                "Content-Range, Content-Length, Accept-Ranges",
            )
            .header(header::CACHE_CONTROL, "no-store")
            .body(chunk)
            .unwrap_or_else(|_| empty_status_response(StatusCode::INTERNAL_SERVER_ERROR));
    }

    if file_len == 0 {
        return Response::builder()
            .status(StatusCode::OK)
            .header(header::CONTENT_TYPE, mime)
            .header(header::ACCEPT_RANGES, "bytes")
            .header(header::CONTENT_LENGTH, "0")
            .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
            .header(header::CACHE_CONTROL, "no-store")
            .body(Vec::new())
            .unwrap_or_else(|_| empty_status_response(StatusCode::INTERNAL_SERVER_ERROR));
    }

    if file_len <= MAX_FULL_RESPONSE_BYTES {
        let mut bytes = Vec::with_capacity(file_len as usize);
        if file
            .take(MAX_FULL_RESPONSE_BYTES)
            .read_to_end(&mut bytes)
            .is_err()
        {
            return empty_status_response(StatusCode::INTERNAL_SERVER_ERROR);
        }
        return Response::builder()
            .status(StatusCode::OK)
            .header(header::CONTENT_TYPE, mime)
            .header(header::ACCEPT_RANGES, "bytes")
            .header(header::CONTENT_LENGTH, bytes.len().to_string())
            .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
            .header(
                header::ACCESS_CONTROL_EXPOSE_HEADERS,
                "Content-Range, Content-Length, Accept-Ranges",
            )
            .header(header::CACHE_CONTROL, "no-store")
            .body(bytes)
            .unwrap_or_else(|_| empty_status_response(StatusCode::INTERNAL_SERVER_ERROR));
    }

    Response::builder()
        .status(StatusCode::PAYLOAD_TOO_LARGE)
        .header(header::CONTENT_TYPE, mime)
        .header(header::ACCEPT_RANGES, "bytes")
        .header(header::CONTENT_LENGTH, "0")
        .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
        .header(
            header::ACCESS_CONTROL_EXPOSE_HEADERS,
            "Content-Range, Content-Length, Accept-Ranges",
        )
        .header(header::CACHE_CONTROL, "no-store")
        .body(Vec::new())
        .unwrap_or_else(|_| empty_status_response(StatusCode::PAYLOAD_TOO_LARGE))
}

pub fn extract_query_param(query: Option<&str>, key: &str) -> Option<String> {
    let q = query?;
    for pair in q.split('&') {
        let Some((k, v)) = pair.split_once('=') else {
            continue;
        };
        if k == key {
            return percent_decode_utf8(v).ok().filter(|s| !s.is_empty());
        }
    }
    None
}

pub fn validate_video_preview_binding(
    state: &AppBackendState,
    pt: Option<&str>,
    candidate_path: &Path,
    actual_id: &FileIdentity,
) -> Result<(), StatusCode> {
    let tok = pt
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .ok_or(StatusCode::FORBIDDEN)?;
    let entry = state.get_preview_token(tok).ok_or(StatusCode::FORBIDDEN)?;
    if entry.path_norm != norm_path_key(candidate_path) {
        return Err(StatusCode::FORBIDDEN);
    }
    if actual_id != &entry.identity {
        return Err(StatusCode::CONFLICT);
    }
    Ok(())
}

fn handle_video_request_blocking<R: Runtime>(
    app_handle: &AppHandle<R>,
    request: &Request<Vec<u8>>,
) -> Response<Vec<u8>> {
    if request.method() == Method::OPTIONS {
        return empty_status_response(StatusCode::NO_CONTENT);
    }
    if request.method() != Method::HEAD && request.method() != Method::GET {
        return empty_status_response(StatusCode::METHOD_NOT_ALLOWED);
    }

    let pt = extract_query_param(request.uri().query(), "pt");
    let raw_uri_path = request.uri().path().trim_start_matches('/');
    let Ok(decoded) = percent_decode_utf8(raw_uri_path) else {
        return empty_status_response(StatusCode::BAD_REQUEST);
    };
    if decoded.is_empty() {
        return empty_status_response(StatusCode::BAD_REQUEST);
    }

    let candidate_path = absolute_lexical_path(PathBuf::from(&decoded).as_path());
    let Some(parent_dir) = candidate_path.parent() else {
        return empty_status_response(StatusCode::FORBIDDEN);
    };
    let Some(filename) = candidate_path.file_name().and_then(|n| n.to_str()) else {
        return empty_status_response(StatusCode::BAD_REQUEST);
    };
    if filename.is_empty()
        || filename == "."
        || filename == ".."
        || filename.contains(['/', '\\', ':', '\0'])
        || !is_video_extension(filename)
    {
        return empty_status_response(StatusCode::FORBIDDEN);
    }

    let (dir_handle, dir_id) = match open_dir_handle(parent_dir) {
        Ok(res) => res,
        Err(_) => {
            if fs::symlink_metadata(parent_dir).is_err() {
                return empty_status_response(StatusCode::NOT_FOUND);
            }
            return empty_status_response(StatusCode::FORBIDDEN);
        }
    };

    let state = app_handle.state::<AppBackendState>();
    if !state.is_video_dir_identity_allowed(&dir_id) {
        return empty_status_response(StatusCode::FORBIDDEN);
    }

    const FILE_READ_ACCESS: u32 = 0x1 | 0x80; // FILE_READ_DATA | FILE_READ_ATTRIBUTES
    const ALL_SHARE: u32 = 1 | 2 | 4;

    #[cfg(windows)]
    let open_res =
        open_child_file_relative_no_follow(&dir_handle, filename, FILE_READ_ACCESS, ALL_SHARE);
    #[cfg(not(windows))]
    let open_res = {
        let _ = &dir_handle;
        open_regular_file_no_follow(&candidate_path, FILE_READ_ACCESS, ALL_SHARE)
    };
    drop(dir_handle);

    let (mut file, file_id) = match open_res {
        Ok(res) => res,
        Err(err) => {
            return match err.kind() {
                ErrorKind::NotFound => empty_status_response(StatusCode::NOT_FOUND),
                ErrorKind::InvalidInput | ErrorKind::PermissionDenied => {
                    empty_status_response(StatusCode::FORBIDDEN)
                }
                _ => empty_status_response(StatusCode::NOT_FOUND),
            };
        }
    };

    if let Err(code) =
        validate_video_preview_binding(&state, pt.as_deref(), &candidate_path, &file_id)
    {
        return empty_status_response(code);
    }

    let file_len = file_id.file_size;
    let mime = video_mime_for_filename(filename);
    let range_header = request
        .headers()
        .get(header::RANGE)
        .and_then(|v| v.to_str().ok());

    let response =
        build_video_response_from_file(request.method(), range_header, &mut file, file_len, mime);
    drop(file);
    response
}

pub fn handle_video_protocol<R: Runtime>(
    ctx: UriSchemeContext<'_, R>,
    request: Request<Vec<u8>>,
    responder: UriSchemeResponder,
) {
    let app_handle = ctx.app_handle().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let resp = handle_video_request_blocking(&app_handle, &request);
        responder.respond(resp);
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cli::StartupSource;
    use crate::fs_ops::{dir_identity_from_path, open_regular_file_no_follow};
    use tempfile::tempdir;

    #[test]
    fn decodes_percent_encoded_windows_and_korean_paths() {
        let encoded = "C%3A%5C%EC%82%AC%EC%A7%84%20%ED%8F%B4%EB%8D%94%5Cclip_01.mp4";
        assert_eq!(
            percent_decode_utf8(encoded).unwrap(),
            r"C:\사진 폴더\clip_01.mp4"
        );
        assert!(percent_decode_utf8("bad%2").is_err());
    }

    #[test]
    fn parses_http_byte_ranges_safely() {
        assert_eq!(
            parse_byte_range("bytes=0-", 1000, 256),
            RangeParseResult::Satisfied(ByteRange { start: 0, end: 255 })
        );
        assert_eq!(
            parse_byte_range("bytes=100-199", 1000, 256),
            RangeParseResult::Satisfied(ByteRange { start: 100, end: 199 })
        );
        assert_eq!(
            parse_byte_range("bytes=-50", 1000, 256),
            RangeParseResult::Satisfied(ByteRange { start: 950, end: 999 })
        );
        assert_eq!(
            parse_byte_range("bytes=1000-", 1000, 256),
            RangeParseResult::NotSatisfiable
        );
        assert_eq!(
            parse_byte_range("bytes=200-100", 1000, 256),
            RangeParseResult::NotSatisfiable
        );
        assert_eq!(
            parse_byte_range("items=0-10", 1000, 256),
            RangeParseResult::Malformed
        );
    }

    #[test]
    fn enforces_head_200_non_range_413_and_dir_identity_scope() {
        let tmp = tempdir().unwrap();
        let allowed_dir = tmp.path().join("allowed");
        let blocked_dir = tmp.path().join("blocked");
        fs::create_dir_all(&allowed_dir).unwrap();
        fs::create_dir_all(&blocked_dir).unwrap();

        let vid_path = allowed_dir.join("clip.mp4");
        fs::write(&vid_path, b"0123456789abcdef").unwrap();

        // 1. HEAD with Range still returns 200 OK with full file length and empty body
        let (mut f1, id1) = open_regular_file_no_follow(&vid_path, 0x81, 7).unwrap();
        let head_resp = build_video_response_from_file(
            &Method::HEAD,
            Some("bytes=0-3"),
            &mut f1,
            id1.file_size,
            "video/mp4",
        );
        assert_eq!(head_resp.status(), StatusCode::OK);
        assert_eq!(head_resp.headers().get(header::CONTENT_LENGTH).unwrap(), "16");
        assert!(head_resp.body().is_empty());
        drop(f1);

        // 2. GET without Range on >16 MiB returns 413 Payload Too Large with Accept-Ranges: bytes
        let (mut f2, _) = open_regular_file_no_follow(&vid_path, 0x81, 7).unwrap();
        let large_resp = build_video_response_from_file(
            &Method::GET,
            None,
            &mut f2,
            MAX_FULL_RESPONSE_BYTES + 1,
            "video/mp4",
        );
        assert_eq!(large_resp.status(), StatusCode::PAYLOAD_TOO_LARGE);
        assert_eq!(large_resp.headers().get(header::ACCEPT_RANGES).unwrap(), "bytes");
        assert!(large_resp.body().is_empty());
        drop(f2);

        // 3. DirIdentity allowlist checks and shrinks when workspace dirs change
        let backend = AppBackendState::new(StartupSource::default());
        backend.set_active_workspace_dirs(Some(&allowed_dir), Some(vec![]));
        let allowed_id = dir_identity_from_path(&allowed_dir).unwrap();
        let blocked_id = dir_identity_from_path(&blocked_dir).unwrap();
        assert!(backend.is_video_dir_identity_allowed(&allowed_id));
        assert!(!backend.is_video_dir_identity_allowed(&blocked_id));

        backend.set_active_workspace_dirs(Some(&blocked_dir), Some(vec![]));
        assert!(!backend.is_video_dir_identity_allowed(&allowed_id));
        assert!(backend.is_video_dir_identity_allowed(&blocked_id));

        // 4. Relative child open + O(1) history_dir_refcounts lifecycle
        backend.add_history_dir_identities(&[allowed_id.clone()]);
        backend.add_history_dir_identities(&[allowed_id.clone()]);
        assert!(backend.is_video_dir_identity_allowed(&allowed_id));
        backend.remove_history_dir_identities(&[allowed_id.clone()]);
        assert!(backend.is_video_dir_identity_allowed(&allowed_id));
        backend.remove_history_dir_identities(&[allowed_id.clone()]);
        assert!(!backend.is_video_dir_identity_allowed(&allowed_id));

        #[cfg(windows)]
        {
            use crate::fs_ops::{open_child_file_relative_no_follow, open_dir_handle};
            let (dir_h, dir_id) = open_dir_handle(&allowed_dir).unwrap();
            assert_eq!(dir_id, allowed_id);
            let (child_h, child_id) =
                open_child_file_relative_no_follow(&dir_h, "clip.mp4", 0x81, 7).unwrap();
            assert_eq!(child_id.file_size, 16);
            drop(child_h);
            assert!(open_child_file_relative_no_follow(&dir_h, "..", 0x81, 7).is_err());
            assert!(open_child_file_relative_no_follow(&dir_h, "clip.mp4:ads", 0x81, 7).is_err());
        }

        // 5. Video preview token binding rejects missing/mismatched token with 403 and modified file with 409
        let other_vid_path = allowed_dir.join("other.mp4");
        fs::write(&other_vid_path, b"other-video-bytes").unwrap();
        let (_f_other, other_id) = open_regular_file_no_follow(&other_vid_path, 0x80, 7).unwrap();
        let pt = backend.issue_preview_token(&vid_path, id1.clone(), None);
        assert_eq!(extract_query_param(Some(&format!("foo=1&pt={}", pt)), "pt").as_deref(), Some(pt.as_str()));
        assert!(validate_video_preview_binding(&backend, Some(&pt), &vid_path, &id1).is_ok());
        assert_eq!(
            validate_video_preview_binding(&backend, None, &vid_path, &id1),
            Err(StatusCode::FORBIDDEN)
        );
        assert_eq!(
            validate_video_preview_binding(&backend, Some(&pt), &other_vid_path, &other_id),
            Err(StatusCode::FORBIDDEN)
        );
        let mut modified_id = id1.clone();
        modified_id.file_size += 1;
        assert_eq!(
            validate_video_preview_binding(&backend, Some(&pt), &vid_path, &modified_id),
            Err(StatusCode::CONFLICT)
        );
    }
}
