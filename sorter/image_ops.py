from concurrent.futures import ThreadPoolExecutor
import datetime
import io
import os
import threading
from PIL import Image, ImageOps, ImageTk, ExifTags

from sorter import fs_ops


HEIF_AVAILABLE = False
pillow_heif = None
try:
    import pillow_heif as _pillow_heif
    _pillow_heif.register_heif_opener()
    pillow_heif = _pillow_heif
    HEIF_AVAILABLE = True
except Exception:
    pillow_heif = None

RAWPY_AVAILABLE = False
rawpy = None
try:
    import rawpy as _rawpy
    rawpy = _rawpy
    RAWPY_AVAILABLE = True
except Exception:
    rawpy = None


_RAW_FLIP_TRANSPOSE = {
    3: Image.Transpose.ROTATE_180 if hasattr(Image, 'Transpose') else Image.ROTATE_180,
    5: Image.Transpose.ROTATE_90 if hasattr(Image, 'Transpose') else Image.ROTATE_90,
    6: Image.Transpose.ROTATE_270 if hasattr(Image, 'Transpose') else Image.ROTATE_270,
}


def extract_embedded_jpeg(raw_bytes):
    """Extract the largest valid embedded JPEG stream from RAW/TIFF bytes, or None."""
    if not raw_bytes or len(raw_bytes) < 4:
        return None
    best = None
    pos = 0
    total = len(raw_bytes)
    while pos < total - 3:
        start = raw_bytes.find(b'\xff\xd8\xff', pos)
        if start < 0:
            break
        end = _scan_jpeg_end(raw_bytes, start)
        if end is not None and end > start + 4:
            candidate = raw_bytes[start:end]
            if best is None or len(candidate) > len(best):
                best = candidate
            pos = end
        else:
            pos = start + 3
    if best is not None and len(best) >= 128:
        return best
    return None


def _scan_jpeg_end(buf, start):
    """Walk JPEG markers starting at SOI (offset `start`) and return end offset after EOI."""
    n = len(buf)
    idx = start + 2
    in_scan = False
    while idx < n - 1:
        if in_scan:
            ff = buf.find(b'\xff', idx)
            if ff < 0 or ff >= n - 1:
                return None
            marker = buf[ff + 1]
            if marker == 0x00 or (0xD0 <= marker <= 0xD7):
                idx = ff + 2
                continue
            if marker == 0xFF:
                idx = ff + 1
                continue
            if marker == 0xD9:
                return ff + 2
            in_scan = False
            idx = ff
        if buf[idx] != 0xFF:
            return None
        while idx < n and buf[idx] == 0xFF:
            idx += 1
        if idx >= n:
            return None
        marker = buf[idx]
        idx += 1
        if marker == 0x00:
            return None
        if marker == 0xD9:
            return idx
        if marker == 0x01 or (0xD0 <= marker <= 0xD7) or marker == 0xD8:
            continue
        if idx + 2 > n:
            return None
        seg_len = int.from_bytes(buf[idx:idx + 2], 'big')
        if seg_len < 2 or idx + seg_len > n:
            return None
        idx += seg_len
        if marker == 0xDA:
            in_scan = True
    return None


def _extract_exif_date_from_image(img):
    exif = img.getexif()
    if not exif:
        return None
    exif_ifd = exif.get_ifd(ExifTags.IFD.Exif) if hasattr(ExifTags, 'IFD') else {}
    taken_date = (
        (exif_ifd.get(36867) if isinstance(exif_ifd, dict) else None)
        or (exif_ifd.get(36868) if isinstance(exif_ifd, dict) else None)
        or exif.get(36867)
        or exif.get(36868)
        or exif.get(306)
    )
    if isinstance(taken_date, bytes):
        taken_date = taken_date.decode('utf-8', errors='ignore')
    if isinstance(taken_date, str):
        cleaned = taken_date.replace('\x00', '').strip()
        return cleaned or None
    return None


def get_taken_date(photo_path):
    try:
        with Image.open(photo_path) as img:
            found = _extract_exif_date_from_image(img)
            if found:
                return found
    except Exception:
        pass

    if fs_ops.is_raw_extension(photo_path):
        try:
            with open(photo_path, 'rb') as f:
                raw_bytes = f.read()
        except OSError:
            return None
        thumb_bytes = None
        if RAWPY_AVAILABLE:
            try:
                with rawpy.imread(io.BytesIO(raw_bytes)) as raw:
                    thumb = raw.extract_thumb()
                    if thumb.format == rawpy.ThumbFormat.JPEG:
                        thumb_bytes = thumb.data
            except Exception:
                thumb_bytes = None
        if thumb_bytes is None:
            thumb_bytes = extract_embedded_jpeg(raw_bytes)
        if thumb_bytes:
            try:
                with Image.open(io.BytesIO(thumb_bytes)) as thumb_img:
                    return _extract_exif_date_from_image(thumb_img)
            except Exception:
                return None
    return None


