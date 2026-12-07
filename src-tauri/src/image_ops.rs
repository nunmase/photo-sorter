use crate::cli::{absolute_lexical_path, clean_path_string};
use crate::fs_ops::{
    file_identity_from_path_no_follow, is_heif_extension, is_raw_extension, is_video_extension,
    open_regular_file_no_follow, pin_verified_parent, DirIdentity, FileIdentity,
};
use chrono::NaiveDateTime;
use image::codecs::jpeg::JpegEncoder;
use image::{ExtendedColorType, ImageDecoder, ImageEncoder, ImageFormat, ImageReader};
use lru::LruCache;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{BufReader, Cursor, Read, Seek, SeekFrom};
use std::num::NonZeroUsize;
use std::path::Path;
use std::sync::{Arc, Condvar, Mutex};

pub const MAX_IMAGE_FILE_BYTES: u64 = 256 * 1024 * 1024;
pub const MAX_WIC_DECODE_PIXELS: u64 = 100_000_000;
pub const MAX_WIC_RGB_BYTES: usize = 300 * 1024 * 1024;

#[derive(Debug, Clone)]
pub struct RenderedPhoto {
    pub bytes: Vec<u8>,
    pub mime: String,
    pub width: u32,
    pub height: u32,
    pub file_identity: FileIdentity,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PhotoMetaResponse {
    pub media_kind: String,
    pub width: u32,
    pub height: u32,
    pub mime: String,
    pub badge_tags: String,
    pub sidecars: Vec<String>,
    pub preview_token: String,
}

#[derive(Debug, Clone, Hash, PartialEq, Eq)]
struct CacheKey {
    path_norm: String,
    identity: FileIdentity,
}

impl CacheKey {
    fn normalize_path(path: &Path) -> String {
        let cleaned = clean_path_string(&absolute_lexical_path(path));
        if cfg!(windows) {
            cleaned.to_ascii_lowercase()
        } else {
            cleaned
        }
    }

    fn from_logical_and_effective_path(
        logical_path: &Path,
        effective_path: &Path,
    ) -> Result<Self, String> {
        let identity = file_identity_from_path_no_follow(effective_path)?;
        Ok(Self {
            path_norm: Self::normalize_path(logical_path),
            identity,
        })
    }

