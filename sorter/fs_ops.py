import datetime
import errno
import os
import queue
import re
import shutil
import stat
from tempfile import TemporaryDirectory
import threading


STANDARD_IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.jfif', '.png', '.gif', '.bmp', '.tif', '.tiff', '.webp')
HEIF_EXTENSIONS = ('.heic', '.heif')
RAW_EXTENSIONS = ('.dng', '.cr2', '.cr3', '.nef', '.arw', '.raf', '.orf', '.rw2', '.pef', '.srw')
SUPPORTED_EXTENSIONS = STANDARD_IMAGE_EXTENSIONS + HEIF_EXTENSIONS + RAW_EXTENSIONS
SIDECAR_EXTENSIONS = ('.mov', '.aae')
MAX_PRESETS = 9
INVALID_FOLDER_CHARS = frozenset('<>:"/\\|?*')
WINDOWS_RESERVED_NAMES = frozenset({
    'CON', 'PRN', 'AUX', 'NUL',
    *(f'COM{i}' for i in range(1, 10)),
    *(f'LPT{i}' for i in range(1, 10)),
})
SORT_OPTIONS = [
    '파일 이름 오름차순',
    '파일 이름 내림차순',
    '수정 날짜 오름차순',
    '수정 날짜 내림차순',
    '촬영 날짜 오름차순',
    '촬영 날짜 내림차순',
]

_NATURAL_SORT_RE = re.compile(r'(\d+)')


def natural_sort_key(text):
    """Sort filenames naturally (numbers numerically, text case-insensitively)."""
    return (
        tuple(
            (0, int(part), len(part)) if part.isdigit() else (1, part.casefold(), 0)
            for part in _NATURAL_SORT_RE.split(text)
            if part
        ),
        text,
    )


def move_without_overwrite(source_path, destination_path):
    """Move a photo while preserving any file at the destination."""
    if os.path.lexists(destination_path):
        raise FileExistsError(f"같은 이름의 파일 또는 폴더가 있습니다.\n{destination_path}")

    # Windows의 같은 드라이브 안에서는 기존 파일을 덮어쓰지 않는 이름 변경을 사용한다.
    if os.name == 'nt':
        try:
            os.rename(source_path, destination_path)
            return
        except OSError as error:
            if error.errno != errno.EXDEV:
                raise

    # 복사가 끝난 파일만 최종 이름으로 옮기고, 기존 파일이 생겼으면 중단한다.
    destination_folder = os.path.dirname(destination_path) or '.'
    with TemporaryDirectory(dir=destination_folder) as temporary_folder:
        staged_path = os.path.join(temporary_folder, 'photo')
        shutil.copy2(source_path, staged_path, follow_symlinks=False)
        if os.name == 'nt':
            os.rename(staged_path, destination_path)
        else:
            os.link(staged_path, destination_path, follow_symlinks=False)

        try:
            os.unlink(source_path)
        except OSError:
            if os.name == 'nt' and not os.path.islink(destination_path):
                os.chmod(destination_path, stat.S_IWRITE)
            os.unlink(destination_path)
            raise


def is_raw_extension(filename):
    return os.path.splitext(filename)[1].casefold() in RAW_EXTENSIONS


def is_heif_extension(filename):
    return os.path.splitext(filename)[1].casefold() in HEIF_EXTENSIONS


def find_photo_sidecars(source_folder, photo_filename):
    """Return same-stem Live Photo/edit sidecar filenames (.mov/.aae) for a photo."""
    if not source_folder or not photo_filename:
        return []
    stem = os.path.splitext(photo_filename)[0].casefold()
    if not stem:
        return []
    try:
        entries = os.listdir(source_folder)
    except OSError:
        return []
    matches = []
    for entry in entries:
        if entry.startswith('.'):
            continue
        entry_stem, entry_ext = os.path.splitext(entry)
        if entry_stem.casefold() != stem:
            continue
        if entry_ext.casefold() not in SIDECAR_EXTENSIONS:
            continue
        if os.path.isfile(os.path.join(source_folder, entry)):
            matches.append(entry)
    return sorted(matches, key=natural_sort_key)


