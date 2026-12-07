import datetime
import json
import os
import shutil
import sys
import tempfile


def get_settings_path():
    if sys.platform.startswith('win'):
        appdata = os.getenv('APPDATA') or os.path.expanduser('~')
        settings_dir = os.path.join(appdata, 'PhotoSorter')
    elif sys.platform == 'darwin':
        home_dir = os.path.expanduser('~')
        settings_dir = os.path.join(home_dir, 'Library', 'Application Support', 'PhotoSorter')
    else:
        home_dir = os.path.expanduser('~')
        settings_dir = os.path.join(home_dir, '.config', 'PhotoSorter')

    os.makedirs(settings_dir, exist_ok=True)
    return os.path.join(settings_dir, 'settings.json')


def save_settings_atomic(settings_path, payload):
    """Write settings atomically via temp file + fsync + os.replace."""
    settings_dir = os.path.dirname(settings_path)
    tmp_path = None
    try:
        os.makedirs(settings_dir, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            'w',
            encoding='utf-8',
            dir=settings_dir,
            prefix='.settings_',
            suffix='.tmp',
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            json.dump(payload, tmp, ensure_ascii=False, indent=4)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, settings_path)
        return True
    except OSError:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return False


def load_settings_raw(settings_path):
    """Return (settings_dict, corrupt_backup_path). Returns (None, None) if file does not exist."""
    if not os.path.exists(settings_path):
        return None, None

    try:
        with open(settings_path, 'r', encoding='utf-8') as f:
            settings = json.load(f)
        if not isinstance(settings, dict):
            raise ValueError("Settings root must be a JSON object")
        return settings, None
    except (OSError, ValueError, TypeError):
        stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        backup_path = f"{settings_path}.corrupt.{stamp}.bak"
        try:
            shutil.copy2(settings_path, backup_path)
        except OSError:
            try:
                os.replace(settings_path, backup_path)
            except OSError:
                backup_path = None
        return None, backup_path


def sanitize_loaded_paths(settings, is_same_path_fn):
    raw_source = settings.get('source_folder', '')
    source_folder = raw_source if (isinstance(raw_source, str) and os.path.isdir(raw_source)) else ''

    loaded_dests = {}
    raw_dests = settings.get('destination_folders')
    if isinstance(raw_dests, dict):
        for k, v in raw_dests.items():
            try:
                slot = int(k)
            except (TypeError, ValueError):
                continue
            if (
                1 <= slot <= 9
                and isinstance(v, str)
                and os.path.isdir(v)
                and not is_same_path_fn(v, source_folder)
            ):
                loaded_dests[slot] = v
    return source_folder, loaded_dests