    fn from_path(path: &Path) -> Result<Self, String> {
        Self::from_logical_and_effective_path(path, path)
    }
}

#[derive(Clone)]
enum SlotOutcome {
    Ready(Result<Arc<RenderedPhoto>, String>),
    Cancelled,
}

type LoadSlot = Arc<(Mutex<Option<SlotOutcome>>, Condvar)>;

struct CacheInner {
    lru: LruCache<CacheKey, Arc<RenderedPhoto>>,
    generation: u64,
    loading: HashMap<(u64, CacheKey), LoadSlot>,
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
                loading: HashMap::new(),
            }),
        }
    }

    pub fn invalidate_preloads(&self) {
        if let Ok(mut guard) = self.inner.lock() {
            guard.generation += 1;
        }
    }

    pub fn invalidate_paths(&self, paths: &[&Path]) {
        if let Ok(mut guard) = self.inner.lock() {
            guard.generation += 1;
            if paths.is_empty() {
                return;
            }
            let norms: HashSet<String> = paths.iter().map(|p| CacheKey::normalize_path(p)).collect();
            let stale_keys: Vec<CacheKey> = guard
                .lru
                .iter()
                .filter(|(k, _)| norms.contains(&k.path_norm))
                .map(|(k, _)| k.clone())
                .collect();
            for k in stale_keys {
                guard.lru.pop(&k);
            }
        }
    }

    pub fn clear(&self) {
        if let Ok(mut guard) = self.inner.lock() {
            guard.generation += 1;
            guard.lru.clear();
        }
    }

    pub fn get_or_load(&self, path: &Path) -> Result<Arc<RenderedPhoto>, String> {
        self.get_or_load_paths_with(path, path, prepare_photo_for_display)
    }

    pub fn get_or_load_with_effective_path(
        &self,
        logical_path: &Path,
        effective_path: &Path,
    ) -> Result<Arc<RenderedPhoto>, String> {
        self.get_or_load_paths_with(logical_path, effective_path, prepare_photo_for_display)
    }

    pub fn get_or_load_pinned(
        &self,
        logical_path: &Path,
        expected_parent_dir: Option<&DirIdentity>,
    ) -> Result<Arc<RenderedPhoto>, String> {
        match expected_parent_dir {
            Some(dir_id) => {
                let (_parent_guard, effective_path) = pin_verified_parent(logical_path, dir_id)?;
                self.get_or_load_with_effective_path(logical_path, &effective_path)
            }
            None => self.get_or_load(logical_path),
        }
    }

    #[cfg(test)]
    pub(crate) fn get_or_load_with<F>(
        &self,
        path: &Path,
        loader: F,
    ) -> Result<Arc<RenderedPhoto>, String>
    where
        F: FnOnce(&Path) -> Result<RenderedPhoto, String>,
    {
        self.get_or_load_paths_with(path, path, loader)
    }

    fn get_or_load_paths_with<F>(
        &self,
        logical_path: &Path,
        effective_path: &Path,
        loader: F,
    ) -> Result<Arc<RenderedPhoto>, String>
    where
        F: FnOnce(&Path) -> Result<RenderedPhoto, String>,
    {
        let key = CacheKey::from_logical_and_effective_path(logical_path, effective_path)?;
        let mut loader_opt = Some(loader);

        loop {
            enum Action {
                Hit(Arc<RenderedPhoto>),
                Wait(LoadSlot),
                Load(LoadSlot, u64),
            }

            let action = {
                let mut guard = self
                    .inner
                    .lock()
                    .map_err(|_| "캐시 잠금 오류".to_string())?;
                let hit_opt = guard
                    .lru
                    .get(&key)
                    .filter(|hit| hit.file_identity == key.identity)
                    .cloned();
                if let Some(hit) = hit_opt {
                    Action::Hit(hit)
                } else {
                    guard.lru.pop(&key);
                    let gen = guard.generation;
                    if let Some(existing) = guard.loading.get(&(gen, key.clone())) {
                        Action::Wait(Arc::clone(existing))
                    } else {
                        let new_slot: LoadSlot = Arc::new((Mutex::new(None), Condvar::new()));
                        guard
                            .loading
                            .insert((gen, key.clone()), Arc::clone(&new_slot));
                        Action::Load(new_slot, gen)
                    }
                }
            };

            match action {
                Action::Hit(hit) => return Ok(hit),
                Action::Wait(slot) => {
                    let (lock, cvar) = &*slot;
                    let mut result_guard =
                        lock.lock().map_err(|_| "로딩 대기 잠금 오류".to_string())?;
                    while result_guard.is_none() {
                        result_guard = cvar
                            .wait(result_guard)
                            .map_err(|_| "로딩 대기 오류".to_string())?;
                    }
                    match result_guard.as_ref() {
                        Some(SlotOutcome::Ready(res)) => return res.clone(),
                        Some(SlotOutcome::Cancelled) | None => continue,
                    }
                }
                Action::Load(slot, start_gen) => {
                    let loader_fn = loader_opt
                        .take()
                        .ok_or_else(|| "이미지 로더 상태 오류".to_string())?;
                    let load_res = loader_fn(effective_path).map(Arc::new);

                    if let Ok(mut guard) = self.inner.lock() {
                        if guard
                            .loading
                            .get(&(start_gen, key.clone()))
                            .is_some_and(|s| Arc::ptr_eq(s, &slot))
                        {
                            guard.loading.remove(&(start_gen, key.clone()));
                        }
                        if let Ok(ref rendered) = load_res {
                            if guard.generation == start_gen {
                                guard.lru.put(key.clone(), Arc::clone(rendered));
                            }
                        }
                    }

                    let (lock, cvar) = &*slot;
                    if let Ok(mut result_guard) = lock.lock() {
                        *result_guard = Some(SlotOutcome::Ready(load_res.clone()));
                        cvar.notify_all();
                    }
                    return load_res;
                }
            }
        }
    }

    pub fn preload_paths(self: &Arc<Self>, paths: Vec<String>) {
        let items = paths.into_iter().map(|p| (p, None)).collect();
        self.preload_paths_pinned(items);
    }

    pub fn preload_paths_pinned(self: &Arc<Self>, items: Vec<(String, Option<DirIdentity>)>) {
        self.preload_paths_pinned_with(items, prepare_photo_for_display);
    }

    pub(crate) fn preload_paths_pinned_with<F>(
        self: &Arc<Self>,
        items: Vec<(String, Option<DirIdentity>)>,
        loader: F,
    ) where
        F: Fn(&Path) -> Result<RenderedPhoto, String> + Send + Sync + 'static,
    {
        let loader_arc = Arc::new(loader);
        for (raw_path, expected_parent_dir) in items {
            let path = Path::new(&raw_path);
            let filename = path.file_name().and_then(|n| n.to_str()).unwrap_or("");
            if is_video_extension(filename) {
                continue;
            }
            let key = if let Some(ref dir_id) = expected_parent_dir {
                let Ok((_guard, eff)) = pin_verified_parent(path, dir_id) else {
                    continue;
                };
                if !eff.is_file() {
                    continue;
                }
                let Ok(k) = CacheKey::from_logical_and_effective_path(path, &eff) else {
                    continue;
                };
                k
            } else {
                if !path.is_file() {
                    continue;
                }
                let Ok(k) = CacheKey::from_path(path) else {
                    continue;
                };
                k
            };

            let (slot, start_gen) = {
                let Ok(mut guard) = self.inner.lock() else {
                    return;
                };
                let gen = guard.generation;
                if guard.lru.contains(&key) || guard.loading.contains_key(&(gen, key.clone())) {
                    continue;
                }
                let new_slot: LoadSlot = Arc::new((Mutex::new(None), Condvar::new()));
                guard
                    .loading
                    .insert((gen, key.clone()), Arc::clone(&new_slot));
                (new_slot, gen)
            };

            let cache_arc = Arc::clone(self);
            let loader_fn = Arc::clone(&loader_arc);
            let path_buf = path.to_path_buf();
            rayon::spawn(move || {
                let still_current = cache_arc
                    .inner
                    .lock()
                    .map(|g| g.generation == start_gen)
                    .unwrap_or(false);
                if !still_current {
                    if let Ok(mut guard) = cache_arc.inner.lock() {
                        if guard
                            .loading
                            .get(&(start_gen, key.clone()))
                            .is_some_and(|s| Arc::ptr_eq(s, &slot))
                        {
                            guard.loading.remove(&(start_gen, key.clone()));
                        }
                    }
                    let (lock, cvar) = &*slot;
                    if let Ok(mut result_guard) = lock.lock() {
                        *result_guard = Some(SlotOutcome::Cancelled);
                        cvar.notify_all();
                    }
                    return;
                }

                let load_res = if let Some(ref dir_id) = expected_parent_dir {
                    match pin_verified_parent(&path_buf, dir_id) {
                        Ok((_guard, eff)) => loader_fn(&eff).map(Arc::new),
                        Err(err) => Err(err),
                    }
                } else {
                    loader_fn(&path_buf).map(Arc::new)
                };
                if let Ok(mut guard) = cache_arc.inner.lock() {
                    if guard
                        .loading
                        .get(&(start_gen, key.clone()))
                        .is_some_and(|s| Arc::ptr_eq(s, &slot))
                    {
                        guard.loading.remove(&(start_gen, key.clone()));
                    }
                    if let Ok(ref rendered) = load_res {
                        if guard.generation == start_gen {
                            guard.lru.put(key.clone(), Arc::clone(rendered));
                        }
                    }
                }
                let (lock, cvar) = &*slot;
                if let Ok(mut result_guard) = lock.lock() {
                    *result_guard = Some(SlotOutcome::Ready(load_res));
                    cvar.notify_all();
                }
            });
        }
    }
}