def parse_taken_date(date_str):
    if not date_str:
        return None
    cleaned = str(date_str).replace('\x00', '').strip()
    if not cleaned:
        return None
    candidates = (cleaned,) if len(cleaned) <= 19 else (cleaned, cleaned[:19])
    formats = (
        '%Y:%m:%d %H:%M:%S',
        '%Y-%m-%d %H:%M:%S',
        '%Y/%m/%d %H:%M:%S',
        '%Y:%m:%d %H:%M',
        '%Y-%m-%d %H:%M',
    )
    for text in candidates:
        for fmt in formats:
            try:
                return datetime.datetime.strptime(text, fmt)
            except ValueError:
                continue
    return None


def get_taken_date_safe(photo_path):
    return parse_taken_date(get_taken_date(photo_path))


def _apply_raw_flip(img, flip):
    op = _RAW_FLIP_TRANSPOSE.get(flip)
    if op is None:
        return img
    transposed = img.transpose(op)
    transposed.load()
    return transposed


def _materialize_pil_with_exif(raw_img):
    transposed = ImageOps.exif_transpose(raw_img)
    if transposed is raw_img:
        copied = raw_img.copy()
        copied.load()
        return copied
    transposed.load()
    return transposed


def _decode_raw_bytes_to_pil(raw_bytes):
    if RAWPY_AVAILABLE:
        try:
            with rawpy.imread(io.BytesIO(raw_bytes)) as raw:
                flip = getattr(getattr(raw, 'sizes', None), 'flip', 0)
                try:
                    thumb = raw.extract_thumb()
                except Exception:
                    thumb = None
                if thumb is not None:
                    if thumb.format == rawpy.ThumbFormat.JPEG:
                        with Image.open(io.BytesIO(thumb.data)) as thumb_img:
                            has_ori = 274 in (thumb_img.getexif() or {})
                            img = _materialize_pil_with_exif(thumb_img)
                        if not has_ori and flip:
                            rotated = _apply_raw_flip(img, flip)
                            if rotated is not img:
                                img.close()
                                img = rotated
                        return img
                    if thumb.format == rawpy.ThumbFormat.BITMAP:
                        img = Image.fromarray(thumb.data)
                        img.load()
                        if flip:
                            rotated = _apply_raw_flip(img, flip)
                            if rotated is not img:
                                img.close()
                                img = rotated
                        return img
                rgb = raw.postprocess(use_camera_wb=True, half_size=True)
                img = Image.fromarray(rgb)
                img.load()
                return img
        except Exception:
            pass

    embedded = extract_embedded_jpeg(raw_bytes)
    if embedded is not None:
        with Image.open(io.BytesIO(embedded)) as thumb_img:
            return _materialize_pil_with_exif(thumb_img)

    with Image.open(io.BytesIO(raw_bytes)) as raw_img:
        return _materialize_pil_with_exif(raw_img)


def _decode_image_from_bytes(photo_path, raw_bytes):
    """Decode photo bytes (standard, HEIC/HEIF, or RAW) to an EXIF-oriented PIL Image."""
    if fs_ops.is_raw_extension(photo_path):
        return _decode_raw_bytes_to_pil(raw_bytes)
    with Image.open(io.BytesIO(raw_bytes)) as raw_img:
        return _materialize_pil_with_exif(raw_img)