def format_photo_badge_tags(photo_filename, sidecar_names=()):
    """Return compact badge suffix for RAW / Live Photo / AAE items, or '' for plain photos."""
    tags = []
    if is_raw_extension(photo_filename):
        tags.append('RAW')
    has_mov = any(name.casefold().endswith('.mov') for name in sidecar_names)
    has_aae = any(name.casefold().endswith('.aae') for name in sidecar_names)
    if has_mov and has_aae:
        tags.append('LIVE+AAE')
    elif has_mov:
        tags.append('LIVE')
    elif has_aae:
        tags.append('AAE')
    if not tags:
        return ""
    return f" [{' · '.join(tags)}]"


def move_bundle_without_overwrite(pairs):
    """Atomically pre-check and move a photo plus its paired sidecars without overwriting."""
    bundle = list(pairs)
    if not bundle:
        return

    seen_dests = set()
    for source_path, destination_path in bundle:
        if not os.path.lexists(source_path):
            raise FileNotFoundError(f"원본 파일을 찾을 수 없습니다.\n{source_path}")
        norm_dest = os.path.normcase(os.path.abspath(destination_path))
        if norm_dest in seen_dests or os.path.lexists(destination_path):
            raise FileExistsError(f"같은 이름의 파일 또는 폴더가 있습니다.\n{destination_path}")
        seen_dests.add(norm_dest)

    moved = []
    try:
        for source_path, destination_path in bundle:
            move_without_overwrite(source_path, destination_path)
            moved.append((source_path, destination_path))
    except OSError:
        for orig_src, orig_dst in reversed(moved):
            try:
                move_without_overwrite(orig_dst, orig_src)
            except OSError:
                pass
        raise


class FileOpWorker:
    """Serialized background worker queue for non-blocking move and undo file operations."""

    def __init__(self):
        self._queue = queue.Queue()
        self._lock = threading.Lock()
        self._thread = None
        self._closed = False

    def _ensure_started(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("FileOpWorker is already shut down")
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run,
                    name='PhotoSorterFileOpWorker',
                    daemon=True,
                )
                self._thread.start()

    def _run(self):
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                fn, on_done = item
                err = None
                try:
                    fn()
                except Exception as exc:
                    err = exc
                if on_done is not None:
                    try:
                        on_done(err)
                    except Exception:
                        pass
            finally:
                self._queue.task_done()

    def submit(self, fn, on_done=None):
        self._ensure_started()
        self._queue.put((fn, on_done))

    def shutdown(self, wait=True, timeout=2.0):
        with self._lock:
            self._closed = True
            thread = self._thread
        if thread is not None and thread.is_alive():
            self._queue.put(None)
            if wait:
                thread.join(timeout=timeout)


def is_same_path(path_a, path_b):
    if not path_a or not path_b:
        return False
    try:
        norm_a = os.path.normcase(os.path.realpath(path_a))
    except OSError:
        norm_a = os.path.normcase(os.path.abspath(path_a))
    try:
        norm_b = os.path.normcase(os.path.realpath(path_b))
    except OSError:
        norm_b = os.path.normcase(os.path.abspath(path_b))
    return norm_a == norm_b


def safe_getmtime(file_path):
    try:
        return os.path.getmtime(file_path)
    except OSError:
        return 0.0