pub fn extract_embedded_jpegs_sorted(raw_bytes: &[u8]) -> Vec<&[u8]> {
    if raw_bytes.len() < 4 {
        return Vec::new();
    }
    let mut candidates: Vec<&[u8]> = Vec::new();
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
                if candidate.len() >= 128 {
                    candidates.push(candidate);
                }
                pos = end;
            } else {
                pos = start + 3;
            }
        } else {
            pos = start + 3;
        }
    }

    candidates.sort_by(|a, b| b.len().cmp(&a.len()));
    candidates
}

pub fn extract_embedded_jpeg(raw_bytes: &[u8]) -> Option<&[u8]> {
    extract_embedded_jpegs_sorted(raw_bytes).into_iter().next()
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

struct BoundedReader<R> {
    inner: R,
    remaining: u64,
}

impl<R> BoundedReader<R> {
    fn new(inner: R, max_bytes: u64) -> Self {
        Self {
            inner,
            remaining: max_bytes.saturating_add(1),
        }
    }
}

impl<R: Read> Read for BoundedReader<R> {
    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        if self.remaining == 0 {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidData,
                "이미지 파일 크기가 허용 한도를 초과했습니다.",
            ));
        }
        let cap = (buf.len() as u64).min(self.remaining) as usize;
        let n = self.inner.read(&mut buf[..cap])?;
        self.remaining = self.remaining.saturating_sub(n as u64);
        if self.remaining == 0 && n > 0 {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidData,
                "이미지 파일 크기가 허용 한도를 초과했습니다.",
            ));
        }
        Ok(n)
    }
}

impl<R: Seek> Seek for BoundedReader<R> {
    fn seek(&mut self, pos: SeekFrom) -> std::io::Result<u64> {
        self.inner.seek(pos)
    }
}

fn read_handle_bounded(file: &mut fs::File, max_bytes: u64) -> Result<Vec<u8>, String> {
    let mut buf = Vec::new();
    file.take(max_bytes.saturating_add(1))
        .read_to_end(&mut buf)
        .map_err(|e| format!("이미지 파일을 읽을 수 없습니다: {}", e))?;
    if (buf.len() as u64) > max_bytes {
        return Err("이미지 파일 크기가 허용 한도(256 MiB)를 초과했습니다.".to_string());
    }
    Ok(buf)
}

