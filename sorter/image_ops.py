import datetime
import os
from PIL import Image, ImageOps, ImageTk, ExifTags


def get_taken_date(photo_path):
    try:
        with Image.open(photo_path) as img:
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


class PhotoRenderCache:
    """Small LRU cache keeping recent EXIF-corrected PhotoImage instances."""

    def __init__(self, max_entries=4):
        self.max_entries = max(1, int(max_entries))
        self.cache = {}

    def __len__(self):
        return len(self.cache)

    def clear(self):
        self.cache.clear()

    def load_and_render(self, photo_path, frame_width, frame_height, master):
        stat_res = os.stat(photo_path)
        cache_key = (
            os.path.normcase(os.path.abspath(photo_path)),
            frame_width,
            frame_height,
            stat_res.st_mtime_ns,
            stat_res.st_size,
        )
        cached = self.cache.pop(cache_key, None)
        if cached is not None:
            self.cache[cache_key] = cached
            return cached

        with Image.open(photo_path) as raw_img:
            img = ImageOps.exif_transpose(raw_img)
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

                resized = render_img.resize(
                    (max(1, int(new_width)), max(1, int(new_height))),
                    Image.LANCZOS,
                )
                try:
                    rendered = ImageTk.PhotoImage(resized, master=master)
                finally:
                    resized.close()
            finally:
                if converted is not None:
                    converted.close()
                if img is not raw_img:
                    img.close()

        result = (rendered, oriented_size)
        self.cache[cache_key] = result
        while len(self.cache) > self.max_entries:
            oldest_key = next(iter(self.cache))
            self.cache.pop(oldest_key, None)
        return result
