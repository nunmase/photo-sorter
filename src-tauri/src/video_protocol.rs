use crate::cli::{absolute_clean_path, clean_path_string};
use crate::commands::AppBackendState;
use crate::fs_ops::{is_video_extension, video_mime_for_filename};
use std::fs;
use std::io::{Read, Seek, SeekFrom};
use std::path::PathBuf;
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
    // Multi-range requests are uncommon for <video>; satisfy the first range cleanly.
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

fn handle_video_request_blocking<R: Runtime>(
    app_handle: &AppHandle<R>,
    request: &Request<Vec<u8>>,
) -> Response<Vec<u8>> {
    if request.method() == Method::OPTIONS {
        return empty_status_response(StatusCode::NO_CONTENT);
    }
    let is_head = request.method() == Method::HEAD;
    if !is_head && request.method() != Method::GET {
        return empty_status_response(StatusCode::METHOD_NOT_ALLOWED);
    }

    let raw_uri_path = request.uri().path().trim_start_matches('/');
    let Ok(decoded) = percent_decode_utf8(raw_uri_path) else {
        return empty_status_response(StatusCode::BAD_REQUEST);
    };
    if decoded.is_empty() {
        return empty_status_response(StatusCode::BAD_REQUEST);
    }

    let candidate_path = absolute_clean_path(PathBuf::from(&decoded).as_path());
    let clean_path = PathBuf::from(clean_path_string(&candidate_path));
    let filename = clean_path
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("");
    if !is_video_extension(filename) {
        return empty_status_response(StatusCode::FORBIDDEN);
    }

    let state = app_handle.state::<AppBackendState>();
    if !state.is_video_path_allowed(&clean_path) {
        return empty_status_response(StatusCode::FORBIDDEN);
    }
    if !clean_path.is_file() {
        return empty_status_response(StatusCode::NOT_FOUND);
    }

    let Ok(meta) = fs::metadata(&clean_path) else {
        return empty_status_response(StatusCode::NOT_FOUND);
    };
    let file_len = meta.len();
    let mime = video_mime_for_filename(filename);

    let range_header = request
        .headers()
        .get(header::RANGE)
        .and_then(|v| v.to_str().ok());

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
        if is_head {
            return Response::builder()
                .status(StatusCode::PARTIAL_CONTENT)
                .header(header::CONTENT_TYPE, mime)
                .header(header::ACCEPT_RANGES, "bytes")
                .header(
                    header::CONTENT_RANGE,
                    format!("bytes {}-{}/{}", range.start, range.end, file_len),
                )
                .header(header::CONTENT_LENGTH, wanted_len.to_string())
                .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
                .header(
                    header::ACCESS_CONTROL_EXPOSE_HEADERS,
                    "Content-Range, Content-Length, Accept-Ranges",
                )
                .header(header::CACHE_CONTROL, "no-store")
                .body(Vec::new())
                .unwrap_or_else(|_| empty_status_response(StatusCode::INTERNAL_SERVER_ERROR));
        }

        // Open, read the single range chunk, and drop the file handle BEFORE responding so
        // Windows never retains a handle lock during file move/rename operations.
        let chunk = {
            let Ok(mut file) = fs::File::open(&clean_path) else {
                return empty_status_response(StatusCode::NOT_FOUND);
            };
            if file.seek(SeekFrom::Start(range.start)).is_err() {
                return empty_status_response(StatusCode::INTERNAL_SERVER_ERROR);
            }
            let mut buf = Vec::with_capacity(wanted_len);
            if file.take(wanted_len as u64).read_to_end(&mut buf).is_err() {
                return empty_status_response(StatusCode::INTERNAL_SERVER_ERROR);
            }
            buf
        };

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

    if is_head {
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
        let bytes = {
            let Ok(mut file) = fs::File::open(&clean_path) else {
                return empty_status_response(StatusCode::NOT_FOUND);
            };
            let mut buf = Vec::with_capacity(file_len as usize);
            if file.read_to_end(&mut buf).is_err() {
                return empty_status_response(StatusCode::INTERNAL_SERVER_ERROR);
            }
            buf
        };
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

    // Large file without Range header: serve initial chunk with 206 so player switches to Range seeks.
    let init_len = MAX_RANGE_CHUNK_BYTES.min(file_len) as usize;
    let chunk = {
        let Ok(file) = fs::File::open(&clean_path) else {
            return empty_status_response(StatusCode::NOT_FOUND);
        };
        let mut buf = Vec::with_capacity(init_len);
        if file.take(init_len as u64).read_to_end(&mut buf).is_err() {
            return empty_status_response(StatusCode::INTERNAL_SERVER_ERROR);
        }
        buf
    };
    let actual_end = (chunk.len() as u64).saturating_sub(1);
    Response::builder()
        .status(StatusCode::PARTIAL_CONTENT)
        .header(header::CONTENT_TYPE, mime)
        .header(header::ACCEPT_RANGES, "bytes")
        .header(
            header::CONTENT_RANGE,
            format!("bytes 0-{}/{}", actual_end, file_len),
        )
        .header(header::CONTENT_LENGTH, chunk.len().to_string())
        .header(header::ACCESS_CONTROL_ALLOW_ORIGIN, "*")
        .header(
            header::ACCESS_CONTROL_EXPOSE_HEADERS,
            "Content-Range, Content-Length, Accept-Ranges",
        )
        .header(header::CACHE_CONTROL, "no-store")
        .body(chunk)
        .unwrap_or_else(|_| empty_status_response(StatusCode::INTERNAL_SERVER_ERROR))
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
}