pub(crate) fn read_file_bounded_with_identity(
    path: &Path,
    max_bytes: u64,
) -> Result<(Vec<u8>, FileIdentity), String> {
    const FILE_READ_ACCESS: u32 = 0x1 | 0x80; // FILE_READ_DATA | FILE_READ_ATTRIBUTES
    const ALL_SHARE: u32 = 1 | 2 | 4;
    let (mut file, identity) = open_regular_file_no_follow(path, FILE_READ_ACCESS, ALL_SHARE)
        .map_err(|e| format!("이미지 파일을 읽을 수 없습니다: {}", e))?;
    if identity.file_size > max_bytes {
        return Err("이미지 파일 크기가 허용 한도(256 MiB)를 초과했습니다.".to_string());
    }
    let bytes = read_handle_bounded(&mut file, max_bytes)?;
    drop(file);
    Ok((bytes, identity))
}

pub fn get_taken_date_timestamp(path: &Path) -> Option<i64> {
    let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("");
    if is_video_extension(name) {
        return None;
    }

    const FILE_READ_ACCESS: u32 = 0x1 | 0x80;
    const ALL_SHARE: u32 = 1 | 2 | 4;
    let (mut file, identity) =
        open_regular_file_no_follow(path, FILE_READ_ACCESS, ALL_SHARE).ok()?;
    if identity.file_size == 0 || identity.file_size > MAX_IMAGE_FILE_BYTES {
        return None;
    }

    {
        let bounded = BoundedReader::new(&mut file, MAX_IMAGE_FILE_BYTES);
        let mut reader = BufReader::new(bounded);
        if let Ok(exif) = exif::Reader::new().read_from_container(&mut reader) {
            if let Some(ts) = read_exif_taken_ts_from_exif(&exif) {
                return Some(ts);
            }
        }
    }

    if is_raw_extension(name) {
        file.seek(SeekFrom::Start(0)).ok()?;
        let raw_bytes = read_handle_bounded(&mut file, MAX_IMAGE_FILE_BYTES).ok()?;
        drop(file);
        for jpeg in extract_embedded_jpegs_sorted(&raw_bytes) {
            let mut cursor = Cursor::new(jpeg);
            if let Ok(exif) = exif::Reader::new().read_from_container(&mut cursor) {
                if let Some(ts) = read_exif_taken_ts_from_exif(&exif) {
                    return Some(ts);
                }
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

#[derive(Debug, Clone, Copy)]
struct IsoBox<'a> {
    box_type: [u8; 4],
    payload: &'a [u8],
    next_offset: usize,
}

fn read_iso_box(data: &[u8], offset: usize) -> Option<IsoBox<'_>> {
    if offset.checked_add(8)? > data.len() {
        return None;
    }
    let size32 = u32::from_be_bytes([data[offset], data[offset + 1], data[offset + 2], data[offset + 3]]) as u64;
    let box_type = [data[offset + 4], data[offset + 5], data[offset + 6], data[offset + 7]];
    let (header_len, total_size) = if size32 == 1 {
        if offset.checked_add(16)? > data.len() {
            return None;
        }
        let size64 = u64::from_be_bytes([
            data[offset + 8],
            data[offset + 9],
            data[offset + 10],
            data[offset + 11],
            data[offset + 12],
            data[offset + 13],
            data[offset + 14],
            data[offset + 15],
        ]);
        if size64 < 16 {
            return None;
        }
        (16usize, size64)
    } else if size32 == 0 {
        (8usize, (data.len() - offset) as u64)
    } else {
        if size32 < 8 {
            return None;
        }
        (8usize, size32)
    };

    let end = offset.checked_add(usize::try_from(total_size).ok()?)?;
    if end > data.len() || end < offset + header_len {
        return None;
    }
    Some(IsoBox {
        box_type,
        payload: &data[offset + header_len..end],
        next_offset: end,
    })
}

fn parse_heif_meta_primary_irot(meta_payload: &[u8]) -> bool {
    if meta_payload.len() < 4 {
        return false;
    }
    let children = &meta_payload[4..]; // FullBox version + flags

    let mut primary_id: Option<u32> = None;
    let mut irot_indices: HashSet<u16> = HashSet::new();
    let mut ipma_payloads: Vec<&[u8]> = Vec::new();

    let mut offset = 0usize;
    while let Some(b) = read_iso_box(children, offset) {
        offset = b.next_offset;
        match &b.box_type {
            b"pitm" => {
                if b.payload.len() >= 6 {
                    let version = b.payload[0];
                    if version == 0 && b.payload.len() >= 6 {
                        primary_id = Some(u16::from_be_bytes([b.payload[4], b.payload[5]]) as u32);
                    } else if version >= 1 && b.payload.len() >= 8 {
                        primary_id = Some(u32::from_be_bytes([
                            b.payload[4],
                            b.payload[5],
                            b.payload[6],
                            b.payload[7],
                        ]));
                    }
                }
            }
            b"iprp" => {
                let mut iprp_off = 0usize;
                while let Some(sub) = read_iso_box(b.payload, iprp_off) {
                    iprp_off = sub.next_offset;
                    match &sub.box_type {
                        b"ipco" => {
                            let mut ipco_off = 0usize;
                            let mut prop_idx: u16 = 1;
                            while let Some(prop) = read_iso_box(sub.payload, ipco_off) {
                                ipco_off = prop.next_offset;
                                if &prop.box_type == b"irot" {
                                    irot_indices.insert(prop_idx);
                                }
                                prop_idx = prop_idx.saturating_add(1);
                            }
                        }
                        b"ipma" => {
                            ipma_payloads.push(sub.payload);
                        }
                        _ => {}
                    }
                }
            }
            _ => {}
        }
    }

    let Some(target_id) = primary_id else {
        return false;
    };
    if irot_indices.is_empty() {
        return false;
    }

    for ipma in ipma_payloads {
        if ipma.len() < 8 {
            continue;
        }
        let version = ipma[0];
        let flags = u32::from_be_bytes([0, ipma[1], ipma[2], ipma[3]]);
        let entry_count = u32::from_be_bytes([ipma[4], ipma[5], ipma[6], ipma[7]]);
        let mut cursor = 8usize;
        let large_prop_index = (flags & 1) != 0;

        for _ in 0..entry_count {
            let item_id = if version < 1 {
                if cursor + 2 > ipma.len() {
                    break;
                }
                let v = u16::from_be_bytes([ipma[cursor], ipma[cursor + 1]]) as u32;
                cursor += 2;
                v
            } else {
                if cursor + 4 > ipma.len() {
                    break;
                }
                let v = u32::from_be_bytes([
                    ipma[cursor],
                    ipma[cursor + 1],
                    ipma[cursor + 2],
                    ipma[cursor + 3],
                ]);
                cursor += 4;
                v
            };

            if cursor >= ipma.len() {
                break;
            }
            let assoc_count = ipma[cursor] as usize;
            cursor += 1;

            for _ in 0..assoc_count {
                let prop_idx = if large_prop_index {
                    if cursor + 2 > ipma.len() {
                        return false;
                    }
                    let raw = u16::from_be_bytes([ipma[cursor], ipma[cursor + 1]]);
                    cursor += 2;
                    raw & 0x7FFF
                } else {
                    if cursor >= ipma.len() {
                        return false;
                    }
                    let raw = ipma[cursor];
                    cursor += 1;
                    (raw & 0x7F) as u16
                };

                if item_id == target_id && irot_indices.contains(&prop_idx) {
                    return true;
                }
            }
        }
    }

    false
}

pub fn has_heif_primary_irot(raw_bytes: &[u8]) -> bool {
    let mut offset = 0usize;
    while let Some(b) = read_iso_box(raw_bytes, offset) {
        offset = b.next_offset;
        if &b.box_type == b"meta" && parse_heif_meta_primary_irot(b.payload) {
            return true;
        }
    }
    false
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
        file_identity: FileIdentity::default(),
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

pub(crate) fn validate_wic_buffer_budget(
    raw_len: usize,
    width: u32,
    height: u32,
) -> Result<(u32, usize), String> {
    if raw_len == 0
        || (raw_len as u64) > MAX_IMAGE_FILE_BYTES
        || u32::try_from(raw_len).is_err()
    {
        return Err("이미지 입력 크기가 허용 한도를 초과했습니다.".to_string());
    }
    if width == 0 || height == 0 {
        return Err("잘못된 이미지 크기입니다.".to_string());
    }
    let pixels = (width as u64)
        .checked_mul(height as u64)
        .ok_or_else(|| "이미지 해상도가 허용 한도를 초과했습니다.".to_string())?;
    if pixels > MAX_WIC_DECODE_PIXELS {
        return Err("이미지 해상도가 허용 한도(1억 화소)를 초과했습니다.".to_string());
    }
    let stride = width
        .checked_mul(3)
        .ok_or_else(|| "이미지 버퍼 크기 초과".to_string())?;
    let buf_len_u64 = (stride as u64)
        .checked_mul(height as u64)
        .ok_or_else(|| "이미지 버퍼 크기 초과".to_string())?;
    if buf_len_u64 > MAX_WIC_RGB_BYTES as u64 || u32::try_from(buf_len_u64).is_err() {
        return Err("이미지 디코드 메모리 한도를 초과했습니다.".to_string());
    }
    let buf_len = usize::try_from(buf_len_u64)
        .map_err(|_| "이미지 버퍼 크기 초과".to_string())?;
    Ok((stride, buf_len))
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

    if raw_bytes.is_empty()
        || (raw_bytes.len() as u64) > MAX_IMAGE_FILE_BYTES
        || u32::try_from(raw_bytes.len()).is_err()
    {
        return Err("이미지 입력 크기가 Windows WIC 허용 한도를 초과했습니다.".to_string());
    }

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
        let (stride, buf_len) = validate_wic_buffer_budget(raw_bytes.len(), width, height)?;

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
        file_identity: FileIdentity::default(),
    })
}

fn prepare_photo_bytes_inner(path: &Path, raw_bytes: &[u8]) -> Result<RenderedPhoto, String> {
    let filename = path.file_name().and_then(|n| n.to_str()).unwrap_or("");

    // 1. HEIC / HEIF (Windows WIC)
    if is_heif_extension(filename) {
        let mut img = decode_via_windows_wic(raw_bytes)?;
        if !has_heif_primary_irot(raw_bytes) {
            let ori = detect_exif_orientation(raw_bytes);
            if (2..=8).contains(&ori) {
                img = apply_orientation(img, ori);
            }
        }
        return encode_dynamic_image(img);
    }

    // 2. DSLR / ProRAW (순수 Rust 내장 JPEG 추출 및 실제 디코드 검증 -> 작은 후보/Windows WIC 폴백)
    if is_raw_extension(filename) {
        let outer_ori = detect_exif_orientation(raw_bytes);
        for jpeg in extract_embedded_jpegs_sorted(raw_bytes) {
            let Ok(img) = image::load_from_memory_with_format(jpeg, ImageFormat::Jpeg) else {
                continue;
            };
            let inner_ori = detect_exif_orientation(jpeg);
            if outer_ori == 1 || inner_ori == outer_ori {
                if let Ok(direct) = prepare_jpeg_bytes_directly(jpeg) {
                    return Ok(direct);
                }
            }
            let effective_ori = if inner_ori != 1 { inner_ori } else { outer_ori };
            return encode_dynamic_image(apply_orientation(img, effective_ori));
        }
        if let Ok(mut img) = decode_via_windows_wic(raw_bytes) {
            if (2..=8).contains(&outer_ori) {
                img = apply_orientation(img, outer_ori);
            }
            return encode_dynamic_image(img);
        }
        let img = image::load_from_memory(raw_bytes)
            .map_err(|e| format!("RAW 미리보기를 디코드할 수 없습니다: {}", e))?;
        return encode_dynamic_image(apply_orientation(img, outer_ori));
    }

    // 3. 표준 이미지 (JPEG / PNG / GIF / BMP / TIFF / WebP / JFIF)
    let format = ImageReader::new(Cursor::new(raw_bytes))
        .with_guessed_format()
        .map_err(|e| format!("이미지 형식을 판별할 수 없습니다: {}", e))?
        .format()
        .or_else(|| ImageFormat::from_path(path).ok())
        .ok_or_else(|| "지원하지 않는 이미지 형식입니다.".to_string())?;

    let orientation = detect_exif_orientation(raw_bytes);

    let needs_transcode = match format {
        ImageFormat::Tiff => true,
        ImageFormat::Jpeg => return prepare_jpeg_bytes_directly(raw_bytes),
        ImageFormat::Png | ImageFormat::Gif | ImageFormat::Bmp | ImageFormat::WebP => {
            let reader = ImageReader::with_format(Cursor::new(raw_bytes), format);
            if let Err(e) = reader.into_decoder() {
                return Err(format!("손상된 이미지 파일입니다: {}", e));
            }
            false
        }
        _ => true,
    };

    if needs_transcode {
        let img = image::load_from_memory_with_format(raw_bytes, format)
            .or_else(|_| image::load_from_memory(raw_bytes))
            .map_err(|e| format!("이미지 디코드 실패: {}", e))?;
        return encode_dynamic_image(apply_orientation(img, orientation));
    }

    let dims = imagesize::blob_size(raw_bytes)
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
        bytes: raw_bytes.to_vec(),
        mime: format_mime(format).to_string(),
        width,
        height,
        file_identity: FileIdentity::default(),
    })
}

