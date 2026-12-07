use crate::cli::clean_path_string;
use chrono::NaiveDateTime;
use image::{ExtendedColorType, ImageDecoder, ImageFormat, ImageReader};
use lru::LruCache;
use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::fs;
use std::io::Cursor;
use std::num::NonZeroUsize;
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::UNIX_EPOCH;

#[derive(Debug, Clone)]
pub struct RenderedPhoto {
    pub bytes: Vec<u8>,
    pub mime: String,
    pub width: u32,
    pub height: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PhotoMetaResponse {
    pub width: u32,
    pub height: u32,
    pub mime: String,
}

#[derive(Debug, Clone, Hash, PartialEq, Eq)]
struct CacheKey {
    path_norm: String,
    mtime_ns: u128,
    size: u64,
}

impl CacheKey {
    fn from_path(path: &Path) -> Result<Self, String> {
        let meta = fs::metadata(path).map_err(|e| format!("사진 파일 접근 실패: {}", e))?;
        let mtime_ns = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let cleaned = clean_path_string(path);
        let norm = if cfg!(windows) {
            cleaned.to_lowercase()
        } else {
            cleaned
        };
        Ok(Self {
            path_norm: norm,
            mtime_ns,
            size: meta.len(),
        })
    }
}

struct CacheInner {
    lru: LruCache<CacheKey, Arc<RenderedPhoto>>,
    generation: u64,
    inflight: HashSet<CacheKey>,
}

pub struct PhotoCacheState {
    inner: Mutex<CacheInner>,
}

impl PhotoCacheState {
    pub fn new(capacity: usize) -> Self {
        let cap = NonZeroUsize::new(capacity.max(2)).unwrap();
        Self {
            inner: Mutex::new(CacheInner {
                lru: LruCache::new(cap),
                generation: 0,
                inflight: HashSet::new(),
            }),
        }
    }

    pub fn invalidate_preloads(&self) {
        if let Ok(mut guard) = self.inner.lock() {
            guard.generation += 1;
            guard.inflight.clear();
        }
    }

    pub fn clear(&self) {
        if let Ok(mut guard) = self.inner.lock() {
            guard.generation += 1;
            guard.inflight.clear();
            guard.lru.clear();
        }
    }

    pub fn get_or_load(&self, path: &Path) -> Result<Arc<RenderedPhoto>, String> {
        let key = CacheKey::from_path(path)?;
        if let Ok(mut guard) = self.inner.lock() {
            if let Some(hit) = guard.lru.get(&key) {
                return Ok(Arc::clone(hit));
            }
        }

        let loaded = Arc::new(prepare_photo_for_display(path)?);
        if let Ok(mut guard) = self.inner.lock() {
            guard.lru.put(key, Arc::clone(&loaded));
        }
        Ok(loaded)
    }

