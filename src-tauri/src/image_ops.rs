use crate::cli::clean_path_string;
use crate::fs_ops::{is_heif_extension, is_raw_extension, is_video_extension};
use chrono::NaiveDateTime;
use image::codecs::jpeg::JpegEncoder;
use image::{ExtendedColorType, ImageDecoder, ImageEncoder, ImageFormat, ImageReader};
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
    pub media_kind: String,
    pub width: u32,
    pub height: u32,
    pub mime: String,
    pub badge_tags: String,
    pub sidecars: Vec<String>,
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
            let filename = path.file_name().and_then(|n| n.to_str()).unwrap_or("");
            if is_video_extension(filename) || !path.is_file() {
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

pub fn extract_embedded_jpeg(raw_bytes: &[u8]) -> Option<&[u8]> {
    if raw_bytes.len() < 4 {
        return None;
    }
    let mut best: Option<&[u8]> = None;
    let mut pos = 0usize;
    let total = raw_bytes.len();

    while pos + 3 < total {
        let Some(rel_start) = raw_bytes[pos..].windows(3).position(|w| w == [0xFF, 0xD8, 0xFF]) else {
            break;
        };
        let start = pos + rel_start;
        if let Some(end) = scan_jpeg_end(raw_bytes, start) {
            if end > start + 4 {
                let candidate = &raw_bytes[start..end];
                if best.map(|b| candidate.len() > b.len()).unwrap_or(true) {
                    best = Some(candidate);
                }
                pos = end;
            } else {
                pos = start + 3;
            }
        } else {
            pos = start + 3;
        }
    }

    best.filter(|b| b.len() >= 128)
}

fn scan_jpeg_end(buf: &[u8], start: usize) -> Option<usize> {
    let n = buf.len();
    let mut idx = start + 2;
    let mut in_scan = false;

    while idx + 1 < n {
        if in_scan {
            let rel_ff = buf[idx..].iter().position(|&b| b == 0xFF)?;
            let ff = idx + rel_ff;
            if ff + 1 >= n {
                return None;
            }
            let marker = buf[ff + 1];
            if marker == 0x00 || (0xD0..=0xD7).contains(&marker) {
                idx = ff + 2;
                continue;
            }
            if marker == 0xFF {
                idx = ff + 1;
                continue;
            }
            if marker == 0xD9 {
                return Some(ff + 2);
            }
            in_scan = false;
            idx = ff;
        }

        if buf[idx] != 0xFF {
            return None;
        }
        while idx < n && buf[idx] == 0xFF {
            idx += 1;
        }
        if idx >= n {
            return None;
        }
        let marker = buf[idx];
        idx += 1;
        if marker == 0x00 {
            return None;
        }
        if marker == 0xD9 {
            return Some(idx);
        }
        if marker == 0x01 || (0xD0..=0xD8).contains(&marker) {
            continue;
        }
        if idx + 2 > n {
            return None;
        }
        let seg_len = u16::from_be_bytes([buf[idx], buf[idx + 1]]) as usize;
        if seg_len < 2 || idx + seg_len > n {
            return None;
        }
        idx += seg_len;
        if marker == 0xDA {
            in_scan = true;
        }
    }
    None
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

fn read_exif_taken_ts_from_exif(exif: &exif::Exif) -> Option<i64> {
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

pub fn get_taken_date_timestamp(path: &Path) -> Option<i64> {
    let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("");
    if is_video_extension(name) {
        return None;
    }

    if let Ok(file) = fs::File::open(path) {
        let mut reader = std::io::BufReader::new(file);
        if let Ok(exif) = exif::Reader::new().read_from_container(&mut reader) {
            if let Some(ts) = read_exif_taken_ts_from_exif(&exif) {
                return Some(ts);
            }
        }
    }

    if is_raw_extension(name) {
        let raw_bytes = fs::read(path).ok()?;
        let jpeg = extract_embedded_jpeg(&raw_bytes)?;
        let mut cursor = Cursor::new(jpeg);
        let exif = exif::Reader::new().read_from_container(&mut cursor).ok()?;
        return read_exif_taken_ts_from_exif(&exif);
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

fn has_heif_irot_box(raw_bytes: &[u8]) -> bool {
    let scan_end = raw_bytes
        .windows(4)
        .position(|w| w == b"mdat")
        .unwrap_or_else(|| raw_bytes.len().min(65536));
    raw_bytes[..scan_end.min(raw_bytes.len())]
        .windows(4)
        .any(|w| w == b"irot")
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

fn encode_dynamic_image(oriented: image::DynamicImage) -> Result<RenderedPhoto, String> {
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
        let encoder = JpegEncoder::new_with_quality(&mut out_bytes, 90);
        encoder
            .write_image(
                rgb.as_raw(),
                width,
                height,
                image::ExtendedColorType::Rgb8,
            )
            .map_err(|e| format!("JPEG 인코드 실패: {}", e))?;
        "image/jpeg".to_string()
    };

    Ok(RenderedPhoto {
        bytes: out_bytes,
        mime,
        width,
        height,
    })
}

#[cfg(windows)]
struct ComGuard(bool);

#[cfg(windows)]
impl Drop for ComGuard {
    fn drop(&mut self) {
        if self.0 {
            unsafe {
                windows::Win32::System::Com::CoUninitialize();
            }
        }
    }
}

#[cfg(windows)]
fn decode_via_windows_wic(raw_bytes: &[u8]) -> Result<image::DynamicImage, String> {
    use windows::Win32::Graphics::Imaging::{
        CLSID_WICImagingFactory, GUID_WICPixelFormat24bppRGB, IWICImagingFactory,
        WICBitmapDitherTypeNone, WICBitmapPaletteTypeCustom, WICDecodeMetadataCacheOnDemand,
    };
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED,
    };

    const WINCODEC_ERR_COMPONENTNOTFOUND: i32 = 0x88982F50u32 as i32;

    unsafe {
        let hr = CoInitializeEx(None, COINIT_MULTITHREADED);
        let _com_guard = ComGuard(hr.is_ok());

        let factory: IWICImagingFactory =
            CoCreateInstance(&CLSID_WICImagingFactory, None, CLSCTX_INPROC_SERVER)
                .map_err(|e| format!("Windows WIC 팩터리 초기화 실패: {}", e))?;

        let stream = factory
            .CreateStream()
            .map_err(|e| format!("Windows WIC 스트림 생성 실패: {}", e))?;
        stream
            .InitializeFromMemory(raw_bytes)
            .map_err(|e| format!("Windows WIC 메모리 스트림 초기화 실패: {}", e))?;

        let decoder = match factory.CreateDecoderFromStream(
            &stream,
            std::ptr::null(),
            WICDecodeMetadataCacheOnDemand,
        ) {
            Ok(dec) => dec,
            Err(e) => {
                if e.code().0 == WINCODEC_ERR_COMPONENTNOTFOUND {
                    return Err(
                        "Windows HEIF/RAW 이미지 확장(Microsoft Store)이 설치되어 있지 않아 이 파일을 열 수 없습니다."
                            .to_string(),
                    );
                }
                return Err(format!("Windows WIC 디코더 열기 실패: {}", e));
            }
        };

        let frame = decoder
            .GetFrame(0)
            .map_err(|e| format!("Windows WIC 프레임 읽기 실패: {}", e))?;
        let mut width = 0u32;
        let mut height = 0u32;
        frame
            .GetSize(&mut width, &mut height)
            .map_err(|e| format!("Windows WIC 해상도 확인 실패: {}", e))?;
        if width == 0 || height == 0 {
            return Err("잘못된 이미지 크기입니다.".to_string());
        }

        let converter = factory
            .CreateFormatConverter()
            .map_err(|e| format!("Windows WIC 포맷 변환기 생성 실패: {}", e))?;
        converter
            .Initialize(
                &frame,
                &GUID_WICPixelFormat24bppRGB,
                WICBitmapDitherTypeNone,
                None,
                0.0,
                WICBitmapPaletteTypeCustom,
            )
            .map_err(|e| format!("Windows WIC RGB 변환 초기화 실패: {}", e))?;

        let stride = width
            .checked_mul(3)
            .ok_or_else(|| "이미지 버퍼 크기 초과".to_string())?;
        let buf_len = (stride as usize)
            .checked_mul(height as usize)
            .ok_or_else(|| "이미지 버퍼 크기 초과".to_string())?;
        let mut rgb_buf = vec![0u8; buf_len];
        converter
            .CopyPixels(std::ptr::null(), stride, &mut rgb_buf)
            .map_err(|e| format!("Windows WIC 픽셀 복사 실패: {}", e))?;

        drop(converter);
        drop(frame);
        drop(decoder);
        drop(stream);
        drop(factory);

        let rgb = image::RgbImage::from_raw(width, height, rgb_buf)
            .ok_or_else(|| "Windows WIC RGB 버퍼 구성 실패".to_string())?;
        Ok(image::DynamicImage::ImageRgb8(rgb))
    }
}

#[cfg(not(windows))]
fn decode_via_windows_wic(_raw_bytes: &[u8]) -> Result<image::DynamicImage, String> {
    Err("Windows WIC 디코더는 Windows에서만 지원됩니다.".to_string())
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

fn prepare_jpeg_bytes_directly(raw_bytes: &[u8]) -> Result<RenderedPhoto, String> {
    let reader = ImageReader::with_format(Cursor::new(raw_bytes), ImageFormat::Jpeg);
    let decoder = reader
        .into_decoder()
        .map_err(|e| format!("손상된 JPEG 이미지입니다: {}", e))?;
    if matches!(
        decoder.original_color_type(),
        ExtendedColorType::Cmyk8 | ExtendedColorType::Unknown(_)
    ) {
        let img = image::load_from_memory_with_format(raw_bytes, ImageFormat::Jpeg)
            .map_err(|e| format!("JPEG 디코드 실패: {}", e))?;
        let ori = detect_exif_orientation(raw_bytes);
        return encode_dynamic_image(apply_orientation(img, ori));
    }

    let dims = imagesize::blob_size(raw_bytes)
        .map_err(|e| format!("이미지 크기 확인 실패: {}", e))?;
    let (raw_w, raw_h) = (dims.width as u32, dims.height as u32);
    if raw_w == 0 || raw_h == 0 {
        return Err("잘못된 이미지 크기입니다.".to_string());
    }
    let ori = detect_exif_orientation(raw_bytes);
    let (width, height) = if matches!(ori, 5 | 6 | 7 | 8) {
        (raw_h, raw_w)
    } else {
        (raw_w, raw_h)
    };
    Ok(RenderedPhoto {
        bytes: raw_bytes.to_vec(),
        mime: "image/jpeg".to_string(),
        width,
        height,
    })
}

pub fn prepare_photo_for_display(path: &Path) -> Result<RenderedPhoto, String> {
    // 전체 바이트를 메모리에 읽고 파일 핸들을 즉시 닫아 Windows 파일 잠금을 방지한다.
    let raw_bytes = fs::read(path).map_err(|e| format!("이미지 파일을 읽을 수 없습니다: {}", e))?;
    if raw_bytes.is_empty() {
        return Err("빈 이미지 파일입니다.".to_string());
    }

    let filename = path.file_name().and_then(|n| n.to_str()).unwrap_or("");

    // 1. HEIC / HEIF (Windows WIC)
    if is_heif_extension(filename) {
        let mut img = decode_via_windows_wic(&raw_bytes)?;
        if !has_heif_irot_box(&raw_bytes) {
            let ori = detect_exif_orientation(&raw_bytes);
            if (2..=8).contains(&ori) {
                img = apply_orientation(img, ori);
            }
        }
        return encode_dynamic_image(img);
    }

    // 2. DSLR / ProRAW (순수 Rust 내장 JPEG 추출 우선 -> Windows WIC 폴백)
    if is_raw_extension(filename) {
        let outer_ori = detect_exif_orientation(&raw_bytes);
        if let Some(jpeg) = extract_embedded_jpeg(&raw_bytes) {
            let inner_ori = detect_exif_orientation(jpeg);
            if outer_ori == 1 || inner_ori == outer_ori {
                if let Ok(direct) = prepare_jpeg_bytes_directly(jpeg) {
                    return Ok(direct);
                }
            }
            if let Ok(img) = image::load_from_memory_with_format(jpeg, ImageFormat::Jpeg) {
                let effective_ori = if inner_ori != 1 { inner_ori } else { outer_ori };
                return encode_dynamic_image(apply_orientation(img, effective_ori));
            }
        }
        if let Ok(mut img) = decode_via_windows_wic(&raw_bytes) {
            if (2..=8).contains(&outer_ori) {
                img = apply_orientation(img, outer_ori);
            }
            return encode_dynamic_image(img);
        }
        let img = image::load_from_memory(&raw_bytes)
            .map_err(|e| format!("RAW 미리보기를 디코드할 수 없습니다: {}", e))?;
        return encode_dynamic_image(apply_orientation(img, outer_ori));
    }

    // 3. 표준 이미지 (JPEG / PNG / GIF / BMP / TIFF / WebP / JFIF)
    let format = ImageReader::new(Cursor::new(&raw_bytes))
        .with_guessed_format()
        .map_err(|e| format!("이미지 형식을 판별할 수 없습니다: {}", e))?
        .format()
        .or_else(|| ImageFormat::from_path(path).ok())
        .ok_or_else(|| "지원하지 않는 이미지 형식입니다.".to_string())?;

    let orientation = detect_exif_orientation(&raw_bytes);

    let needs_transcode = match format {
        ImageFormat::Tiff => true,
        ImageFormat::Jpeg => return prepare_jpeg_bytes_directly(&raw_bytes),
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
        return encode_dynamic_image(apply_orientation(img, orientation));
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

    #[test]
    fn extracts_largest_embedded_jpeg_from_raw_and_prepares_dng() {
        let tmp = tempdir().unwrap();

        let mut tiny_jpg = Vec::new();
        let tiny_img: ImageBuffer<Rgb<u8>, Vec<u8>> =
            ImageBuffer::from_pixel(16, 12, Rgb([10, 10, 10]));
        tiny_img
            .write_to(&mut Cursor::new(&mut tiny_jpg), ImageFormat::Jpeg)
            .unwrap();

        let mut full_jpg = Vec::new();
        let full_img: ImageBuffer<Rgb<u8>, Vec<u8>> =
            ImageBuffer::from_pixel(180, 120, Rgb([40, 130, 210]));
        full_img
            .write_to(&mut Cursor::new(&mut full_jpg), ImageFormat::Jpeg)
            .unwrap();

        let mut raw_payload = b"II*\x00\x08\x00\x00\x00".to_vec();
        raw_payload.extend_from_slice(&[0u8; 32]);
        raw_payload.extend_from_slice(&tiny_jpg);
        raw_payload.extend_from_slice(&[0u8; 16]);
        raw_payload.extend_from_slice(&full_jpg);
        raw_payload.extend_from_slice(&[0u8; 16]);

        let extracted = extract_embedded_jpeg(&raw_payload).unwrap();
        assert_eq!(extracted, full_jpg.as_slice());

        let dng_path = tmp.path().join("RAW_0001.dng");
        fs::write(&dng_path, &raw_payload).unwrap();
        let rendered = prepare_photo_for_display(&dng_path).unwrap();
        assert_eq!((rendered.width, rendered.height), (180, 120));
        assert_eq!(rendered.mime, "image/jpeg");
    }

    #[cfg(windows)]
    #[test]
    fn windows_wic_decodes_in_memory_png() {
        let mut png_bytes = Vec::new();
        let img: ImageBuffer<Rgb<u8>, Vec<u8>> =
            ImageBuffer::from_pixel(36, 24, Rgb([90, 180, 70]));
        img.write_to(&mut Cursor::new(&mut png_bytes), ImageFormat::Png)
            .unwrap();
        let decoded = decode_via_windows_wic(&png_bytes).unwrap();
        assert_eq!((decoded.width(), decoded.height()), (36, 24));
    }

    #[test]
    fn detects_heif_irot_box_before_mdat() {
        let before_mdat = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00meta....irot....mdat....";
        assert!(has_heif_irot_box(before_mdat));

        let after_mdat = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00meta....mdat....irot....";
        assert!(!has_heif_irot_box(after_mdat));
    }

    #[test]
    fn raw_embedded_jpeg_preserves_orientation_and_exif_date() {
        let tmp = tempdir().unwrap();
        let mut base_jpg = Vec::new();
        let img: ImageBuffer<Rgb<u8>, Vec<u8>> =
            ImageBuffer::from_pixel(120, 80, Rgb([30, 90, 180]));
        img.write_to(&mut Cursor::new(&mut base_jpg), ImageFormat::Jpeg)
            .unwrap();
        assert_eq!(&base_jpg[..2], b"\xFF\xD8");

        let mut tiff = Vec::new();
        tiff.extend_from_slice(b"II*\x00");
        tiff.extend_from_slice(&8u32.to_le_bytes());
        tiff.extend_from_slice(&2u16.to_le_bytes()); // IFD0 count = 2
        // Entry 1: Orientation (0x0112), SHORT(3), count=1, value=6
        tiff.extend_from_slice(&0x0112u16.to_le_bytes());
        tiff.extend_from_slice(&3u16.to_le_bytes());
        tiff.extend_from_slice(&1u32.to_le_bytes());
        tiff.extend_from_slice(&6u16.to_le_bytes());
        tiff.extend_from_slice(&0u16.to_le_bytes());
        // Entry 2: DateTime (0x0132), ASCII(2), count=20, offset=38
        tiff.extend_from_slice(&0x0132u16.to_le_bytes());
        tiff.extend_from_slice(&2u16.to_le_bytes());
        tiff.extend_from_slice(&20u32.to_le_bytes());
        tiff.extend_from_slice(&38u32.to_le_bytes());
        tiff.extend_from_slice(&0u32.to_le_bytes()); // next IFD
        tiff.extend_from_slice(b"2026:11:24 15:04:05\0");

        let mut jpg_with_exif = Vec::new();
        jpg_with_exif.extend_from_slice(b"\xFF\xD8\xFF\xE1");
        let seg_len = (2 + 6 + tiff.len()) as u16;
        jpg_with_exif.extend_from_slice(&seg_len.to_be_bytes());
        jpg_with_exif.extend_from_slice(b"Exif\0\0");
        jpg_with_exif.extend_from_slice(&tiff);
        jpg_with_exif.extend_from_slice(&base_jpg[2..]);

        let mut dng_payload = b"II*\x00\x08\x00\x00\x00".to_vec();
        dng_payload.extend_from_slice(&[0u8; 40]);
        dng_payload.extend_from_slice(&jpg_with_exif);
        let dng_path = tmp.path().join("PORTRAIT_RAW.dng");
        fs::write(&dng_path, &dng_payload).unwrap();

        // Orientation 6 swaps 120x80 -> 80x120 in meta
        let rendered = prepare_photo_for_display(&dng_path).unwrap();
        assert_eq!((rendered.width, rendered.height), (80, 120));

        // Taken date should resolve from embedded JPEG EXIF
        let ts = get_taken_date_timestamp(&dng_path).unwrap();
        let expected = parse_taken_date_str("2026:11:24 15:04:05").unwrap();
        assert_eq!(ts, expected);
    }
}