pub fn prepare_photo_for_display(path: &Path) -> Result<RenderedPhoto, String> {
    // 단일 핸들로 크기 상한을 강제하며 메모리에 읽고 즉시 핸들을 닫아 Windows 파일 잠금을 방지한다.
    let (raw_bytes, file_identity) = read_file_bounded_with_identity(path, MAX_IMAGE_FILE_BYTES)?;
    if raw_bytes.is_empty() {
        return Err("빈 이미지 파일입니다.".to_string());
    }
    let mut rendered = prepare_photo_bytes_inner(path, &raw_bytes)?;
    rendered.file_identity = file_identity;
    Ok(rendered)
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

    fn make_iso_box(box_type: &[u8; 4], payload: &[u8]) -> Vec<u8> {
        let total_len = (8 + payload.len()) as u32;
        let mut out = Vec::with_capacity(total_len as usize);
        out.extend_from_slice(&total_len.to_be_bytes());
        out.extend_from_slice(box_type);
        out.extend_from_slice(payload);
        out
    }

    fn make_full_box(box_type: &[u8; 4], version: u8, flags: u32, body: &[u8]) -> Vec<u8> {
        let mut payload = Vec::with_capacity(4 + body.len());
        payload.push(version);
        payload.push(((flags >> 16) & 0xFF) as u8);
        payload.push(((flags >> 8) & 0xFF) as u8);
        payload.push((flags & 0xFF) as u8);
        payload.extend_from_slice(body);
        make_iso_box(box_type, &payload)
    }

    fn build_test_heif(primary_id: u16, ipco_boxes: &[Vec<u8>], ipma_entries: &[(u16, &[u8])], meta_after_mdat: bool) -> Vec<u8> {
        let ftyp = make_iso_box(b"ftyp", b"heic\x00\x00\x00\x00mif1heic");
        let pitm = make_full_box(b"pitm", 0, 0, &primary_id.to_be_bytes());

        let mut ipco_payload = Vec::new();
        for b in ipco_boxes {
            ipco_payload.extend_from_slice(b);
        }
        let ipco = make_iso_box(b"ipco", &ipco_payload);

        let mut ipma_body = Vec::new();
        ipma_body.extend_from_slice(&(ipma_entries.len() as u32).to_be_bytes());
        for (item_id, props) in ipma_entries {
            ipma_body.extend_from_slice(&item_id.to_be_bytes());
            ipma_body.push(props.len() as u8);
            ipma_body.extend_from_slice(props);
        }
        let ipma = make_full_box(b"ipma", 0, 0, &ipma_body);

        let mut iprp_payload = Vec::new();
        iprp_payload.extend_from_slice(&ipco);
        iprp_payload.extend_from_slice(&ipma);
        let iprp = make_iso_box(b"iprp", &iprp_payload);

        let mut meta_body = Vec::new();
        meta_body.extend_from_slice(&pitm);
        meta_body.extend_from_slice(&iprp);
        let meta = make_full_box(b"meta", 0, 0, &meta_body);
        let mdat = make_iso_box(b"mdat", b"dummy-mdat-with-irot-bytes-inside");

        let mut file = Vec::new();
        file.extend_from_slice(&ftyp);
        if meta_after_mdat {
            file.extend_from_slice(&mdat);
            file.extend_from_slice(&meta);
        } else {
            file.extend_from_slice(&meta);
            file.extend_from_slice(&mdat);
        }
        file
    }

    #[test]
    fn parses_heif_primary_irot_precisely() {
        let ispe = make_full_box(b"ispe", 0, 0, &[0; 8]);
        let irot = make_iso_box(b"irot", &[1]);

        // Case 1: primary item (id=1) is associated with property #2 (irot)
        let primary_has_irot = build_test_heif(1, &[ispe.clone(), irot.clone()], &[(1, &[1, 2]), (2, &[1])], false);
        assert!(has_heif_primary_irot(&primary_has_irot));

        // Case 2: thumbnail item (id=2) has irot, primary item (id=1) does NOT
        let thumb_only_irot = build_test_heif(1, &[ispe.clone(), irot.clone()], &[(1, &[1]), (2, &[1, 2])], false);
        assert!(!has_heif_primary_irot(&thumb_only_irot));

        // Case 3: meta box appears AFTER mdat and primary item has irot
        let after_mdat_irot = build_test_heif(1, &[ispe, irot], &[(1, &[1, 0x82])], true);
        assert!(has_heif_primary_irot(&after_mdat_irot));
    }

    #[test]
    fn enforces_wic_buffer_budgets_and_raw_fallback_and_cache_generation() {
        // 1. WIC buffer & u32 safety bounds
        assert!(validate_wic_buffer_budget(1024, 4000, 3000).is_ok());
        assert!(validate_wic_buffer_budget(0, 100, 100).is_err());
        assert!(validate_wic_buffer_budget((MAX_IMAGE_FILE_BYTES as usize) + 1, 10, 10).is_err());
        assert!(validate_wic_buffer_budget(1024, 15000, 10000).is_err()); // 150 MP > 100 MP
        assert!(validate_wic_buffer_budget(1024, u32::MAX, 2).is_err()); // stride/u32 overflow

        // 2. RAW embedded JPEG fallback when largest candidate is corrupt
        let tmp = tempdir().unwrap();
        let mut valid_thumb = Vec::new();
        let thumb_img: ImageBuffer<Rgb<u8>, Vec<u8>> =
            ImageBuffer::from_pixel(32, 24, Rgb([20, 80, 160]));
        thumb_img
            .write_to(&mut Cursor::new(&mut valid_thumb), ImageFormat::Jpeg)
            .unwrap();

        let mut corrupt_large = vec![0xFF, 0xD8, 0xFF, 0xE0, 0x00, 0x10];
        corrupt_large.extend_from_slice(&vec![0xAAu8; 500]);
        corrupt_large.extend_from_slice(&[0xFF, 0xD9]);

        let mut raw_payload = b"II*\x00\x08\x00\x00\x00".to_vec();
        raw_payload.extend_from_slice(&valid_thumb);
        raw_payload.extend_from_slice(&corrupt_large);
        let dng_path = tmp.path().join("FALLBACK.dng");
        fs::write(&dng_path, &raw_payload).unwrap();

        let rendered = prepare_photo_for_display(&dng_path).unwrap();
        assert_eq!((rendered.width, rendered.height), (32, 24));

        // 3. Cache generation guard prevents stale re-insertion after clear()
        let jpg_path = tmp.path().join("cache_gen.jpg");
        thumb_img.save_with_format(&jpg_path, ImageFormat::Jpeg).unwrap();
        let cache = PhotoCacheState::new(4);
        let res = cache
            .get_or_load_with(&jpg_path, |p| {
                cache.clear();
                prepare_photo_for_display(p)
            })
            .unwrap();
        assert_eq!(res.width, 32);
        let key = CacheKey::from_path(&jpg_path).unwrap();
        assert!(!cache.inner.lock().unwrap().lru.contains(&key));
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

    #[test]
    fn raw_verifies_full_decode_and_cache_cancels_stale_preload_cleanly() {
        let tmp = tempdir().unwrap();

        // 1. Valid smaller preview (20x16) vs larger JPEG whose header is valid but SOS scan payload is corrupt
        let mut valid_small = Vec::new();
        let small_img: ImageBuffer<Rgb<u8>, Vec<u8>> =
            ImageBuffer::from_pixel(20, 16, Rgb([10, 100, 200]));
        small_img
            .write_to(&mut Cursor::new(&mut valid_small), ImageFormat::Jpeg)
            .unwrap();

        let mut header_ok_bad_scan = Vec::new();
        let big_img: ImageBuffer<Rgb<u8>, Vec<u8>> =
            ImageBuffer::from_pixel(160, 120, Rgb([200, 100, 50]));
        big_img
            .write_to(&mut Cursor::new(&mut header_ok_bad_scan), ImageFormat::Jpeg)
            .unwrap();
        // Corrupt SOS component count (Ns = 99) while keeping valid marker lengths and EOI so header probes pass but full decode fails
        if let Some(sos_pos) = header_ok_bad_scan.windows(2).position(|w| w == [0xFF, 0xDA]) {
            if sos_pos + 4 < header_ok_bad_scan.len() {
                header_ok_bad_scan[sos_pos + 4] = 99;
            }
            let body_end = header_ok_bad_scan.len().saturating_sub(2);
            let tail = header_ok_bad_scan.split_off(body_end);
            header_ok_bad_scan.extend_from_slice(&[0x11u8; 400]);
            header_ok_bad_scan.extend_from_slice(&tail);
        }

        let mut raw_payload = b"II*\x00\x08\x00\x00\x00".to_vec();
        raw_payload.extend_from_slice(&valid_small);
        raw_payload.extend_from_slice(&header_ok_bad_scan);
        let dng_path = tmp.path().join("HEADER_OK_BAD_SCAN.dng");
        fs::write(&dng_path, &raw_payload).unwrap();

        let rendered = prepare_photo_for_display(&dng_path).unwrap();
        assert_eq!((rendered.width, rendered.height), (20, 16));

        // 2. BoundedReader rejects inputs exceeding max_bytes
        let mut cursor = Cursor::new(vec![1u8; 64]);
        let mut bounded = BoundedReader::new(&mut cursor, 32);
        let mut out = Vec::new();
        assert!(bounded.read_to_end(&mut out).is_err());

        // 3. Preload cancellation due to clear() wakes concurrent waiter and retries on new generation
        let jpg_path = tmp.path().join("single_flight.jpg");
        small_img.save_with_format(&jpg_path, ImageFormat::Jpeg).unwrap();
        let cache = Arc::new(PhotoCacheState::new(4));
        let (tx_entered, rx_entered) = std::sync::mpsc::channel();
        let barrier = Arc::new(Mutex::new(false));
        let barrier_bg = Arc::clone(&barrier);
        let cvar_bg = Arc::new(Condvar::new());
        let cvar_fg = Arc::clone(&cvar_bg);

        let key = CacheKey::from_path(&jpg_path).unwrap();
        {
            let mut g = cache.inner.lock().unwrap();
            let slot: LoadSlot = Arc::new((Mutex::new(None), Condvar::new()));
            let gen = g.generation;
            g.loading.insert((gen, key.clone()), Arc::clone(&slot));
            let cache_bg = Arc::clone(&cache);
            std::thread::spawn(move || {
                tx_entered.send(()).unwrap();
                let mut bg = barrier_bg.lock().unwrap();
                while !*bg {
                    bg = cvar_bg.wait(bg).unwrap();
                }
                cache_bg.clear();
                let (lock, cvar) = &*slot;
                *lock.lock().unwrap() = Some(SlotOutcome::Cancelled);
                cvar.notify_all();
            });
        }

        rx_entered.recv().unwrap();
        let cache_waiter = Arc::clone(&cache);
        let jpg_waiter = jpg_path.clone();
        let waiter_handle = std::thread::spawn(move || cache_waiter.get_or_load(&jpg_waiter).unwrap());
        std::thread::sleep(std::time::Duration::from_millis(20));
        {
            *barrier.lock().unwrap() = true;
            cvar_fg.notify_all();
        }
        let waited = waiter_handle.join().unwrap();
        assert_eq!((waited.width, waited.height), (20, 16));
    }
}