    pub fn preload_paths(self: &Arc<Self>, paths: Vec<String>) {
        let current_gen = match self.inner.lock() {
            Ok(g) => g.generation,
            Err(_) => return,
        };

        for raw_path in paths {
            let path = Path::new(&raw_path);
            if !path.is_file() {
                continue;
            }
            let Ok(key) = CacheKey::from_path(path) else {
                continue;
            };
            {
                let Ok(mut guard) = self.inner.lock() else {
                    return;
                };
                if guard.lru.contains(&key) || guard.inflight.contains(&key) {
                    continue;
                }
                guard.inflight.insert(key.clone());
            }

            let cache_arc = Arc::clone(self);
            let path_buf = path.to_path_buf();
            rayon::spawn(move || {
                let valid = cache_arc
                    .inner
                    .lock()
                    .map(|g| g.generation == current_gen)
                    .unwrap_or(false);
                if valid {
                    if let Ok(rendered) = prepare_photo_for_display(&path_buf) {
                        if let Ok(mut guard) = cache_arc.inner.lock() {
                            if guard.generation == current_gen {
                                guard.lru.put(key.clone(), Arc::new(rendered));
                            }
                        }
                    }
                }
                if let Ok(mut guard) = cache_arc.inner.lock() {
                    guard.inflight.remove(&key);
                }
            });
        }
    }
}

pub fn parse_taken_date_str(raw: &str) -> Option<i64> {
    let cleaned = raw.replace('\0', "");
    let trimmed = cleaned.trim();
    if trimmed.is_empty() {
        return None;
    }
    let prefix_19 = if trimmed.len() >= 19 {
        &trimmed[..19]
    } else {
        trimmed
    };
    let formats = [
        "%Y:%m:%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
    ];
    for candidate in [trimmed, prefix_19] {
        for fmt in formats {
            if let Ok(dt) = NaiveDateTime::parse_from_str(candidate, fmt) {
                return Some(dt.and_utc().timestamp_millis());
            }
        }
    }
    let short_formats = ["%Y:%m:%d %H:%M", "%Y-%m-%d %H:%M"];
    for fmt in short_formats {
        if let Ok(dt) = NaiveDateTime::parse_from_str(trimmed, fmt) {
            return Some(dt.and_utc().timestamp_millis());
        }
    }
    None
}

pub fn get_taken_date_timestamp(path: &Path) -> Option<i64> {
    let file = fs::File::open(path).ok()?;
    let mut reader = std::io::BufReader::new(file);
    let exif = exif::Reader::new().read_from_container(&mut reader).ok()?;

    for tag in [
        exif::Tag::DateTimeOriginal,
        exif::Tag::DateTimeDigitized,
        exif::Tag::DateTime,
    ] {
        if let Some(field) = exif.get_field(tag, exif::In::PRIMARY) {
            let text = field.display_value().to_string();
            if let Some(ts) = parse_taken_date_str(&text) {
                return Some(ts);
            }
        }
    }
    None
}

fn detect_exif_orientation(bytes: &[u8]) -> u16 {
    let mut cursor = Cursor::new(bytes);
    if let Ok(exif) = exif::Reader::new().read_from_container(&mut cursor) {
        if let Some(field) = exif.get_field(exif::Tag::Orientation, exif::In::PRIMARY) {
            if let Some(v) = field.value.get_uint(0) {
                if (1..=8).contains(&v) {
                    return v as u16;
                }
            }
        }
    }
    1
}

fn apply_orientation(img: image::DynamicImage, orientation: u16) -> image::DynamicImage {
    match orientation {
        2 => img.fliph(),
        3 => img.rotate180(),
        4 => img.flipv(),
        5 => img.rotate90().fliph(),
        6 => img.rotate90(),
        7 => img.rotate270().fliph(),
        8 => img.rotate270(),
        _ => img,
    }
}

fn format_mime(fmt: ImageFormat) -> &'static str {
    match fmt {
        ImageFormat::Jpeg => "image/jpeg",
        ImageFormat::Png => "image/png",
        ImageFormat::Gif => "image/gif",
        ImageFormat::Bmp => "image/bmp",
        ImageFormat::WebP => "image/webp",
        ImageFormat::Tiff => "image/tiff",
        _ => "application/octet-stream",
    }
}