class PhotoRenderCache:
    """Thread-safe decoded PIL LRU cache paired with main-thread PhotoImage LRU cache."""

    def __init__(self, max_entries=4, pil_max_entries=6):
        self.max_entries = max(1, int(max_entries))
        self.pil_max_entries = max(1, int(pil_max_entries))
        self.cache = {}
        self._pil_cache = {}
        self._lock = threading.RLock()

    def __len__(self):
        return len(self.cache)

    def clear(self):
        with self._lock:
            self.cache.clear()
            self._pil_cache.clear()

    @staticmethod
    def make_cache_key(photo_path, frame_width, frame_height):
        stat_res = os.stat(photo_path)
        return (
            os.path.normcase(os.path.abspath(photo_path)),
            frame_width,
            frame_height,
            stat_res.st_mtime_ns,
            stat_res.st_size,
        )

    def has_pil_cached(self, cache_key):
        with self._lock:
            return cache_key in self._pil_cache

    def decode_and_resize_pil(self, photo_path, frame_width, frame_height):
        """Read bytes, close handle immediately, decode and resize to PIL.Image (worker-safe)."""
        cache_key = self.make_cache_key(photo_path, frame_width, frame_height)
        with self._lock:
            cached_pil = self._pil_cache.pop(cache_key, None)
            if cached_pil is not None:
                self._pil_cache[cache_key] = cached_pil
                return cached_pil

        # 파일 바이트를 메모리에 먼저 읽고 핸들을 즉시 닫아 분류 이동 시 Windows 파일 잠금을 방지한다.
        with open(photo_path, 'rb') as f:
            raw_bytes = f.read()

        img = _decode_image_from_bytes(photo_path, raw_bytes)
        converted = None
        try:
            if img.width <= 0 or img.height <= 0:
                raise ValueError("Invalid image dimensions")
            oriented_size = (img.width, img.height)
            render_img = img
            if img.mode not in ('RGB', 'RGBA', 'L'):
                has_alpha = 'A' in img.mode or (
                    img.mode == 'P' and 'transparency' in img.info
                )
                target_mode = 'RGBA' if has_alpha else 'RGB'
                converted = img.convert(target_mode)
                render_img = converted

            img_ratio = render_img.width / render_img.height
            frame_ratio = frame_width / frame_height
            if img_ratio > frame_ratio:
                new_width = frame_width
                new_height = frame_width / img_ratio
            else:
                new_height = frame_height
                new_width = frame_height * img_ratio

            resample = Image.Resampling.LANCZOS if hasattr(Image, 'Resampling') else Image.LANCZOS
            resized = render_img.resize(
                (max(1, int(new_width)), max(1, int(new_height))),
                resample,
            )
            resized.load()
        finally:
            if converted is not None:
                converted.close()
            img.close()

        result = (resized, oriented_size)
        with self._lock:
            self._pil_cache[cache_key] = result
            while len(self._pil_cache) > self.pil_max_entries:
                oldest_key = next(iter(self._pil_cache))
                self._pil_cache.pop(oldest_key, None)
        return result

    def load_and_render(self, photo_path, frame_width, frame_height, master):
        cache_key = self.make_cache_key(photo_path, frame_width, frame_height)
        cached = self.cache.pop(cache_key, None)
        if cached is not None:
            self.cache[cache_key] = cached
            return cached

        pil_img, oriented_size = self.decode_and_resize_pil(photo_path, frame_width, frame_height)
        rendered = ImageTk.PhotoImage(pil_img, master=master)
        result = (rendered, oriented_size)
        self.cache[cache_key] = result
        while len(self.cache) > self.max_entries:
            oldest_key = next(iter(self.cache))
            self.cache.pop(oldest_key, None)
        return result


class BackgroundPreloader:
    """Multithreaded background decoder pre-warming PhotoRenderCache PIL entries."""

    def __init__(self, render_cache, max_workers=2):
        self.render_cache = render_cache
        self.max_workers = max(1, int(max_workers))
        self._lock = threading.Lock()
        self._executor = None
        self._generation = 0
        self._inflight = set()
        self._futures = set()
        self._closed = False

    def invalidate(self):
        with self._lock:
            self._generation += 1
            self._inflight.clear()

    def schedule(self, paths, frame_width, frame_height):
        if frame_width < 10 or frame_height < 10:
            return
        with self._lock:
            if self._closed:
                return
            gen = self._generation
            to_submit = []
            for path in paths:
                if not path or not os.path.isfile(path):
                    continue
                try:
                    cache_key = self.render_cache.make_cache_key(path, frame_width, frame_height)
                except OSError:
                    continue
                if self.render_cache.has_pil_cached(cache_key) or cache_key in self._inflight:
                    continue
                self._inflight.add(cache_key)
                to_submit.append((cache_key, path))

            if not to_submit:
                return
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=self.max_workers,
                    thread_name_prefix='PhotoPreload',
                )
            for cache_key, path in to_submit:
                try:
                    fut = self._executor.submit(
                        self._worker, gen, cache_key, path, frame_width, frame_height
                    )
                except RuntimeError:
                    self._inflight.discard(cache_key)
                    continue
                self._futures.add(fut)
                fut.add_done_callback(lambda f: self._on_future_done(f))

    def _worker(self, generation, cache_key, path, frame_width, frame_height):
        try:
            with self._lock:
                if self._closed or generation != self._generation:
                    return
            self.render_cache.decode_and_resize_pil(path, frame_width, frame_height)
        except Exception:
            pass
        finally:
            with self._lock:
                self._inflight.discard(cache_key)

    def _on_future_done(self, future):
        with self._lock:
            self._futures.discard(future)

    def wait_idle(self, timeout=5.0):
        with self._lock:
            pending = list(self._futures)
        for fut in pending:
            try:
                fut.result(timeout=timeout)
            except Exception:
                pass

    def shutdown(self):
        with self._lock:
            self._closed = True
            self._generation += 1
            self._inflight.clear()
            executor = self._executor
            self._executor = None
        if executor is not None:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                executor.shutdown(wait=False)