def validate_folder_name(raw_name):
    if not isinstance(raw_name, str):
        return None, "폴더 이름은 문자열이어야 합니다."
    clean = raw_name.strip()
    if not clean:
        return None, "폴더 이름이 비어 있습니다."
    if clean in ('.', '..'):
        return None, f"사용할 수 없는 폴더 이름입니다: {clean}"
    if clean.endswith('.') or clean.endswith(' '):
        return None, f"폴더 이름 끝에는 마침표나 공백을 쓸 수 없습니다: {clean}"
    if any(ord(ch) < 32 or ch in INVALID_FOLDER_CHARS for ch in clean):
        return None, f"폴더 이름에 사용할 수 없는 문자가 있습니다: {clean}"
    base_upper = clean.split('.')[0].upper()
    if clean.upper() in WINDOWS_RESERVED_NAMES or base_upper in WINDOWS_RESERVED_NAMES:
        return None, f"Windows 예약 이름은 사용할 수 없습니다: {clean}"
    return clean, None


def parse_preset_folder_names(raw_text):
    tokens = []
    for line in raw_text.replace('\r\n', '\n').split('\n'):
        for part in line.split(','):
            if part.strip():
                tokens.append(part.strip())
    if not tokens:
        return [], "하위 폴더 이름을 1개 이상 입력하세요."
    cleaned = []
    seen = set()
    for token in tokens:
        name, error = validate_folder_name(token)
        if error:
            return [], error
        norm = os.path.normcase(name)
        if norm in seen:
            return [], f"중복된 폴더 이름이 있습니다: {name}"
        seen.add(norm)
        cleaned.append(name)
    if len(cleaned) > 9:
        return [], "하위 폴더는 최대 9개까지 지정할 수 있습니다."
    return cleaned, None


def sanitize_folder_presets(raw_presets, max_presets=MAX_PRESETS):
    if not isinstance(raw_presets, list):
        return []
    sanitized = []
    for entry in raw_presets:
        if len(sanitized) >= max_presets:
            break
        if not isinstance(entry, dict):
            continue
        preset_name = str(entry.get('name', '')).strip()
        raw_folders = entry.get('folders')
        if not preset_name or not isinstance(raw_folders, list):
            continue
        valid_folders = []
        seen = set()
        for item in raw_folders:
            clean_name, err = validate_folder_name(item)
            if err:
                valid_folders = []
                break
            norm = os.path.normcase(clean_name)
            if norm in seen:
                continue
            seen.add(norm)
            valid_folders.append(clean_name)
            if len(valid_folders) >= 9:
                break
        if valid_folders:
            sanitized.append({'name': preset_name, 'folders': valid_folders})
    return sanitized


def list_photo_files(folder_path, extensions=SUPPORTED_EXTENSIONS):
    entries = os.listdir(folder_path)
    return [
        f for f in entries
        if os.path.isfile(os.path.join(folder_path, f))
        and not f.startswith('.')
        and f.lower().endswith(extensions)
    ]


def count_photos_in_folder(folder_path, extensions=SUPPORTED_EXTENSIONS):
    if not folder_path or not os.path.isdir(folder_path):
        return 0
    try:
        return len(list_photo_files(folder_path, extensions=extensions))
    except OSError:
        return 0


def sort_photo_files(source_folder, photo_files, sort_option, taken_date_fn):
    if sort_option == '파일 이름 오름차순':
        return sorted(photo_files, key=natural_sort_key)
    if sort_option == '파일 이름 내림차순':
        return sorted(photo_files, key=natural_sort_key, reverse=True)
    if sort_option == '수정 날짜 오름차순':
        return sorted(
            photo_files,
            key=lambda x: (safe_getmtime(os.path.join(source_folder, x)), natural_sort_key(x)),
        )
    if sort_option == '수정 날짜 내림차순':
        return sorted(
            photo_files,
            key=lambda x: (safe_getmtime(os.path.join(source_folder, x)), natural_sort_key(x)),
            reverse=True,
        )
    if sort_option in ('촬영 날짜 오름차순', '촬영 날짜 내림차순'):
        reverse_sort = (sort_option == '촬영 날짜 내림차순')
        return sorted(
            photo_files,
            key=lambda x: (
                taken_date_fn(os.path.join(source_folder, x)) or datetime.datetime.min,
                natural_sort_key(x),
            ),
            reverse=reverse_sort,
        )
    return sorted(photo_files, key=natural_sort_key)