pub fn prepare_photo_for_display(path: &Path) -> Result<RenderedPhoto, String> {
    // 전체 바이트를 메모리에 읽고 파일 핸들을 즉시 닫아 Windows 파일 잠금을 방지한다.
    let raw_bytes = fs::read(path).map_err(|e| format!("이미지 파일을 읽을 수 없습니다: {}", e))?;
    if raw_bytes.is_empty() {
        return Err("빈 이미지 파일입니다.".to_string());
    }

    let format = ImageReader::new(Cursor::new(&raw_bytes))
        .with_guessed_format()
        .map_err(|e| format!("이미지 형식을 판별할 수 없습니다: {}", e))?
        .format()
        .or_else(|| ImageFormat::from_path(path).ok())
        .ok_or_else(|| "지원하지 않는 이미지 형식입니다.".to_string())?;

    let orientation = detect_exif_orientation(&raw_bytes);

    let needs_transcode = match format {
        ImageFormat::Tiff => true,
        ImageFormat::Jpeg => {
            let reader = ImageReader::with_format(Cursor::new(&raw_bytes), ImageFormat::Jpeg);
            let decoder = reader
                .into_decoder()
                .map_err(|e| format!("손상된 JPEG 이미지입니다: {}", e))?;
            matches!(
                decoder.original_color_type(),
                ExtendedColorType::Cmyk8 | ExtendedColorType::Unknown(_)
            )
        }
        ImageFormat::Png | ImageFormat::Gif | ImageFormat::Bmp | ImageFormat::WebP => {
            let reader = ImageReader::with_format(Cursor::new(&raw_bytes), format);
            if let Err(e) = reader.into_decoder() {
                return Err(format!("손상된 이미지 파일입니다: {}", e));
            }
            false
        }
        _ => true,
    };

    if needs_transcode {
        let img = image::load_from_memory_with_format(&raw_bytes, format)
            .or_else(|_| image::load_from_memory(&raw_bytes))
            .map_err(|e| format!("이미지 디코드 실패: {}", e))?;
        let oriented = apply_orientation(img, orientation);
        let width = oriented.width();
        let height = oriented.height();
        if width == 0 || height == 0 {
            return Err("잘못된 이미지 크기입니다.".to_string());
        }

        let has_alpha = oriented.color().has_alpha();
        let mut out_bytes = Vec::new();
        let mime = if has_alpha {
            let rgba = oriented.to_rgba8();
            let dyn_rgba = image::DynamicImage::ImageRgba8(rgba);
            dyn_rgba
                .write_to(&mut Cursor::new(&mut out_bytes), ImageFormat::Png)
                .map_err(|e| format!("PNG 인코드 실패: {}", e))?;
            "image/png".to_string()
        } else {
            let rgb = oriented.to_rgb8();
            let dyn_rgb = image::DynamicImage::ImageRgb8(rgb);
            dyn_rgb
                .write_to(&mut Cursor::new(&mut out_bytes), ImageFormat::Jpeg)
                .map_err(|e| format!("JPEG 인코드 실패: {}", e))?;
            "image/jpeg".to_string()
        };

        return Ok(RenderedPhoto {
            bytes: out_bytes,
            mime,
            width,
            height,
        });
    }

    let dims = imagesize::blob_size(&raw_bytes)
        .map_err(|e| format!("이미지 크기 확인 실패: {}", e))?;
    let (raw_w, raw_h) = (dims.width as u32, dims.height as u32);
    if raw_w == 0 || raw_h == 0 {
        return Err("잘못된 이미지 크기입니다.".to_string());
    }
    let (width, height) = if matches!(orientation, 5 | 6 | 7 | 8) {
        (raw_h, raw_w)
    } else {
        (raw_w, raw_h)
    };

    Ok(RenderedPhoto {
        bytes: raw_bytes,
        mime: format_mime(format).to_string(),
        width,
        height,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::{ImageBuffer, Rgb};
    use tempfile::tempdir;

    #[test]
    fn parses_exif_date_variants() {
        assert!(parse_taken_date_str("2026:11:24 14:30:05").is_some());
        assert!(parse_taken_date_str("2026-11-24 14:30").is_some());
        assert!(parse_taken_date_str("2026/11/24 14:30:05+09:00").is_some());
        assert!(parse_taken_date_str("not-a-date").is_none());
    }

    #[test]
    fn prepares_tiff_and_rejects_corrupt_files() {
        let tmp = tempdir().unwrap();
        let tif_path = tmp.path().join("test.tif");
        let img: ImageBuffer<Rgb<u8>, Vec<u8>> =
            ImageBuffer::from_pixel(40, 20, Rgb([20, 120, 220]));
        img.save_with_format(&tif_path, ImageFormat::Tiff).unwrap();

        let rendered = prepare_photo_for_display(&tif_path).unwrap();
        assert_eq!((rendered.width, rendered.height), (40, 20));
        assert_eq!(rendered.mime, "image/jpeg");

        let corrupt_path = tmp.path().join("broken.jpg");
        fs::write(&corrupt_path, b"not a jpeg").unwrap();
        assert!(prepare_photo_for_display(&corrupt_path).is_err());
    }
}
