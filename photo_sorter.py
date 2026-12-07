import ctypes
import errno
import os
import re
import shutil
import stat
import tempfile
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, Toplevel, ttk
from PIL import Image, ImageOps, ImageTk, ExifTags
import json
import sys
import datetime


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


def _get_virtual_screen_bounds(widget):
    """Return (vx, vy, vw, vh) covering the active virtual desktop."""
    if sys.platform.startswith('win'):
        try:
            user32 = ctypes.windll.user32
            vx = int(user32.GetSystemMetrics(76))
            vy = int(user32.GetSystemMetrics(77))
            vw = int(user32.GetSystemMetrics(78))
            vh = int(user32.GetSystemMetrics(79))
            if vw > 0 and vh > 0:
                return (vx, vy, vw, vh)
        except Exception:
            pass
    try:
        sw = max(640, int(widget.winfo_screenwidth()))
        sh = max(480, int(widget.winfo_screenheight()))
        return (0, 0, sw, sh)
    except Exception:
        return (0, 0, 1280, 720)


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


class _HoverTooltip:
    """Dark hover tooltip bound safely with add='+'."""

    def __init__(self, widgets, text_provider, theme, font, delay_ms=350):
        if isinstance(widgets, tk.Widget):
            self.widgets = [widgets]
        else:
            self.widgets = list(widgets)
        self.text_provider = text_provider
        self.theme = theme
        self.font = font
        self.delay_ms = delay_ms
        self._after_id = None
        self._tip_window = None
        self._active_widget = None
        self._alive = bool(self.widgets)
        self._timer_root = self.widgets[0]._root() if self.widgets else None

        for widget in self.widgets:
            widget.bind('<Enter>', lambda _e, w=widget: self._schedule(w), add='+')
            widget.bind('<Leave>', self._hide, add='+')
            widget.bind('<ButtonPress>', self._hide, add='+')
            widget.bind('<Destroy>', self._on_widget_destroy, add='+')

    def _schedule(self, widget):
        self._cancel_timer()
        self._active_widget = widget
        owner = self._timer_root or widget._root()
        try:
            self._after_id = owner.after(self.delay_ms, self._show)
        except tk.TclError:
            self._after_id = None

    def _cancel_timer(self):
        if self._after_id is not None and self._timer_root is not None:
            try:
                self._timer_root.after_cancel(self._after_id)
            except tk.TclError:
                pass
        self._after_id = None

    def _hide(self, _event=None):
        self._cancel_timer()
        if self._tip_window is not None:
            try:
                if self._tip_window.winfo_exists():
                    self._tip_window.destroy()
            except tk.TclError:
                pass
            self._tip_window = None

    def _on_widget_destroy(self, event):
        if event.widget in self.widgets:
            self.widgets.remove(event.widget)
        if event.widget is self._active_widget:
            self._hide()
            self._active_widget = None
        if not self.widgets:
            self._hide()
            self._alive = False

    def _show(self):
        self._after_id = None
        widget = self._active_widget
        if widget is None:
            return
        try:
            if not widget.winfo_exists() or not widget.winfo_ismapped():
                return
            text = self.text_provider()
        except tk.TclError:
            return
        if not text:
            return

        self._hide()
        try:
            tip = Toplevel(widget)
            tip.overrideredirect(True)
            tip.attributes('-topmost', True)
            tip.configure(bg=self.theme['border_control'], padx=1, pady=1)
            label = tk.Label(
                tip,
                text=text,
                bg=self.theme['bg_surface'],
                fg=self.theme['text_primary'],
                font=self.font,
                justify=tk.LEFT,
                padx=8,
                pady=5,
            )
            label.pack()
            tip.update_idletasks()
            req_w = tip.winfo_reqwidth()
            req_h = tip.winfo_reqheight()
            screen_w = widget.winfo_screenwidth()
            screen_h = widget.winfo_screenheight()
            x = widget.winfo_pointerx() + 12
            y = widget.winfo_pointery() + 18
            if x + req_w > screen_w - 8:
                x = max(8, screen_w - req_w - 8)
            if y + req_h > screen_h - 8:
                y = max(8, widget.winfo_pointery() - req_h - 10)
            tip.geometry(f'+{x}+{y}')
            self._tip_window = tip
        except tk.TclError:
            self._tip_window = None


class PhotoSorterApp:
    SUPPORTED_EXTENSIONS = ('.jpg', '.jpeg', '.jfif', '.png', '.gif', '.bmp', '.tif', '.tiff', '.webp')
    MAX_PRESETS = 9
    _GEOMETRY_RE = re.compile(r'^(\d+)x(\d+)([+-]\d+)([+-]\d+)$')
    INVALID_FOLDER_CHARS = frozenset('<>:"/\\|?*')
    WINDOWS_RESERVED_NAMES = frozenset({
        'CON', 'PRN', 'AUX', 'NUL',
        *(f'COM{i}' for i in range(1, 10)),
        *(f'LPT{i}' for i in range(1, 10)),
    })
    RESERVED_CLASSIFICATION_KEYS = frozenset(
        {str(n) for n in range(1, 10)} | {f'KP_{n}' for n in range(1, 10)}
    )
    RESERVED_PEEK_DEFAULT_KEYS = frozenset({'Left', 'Right'})
    HOLD_ACTION_KEYS = frozenset({'peek_prev', 'peek_next'})
    PEEK_KEYSYM_ALIASES = {
        '0': frozenset({'0', 'KP_0'}),
        'KP_0': frozenset({'0', 'KP_0'}),
        'period': frozenset({'period', 'KP_Decimal'}),
        'KP_Decimal': frozenset({'period', 'KP_Decimal'}),
        'Insert': frozenset({'Insert', 'KP_Insert'}),
        'KP_Insert': frozenset({'Insert', 'KP_Insert'}),
        'Delete': frozenset({'Delete', 'KP_Delete'}),
        'KP_Delete': frozenset({'Delete', 'KP_Delete'}),
    }
    PEEK_KEYCODE_ALIASES = {
        '0': 96,
        'KP_0': 96,
        'period': 110,
        'KP_Decimal': 110,
        'Insert': 45,
        'KP_Insert': 45,
        'Delete': 46,
        'KP_Delete': 46,
    }
    IME_TOGGLE_KEYSYMS = frozenset({
        'Hangul', 'Hangul_Hanja', 'Kanji', 'Henkan', 'Muhenkan',
        'Mode_switch', 'Kana_Shift', 'Eisu_toggle',
        'ISO_Next_Group', 'ISO_Prev_Group',
    })
    IME_TOGGLE_KEYCODES = frozenset({21, 25})
    IGNORED_MODIFIER_KEYSYMS = frozenset({
        'Shift_L', 'Shift_R',
        'Control_L', 'Control_R',
        'Alt_L', 'Alt_R',
        'Win_L', 'Win_R',
        'Super_L', 'Super_R',
        'Meta_L', 'Meta_R',
        'Hyper_L', 'Hyper_R',
    })
    IGNORED_MODIFIER_KEYCODES = frozenset({16, 17, 18, 91, 92})
    NON_BINDABLE_SYSTEM_KEYSYMS = frozenset({
        'Caps_Lock', 'Num_Lock', 'Scroll_Lock',
        'Escape', 'Tab', 'ISO_Left_Tab', 'Return', 'KP_Enter',
        'Print', 'Pause', 'Break', 'Cancel', 'Sys_Req', 'Menu', 'App',
    })
    KOREAN_2BEOLSIK_TO_KEYSYM = {
        'ㅂ': 'q', 'ㅃ': 'q', 'ㅈ': 'w', 'ㅉ': 'w', 'ㄷ': 'e', 'ㄸ': 'e',
        'ㄱ': 'r', 'ㄲ': 'r', 'ㅅ': 't', 'ㅆ': 't', 'ㅛ': 'y', 'ㅕ': 'u',
        'ㅑ': 'i', 'ㅐ': 'o', 'ㅒ': 'o', 'ㅔ': 'p', 'ㅖ': 'p',
        'ㅁ': 'a', 'ㄴ': 's', 'ㅇ': 'd', 'ㄹ': 'f', 'ㅎ': 'g',
        'ㅗ': 'h', 'ㅓ': 'j', 'ㅏ': 'k', 'ㅣ': 'l',
        'ㅋ': 'z', 'ㅌ': 'x', 'ㅊ': 'c', 'ㅍ': 'v',
        'ㅠ': 'b', 'ㅜ': 'n', 'ㅡ': 'm',
    }
    THEME = {
        'bg_stage': '#0C0C0E',
        'bg_chrome': '#16161A',
        'bg_meta': '#1B1B20',
        'bg_surface': '#202026',
        'bg_control': '#2A2A32',
        'bg_control_hover': '#353540',
        'bg_control_active': '#3E3E4B',
        'bg_slot': '#22222A',
        'bg_slot_hover': '#2C2C37',
        'bg_slot_empty': '#19191F',
        'bg_status': '#121216',
        'border_subtle': '#2B2B35',
        'border_control': '#666678',
        'border_slot': '#3F3F4E',
        'text_primary': '#F4F4F6',
        'text_secondary': '#B4B4C0',
        'text_muted': '#9696A6',
        'accent_solid': '#2563EB',
        'accent_hover': '#1D4ED8',
        'text_on_accent': '#FFFFFF',
        'active_solid': '#DC2626',
        'active_hover': '#B91C1C',
        'text_on_active': '#FFFFFF',
        'badge_idle_bg': '#2A2A32',
        'badge_idle_fg': '#B4B4C0',
        'badge_active_bg': '#451418',
        'badge_active_fg': '#FCA5A5',
        'badge_peek_prev_bg': '#3D2B10',
        'badge_peek_prev_fg': '#FCD34D',
        'badge_peek_next_bg': '#10323A',
        'badge_peek_next_fg': '#67E8F9',
        'status_ok': '#4ADE80',
        'status_info': '#93C5FD',
        'status_err': '#FCA5A5',
        'keycap_bg': '#32323D',
        'keycap_active_bg': '#2563EB',
        'keycap_empty_bg': '#23232B',
    }
    FONTS = {
        'ui': ('Malgun Gothic', 9),
        'ui_bold': ('Malgun Gothic', 9, 'bold'),
        'meta': ('Malgun Gothic', 9),
        'empty_title': ('Malgun Gothic', 11, 'bold'),
        'empty_body': ('Malgun Gothic', 10),
        'keycap': ('Consolas', 9, 'bold'),
    }

    def __init__(self, root):
        self.root = root
        self.root.title("사진 분류 프로그램 1.55")
        screen_w = max(640, self.root.winfo_screenwidth())
        screen_h = max(480, self.root.winfo_screenheight())
        init_w = min(1080, max(640, screen_w - 80))
        init_h = min(720, max(480, screen_h - 100))
        self._initial_width = init_w
        self._saved_window_geometry = None
        self._saved_window_state = 'normal'
        self.root.geometry(f"{init_w}x{init_h}")  # 창 크기 조정
        self.root.minsize(520, 400)
        self.root.configure(bg=self.THEME['bg_chrome'])

        self._tk_fonts = {k: tkfont.Font(root=self.root, font=v) for k, v in self.FONTS.items()}
        self._layout_job = None
        self._toolbar_wrapped = None
        self._dest_bar_cols = None
        self._dest_popup_resize_job = None
        self._tooltips = []
        self._full_photo_meta_text = ""

        self.source_folder = ""
        self.destination_folders = {}
        self.folder_presets = []
        self._previous_workspace_state = None
        self.photo_list = []
        self.current_photo_index = 0  # 현재 사진 인덱스
        self.current_photo_dimensions = None

        self.is_sorting_mode = False

        self.resize_job = None  # resize_job 초기화

        self.move_history = []  # 이동 기록을 저장할 스택
        self._peek_mode = None
        self._peek_trigger_key = None
        self._peek_trigger_keycode = None
        self._peek_info = None
        self._pre_peek_feedback = None
        self._render_cache = {}

        # 단축키 관련 변수 초기화
        self.shortcuts = {
            'select_source_folder': None,
            'select_all_destination_folders': None,
            'select_specific_destination_folders': None,
            'resort_folder': None,
            'set_shortcuts': None,
            'toggle_sorting_mode': None,
            'undo_move': None,  # 실행 취소 단축키 추가
            'peek_prev': None,
            'peek_next': None,
        }
        self.function_map = {
            'select_source_folder': self.select_source_folder,
            'select_all_destination_folders': self.select_all_destination_folders,
            'select_specific_destination_folders': self.select_specific_destination_folders,
            'resort_folder': self.open_resort_picker,
            'set_shortcuts': self.set_shortcuts,
            'toggle_sorting_mode': self.toggle_sorting_mode,
            'undo_move': self.undo_move,  # 실행 취소 함수 매핑
            'peek_prev': lambda: None,
            'peek_next': lambda: None,
        }
        self.shortcut_key_labels = {}  # 단축키 레이블 저장
        self._bound_shortcuts = {}
        self.waiting_for_key = None
        self._shortcut_popup = None
        self._dest_popup = None
        self._dest_folder_labels = None
        self._dest_batch_button = None
        self._preset_popup = None
        self._preset_editor_popup = None
        self._resort_popup = None
        self._resort_confirm_popup = None
        self._confirm_popup = None
        self.prompt_label = None
        self.dest_slot_widgets = {}
        self.last_feedback = (
            "준비됨 · 원본 폴더와 분류 폴더를 선택한 뒤 [분류 시작]을 누르세요",
            'secondary',
        )

        # 정렬 옵션 설정
        self.sort_options = [
            '파일 이름 오름차순',
            '파일 이름 내림차순',
            '수정 날짜 오름차순',
            '수정 날짜 내림차순',
            '촬영 날짜 오름차순',    # 추가
            '촬영 날짜 내림차순'     # 추가
        ]
        self.selected_sort_option = tk.StringVar()
        self.selected_sort_option.set(self.sort_options[0])  # 기본값 설정

        # UI 설정
        self._configure_styles()
        self.setup_ui()

        # 설정 불러오기
        self.load_settings()
        self.update_labels()
        self.root.after_idle(self._refresh_responsive_layout)

    def get_settings_path(self):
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

    @staticmethod
    def _is_same_path(path_a, path_b):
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

    def _is_rect_on_virtual_screen(self, x, y, w, h):
        vx, vy, vw, vh = _get_virtual_screen_bounds(self.root)
        overlap_w = min(x + w, vx + vw) - max(x, vx)
        overlap_h = min(y + h, vy + vh) - max(y, vy)
        return overlap_w >= 60 and overlap_h >= 30

    def _capture_window_geometry(self):
        try:
            if not self.root.winfo_exists():
                return
            state = self.root.state()
            if state in ('withdrawn', 'iconic'):
                return
            if state == 'zoomed':
                self._saved_window_state = 'zoomed'
                return
            geom = self.root.geometry()
        except tk.TclError:
            return
        match = self._GEOMETRY_RE.match(geom or '')
        if not match:
            return
        w, h, x, y = (int(part) for part in match.groups())
        if w >= 520 and h >= 400 and self._is_rect_on_virtual_screen(x, y, w, h):
            self._saved_window_geometry = f"{w}x{h}{x:+d}{y:+d}"
            self._saved_window_state = 'normal'

    def _compute_restored_window_geometry(self, geom_str):
        if not isinstance(geom_str, str):
            return None
        match = self._GEOMETRY_RE.match(geom_str.strip())
        if not match:
            return None
        w, h, x, y = (int(part) for part in match.groups())
        vx, vy, vw, vh = _get_virtual_screen_bounds(self.root)
        max_w = max(520, vw - 40)
        max_h = max(400, vh - 60)
        w = max(520, min(w, max_w))
        h = max(400, min(h, max_h))
        x = max(vx, min(x, vx + vw - w))
        y = max(vy, min(y, vy + vh - h))
        return (w, h, x, y)

    def _apply_saved_window_geometry(self, geom_str, state_str):
        restored = self._compute_restored_window_geometry(geom_str)
        if restored is not None:
            w, h, x, y = restored
            self._initial_width = w
            self._saved_window_geometry = f"{w}x{h}{x:+d}{y:+d}"
            try:
                self.root.geometry(self._saved_window_geometry)
            except tk.TclError:
                pass
        if state_str == 'zoomed':
            self._saved_window_state = 'zoomed'
            try:
                if self.root.state() != 'withdrawn':
                    self.root.state('zoomed')
            except tk.TclError:
                pass
        else:
            self._saved_window_state = 'normal'

    def save_settings(self):
        self._capture_window_geometry()
        settings = {
            'source_folder': self.source_folder,
            'destination_folders': self.destination_folders,
            'folder_presets': self.folder_presets,
            'shortcuts': self.shortcuts,
            'selected_sort_option': self.selected_sort_option.get(),
        }
        if self._saved_window_geometry is not None or self._saved_window_state == 'zoomed':
            settings['window_geometry'] = self._saved_window_geometry
            settings['window_state'] = self._saved_window_state

        settings_path = self.get_settings_path()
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
                json.dump(settings, tmp, ensure_ascii=False, indent=4)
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
            if hasattr(self, 'feedback_label'):
                self._set_feedback("설정을 저장하지 못했습니다", 'err')
            return False

    def _validate_folder_name(self, raw_name):
        if not isinstance(raw_name, str):
            return None, "폴더 이름은 문자열이어야 합니다."
        clean = raw_name.strip()
        if not clean:
            return None, "폴더 이름이 비어 있습니다."
        if clean in ('.', '..'):
            return None, f"사용할 수 없는 폴더 이름입니다: {clean}"
        if clean.endswith('.') or clean.endswith(' '):
            return None, f"폴더 이름 끝에는 마침표나 공백을 쓸 수 없습니다: {clean}"
        if any(ord(ch) < 32 or ch in self.INVALID_FOLDER_CHARS for ch in clean):
            return None, f"폴더 이름에 사용할 수 없는 문자가 있습니다: {clean}"
        base_upper = clean.split('.')[0].upper()
        if clean.upper() in self.WINDOWS_RESERVED_NAMES or base_upper in self.WINDOWS_RESERVED_NAMES:
            return None, f"Windows 예약 이름은 사용할 수 없습니다: {clean}"
        return clean, None

    def _parse_preset_folder_names(self, raw_text):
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
            name, error = self._validate_folder_name(token)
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

    def _sanitize_folder_presets(self, raw_presets):
        if not isinstance(raw_presets, list):
            return []
        sanitized = []
        for entry in raw_presets:
            if len(sanitized) >= self.MAX_PRESETS:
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
                clean_name, err = self._validate_folder_name(item)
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

    def load_settings(self):
        settings_path = self.get_settings_path()
        if not os.path.exists(settings_path):
            return

        try:
            with open(settings_path, 'r', encoding='utf-8') as f:
                settings = json.load(f)
            if not isinstance(settings, dict):
                raise ValueError("Settings root must be a JSON object")
        except (OSError, ValueError, TypeError):
            stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
            backup_path = f"{settings_path}.corrupt.{stamp}.bak"
            try:
                shutil.copy2(settings_path, backup_path)
            except OSError:
                try:
                    os.replace(settings_path, backup_path)
                except OSError:
                    pass
            self._clear_bound_shortcuts()
            self.source_folder = ''
            self.destination_folders = {}
            self.folder_presets = []
            self.shortcuts = self._default_shortcuts()
            self.selected_sort_option.set(self.sort_options[0])
            self.update_labels()
            self._set_feedback("설정 파일이 손상되어 백업 후 기본값으로 복구했습니다", 'err')
            return

        raw_source = settings.get('source_folder', '')
        self.source_folder = raw_source if (isinstance(raw_source, str) and os.path.isdir(raw_source)) else ''

        loaded_dests = {}
        raw_dests = settings.get('destination_folders')
        if isinstance(raw_dests, dict):
            for k, v in raw_dests.items():
                try:
                    slot = int(k)
                except (TypeError, ValueError):
                    continue
                if 1 <= slot <= 9 and isinstance(v, str) and os.path.isdir(v) and not self._is_same_path(v, self.source_folder):
                    loaded_dests[slot] = v
        self.destination_folders = loaded_dests
        self.folder_presets = self._sanitize_folder_presets(settings.get('folder_presets'))

        self._clear_bound_shortcuts()
        merged_shortcuts = self._default_shortcuts()
        raw_shortcuts = settings.get('shortcuts')
        if isinstance(raw_shortcuts, dict):
            key_owner = {}
            for func_name, key_sym in raw_shortcuts.items():
                if func_name not in self.function_map:
                    continue
                if not isinstance(key_sym, str):
                    continue
                key_sym = key_sym.strip()
                if not key_sym or key_sym == '??' or self._is_reserved_classification_key(key_sym):
                    continue
                try:
                    self._bind_shortcut(func_name, key_sym)
                except tk.TclError:
                    continue
                if key_sym in key_owner:
                    previous_owner = key_owner[key_sym]
                    if previous_owner not in self.HOLD_ACTION_KEYS and func_name in self.HOLD_ACTION_KEYS:
                        self._unbind_shortcut(key_sym)
                    merged_shortcuts[previous_owner] = None
                    self._bound_shortcuts.pop(previous_owner, None)
                key_owner[key_sym] = func_name
                merged_shortcuts[func_name] = key_sym
        self.shortcuts = merged_shortcuts

        raw_sort = settings.get('selected_sort_option', self.sort_options[0])
        self.selected_sort_option.set(raw_sort if raw_sort in self.sort_options else self.sort_options[0])
        self._apply_saved_window_geometry(settings.get('window_geometry'), settings.get('window_state'))

        # UI 업데이트
        self.update_labels()
        if self.source_folder:
            self.load_photos()

    def _default_shortcuts(self):
        return {func_name: None for func_name in self.function_map}

    def _format_shortcut_label(self, key_sym):
        return key_sym if key_sym else '없음'

    def _is_reserved_classification_key(self, key_sym, char=''):
        return (
            key_sym in self.RESERVED_CLASSIFICATION_KEYS
            or char in self.RESERVED_CLASSIFICATION_KEYS
        )

    def _is_ime_toggle_key(self, event):
        key_sym = getattr(event, 'keysym', '')
        keycode = getattr(event, 'keycode', None)
        char = getattr(event, 'char', '')
        if key_sym in self.IME_TOGGLE_KEYSYMS or keycode in self.IME_TOGGLE_KEYCODES:
            return True
        if keycode == 229 and not char and key_sym in ('', '??'):
            return True
        return False

    def _is_ignored_capture_key(self, event):
        if self._is_ime_toggle_key(event):
            return True
        key_sym = getattr(event, 'keysym', '')
        keycode = getattr(event, 'keycode', None)
        return (
            key_sym in self.IGNORED_MODIFIER_KEYSYMS
            or keycode in self.IGNORED_MODIFIER_KEYCODES
        )

    @classmethod
    def _is_reserved_peek_default_key(cls, key_sym):
        return key_sym in cls.RESERVED_PEEK_DEFAULT_KEYS

    def _validate_keysym_with_tk(self, key_sym):
        self.root.bind_class('__PhotoSorterKeyProbe__', f'<KeyPress-{key_sym}>', 'break')
        self.root.unbind_class('__PhotoSorterKeyProbe__', f'<KeyPress-{key_sym}>')

    def _resolve_ime_fallback_keysym(self, event):
        if getattr(event, 'keysym', '') not in ('', '??'):
            return None
        keycode = getattr(event, 'keycode', None)
        if isinstance(keycode, int):
            if 65 <= keycode <= 90:
                return chr(keycode).lower()
            if 48 <= keycode <= 57:
                return chr(keycode)
            keycode_map = {
                37: 'Left',
                39: 'Right',
                45: 'Insert',
                46: 'Delete',
                96: '0',
                110: 'period',
                190: 'period',
            }
            if keycode in keycode_map:
                return keycode_map[keycode]
        char = getattr(event, 'char', '')
        if char == '.':
            return 'period'
        if char in self.KOREAN_2BEOLSIK_TO_KEYSYM:
            return self.KOREAN_2BEOLSIK_TO_KEYSYM[char]
        return None

    def _bind_shortcut(self, func_name, key_sym):
        if (
            not isinstance(key_sym, str)
            or not key_sym
            or key_sym == '??'
            or key_sym in self.IME_TOGGLE_KEYSYMS
            or key_sym in self.IGNORED_MODIFIER_KEYSYMS
            or key_sym in self.NON_BINDABLE_SYSTEM_KEYSYMS
            or self._is_reserved_classification_key(key_sym)
            or self._is_reserved_peek_default_key(key_sym)
        ):
            raise tk.TclError(f"Unsupported shortcut keysym: {key_sym!r}")
        if func_name in self.HOLD_ACTION_KEYS:
            self._validate_keysym_with_tk(key_sym)
            return
        self.root.bind_all(
            f'<KeyPress-{key_sym}>',
            lambda e, fn=func_name: self.execute_shortcut(e, fn),
        )
        self._bound_shortcuts[func_name] = key_sym

    def _unbind_shortcut(self, key_sym):
        if key_sym:
            try:
                self.root.unbind_all(f'<KeyPress-{key_sym}>')
            except tk.TclError:
                pass

    def _clear_bound_shortcuts(self):
        for key_sym in list(self._bound_shortcuts.values()):
            self._unbind_shortcut(key_sym)
        self._bound_shortcuts.clear()

    def _close_shortcuts_popup(self, popup):
        if self._shortcut_popup is popup:
            self.waiting_for_key = None
            self._shortcut_popup = None
            self.prompt_label = None
        if popup.winfo_exists():
            popup.destroy()

    def _configure_styles(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use('clam')
        except tk.TclError:
            pass

        style.configure(
            'Dark.TCombobox',
            fieldbackground=self.THEME['bg_control'],
            background=self.THEME['bg_control'],
            foreground=self.THEME['text_primary'],
            arrowcolor=self.THEME['text_primary'],
            bordercolor=self.THEME['border_control'],
            darkcolor=self.THEME['bg_control'],
            lightcolor=self.THEME['bg_control'],
            selectbackground=self.THEME['bg_control'],
            selectforeground=self.THEME['text_primary'],
            padding=(8, 4),
        )
        style.map(
            'Dark.TCombobox',
            fieldbackground=[
                ('readonly', 'hover', self.THEME['bg_control_hover']),
                ('readonly', self.THEME['bg_control']),
            ],
            background=[
                ('active', self.THEME['bg_control_hover']),
                ('pressed', self.THEME['bg_control_active']),
                ('readonly', self.THEME['bg_control']),
            ],
            foreground=[('readonly', self.THEME['text_primary'])],
            selectbackground=[('readonly', self.THEME['bg_control'])],
            selectforeground=[('readonly', self.THEME['text_primary'])],
            arrowcolor=[('readonly', self.THEME['text_primary'])],
        )

        self.root.option_add('*TCombobox*Listbox.background', self.THEME['bg_surface'])
        self.root.option_add('*TCombobox*Listbox.foreground', self.THEME['text_primary'])
        self.root.option_add('*TCombobox*Listbox.selectBackground', self.THEME['accent_solid'])
        self.root.option_add('*TCombobox*Listbox.selectForeground', self.THEME['text_on_accent'])

    def _button_palette(self, variant):
        if variant == 'primary':
            return (
                self.THEME['accent_solid'],
                self.THEME['accent_hover'],
                self.THEME['text_on_accent'],
                self.THEME['accent_solid'],
            )
        if variant == 'danger':
            return (
                self.THEME['active_solid'],
                self.THEME['active_hover'],
                self.THEME['text_on_active'],
                self.THEME['active_solid'],
            )
        return (
            self.THEME['bg_control'],
            self.THEME['bg_control_hover'],
            self.THEME['text_primary'],
            self.THEME['border_control'],
        )

    def _apply_button_variant(self, button, variant):
        bg, hover_bg, fg, border = self._button_palette(variant)
        button._base_bg = bg
        button._hover_bg = hover_bg
        button.config(
            bg=bg,
            fg=fg,
            activebackground=self.THEME['bg_control_active'] if variant == 'secondary' else hover_bg,
            activeforeground=fg,
            highlightbackground=border,
            highlightcolor=border,
        )

    def _make_button(self, parent, text, command, variant='secondary', padx=11, pady=5, font=None):
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            relief=tk.FLAT,
            bd=0,
            highlightthickness=1,
            cursor='hand2',
            font=font or self.FONTS['ui'],
            padx=padx,
            pady=pady,
            disabledforeground=self.THEME['text_muted'],
        )
        self._apply_button_variant(btn, variant)

        def on_enter(_e):
            if str(btn.cget('state')) != 'disabled':
                btn.config(bg=btn._hover_bg)

        def on_leave(_e):
            if str(btn.cget('state')) != 'disabled':
                btn.config(bg=btn._base_bg)

        btn.bind('<Enter>', on_enter)
        btn.bind('<Leave>', on_leave)
        return btn

    def _measure_text(self, text, font_key='meta'):
        if not text:
            return 0
        font_obj = getattr(self, '_tk_fonts', {}).get(font_key)
        if font_obj is not None:
            try:
                return font_obj.measure(text)
            except tk.TclError:
                pass
        return len(text) * 8

    def _fit_text_px(self, text, max_px, font_key='meta'):
        if not text:
            return ''
        if max_px <= 0:
            return '…'
        if self._measure_text(text, font_key) <= max_px:
            return text
        if self._measure_text('…', font_key) > max_px:
            return '…'
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._measure_text(f"{text[:mid]}…", font_key) <= max_px:
                lo = mid
            else:
                hi = mid - 1
        return f"{text[:lo]}…"

    def _fit_path_px(self, path, max_px, font_key='meta'):
        if not path:
            return '없음'
        if self._measure_text(path, font_key) <= max_px:
            return path
        norm = os.path.normpath(path)
        tail = os.path.basename(norm) or norm
        suffix = f"...\\{tail}"
        if self._measure_text(suffix, font_key) <= max_px:
            lo, hi = 0, max(0, len(path) - len(tail))
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if self._measure_text(f"{path[:mid]}{suffix}", font_key) <= max_px:
                    lo = mid
                else:
                    hi = mid - 1
            return f"{path[:lo]}{suffix}"
        if self._measure_text(tail, font_key) <= max_px:
            return tail
        return self._fit_text_px(tail, max_px, font_key)

    def _get_container_width(self, widget, fallback_pad=28):
        if widget is not None:
            try:
                if widget.winfo_exists():
                    w = widget.winfo_width()
                    if w > 50:
                        return w
            except tk.TclError:
                pass
        try:
            if self.root.winfo_exists():
                rw = self.root.winfo_width()
                if rw > 50:
                    return max(200, rw - fallback_pad)
        except tk.TclError:
            pass
        return max(200, getattr(self, '_initial_width', 1080) - fallback_pad)

    def _add_tooltip(self, widgets, text_provider, font_key='ui'):
        self._tooltips = [t for t in self._tooltips if getattr(t, '_alive', False)]
        tip = _HoverTooltip(widgets, text_provider, self.THEME, self.FONTS.get(font_key, self.FONTS['ui']))
        self._tooltips.append(tip)
        return tip

    def _fit_popup_geometry(self, popup, min_w, min_h, pref_w=None, pref_h=None, owner=None):
        popup.update_idletasks()
        vx, vy, vw, vh = _get_virtual_screen_bounds(popup)
        req_w = max(min_w, pref_w if pref_w is not None else popup.winfo_reqwidth())
        req_h = max(min_h, pref_h if pref_h is not None else (popup.winfo_reqheight() + 10))
        max_w = max(min_w, vw - 80)
        max_h = max(min_h, vh - 100)
        target_w = min(req_w, max_w)
        target_h = min(req_h, max_h)

        parent_win = owner if (owner is not None and owner.winfo_exists()) else (
            popup.master if (popup.master is not None and popup.master.winfo_exists()) else self.root
        )
        centered = False
        if parent_win is not None:
            try:
                if parent_win.state() != 'withdrawn' and parent_win.winfo_width() > 50:
                    px = parent_win.winfo_rootx()
                    py = parent_win.winfo_rooty()
                    pw = parent_win.winfo_width()
                    ph = parent_win.winfo_height()
                    if self._is_rect_on_virtual_screen(px, py, pw, ph):
                        x = px + (pw - target_w) // 2
                        y = py + (ph - target_h) // 2
                        x = max(vx + 8, min(x, vx + vw - target_w - 8))
                        y = max(vy + 8, min(y, vy + vh - target_h - 40))
                        popup.geometry(f"{target_w}x{target_h}{x:+d}{y:+d}")
                        centered = True
            except tk.TclError:
                centered = False

        if not centered:
            popup.geometry(f"{target_w}x{target_h}")
        popup.minsize(min(min_w, target_w), min(min_h, target_h))

    @staticmethod
    def _shorten_path(path, max_len=36):
        if not path:
            return '없음'
        if len(path) <= max_len:
            return path
        tail = os.path.basename(os.path.normpath(path))
        if len(tail) + 6 < max_len:
            prefix_len = max_len - len(tail) - 4
            return f"{path[:prefix_len]}...\\{tail}"
        return f"...{path[-(max_len - 3):]}"

    @staticmethod
    def _shorten_name(name, max_len=12):
        if len(name) <= max_len:
            return name
        return f"{name[:max_len - 1]}…"

    def setup_ui(self):
        # 1단: 상단 헤더 (반응형 툴바 + 메타 정보 바)
        self.button_frame = tk.Frame(self.root, bg=self.THEME['bg_chrome'])
        self.button_frame.pack(fill=tk.X, padx=14, pady=(10, 8))

        self._toolbar_left = tk.Frame(self.button_frame, bg=self.THEME['bg_chrome'])
        self.source_folder_button = self._make_button(self._toolbar_left, "원본 폴더", self.select_source_folder)
        self.source_folder_button.pack(side=tk.LEFT, padx=(0, 6))
        self.specific_dest_button = self._make_button(self._toolbar_left, "분류 폴더", self.select_specific_destination_folders)
        self.specific_dest_button.pack(side=tk.LEFT, padx=(0, 6))
        self.shortcuts_button = self._make_button(self._toolbar_left, "단축키", self.set_shortcuts)
        self.shortcuts_button.pack(side=tk.LEFT, padx=(0, 10))

        tk.Frame(self._toolbar_left, bg=self.THEME['border_subtle'], width=1, height=22).pack(side=tk.LEFT, padx=(0, 10))

        tk.Label(
            self._toolbar_left,
            text="정렬",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['ui'],
        ).pack(side=tk.LEFT, padx=(0, 6))
        self.sort_option_menu = ttk.Combobox(
            self._toolbar_left,
            textvariable=self.selected_sort_option,
            values=self.sort_options,
            state='readonly',
            width=15,
            style='Dark.TCombobox',
            font=self.FONTS['ui'],
        )
        self.sort_option_menu.pack(side=tk.LEFT)
        self.sort_option_menu.bind('<<ComboboxSelected>>', self.on_sort_option_changed)

        self._toolbar_right = tk.Frame(self.button_frame, bg=self.THEME['bg_chrome'])
        self.undo_button = self._make_button(
            self._toolbar_right,
            "실행 취소",
            self.undo_move,
            padx=12,
        )
        self.undo_button.pack(side=tk.LEFT, padx=(0, 8))

        self.sort_button = self._make_button(
            self._toolbar_right,
            "분류 시작",
            self.toggle_sorting_mode,
            variant='primary',
            padx=14,
            font=self.FONTS['ui_bold'],
        )
        self.sort_button.pack(side=tk.LEFT)

        self.shortcut_action_buttons = {
            'select_source_folder': (self.source_folder_button, "원본 폴더"),
            'select_specific_destination_folders': (self.specific_dest_button, "분류 폴더"),
            'set_shortcuts': (self.shortcuts_button, "단축키"),
            'undo_move': (self.undo_button, "실행 취소"),
        }

        tk.Frame(self.root, bg=self.THEME['border_subtle'], height=1).pack(fill=tk.X)

        self.meta_bar = tk.Frame(self.root, bg=self.THEME['bg_meta'])
        self.meta_bar.pack(fill=tk.X)
        self.meta_inner = tk.Frame(self.meta_bar, bg=self.THEME['bg_meta'])
        self.meta_inner.pack(fill=tk.X, padx=14, pady=5)
        self.meta_inner.columnconfigure(0, weight=0)
        self.meta_inner.columnconfigure(1, weight=1)
        self.meta_inner.columnconfigure(2, weight=0)

        self.mode_badge = tk.Label(
            self.meta_inner,
            text="대기",
            bg=self.THEME['badge_idle_bg'],
            fg=self.THEME['badge_idle_fg'],
            font=self.FONTS['ui_bold'],
            padx=8,
            pady=2,
        )
        self.mode_badge.grid(row=0, column=0, sticky='w', padx=(0, 10))

        self.info_label = tk.Label(
            self.meta_inner,
            text="원본 폴더: 없음  ·  분류 폴더: 0/9",
            bg=self.THEME['bg_meta'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['meta'],
            anchor='w',
            width=1,
        )
        self.info_label.grid(row=0, column=1, sticky='ew', padx=(0, 12))

        self.photo_meta_label = tk.Label(
            self.meta_inner,
            text="사진 없음",
            bg=self.THEME['bg_meta'],
            fg=self.THEME['text_primary'],
            font=self.FONTS['meta'],
            anchor='e',
        )
        self.photo_meta_label.grid(row=0, column=2, sticky='e')

        self._add_tooltip(self.info_label, lambda: self.source_folder, font_key='meta')
        self._add_tooltip(self.photo_meta_label, lambda: self._full_photo_meta_text, font_key='meta')

        tk.Frame(self.root, bg=self.THEME['border_subtle'], height=1).pack(fill=tk.X)

        # 2단보다 먼저 하단 1~9 분류 바를 BOTTOM에 고정해 사진 크기에 의해 하단이 잘리지 않게 함
        self.bottom_frame = tk.Frame(self.root, bg=self.THEME['bg_chrome'])
        self.bottom_frame.pack(side=tk.BOTTOM, fill=tk.X)

        tk.Frame(self.bottom_frame, bg=self.THEME['border_subtle'], height=1).pack(fill=tk.X)

        self.dest_bar_frame = tk.Frame(self.bottom_frame, bg=self.THEME['bg_chrome'])
        self.dest_bar_frame.pack(fill=tk.X, padx=12, pady=(8, 6))

        for idx in range(9):
            slot_num = idx + 1
            card = tk.Frame(
                self.dest_bar_frame,
                bg=self.THEME['bg_slot_empty'],
                highlightbackground=self.THEME['border_subtle'],
                highlightcolor=self.THEME['border_subtle'],
                highlightthickness=1,
                cursor='hand2',
                padx=6,
                pady=5,
            )

            keycap = tk.Label(
                card,
                text=str(slot_num),
                bg=self.THEME['keycap_empty_bg'],
                fg=self.THEME['text_muted'],
                font=self.FONTS['keycap'],
                width=2,
                pady=1,
            )
            keycap.pack(side=tk.LEFT, padx=(0, 6))

            name_label = tk.Label(
                card,
                text='미지정',
                bg=self.THEME['bg_slot_empty'],
                fg=self.THEME['text_muted'],
                font=self.FONTS['ui'],
                anchor='w',
                width=1,
            )
            name_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

            self.dest_slot_widgets[slot_num] = {
                'card': card,
                'keycap': keycap,
                'name': name_label,
                'base_bg': self.THEME['bg_slot_empty'],
                'hover_bg': self.THEME['bg_slot'],
            }

            def on_slot_enter(_e, num=slot_num):
                slot = self.dest_slot_widgets[num]
                bg = slot['hover_bg']
                slot['card'].config(bg=bg)
                slot['name'].config(bg=bg)

            def on_slot_leave(_e, num=slot_num):
                slot = self.dest_slot_widgets[num]
                bg = slot['base_bg']
                slot['card'].config(bg=bg)
                slot['name'].config(bg=bg)

            for widget in (card, keycap, name_label):
                widget.bind('<Button-1>', lambda _e, num=slot_num: self.on_destination_slot_click(num))
                widget.bind('<Button-2>', lambda _e, num=slot_num: self.on_destination_slot_middle_click(num))
                widget.bind('<Button-3>', lambda _e, num=slot_num: self.on_destination_slot_right_click(num))
                widget.bind('<Enter>', on_slot_enter)
                widget.bind('<Leave>', on_slot_leave)

            self._add_tooltip(
                (card, keycap, name_label),
                lambda num=slot_num: self._get_slot_tooltip_text(num),
                font_key='ui',
            )

        self.status_bar = tk.Frame(self.bottom_frame, bg=self.THEME['bg_status'])
        self.status_bar.pack(fill=tk.X)
        self.status_inner = tk.Frame(self.status_bar, bg=self.THEME['bg_status'])
        self.status_inner.pack(fill=tk.X, padx=14, pady=6)
        self.status_inner.columnconfigure(0, weight=1)
        self.status_inner.columnconfigure(1, weight=0)

        self.feedback_label = tk.Label(
            self.status_inner,
            text=self.last_feedback[0],
            bg=self.THEME['bg_status'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['meta'],
            anchor='w',
            width=1,
        )
        self.feedback_label.grid(row=0, column=0, sticky='ew', padx=(0, 12))

        self.history_label = tk.Label(
            self.status_inner,
            text="되돌리기 가능: 0건",
            bg=self.THEME['bg_status'],
            fg=self.THEME['text_muted'],
            font=self.FONTS['meta'],
            anchor='e',
        )
        self.history_label.grid(row=0, column=1, sticky='e')

        self._add_tooltip(self.feedback_label, lambda: self.last_feedback[0], font_key='meta')

        # 2단: 중앙 다크 사진 스테이지 (남은 공간을 채우며 창 축소 시 스테이지만 줄어듦)
        self.stage_frame = tk.Frame(self.root, bg=self.THEME['bg_stage'])
        self.stage_frame.pack(expand=True, fill=tk.BOTH)
        self.image_frame = tk.Frame(self.stage_frame, bg=self.THEME['bg_stage'])
        self.image_frame.pack(expand=True, fill=tk.BOTH, padx=16, pady=12)
        self.image_label = tk.Label(
            self.image_frame,
            bg=self.THEME['bg_stage'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['empty_body'],
            justify=tk.CENTER,
            wraplength=760,
        )
        self.image_label.pack(expand=True, fill=tk.BOTH)

        self._relayout_toolbar()
        self._relayout_dest_bar()

        self.root.bind("<KeyPress>", self.handle_keypress)
        self.root.bind("<KeyRelease>", self.handle_keyrelease)
        self.root.bind("<FocusOut>", self._on_root_focus_out)
        self.root.bind("<Configure>", self.on_resize)  # 창 크기 변경 이벤트 바인딩

    def _get_slot_tooltip_text(self, folder_number):
        folder_path = self.destination_folders.get(folder_number)
        if folder_path:
            folder_name = os.path.basename(os.path.normpath(folder_path)) or folder_path
            return f"[{folder_number}] {folder_name}\n{folder_path}\n(우클릭: 재분류 · 휠클릭: 연결 해제)"
        return f"[{folder_number}] 미지정 · 클릭하여 분류 폴더 연결"

    def _relayout_toolbar(self, avail_w=None):
        if not hasattr(self, 'button_frame') or not self.button_frame.winfo_exists():
            return
        if avail_w is None:
            avail_w = self._get_container_width(self.button_frame, fallback_pad=28)
        self._toolbar_left.update_idletasks()
        self._toolbar_right.update_idletasks()
        needed_w = self._toolbar_left.winfo_reqwidth() + self._toolbar_right.winfo_reqwidth() + 24
        should_wrap = avail_w < needed_w
        if should_wrap == self._toolbar_wrapped:
            return
        self._toolbar_wrapped = should_wrap
        self._toolbar_left.grid_forget()
        self._toolbar_right.grid_forget()
        self.button_frame.columnconfigure(0, weight=1)
        self.button_frame.columnconfigure(1, weight=0)
        if should_wrap:
            self._toolbar_left.grid(row=0, column=0, columnspan=2, sticky='w')
            self._toolbar_right.grid(row=1, column=0, columnspan=2, sticky='e', pady=(6, 0))
        else:
            self._toolbar_left.grid(row=0, column=0, sticky='w')
            self._toolbar_right.grid(row=0, column=1, sticky='e')

    def _relayout_dest_bar(self, bar_w=None):
        if bar_w is None:
            bar_w = self._get_container_width(self.dest_bar_frame, fallback_pad=24)
        cols = 9 if bar_w >= 860 else 5
        if cols != self._dest_bar_cols and self.dest_slot_widgets:
            self._dest_bar_cols = cols
            for col_idx in range(9):
                self.dest_bar_frame.columnconfigure(col_idx, weight=0, uniform='')
            for col_idx in range(cols):
                self.dest_bar_frame.columnconfigure(col_idx, weight=1, uniform='dest_slot')
            for idx in range(9):
                slot_num = idx + 1
                card = self.dest_slot_widgets[slot_num]['card']
                if cols == 9:
                    card.grid(row=0, column=idx, sticky='ew', padx=3, pady=0)
                else:
                    row = 0 if idx < 5 else 1
                    col = idx if idx < 5 else idx - 5
                    pady = (0, 4) if row == 0 else 0
                    card.grid(row=row, column=col, sticky='ew', padx=3, pady=pady)
        return bar_w, cols

    def _refresh_feedback_label(self):
        if not hasattr(self, 'feedback_label') or not self.feedback_label.winfo_exists():
            return
        message, tone = self.last_feedback
        color_map = {
            'ok': self.THEME['status_ok'],
            'info': self.THEME['status_info'],
            'err': self.THEME['status_err'],
            'secondary': self.THEME['text_secondary'],
        }
        inner_w = self._get_container_width(getattr(self, 'status_inner', None), fallback_pad=28)
        hist_w = 120
        if hasattr(self, 'history_label') and self.history_label.winfo_exists():
            hist_w = max(self.history_label.winfo_width(), self.history_label.winfo_reqwidth(), 90)
        budget = max(100, inner_w - hist_w - 20)
        display_msg = self._fit_text_px(message, budget, 'meta')
        self.feedback_label.config(text=display_msg, fg=color_map.get(tone, self.THEME['text_secondary']))

    def _refresh_info_label(self):
        if not hasattr(self, 'info_label') or not self.info_label.winfo_exists():
            return
        dest_count = len(self.destination_folders)
        prefix = "원본 폴더: "
        suffix = f"  ·  분류 폴더: {dest_count}/9"
        if not self.source_folder:
            self.info_label.config(text=f"{prefix}없음{suffix}")
            return
        inner_w = self._get_container_width(getattr(self, 'meta_inner', None), fallback_pad=28)
        badge_w = 44
        if hasattr(self, 'mode_badge') and self.mode_badge.winfo_exists():
            badge_w = max(self.mode_badge.winfo_width(), self.mode_badge.winfo_reqwidth(), 44)
        meta_w = 60
        if hasattr(self, 'photo_meta_label') and self.photo_meta_label.winfo_exists():
            meta_w = max(self.photo_meta_label.winfo_width(), self.photo_meta_label.winfo_reqwidth(), 60)
        info_budget = max(120, inner_w - badge_w - meta_w - 28)
        fixed_px = self._measure_text(prefix + suffix, 'meta')
        path_budget = max(60, info_budget - fixed_px)
        source_text = self._fit_path_px(self.source_folder, path_budget, 'meta')
        self.info_label.config(text=f"{prefix}{source_text}{suffix}")

    def _refresh_responsive_layout(self):
        self._layout_job = None
        if not self.root.winfo_exists():
            return
        self._capture_window_geometry()
        self._relayout_toolbar()
        self.update_destination_bar()
        self._update_photo_meta()
        self._refresh_feedback_label()
        if (
            hasattr(self, 'stage_frame')
            and self.stage_frame.winfo_exists()
            and hasattr(self, 'image_label')
            and self.image_label.winfo_exists()
        ):
            stage_w = self._get_container_width(self.stage_frame, fallback_pad=32)
            self.image_label.config(wraplength=max(240, stage_w - 48))

    def _set_feedback(self, message, tone='secondary'):
        self.last_feedback = (message, tone)
        self._refresh_feedback_label()

    def _format_button_with_shortcut(self, base_text, func_name):
        key = self.shortcuts.get(func_name)
        return f"{base_text} ({key})" if key else base_text

    def _update_shortcut_hints(self):
        for func_name, (button, base_text) in getattr(self, 'shortcut_action_buttons', {}).items():
            if button is not None and button.winfo_exists():
                button.config(text=self._format_button_with_shortcut(base_text, func_name))
        if getattr(self, '_dest_batch_button', None) is not None and self._dest_batch_button.winfo_exists():
            self._dest_batch_button.config(
                text=self._format_button_with_shortcut("순서대로 일괄 선택", 'select_all_destination_folders')
            )
        if hasattr(self, 'sort_button') and self.sort_button.winfo_exists():
            sort_base = "분류 중지" if self.is_sorting_mode else "분류 시작"
            self.sort_button.config(text=self._format_button_with_shortcut(sort_base, 'toggle_sorting_mode'))
        undo_key = self.shortcuts.get('undo_move')
        if hasattr(self, 'history_label') and self.history_label.winfo_exists():
            hint = f"되돌리기 가능: {len(self.move_history)}건"
            if undo_key:
                hint = f"{hint}  ·  단축키 {undo_key}"
            self.history_label.config(text=hint)
        if hasattr(self, '_toolbar_left'):
            self._relayout_toolbar()
        self._refresh_feedback_label()

    def _update_photo_meta(self):
        if getattr(self, '_peek_mode', None) is not None and self._peek_info is not None:
            self._update_peek_meta()
            return
        if self.photo_list and 0 <= self.current_photo_index < len(self.photo_list):
            filename = self.photo_list[self.current_photo_index]
            idx_part = f"{self.current_photo_index + 1} / {len(self.photo_list)}  ·  "
            dim_part = (
                f"  ·  {self.current_photo_dimensions[0]}×{self.current_photo_dimensions[1]}"
                if self.current_photo_dimensions
                else ""
            )
            full_text = f"{idx_part}{filename}{dim_part}"
            self._full_photo_meta_text = full_text
            inner_w = self._get_container_width(getattr(self, 'meta_inner', None), fallback_pad=28)
            photo_budget = max(220, int(inner_w * 0.45))
            if self._measure_text(full_text, 'meta') <= photo_budget:
                shown_text = full_text
            else:
                name_budget = max(60, photo_budget - self._measure_text(f"{idx_part}{dim_part}", 'meta'))
                shown_text = f"{idx_part}{self._fit_text_px(filename, name_budget, 'meta')}{dim_part}"
            self.photo_meta_label.config(text=shown_text, fg=self.THEME['text_primary'])
        else:
            self._full_photo_meta_text = ""
            self.photo_meta_label.config(text="사진 없음", fg=self.THEME['text_muted'])
            if getattr(self, 'photo_image', None) is None and hasattr(self, 'image_label'):
                if not self.source_folder:
                    empty_text = (
                        "원본 폴더를 선택해 사진을 불러오세요\n\n"
                        "상단 [원본 폴더] 버튼으로 사진 폴더를 연 뒤\n"
                        "하단 1~9번 슬롯에 분류 폴더를 연결하세요"
                    )
                else:
                    empty_text = (
                        "분류할 사진이 없습니다\n\n"
                        "다른 원본 폴더를 선택하거나 [실행 취소]로 직전 이동을 되돌릴 수 있습니다"
                    )
                self.image_label.config(image='', text=empty_text, fg=self.THEME['text_secondary'])
        self._refresh_info_label()

    def update_destination_bar(self):
        bar_w, cols = self._relayout_dest_bar()
        card_w = max(72, (bar_w - 6 * cols) // cols)
        name_budget = max(28, card_w - 46)
        for slot_num, slot in self.dest_slot_widgets.items():
            folder_path = self.destination_folders.get(slot_num)
            if folder_path:
                folder_name = os.path.basename(os.path.normpath(folder_path)) or folder_path
                display_name = self._fit_text_px(folder_name, name_budget, 'ui')
                base_bg = self.THEME['bg_slot']
                hover_bg = self.THEME['bg_slot_hover']
                border = self.THEME['accent_solid'] if self.is_sorting_mode else self.THEME['border_slot']
                keycap_bg = self.THEME['keycap_active_bg'] if self.is_sorting_mode else self.THEME['keycap_bg']
                keycap_fg = self.THEME['text_on_accent'] if self.is_sorting_mode else self.THEME['text_primary']
                name_fg = self.THEME['text_primary']
            else:
                display_name = '미지정'
                base_bg = self.THEME['bg_slot_empty']
                hover_bg = self.THEME['bg_slot']
                border = self.THEME['border_subtle']
                keycap_bg = self.THEME['keycap_empty_bg']
                keycap_fg = self.THEME['text_muted']
                name_fg = self.THEME['text_muted']

            slot['base_bg'] = base_bg
            slot['hover_bg'] = hover_bg
            slot['card'].config(bg=base_bg, highlightbackground=border, highlightcolor=border)
            slot['keycap'].config(bg=keycap_bg, fg=keycap_fg)
            slot['name'].config(text=display_name, bg=base_bg, fg=name_fg)

    def on_destination_slot_click(self, folder_number):
        if self._peek_mode is not None:
            self._set_feedback("비교 미리보기 키를 뗀 뒤 분류하세요", 'info')
            return
        if folder_number not in self.destination_folders:
            self.select_destination_folder_slot(folder_number)
            return
        if self.is_sorting_mode:
            self.move_photo(folder_number)
            return
        self._set_feedback(f"먼저 [분류 시작]을 누른 뒤 {folder_number}번 키나 폴더 카드를 사용하세요", 'info')

    def _get_destination_initialdir(self, preferred_dir=None):
        if preferred_dir and os.path.isdir(preferred_dir):
            return preferred_dir
        if self.source_folder and os.path.isdir(self.source_folder):
            return self.source_folder
        return None

    def _ask_destination_directory(self, title, preferred_dir=None, parent=None):
        options = {'title': title}
        initialdir = self._get_destination_initialdir(preferred_dir=preferred_dir)
        if initialdir:
            options['initialdir'] = initialdir
        if parent is not None and parent.winfo_exists():
            options['parent'] = parent
        return filedialog.askdirectory(**options)

    def select_destination_folder_slot(self, folder_number):
        folder = self._ask_destination_directory(f"분류 폴더 {folder_number} 선택", parent=self.root)
        if folder:
            if self._is_same_path(folder, self.source_folder):
                messagebox.showwarning(
                    "분류 폴더 지정 불가",
                    "원본 폴더와 같은 폴더는 분류 폴더로 지정할 수 없습니다.",
                    parent=self.root,
                )
                return
            self.destination_folders[folder_number] = folder
            self.update_labels()
            self.save_settings()
            folder_name = os.path.basename(os.path.normpath(folder)) or folder
            self._set_feedback(f"분류 폴더 [{folder_number}] 연결됨: {folder_name}", 'info')

    def on_sort_option_changed(self, *args):
        if hasattr(self, 'sort_option_menu'):
            self.sort_option_menu.selection_clear()
        self.root.focus_set()
        if self.source_folder:
            self.load_photos()
        self.save_settings()

    def update_labels(self):
        self._refresh_info_label()
        self.update_destination_bar()
        self._update_shortcut_hints()
        self._update_photo_meta()

    def on_destination_slot_middle_click(self, folder_number):
        if folder_number not in self.destination_folders:
            self._set_feedback(f"분류 폴더 [{folder_number}]은(는) 이미 비어 있습니다", 'secondary')
            return
        folder_path = self.destination_folders[folder_number]
        folder_name = os.path.basename(os.path.normpath(folder_path)) or folder_path

        def do_disconnect():
            if folder_number not in self.destination_folders:
                return
            self.destination_folders.pop(folder_number, None)
            if not self.destination_folders and self.is_sorting_mode:
                self.is_sorting_mode = False
                self.update_sort_button()
            self._refresh_dest_popup_labels()
            self.update_labels()
            self.save_settings()
            self._set_feedback(f"분류 폴더 [{folder_number}] 연결을 해제했습니다", 'info')

        self._open_warning_confirm_modal(
            title="분류 폴더 연결 해제",
            message=f"[{folder_number}] {folder_name} 분류 폴더 연결을 해제할까요?\n(실제 폴더나 사진 파일은 삭제되지 않습니다.)",
            confirm_text="연결 해제",
            on_confirm=do_disconnect,
            parent=self.root,
        )

    def on_destination_slot_right_click(self, folder_number):
        if folder_number not in self.destination_folders:
            self._set_feedback("연결된 분류 폴더 카드에서 우클릭하면 재분류할 수 있습니다", 'info')
            return
        self.open_resort_confirm_modal(folder_number)

    def _get_source_initialdir(self):
        if self.source_folder and os.path.isdir(self.source_folder):
            parent_dir = os.path.dirname(os.path.normpath(self.source_folder))
            if parent_dir and os.path.isdir(parent_dir):
                return parent_dir
            return self.source_folder
        return None

    def _clear_destination_overlaps_with_source(self, source_path):
        cleared = []
        for slot_num in list(self.destination_folders):
            dest_path = self.destination_folders[slot_num]
            if self._is_same_path(dest_path, source_path):
                del self.destination_folders[slot_num]
                cleared.append(slot_num)
        return sorted(cleared)

    def select_source_folder(self):
        options = {'title': "원본 폴더 선택", 'parent': self.root}
        initialdir = self._get_source_initialdir()
        if initialdir:
            options['initialdir'] = initialdir
        folder = filedialog.askdirectory(**options)
        if folder:
            self._end_peek(restore_display=False)
            self._render_cache.clear()
            if self.is_sorting_mode:
                self.is_sorting_mode = False
                self.update_sort_button()
            self.source_folder = folder
            cleared_slots = self._clear_destination_overlaps_with_source(folder)
            self.load_photos()
            self.update_labels()  # 레이블 업데이트
            self.save_settings()
            if cleared_slots:
                joined = ', '.join(str(s) for s in cleared_slots)
                self._set_feedback(f"새 원본 폴더와 겹치는 분류 폴더 [{joined}] 연결을 해제했습니다", 'info')

    def _count_photos_in_folder(self, folder_path):
        if not folder_path or not os.path.isdir(folder_path):
            return 0
        try:
            return sum(
                1 for f in os.listdir(folder_path)
                if os.path.isfile(os.path.join(folder_path, f))
                and not f.startswith('.')
                and f.lower().endswith(self.SUPPORTED_EXTENSIONS)
            )
        except OSError:
            return 0

    @staticmethod
    def _safe_getmtime(file_path):
        try:
            return os.path.getmtime(file_path)
        except OSError:
            return 0.0

    def load_photos(self, notify_empty=True, preserve_filename=None):
        self._end_peek(restore_display=False)
        # 원본 폴더에서 이미지 파일 리스트 로드
        try:
            entries = os.listdir(self.source_folder)
        except OSError as error:
            self.photo_list = []
            self.current_photo_index = 0
            if self.is_sorting_mode:
                self.is_sorting_mode = False
                self.update_sort_button()
            self.display_photo()
            self._set_feedback("원본 폴더를 읽지 못했습니다", 'err')
            messagebox.showerror("폴더 읽기 오류", str(error), parent=self.root)
            return

        photo_files = [
            f for f in entries
            if os.path.isfile(os.path.join(self.source_folder, f))
            and not f.startswith('.')
            and f.lower().endswith(self.SUPPORTED_EXTENSIONS)
        ]

        # 정렬 옵션에 따라 정렬
        sort_option = self.selected_sort_option.get()

        if sort_option == '파일 이름 오름차순':
            self.photo_list = sorted(photo_files, key=natural_sort_key)
        elif sort_option == '파일 이름 내림차순':
            self.photo_list = sorted(photo_files, key=natural_sort_key, reverse=True)
        elif sort_option == '수정 날짜 오름차순':
            self.photo_list = sorted(
                photo_files,
                key=lambda x: (self._safe_getmtime(os.path.join(self.source_folder, x)), natural_sort_key(x)),
            )
        elif sort_option == '수정 날짜 내림차순':
            self.photo_list = sorted(
                photo_files,
                key=lambda x: (self._safe_getmtime(os.path.join(self.source_folder, x)), natural_sort_key(x)),
                reverse=True,
            )
        elif sort_option in ('촬영 날짜 오름차순', '촬영 날짜 내림차순'):
            reverse_sort = (sort_option == '촬영 날짜 내림차순')
            try:
                self.root.config(cursor='watch')
                self.root.update_idletasks()
            except tk.TclError:
                pass
            try:
                self.photo_list = sorted(
                    photo_files,
                    key=lambda x: (
                        self.get_taken_date_safe(os.path.join(self.source_folder, x)) or datetime.datetime.min,
                        natural_sort_key(x),
                    ),
                    reverse=reverse_sort,
                )
            finally:
                try:
                    self.root.config(cursor='')
                except tk.TclError:
                    pass
        else:
            self.photo_list = sorted(photo_files, key=natural_sort_key)

        if preserve_filename and preserve_filename in self.photo_list:
            self.current_photo_index = self.photo_list.index(preserve_filename)
        else:
            self.current_photo_index = 0
        if self.photo_list:
            self.display_photo()
            self._set_feedback(f"{len(self.photo_list)}장의 사진을 불러왔습니다", 'info')
        else:
            self.display_photo()
            self._set_feedback("선택한 원본 폴더에 사진이 없습니다", 'secondary')
            if notify_empty:
                messagebox.showinfo("사진이 없습니다", "선택한 원본 폴더에 사진이 없습니다.", parent=self.root)

    def get_taken_date_safe(self, photo_path):
        date_str = get_taken_date(photo_path)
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

    def _get_stage_dimensions(self):
        self.root.update_idletasks()
        frame_width = self.image_frame.winfo_width()
        frame_height = self.image_frame.winfo_height()
        if frame_width < 10 or frame_height < 10:
            return 800, 600
        return frame_width, frame_height

    def _load_and_render_photo(self, photo_path, frame_width, frame_height):
        stat_res = os.stat(photo_path)
        cache_key = (
            os.path.normcase(os.path.abspath(photo_path)),
            frame_width,
            frame_height,
            stat_res.st_mtime_ns,
            stat_res.st_size,
        )
        cached = self._render_cache.pop(cache_key, None)
        if cached is not None:
            self._render_cache[cache_key] = cached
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
                    rendered = ImageTk.PhotoImage(resized, master=self.root)
                finally:
                    resized.close()
            finally:
                if converted is not None:
                    converted.close()
                if img is not raw_img:
                    img.close()

        result = (rendered, oriented_size)
        self._render_cache[cache_key] = result
        while len(self._render_cache) > 4:
            oldest_key = next(iter(self._render_cache))
            self._render_cache.pop(oldest_key, None)
        return result

    def _sync_mode_badge(self):
        if not hasattr(self, 'mode_badge') or not self.mode_badge.winfo_exists():
            return
        if self._peek_mode == 'prev':
            self.mode_badge.config(
                text="◀ 직전 비교",
                bg=self.THEME['badge_peek_prev_bg'],
                fg=self.THEME['badge_peek_prev_fg'],
            )
        elif self._peek_mode == 'next':
            self.mode_badge.config(
                text="▶ 다음 비교",
                bg=self.THEME['badge_peek_next_bg'],
                fg=self.THEME['badge_peek_next_fg'],
            )
        elif self.is_sorting_mode:
            self.mode_badge.config(
                text="분류 중",
                bg=self.THEME['badge_active_bg'],
                fg=self.THEME['badge_active_fg'],
            )
        else:
            self.mode_badge.config(
                text="대기",
                bg=self.THEME['badge_idle_bg'],
                fg=self.THEME['badge_idle_fg'],
            )

    def _format_peek_folder_label(self, folder_path):
        folder_name = os.path.basename(os.path.normpath(folder_path)) or folder_path
        for slot_num in sorted(self.destination_folders):
            if self._is_same_path(self.destination_folders[slot_num], folder_path):
                return f"[{slot_num}] {folder_name}"
        return folder_name

    def _update_peek_meta(self):
        info = self._peek_info
        if not info or not hasattr(self, 'photo_meta_label') or not self.photo_meta_label.winfo_exists():
            return
        filename = info['name']
        dims = info.get('dimensions')
        dim_part = f"  ·  {dims[0]}×{dims[1]}" if dims else ""
        if info['mode'] == 'prev':
            prefix = f"[직전 · {info['folder_label']}]  ·  "
        else:
            prefix = f"[다음 · {info['index'] + 1} / {len(self.photo_list)}]  ·  "
        full_text = f"{prefix}{filename}{dim_part}"
        self._full_photo_meta_text = full_text
        inner_w = self._get_container_width(getattr(self, 'meta_inner', None), fallback_pad=28)
        photo_budget = max(220, int(inner_w * 0.45))
        if self._measure_text(full_text, 'meta') <= photo_budget:
            shown_text = full_text
        else:
            name_budget = max(60, photo_budget - self._measure_text(f"{prefix}{dim_part}", 'meta'))
            shown_text = f"{prefix}{self._fit_text_px(filename, name_budget, 'meta')}{dim_part}"
        fg_key = 'badge_peek_prev_fg' if info['mode'] == 'prev' else 'badge_peek_next_fg'
        self.photo_meta_label.config(text=shown_text, fg=self.THEME[fg_key])
        self._refresh_info_label()

    def _render_active_peek(self):
        if self._peek_mode is None or self._peek_info is None:
            return
        peek_path = self._peek_info['path']
        if not os.path.isfile(peek_path):
            self._end_peek(restore_display=True)
            return
        try:
            frame_w, frame_height = self._get_stage_dimensions()
            rendered_img, oriented_size = self._load_and_render_photo(peek_path, frame_w, frame_height)
        except Exception:
            self._end_peek(restore_display=True)
            return
        self.photo_image = rendered_img
        self.current_photo_dimensions = oriented_size
        self._peek_info['dimensions'] = oriented_size
        self.image_label.config(image=self.photo_image, text='')
        self._sync_mode_badge()
        self._update_peek_meta()

    def _start_peek(self, mode, trigger_key, keycode=None):
        if self._peek_mode == mode:
            return

        frame_w, frame_height = self._get_stage_dimensions()
        if mode == 'prev':
            if not self.move_history:
                self._set_feedback("비교할 직전 분류 사진이 없습니다", 'info')
                return
            _, dest_path, photo_name = self.move_history[-1]
            if not os.path.isfile(dest_path):
                self._set_feedback("직전 분류 사진 파일을 찾을 수 없습니다", 'err')
                return
            try:
                rendered_img, oriented_size = self._load_and_render_photo(dest_path, frame_w, frame_height)
            except Exception:
                self._set_feedback("직전 분류 사진을 불러올 수 없습니다", 'err')
                return
            peek_info = {
                'mode': 'prev',
                'path': dest_path,
                'name': photo_name,
                'dimensions': oriented_size,
                'folder_label': self._format_peek_folder_label(os.path.dirname(dest_path)),
            }
            hint_msg = "직전 분류 사진 비교 중 · 키를 떼면 현재 사진으로 돌아옵니다"
        else:
            if not self.source_folder or not self.photo_list or self.current_photo_index + 1 >= len(self.photo_list):
                self._set_feedback("비교할 다음 사진이 없습니다", 'info')
                return
            rendered_img = None
            oriented_size = None
            peek_info = None
            for idx in range(self.current_photo_index + 1, len(self.photo_list)):
                next_name = self.photo_list[idx]
                next_path = os.path.join(self.source_folder, next_name)
                try:
                    rendered_img, oriented_size = self._load_and_render_photo(next_path, frame_w, frame_height)
                    peek_info = {
                        'mode': 'next',
                        'path': next_path,
                        'name': next_name,
                        'dimensions': oriented_size,
                        'index': idx,
                    }
                    break
                except Exception:
                    continue
            if peek_info is None:
                self._set_feedback("비교할 다음 사진이 없습니다", 'info')
                return
            hint_msg = "다음 예정 사진 비교 중 · 키를 떼면 현재 사진으로 돌아옵니다"

        if self._peek_mode is None:
            self._pre_peek_feedback = self.last_feedback
        self._peek_mode = mode
        self._peek_trigger_key = trigger_key
        self._peek_trigger_keycode = keycode
        self._peek_info = peek_info
        self.photo_image = rendered_img
        self.current_photo_dimensions = oriented_size
        self.image_label.config(image=self.photo_image, text='')
        self._sync_mode_badge()
        self._update_peek_meta()
        self._set_feedback(hint_msg, 'info')

    def _end_peek(self, restore_display=True):
        if self._peek_mode is None:
            return
        self._peek_mode = None
        self._peek_trigger_key = None
        self._peek_trigger_keycode = None
        self._peek_info = None
        prev_feedback = self._pre_peek_feedback
        self._pre_peek_feedback = None
        if prev_feedback is not None:
            self.last_feedback = prev_feedback
        self._sync_mode_badge()
        if restore_display:
            self.display_photo()
            self._refresh_feedback_label()

    def _matches_configured_peek_key(self, configured_key, effective_keysym, keycode, char):
        if not configured_key:
            return False
        aliases = self.PEEK_KEYSYM_ALIASES.get(configured_key)
        if aliases is not None:
            if effective_keysym in aliases:
                return True
            alias_keycode = self.PEEK_KEYCODE_ALIASES.get(configured_key)
            if alias_keycode is not None and keycode == alias_keycode:
                return True
            if configured_key in ('period', 'KP_Decimal') and char == '.':
                return True
            return False
        if len(configured_key) == 1 and configured_key.isalpha():
            return isinstance(effective_keysym, str) and effective_keysym.lower() == configured_key.lower()
        return effective_keysym == configured_key

    def _resolve_peek_action_from_event(self, event):
        key_sym = getattr(event, 'keysym', '')
        fallback = self._resolve_ime_fallback_keysym(event)
        effective = fallback or key_sym
        keycode = getattr(event, 'keycode', None)
        char = getattr(event, 'char', '')
        if effective == 'Left' or keycode == 37:
            return ('prev', 'Left')
        if effective == 'Right' or keycode == 39:
            return ('next', 'Right')
        if self._matches_configured_peek_key(self.shortcuts.get('peek_prev'), effective, keycode, char):
            return ('prev', self.shortcuts['peek_prev'])
        if self._matches_configured_peek_key(self.shortcuts.get('peek_next'), effective, keycode, char):
            return ('next', self.shortcuts['peek_next'])
        return None

    def handle_keyrelease(self, event):
        if self._peek_mode is None:
            return
        peek_match = self._resolve_peek_action_from_event(event)
        if (
            (peek_match is not None and peek_match[0] == self._peek_mode)
            or (self._peek_trigger_keycode is not None and getattr(event, 'keycode', None) == self._peek_trigger_keycode)
        ):
            self._end_peek(restore_display=True)
            return "break"

    def _on_root_focus_out(self, event):
        if event.widget is self.root and self._peek_mode is not None:
            self._end_peek(restore_display=True)

    def _redraw_after_resize(self):
        self.resize_job = None
        if self._peek_mode is not None:
            self._render_active_peek()
        else:
            self.display_photo()

    def display_photo(self):
        self._sync_mode_badge()
        while self.photo_list and 0 <= self.current_photo_index < len(self.photo_list):
            photo_path = os.path.join(self.source_folder, self.photo_list[self.current_photo_index])
            try:
                frame_width, frame_height = self._get_stage_dimensions()
                self.photo_image, oriented_size = self._load_and_render_photo(photo_path, frame_width, frame_height)
                self.current_photo_dimensions = oriented_size
                self.image_label.config(image=self.photo_image, text='')
                self._update_photo_meta()
                return
            except Exception:
                # 이미지 로드에 실패하면 다음 유효한 이미지로 반복 이동 (재귀 깊이 제한 방지)
                self.current_photo_index += 1
                if self.current_photo_index >= len(self.photo_list):
                    self.current_photo_dimensions = None
                    self.photo_image = None
                    self.image_label.config(image='')
                    self.is_sorting_mode = False
                    self.update_sort_button()  # 버튼 UI 업데이트
                    self._update_photo_meta()
                    messagebox.showerror("오류", "유효한 이미지 파일을 찾을 수 없습니다.", parent=self.root)
                    return

        self.current_photo_dimensions = None
        self.photo_image = None
        self.image_label.config(image='')
        self._update_photo_meta()

    def on_resize(self, event):
        if event.widget is not self.root:
            return
        if self._layout_job is not None:
            self.root.after_cancel(self._layout_job)
        self._layout_job = self.root.after(40, self._refresh_responsive_layout)
        # 이전에 예약된 작업이 있으면 취소
        if self.resize_job is not None:
            self.root.after_cancel(self.resize_job)
        # 200밀리초 후에 화면 갱신 호출
        self.resize_job = self.root.after(200, self._redraw_after_resize)

    def select_all_destination_folders(self, folder_labels=None, parent=None):
        if folder_labels is None and self._dest_popup is not None and self._dest_popup.winfo_exists():
            folder_labels = self._dest_folder_labels
        if parent is None and self._dest_popup is not None and self._dest_popup.winfo_exists():
            parent = self._dest_popup

        current_initialdir = self._get_destination_initialdir()
        selected_count = 0
        for i in range(1, 10):
            folder = self._ask_destination_directory(
                f"분류 폴더 {i} 선택",
                preferred_dir=current_initialdir,
                parent=parent,
            )
            if folder:
                if self._is_same_path(folder, self.source_folder):
                    messagebox.showwarning(
                        "분류 폴더 지정 불가",
                        "원본 폴더와 같은 폴더는 분류 폴더로 지정할 수 없습니다.",
                        parent=parent or self.root,
                    )
                    continue
                self.destination_folders[i] = folder
                selected_count += 1
                next_dir = os.path.dirname(os.path.normpath(folder))
                if next_dir and os.path.isdir(next_dir):
                    current_initialdir = next_dir
                elif os.path.isdir(folder):
                    current_initialdir = folder
            else:
                break

        if selected_count == 0:
            self._set_feedback("분류 폴더 일괄 선택을 취소했습니다", 'secondary')
            if parent is not None and parent.winfo_exists():
                parent.lift()
                parent.focus_set()
            return

        if folder_labels:
            self._refresh_dest_popup_labels()

        self.update_labels()  # 레이블 업데이트
        self.save_settings()
        self._set_feedback(f"분류 폴더 {len(self.destination_folders)}개가 연결되었습니다", 'info')
        info_kwargs = {'parent': parent} if (parent is not None and parent.winfo_exists()) else {}
        messagebox.showinfo(
            "분류 폴더 선택 완료",
            f"{len(self.destination_folders)}개의 폴더를 선택했습니다.",
            **info_kwargs,
        )
        if parent is not None and parent.winfo_exists():
            parent.lift()
            parent.focus_set()

    def _refresh_dest_popup_labels(self):
        if (
            self._dest_popup is None
            or not self._dest_popup.winfo_exists()
            or not self._dest_folder_labels
        ):
            return
        popup_w = self._dest_popup.winfo_width()
        if popup_w <= 50:
            popup_w = max(520, self._dest_popup.winfo_reqwidth(), 680)
        col1_px = max(140, popup_w - 205)
        for idx, label in enumerate(self._dest_folder_labels, start=1):
            if label is None or not label.winfo_exists():
                continue
            path = self.destination_folders.get(idx)
            prefix = f"분류 폴더 {idx}: "
            if path:
                prefix_px = self._measure_text(prefix, 'ui')
                short_path = self._fit_path_px(path, max(60, col1_px - prefix_px), 'ui')
                label.config(text=f"{prefix}{short_path}", fg=self.THEME['text_primary'])
            else:
                label.config(text=f"{prefix}선택되지 않음", fg=self.THEME['text_muted'])

    def _on_dest_popup_configure(self, event, popup):
        if event.widget is not popup:
            return
        if self._dest_popup_resize_job is not None:
            try:
                self.root.after_cancel(self._dest_popup_resize_job)
            except tk.TclError:
                pass
        self._dest_popup_resize_job = self.root.after(40, self._refresh_dest_popup_labels)

    def _close_destination_popup(self, popup):
        if self._dest_popup_resize_job is not None:
            try:
                self.root.after_cancel(self._dest_popup_resize_job)
            except tk.TclError:
                pass
            self._dest_popup_resize_job = None
        if self._dest_popup is popup:
            self._dest_popup = None
            self._dest_folder_labels = None
            self._dest_batch_button = None
        if popup.winfo_exists():
            popup.destroy()

    def select_specific_destination_folders(self):
        if self._dest_popup is not None and self._dest_popup.winfo_exists():
            self._dest_popup.lift()
            self._dest_popup.focus_set()
            return

        popup = Toplevel(self.root)
        popup.title("분류 폴더 선택")
        popup.configure(bg=self.THEME['bg_chrome'])
        popup.transient(self.root)
        popup.grab_set()
        popup.focus_set()
        popup.bind("<Escape>", lambda e: self._close_destination_popup(popup))  # ESC 키로 창 닫기
        popup.protocol("WM_DELETE_WINDOW", lambda: self._close_destination_popup(popup))
        popup.columnconfigure(1, weight=1)

        header_frame = tk.Frame(popup, bg=self.THEME['bg_chrome'])
        header_frame.grid(row=0, column=0, columnspan=4, sticky='ew', padx=14, pady=(12, 8))

        tk.Label(
            header_frame,
            text="1~9번 숫자 키에 연결할 분류 폴더를 선택하거나 비우세요.",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['ui'],
            anchor='w',
        ).pack(side=tk.LEFT)

        if self._previous_workspace_state and os.path.isdir(self._previous_workspace_state.get('source_folder', '')):
            def _restore_and_refresh():
                if self.restore_previous_workspace():
                    self._refresh_dest_popup_labels()

            restore_btn = self._make_button(
                header_frame,
                "직전 폴더로 복귀",
                _restore_and_refresh,
                padx=8,
                pady=2,
            )
            restore_btn.pack(side=tk.RIGHT)

        folder_labels = []  # 폴더 레이블들을 저장할 리스트

        for i in range(1, 10):
            tk.Label(
                popup,
                text=str(i),
                bg=self.THEME['keycap_bg'],
                fg=self.THEME['text_primary'],
                font=self.FONTS['keycap'],
                width=3,
                pady=2,
            ).grid(row=i, column=0, padx=(14, 8), pady=5)

            folder_label = tk.Label(
                popup,
                text=f"분류 폴더 {i}: 선택되지 않음",
                bg=self.THEME['bg_chrome'],
                fg=self.THEME['text_muted'],
                font=self.FONTS['ui'],
                anchor='w',
                width=1,
            )
            folder_label.grid(row=i, column=1, sticky='ew', padx=4, pady=5)
            folder_labels.append(folder_label)  # 레이블 저장
            self._add_tooltip(folder_label, lambda slot=i: self.destination_folders.get(slot, ''), font_key='ui')

            self._make_button(
                popup,
                "선택",
                lambda i=i, label=folder_label: self.update_specific_folder(i, label),
                padx=10,
                pady=3,
            ).grid(row=i, column=2, padx=4, pady=5)

            self._make_button(
                popup,
                "비우기",
                lambda i=i, label=folder_label: self.clear_specific_folder(i, label),
                padx=10,
                pady=3,
            ).grid(row=i, column=3, padx=(4, 14), pady=5)

        tk.Frame(popup, bg=self.THEME['border_subtle'], height=1).grid(
            row=10, column=0, columnspan=4, sticky='ew', padx=14, pady=(10, 0)
        )

        footer_frame = tk.Frame(popup, bg=self.THEME['bg_chrome'])
        footer_frame.grid(row=11, column=0, columnspan=4, sticky='ew', padx=14, pady=(10, 12))

        preset_button = self._make_button(
            footer_frame,
            "프리셋",
            lambda: self.open_presets_popup(parent=popup, select_mode=False),
            padx=10,
            pady=5,
        )
        preset_button.pack(side=tk.LEFT, padx=(0, 8))

        batch_button = self._make_button(
            footer_frame,
            self._format_button_with_shortcut("순서대로 일괄 선택", 'select_all_destination_folders'),
            lambda: self.select_all_destination_folders(folder_labels, parent=popup),
            padx=10,
            pady=5,
        )
        batch_button.pack(side=tk.LEFT, padx=(0, 8))

        reset_button = self._make_button(
            footer_frame,
            "모든 분류 폴더 초기화",
            lambda: self.reset_destination_folders(folder_labels),
            variant='danger',
            padx=10,
            pady=5,
        )
        reset_button.pack(side=tk.LEFT)

        close_button = self._make_button(
            footer_frame,
            "닫기",
            lambda: self._close_destination_popup(popup),
            padx=10,
            pady=5,
        )
        close_button.pack(side=tk.RIGHT)

        self._dest_popup = popup
        self._dest_folder_labels = folder_labels
        self._dest_batch_button = batch_button
        self._fit_popup_geometry(popup, min_w=560, min_h=460, pref_w=700)
        self._refresh_dest_popup_labels()
        popup.bind("<Configure>", lambda e, p=popup: self._on_dest_popup_configure(e, p))

    def _close_confirm_popup(self, popup, parent=None):
        if self._confirm_popup is popup:
            self._confirm_popup = None
        if popup.winfo_exists():
            popup.destroy()
        self._restore_modal_parent(parent)

    def _open_warning_confirm_modal(
        self,
        title,
        message,
        confirm_text,
        on_confirm,
        cancel_text="취소",
        parent=None,
    ):
        if self._confirm_popup is not None and self._confirm_popup.winfo_exists():
            self._confirm_popup.lift()
            self._confirm_popup.focus_set()
            return

        owner = parent if (parent is not None and parent.winfo_exists()) else self.root
        popup = Toplevel(owner)
        popup.title(title)
        popup.configure(bg=self.THEME['bg_chrome'])
        popup.transient(owner)
        popup.grab_set()
        popup.columnconfigure(0, weight=1)
        self._confirm_popup = popup
        self._confirm_selected_index = 0

        cancel_modal = lambda: self._close_confirm_popup(popup, owner)
        popup.protocol("WM_DELETE_WINDOW", cancel_modal)

        header = tk.Frame(popup, bg=self.THEME['bg_chrome'])
        header.grid(row=0, column=0, sticky='ew', padx=16, pady=(14, 6))
        tk.Label(
            header,
            text="경고",
            bg=self.THEME['badge_active_bg'],
            fg=self.THEME['badge_active_fg'],
            font=self.FONTS['ui_bold'],
            padx=8,
            pady=2,
        ).pack(side=tk.LEFT, padx=(0, 8))
        tk.Label(
            header,
            text=title,
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_primary'],
            font=self.FONTS['empty_title'],
            anchor='w',
        ).pack(side=tk.LEFT)

        tk.Label(
            popup,
            text=message,
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['ui'],
            anchor='w',
            justify=tk.LEFT,
            wraplength=420,
        ).grid(row=1, column=0, sticky='ew', padx=16, pady=(2, 12))

        tk.Frame(popup, bg=self.THEME['border_subtle'], height=1).grid(
            row=2, column=0, sticky='ew', padx=16
        )

        footer = tk.Frame(popup, bg=self.THEME['bg_chrome'])
        footer.grid(row=3, column=0, sticky='ew', padx=16, pady=(10, 14))
        tk.Label(
            footer,
            text="←/→ 선택 · Enter/Space 확인 · Esc 취소",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_muted'],
            font=self.FONTS['meta'],
            anchor='w',
        ).pack(side=tk.LEFT)

        def confirm_modal():
            cancel_modal()
            on_confirm()

        confirm_btn = self._make_button(
            footer,
            confirm_text,
            confirm_modal,
            variant='danger',
            padx=12,
            pady=5,
        )
        confirm_btn.pack(side=tk.RIGHT)

        cancel_btn = self._make_button(
            footer,
            cancel_text,
            cancel_modal,
            padx=12,
            pady=5,
        )
        cancel_btn.pack(side=tk.RIGHT, padx=(0, 8))
        self._confirm_buttons = (cancel_btn, confirm_btn)

        def update_focus_ring():
            specs = ((cancel_btn, 'secondary'), (confirm_btn, 'danger'))
            for idx, (btn, variant) in enumerate(specs):
                if not btn.winfo_exists():
                    continue
                if idx == self._confirm_selected_index:
                    btn.config(
                        highlightthickness=2,
                        highlightbackground=self.THEME['text_primary'],
                        highlightcolor=self.THEME['text_primary'],
                    )
                else:
                    default_border = self._button_palette(variant)[3]
                    btn.config(
                        highlightthickness=1,
                        highlightbackground=default_border,
                        highlightcolor=default_border,
                    )

        def on_key(event):
            key_sym = getattr(event, 'keysym', '')
            if key_sym == 'Escape':
                cancel_modal()
                return "break"
            if key_sym in ('Left', 'Right', 'Up', 'Down', 'Tab', 'ISO_Left_Tab'):
                self._confirm_selected_index = 1 - self._confirm_selected_index
                update_focus_ring()
                return "break"
            if key_sym in ('Return', 'KP_Enter', 'space'):
                if self._confirm_selected_index == 1:
                    confirm_modal()
                else:
                    cancel_modal()
                return "break"
            return "break"

        update_focus_ring()
        popup.bind("<KeyPress>", on_key)
        self._fit_popup_geometry(popup, min_w=440, min_h=175, pref_w=480, owner=owner)
        popup.focus_set()

    def clear_specific_folder(self, folder_number, folder_label):
        self.destination_folders.pop(folder_number, None)
        if not self.destination_folders and self.is_sorting_mode:
            self.is_sorting_mode = False
            self.update_sort_button()
        if self._dest_popup is not None and self._dest_popup.winfo_exists():
            self._refresh_dest_popup_labels()
        elif folder_label is not None and folder_label.winfo_exists():
            folder_label.config(
                text=f"분류 폴더 {folder_number}: 선택되지 않음",
                fg=self.THEME['text_muted'],
            )
        self.update_labels()
        self.save_settings()
        self._set_feedback(f"분류 폴더 [{folder_number}] 연결을 비웠습니다", 'info')

    def reset_destination_folders(self, folder_labels):
        parent_win = (
            self._dest_popup
            if (self._dest_popup is not None and self._dest_popup.winfo_exists())
            else self.root
        )

        def do_reset():
            self.destination_folders.clear()
            if self.is_sorting_mode:
                self.is_sorting_mode = False
                self.update_sort_button()
            if self._dest_popup is not None and self._dest_popup.winfo_exists():
                self._refresh_dest_popup_labels()
            else:
                for i, label in enumerate(folder_labels, start=1):
                    if label is not None and label.winfo_exists():
                        label.config(
                            text=f"분류 폴더 {i}: 선택되지 않음",
                            fg=self.THEME['text_muted'],
                        )
            self.update_labels()
            self.save_settings()
            self._set_feedback("모든 분류 폴더를 초기화했습니다", 'info')

        self._open_warning_confirm_modal(
            title="분류 폴더 초기화",
            message="모든 분류 폴더 연결을 초기화하시겠습니까?\n(실제 폴더나 사진 파일은 삭제되지 않습니다.)",
            confirm_text="초기화",
            on_confirm=do_reset,
            parent=parent_win,
        )

    def update_specific_folder(self, folder_number, folder_label):
        parent = None
        if folder_label is not None and folder_label.winfo_exists():
            parent = folder_label.winfo_toplevel()
        folder = self._ask_destination_directory(
            f"분류 폴더 {folder_number} 선택",
            parent=parent,
        )
        if folder:
            if self._is_same_path(folder, self.source_folder):
                messagebox.showwarning(
                    "분류 폴더 지정 불가",
                    "원본 폴더와 같은 폴더는 분류 폴더로 지정할 수 없습니다.",
                    parent=parent or self.root,
                )
                if parent is not None and parent.winfo_exists():
                    parent.lift()
                    parent.focus_set()
                return
            self.destination_folders[folder_number] = folder
            if self._dest_popup is not None and self._dest_popup.winfo_exists():
                self._refresh_dest_popup_labels()
            elif folder_label is not None and folder_label.winfo_exists():
                folder_label.config(
                    text=f"분류 폴더 {folder_number}: {folder}",
                    fg=self.THEME['text_primary'],
                )
            self.update_labels()  # 레이블 업데이트
            self.save_settings()
            folder_name = os.path.basename(os.path.normpath(folder)) or folder
            self._set_feedback(f"분류 폴더 [{folder_number}] 연결됨: {folder_name}", 'info')
        if parent is not None and parent.winfo_exists():
            parent.lift()
            parent.focus_set()

    def _restore_modal_parent(self, parent):
        if parent is not None and parent is not self.root:
            try:
                if parent.winfo_exists():
                    parent.lift()
                    parent.grab_set()
                    parent.focus_set()
                    return
            except tk.TclError:
                pass
        try:
            if self.root.winfo_exists():
                self.root.focus_set()
        except tk.TclError:
            pass

    @staticmethod
    def _resolve_digit_from_event(event):
        char = getattr(event, 'char', '')
        if char and char.isascii() and char.isdigit():
            return char
        key_sym = getattr(event, 'keysym', '')
        if len(key_sym) == 1 and key_sym.isdigit():
            return key_sym
        if key_sym.startswith('KP_') and len(key_sym) == 4 and key_sym[3].isdigit():
            return key_sym[3]
        keycode = getattr(event, 'keycode', None)
        if isinstance(keycode, int):
            if 48 <= keycode <= 57:
                return chr(keycode)
            if 96 <= keycode <= 105:
                return chr(keycode - 48)
        return None

    @staticmethod
    def _event_state_bits(event):
        state = getattr(event, 'state', 0)
        return state if isinstance(state, int) else 0

    @classmethod
    def _has_ctrl_modifier(cls, event):
        return bool(cls._event_state_bits(event) & 0x0004)

    @classmethod
    def _has_alt_modifier(cls, event):
        bits = cls._event_state_bits(event)
        if sys.platform.startswith('win'):
            return bool(bits & 0x20000)  # Windows Tk에서는 0x0008이 NumLock이므로 Alt(0x20000)만 판별
        return bool(bits & 0x0008)

    def _has_active_modal(self):
        for attr in (
            '_confirm_popup',
            '_preset_editor_popup',
            '_preset_popup',
            '_resort_confirm_popup',
            '_resort_popup',
            '_dest_popup',
            '_shortcut_popup',
        ):
            win = getattr(self, attr, None)
            if win is not None:
                try:
                    if win.winfo_exists():
                        return True
                except tk.TclError:
                    pass
        if self.waiting_for_key and self._shortcut_popup is not None:
            try:
                if self._shortcut_popup.winfo_exists():
                    return True
            except tk.TclError:
                pass
        return False

    def apply_folder_preset(self, preset_index, clear_existing=True, parent=None):
        owner = parent if (parent is not None and parent.winfo_exists()) else self.root
        msg_kwargs = {'parent': owner} if owner is not self.root else {}
        if not self.source_folder or not os.path.isdir(self.source_folder):
            messagebox.showwarning("원본 폴더 없음", "먼저 원본 폴더를 선택하세요.", **msg_kwargs)
            return False
        if not (0 <= preset_index < len(self.folder_presets)):
            return False

        preset = self.folder_presets[preset_index]
        folders = list(preset.get('folders', []))[:9]
        if not folders:
            return False

        targets = [os.path.join(self.source_folder, name) for name in folders]
        for target_path in targets:
            if os.path.lexists(target_path) and not os.path.isdir(target_path):
                messagebox.showerror(
                    "폴더 생성 불가",
                    f"같은 이름의 파일이 있어 하위 폴더를 만들 수 없습니다.\n{target_path}",
                    **msg_kwargs,
                )
                return False

        created_count = 0
        reused_count = 0
        for target_path in targets:
            if os.path.isdir(target_path):
                reused_count += 1
            else:
                try:
                    os.makedirs(target_path, exist_ok=True)
                    created_count += 1
                except OSError as error:
                    messagebox.showerror("폴더 생성 오류", str(error), **msg_kwargs)
                    return False

        if self.is_sorting_mode:
            self.is_sorting_mode = False
            self.update_sort_button()

        if clear_existing:
            self.destination_folders.clear()
        for slot_num, target_path in enumerate(targets, start=1):
            self.destination_folders[slot_num] = target_path

        self._refresh_dest_popup_labels()
        self.update_labels()
        self.save_settings()
        self._set_feedback(
            f"프리셋 '{preset['name']}' 적용됨 (생성 {created_count}개 · 기존 연결 {reused_count}개)",
            'info',
        )
        return True

    def _close_presets_popup(self, popup, parent=None):
        if self._preset_popup is popup:
            self._preset_popup = None
        if popup.winfo_exists():
            popup.destroy()
        self._restore_modal_parent(parent)

    def _close_preset_editor_popup(self, editor, parent=None):
        if self._preset_editor_popup is editor:
            self._preset_editor_popup = None
        if editor.winfo_exists():
            editor.destroy()
        self._restore_modal_parent(parent)

    def _open_preset_editor(self, parent=None, preset_index=None, on_saved=None):
        if self._preset_editor_popup is not None and self._preset_editor_popup.winfo_exists():
            self._preset_editor_popup.lift()
            self._preset_editor_popup.focus_set()
            return
        is_edit = preset_index is not None and 0 <= preset_index < len(self.folder_presets)
        if not is_edit and len(self.folder_presets) >= self.MAX_PRESETS:
            msg_kwargs = {'parent': parent} if (parent is not None and parent.winfo_exists()) else {}
            messagebox.showwarning("프리셋 한도", f"프리셋은 최대 {self.MAX_PRESETS}개까지 저장할 수 있습니다.", **msg_kwargs)
            return

        owner = parent if (parent is not None and parent.winfo_exists()) else self.root
        editor = Toplevel(owner)
        editor.title("프리셋 편집" if is_edit else "새 프리셋 추가")
        editor.configure(bg=self.THEME['bg_chrome'])
        editor.transient(owner)
        editor.grab_set()
        self._preset_editor_popup = editor

        close_editor = lambda: self._close_preset_editor_popup(editor, owner)
        editor.bind("<Escape>", lambda _e: (close_editor(), "break")[1])
        editor.protocol("WM_DELETE_WINDOW", close_editor)
        editor.columnconfigure(0, weight=1)

        tk.Label(
            editor,
            text="프리셋 이름",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_primary'],
            font=self.FONTS['ui_bold'],
            anchor='w',
        ).grid(row=0, column=0, sticky='w', padx=14, pady=(12, 4))

        name_var = tk.StringVar(value=self.folder_presets[preset_index]['name'] if is_edit else "")
        name_entry = tk.Entry(
            editor,
            textvariable=name_var,
            bg=self.THEME['bg_control'],
            fg=self.THEME['text_primary'],
            insertbackground=self.THEME['text_primary'],
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=self.THEME['border_control'],
            highlightcolor=self.THEME['accent_solid'],
            font=self.FONTS['ui'],
        )
        name_entry.grid(row=1, column=0, sticky='ew', padx=14, pady=(0, 10), ipady=4)

        tk.Label(
            editor,
            text="하위 폴더 이름 (1~9개 · 쉼표(,) 또는 줄바꿈 구분)",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_primary'],
            font=self.FONTS['ui_bold'],
            anchor='w',
        ).grid(row=2, column=0, sticky='w', padx=14, pady=(0, 4))

        folders_text = tk.Text(
            editor,
            height=4,
            bg=self.THEME['bg_control'],
            fg=self.THEME['text_primary'],
            insertbackground=self.THEME['text_primary'],
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=self.THEME['border_control'],
            highlightcolor=self.THEME['accent_solid'],
            font=self.FONTS['ui'],
            padx=6,
            pady=6,
            wrap=tk.WORD,
        )
        folders_text.grid(row=3, column=0, sticky='nsew', padx=14, pady=(0, 6))
        if is_edit:
            folders_text.insert('1.0', ', '.join(self.folder_presets[preset_index]['folders']))

        preview_label = tk.Label(
            editor,
            text="",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['status_info'],
            font=self.FONTS['meta'],
            anchor='w',
            justify=tk.LEFT,
            wraplength=410,
        )
        preview_label.grid(row=4, column=0, sticky='ew', padx=14, pady=(0, 10))

        def update_preview(_e=None):
            raw = folders_text.get('1.0', 'end-1c')
            parsed, err = self._parse_preset_folder_names(raw)
            if err:
                preview_label.config(text=err, fg=self.THEME['status_err'])
            else:
                mapped = '  ·  '.join(f"[{i}] {name}" for i, name in enumerate(parsed, start=1))
                preview_label.config(text=f"{len(parsed)}개 연결 미리보기: {mapped}", fg=self.THEME['status_info'])

        folders_text.bind('<KeyRelease>', update_preview)
        update_preview()

        def save_preset():
            preset_name = name_var.get().strip()
            if not preset_name:
                messagebox.showwarning("이름 필요", "프리셋 이름을 입력하세요.", parent=editor)
                name_entry.focus_set()
                return
            parsed, err = self._parse_preset_folder_names(folders_text.get('1.0', 'end-1c'))
            if err:
                messagebox.showwarning("폴더 이름 확인", err, parent=editor)
                folders_text.focus_set()
                return
            entry = {'name': preset_name, 'folders': parsed}
            if is_edit:
                self.folder_presets[preset_index] = entry
            else:
                if len(self.folder_presets) >= self.MAX_PRESETS:
                    return
                self.folder_presets.append(entry)
            self.save_settings()
            self._set_feedback(f"프리셋 '{preset_name}' 저장됨 ({len(parsed)}개 폴더)", 'info')
            close_editor()
            if on_saved is not None:
                on_saved()

        btn_row = tk.Frame(editor, bg=self.THEME['bg_chrome'])
        btn_row.grid(row=5, column=0, sticky='ew', padx=14, pady=(4, 12))
        tk.Label(
            btn_row,
            text="Ctrl+Enter 저장 · Esc 취소",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_muted'],
            font=self.FONTS['meta'],
            anchor='w',
        ).pack(side=tk.LEFT)
        self._make_button(btn_row, "취소", close_editor, padx=12, pady=5).pack(side=tk.RIGHT)
        self._make_button(btn_row, "저장", save_preset, variant='primary', padx=14, pady=5).pack(side=tk.RIGHT, padx=(0, 8))

        def on_ctrl_enter(_e=None):
            save_preset()
            return "break"

        name_entry.bind('<Return>', lambda _e: (folders_text.focus_set(), 'break')[1])
        for target_widget in (name_entry, folders_text, editor):
            target_widget.bind('<Control-Return>', on_ctrl_enter)
            target_widget.bind('<Control-KP_Enter>', on_ctrl_enter)

        self._fit_popup_geometry(editor, min_w=420, min_h=280, pref_w=450, owner=owner)
        name_entry.focus_set()

    def open_presets_popup(self, parent=None, select_mode=False):
        if self._preset_popup is not None and self._preset_popup.winfo_exists():
            self._preset_popup.lift()
            self._preset_popup.focus_set()
            return

        owner = parent if (parent is not None and parent.winfo_exists()) else self.root
        popup = Toplevel(owner)
        popup.title("하위 폴더 프리셋 선택" if select_mode else "하위 폴더 프리셋")
        popup.configure(bg=self.THEME['bg_chrome'])
        popup.transient(owner)
        popup.grab_set()
        popup.columnconfigure(0, weight=1)
        self._preset_popup = popup

        close_popup = lambda: self._close_presets_popup(popup, owner)
        popup.protocol("WM_DELETE_WINDOW", close_popup)

        header_label = tk.Label(
            popup,
            text="",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['ui'],
            anchor='w',
            justify=tk.LEFT,
            wraplength=540,
        )
        header_label.grid(row=0, column=0, sticky='ew', padx=14, pady=(12, 8))

        body_frame = tk.Frame(popup, bg=self.THEME['bg_chrome'])
        body_frame.grid(row=1, column=0, sticky='nsew', padx=14)
        body_frame.columnconfigure(0, weight=1)
        popup.rowconfigure(1, weight=1)

        tk.Frame(popup, bg=self.THEME['border_subtle'], height=1).grid(
            row=2, column=0, sticky='ew', padx=14, pady=(10, 0)
        )

        footer = tk.Frame(popup, bg=self.THEME['bg_chrome'])
        footer.grid(row=3, column=0, sticky='ew', padx=14, pady=(10, 12))

        selected_idx = [0]
        row_cards = []

        def update_selection_highlight():
            for idx, card_info in enumerate(row_cards):
                active = idx == selected_idx[0]
                bg = self.THEME['bg_slot_hover'] if active else self.THEME['bg_slot']
                border = self.THEME['accent_solid'] if active else self.THEME['border_slot']
                kbg = self.THEME['keycap_active_bg'] if active else self.THEME['keycap_bg']
                kfg = self.THEME['text_on_accent'] if active else self.THEME['text_primary']
                card_info['card'].config(bg=bg, highlightbackground=border, highlightcolor=border)
                card_info['info'].config(bg=bg)
                card_info['title'].config(bg=bg)
                card_info['sub'].config(bg=bg)
                card_info['keycap'].config(bg=kbg, fg=kfg)

        def apply_at(idx):
            if self.apply_folder_preset(idx, clear_existing=True, parent=popup):
                close_popup()

        def edit_at(idx):
            self._open_preset_editor(popup, preset_index=idx, on_saved=rebuild)

        def delete_at(idx):
            if 0 <= idx < len(self.folder_presets):
                preset_name = self.folder_presets[idx]['name']

                def do_delete():
                    if 0 <= idx < len(self.folder_presets) and self.folder_presets[idx]['name'] == preset_name:
                        removed = self.folder_presets.pop(idx)
                        self.save_settings()
                        self._set_feedback(f"프리셋 '{removed['name']}' 삭제됨", 'info')
                        rebuild()

                self._open_warning_confirm_modal(
                    title="프리셋 삭제",
                    message=f"프리셋 '{preset_name}'을(를) 삭제하시겠습니까?",
                    confirm_text="삭제",
                    on_confirm=do_delete,
                    parent=popup,
                )

        add_button = self._make_button(
            footer,
            "+ 프리셋 추가",
            lambda: self._open_preset_editor(popup, on_saved=rebuild),
            variant='primary',
            padx=12,
            pady=5,
        )
        add_button.pack(side=tk.LEFT)
        close_button = self._make_button(footer, "닫기", close_popup, padx=12, pady=5)
        close_button.pack(side=tk.RIGHT)

        def rebuild():
            if not popup.winfo_exists():
                return
            for child in body_frame.winfo_children():
                child.destroy()
            row_cards.clear()

            count = len(self.folder_presets)
            if select_mode and count > 0:
                header_label.config(
                    text=f"적용할 프리셋을 선택하세요 ({count}/{self.MAX_PRESETS}) · 숫자 1~{count} 또는 ↑↓ + Enter"
                )
            elif count > 0:
                header_label.config(
                    text=f"하위 폴더 프리셋 ({count}/{self.MAX_PRESETS}) · 적용 시 원본 폴더 안에 생성·연결됩니다"
                )
            else:
                header_label.config(text=f"하위 폴더 프리셋 (0/{self.MAX_PRESETS})")

            if count == 0:
                empty_box = tk.Frame(
                    body_frame,
                    bg=self.THEME['bg_slot_empty'],
                    highlightbackground=self.THEME['border_subtle'],
                    highlightthickness=1,
                    padx=16,
                    pady=22,
                )
                empty_box.grid(row=0, column=0, sticky='ew', pady=6)
                tk.Label(
                    empty_box,
                    text="등록된 하위 폴더 프리셋이 없습니다.\n아래 [+ 프리셋 추가] 버튼으로 자주 쓰는 하위 폴더 묶음을 최대 9개까지 저장하세요.",
                    bg=self.THEME['bg_slot_empty'],
                    fg=self.THEME['text_secondary'],
                    font=self.FONTS['ui'],
                    justify=tk.CENTER,
                ).pack()
            else:
                if selected_idx[0] >= count:
                    selected_idx[0] = count - 1
                for idx, preset in enumerate(self.folder_presets):
                    card = tk.Frame(
                        body_frame,
                        bg=self.THEME['bg_slot'],
                        highlightbackground=self.THEME['border_slot'],
                        highlightcolor=self.THEME['border_slot'],
                        highlightthickness=1,
                        padx=8,
                        pady=6,
                    )
                    card.grid(row=idx, column=0, sticky='ew', pady=3)
                    card.columnconfigure(1, weight=1)

                    keycap = tk.Label(
                        card,
                        text=str(idx + 1),
                        bg=self.THEME['keycap_bg'],
                        fg=self.THEME['text_primary'],
                        font=self.FONTS['keycap'],
                        width=3,
                        pady=2,
                    )
                    keycap.grid(row=0, column=0, padx=(0, 8))

                    info_box = tk.Frame(card, bg=self.THEME['bg_slot'])
                    info_box.grid(row=0, column=1, sticky='ew', padx=(0, 8))
                    title_lbl = tk.Label(
                        info_box,
                        text=preset['name'],
                        bg=self.THEME['bg_slot'],
                        fg=self.THEME['text_primary'],
                        font=self.FONTS['ui_bold'],
                        anchor='w',
                    )
                    title_lbl.pack(fill=tk.X)
                    folders_joined = '  ·  '.join(f"{n}" for n in preset['folders'])
                    sub_lbl = tk.Label(
                        info_box,
                        text=self._fit_text_px(folders_joined, 280, 'meta'),
                        bg=self.THEME['bg_slot'],
                        fg=self.THEME['text_secondary'],
                        font=self.FONTS['meta'],
                        anchor='w',
                        width=1,
                    )
                    sub_lbl.pack(fill=tk.X)
                    self._add_tooltip(
                        (info_box, title_lbl, sub_lbl),
                        lambda p=preset: f"{p['name']}\n" + '\n'.join(f"[{k}] {v}" for k, v in enumerate(p['folders'], start=1)),
                        font_key='ui',
                    )

                    self._make_button(
                        card,
                        "적용",
                        lambda i=idx: apply_at(i),
                        variant='primary',
                        padx=10,
                        pady=3,
                    ).grid(row=0, column=2, padx=(0, 4))
                    self._make_button(
                        card,
                        "편집",
                        lambda i=idx: edit_at(i),
                        padx=8,
                        pady=3,
                    ).grid(row=0, column=3, padx=(0, 4))
                    self._make_button(
                        card,
                        "삭제",
                        lambda i=idx: delete_at(i),
                        variant='danger',
                        padx=8,
                        pady=3,
                    ).grid(row=0, column=4)

                    row_cards.append({
                        'card': card,
                        'keycap': keycap,
                        'info': info_box,
                        'title': title_lbl,
                        'sub': sub_lbl,
                    })

                update_selection_highlight()

            add_button.config(state='disabled' if count >= self.MAX_PRESETS else 'normal')
            self._fit_popup_geometry(popup, min_w=520, min_h=240, pref_w=580, owner=owner)

        def on_key(event):
            key_sym = getattr(event, 'keysym', '')
            if key_sym == 'Escape':
                close_popup()
                return "break"
            if row_cards:
                if key_sym in ('Up', 'Left'):
                    selected_idx[0] = (selected_idx[0] - 1) % len(row_cards)
                    update_selection_highlight()
                    return "break"
                if key_sym in ('Down', 'Right'):
                    selected_idx[0] = (selected_idx[0] + 1) % len(row_cards)
                    update_selection_highlight()
                    return "break"
                if key_sym in ('Return', 'KP_Enter', 'space'):
                    if key_sym == 'space' and isinstance(getattr(event, 'widget', None), tk.Button):
                        return
                    apply_at(selected_idx[0])
                    return "break"
            digit = self._resolve_digit_from_event(event)
            if digit and digit != '0':
                idx = int(digit) - 1
                if 0 <= idx < len(self.folder_presets):
                    apply_at(idx)
                    return "break"
            return "break"

        popup.bind("<KeyPress>", on_key)
        rebuild()
        popup.focus_set()

    def _close_resort_popup(self, popup):
        if self._resort_popup is popup:
            self._resort_popup = None
        if popup.winfo_exists():
            popup.destroy()
        self._restore_modal_parent(self.root)

    def _close_resort_confirm_popup(self, popup):
        if self._resort_confirm_popup is popup:
            self._resort_confirm_popup = None
        if popup.winfo_exists():
            popup.destroy()
        self._restore_modal_parent(self.root)

    def open_resort_picker(self):
        if self._resort_popup is not None and self._resort_popup.winfo_exists():
            self._resort_popup.lift()
            self._resort_popup.focus_set()
            return

        connected = [
            (slot_num, self.destination_folders[slot_num])
            for slot_num in sorted(self.destination_folders)
            if os.path.isdir(self.destination_folders[slot_num])
        ]
        prev_src = self._previous_workspace_state.get('source_folder', '') if self._previous_workspace_state else ''
        has_recovery = bool(prev_src and os.path.isdir(prev_src))
        if not connected and not has_recovery:
            self._set_feedback("재분류할 연결된 분류 폴더가 없습니다", 'info')
            return

        popup = Toplevel(self.root)
        popup.title("재분류 폴더 선택")
        popup.configure(bg=self.THEME['bg_chrome'])
        popup.transient(self.root)
        popup.grab_set()
        popup.columnconfigure(0, weight=1)
        self._resort_popup = popup

        close_picker = lambda: self._close_resort_popup(popup)
        popup.protocol("WM_DELETE_WINDOW", close_picker)

        tk.Label(
            popup,
            text="원본으로 열어 재분류할 폴더를 선택하세요 (숫자 키 또는 ↑↓ + Enter)",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['ui'],
            anchor='w',
        ).grid(row=0, column=0, sticky='ew', padx=14, pady=(12, 8))

        list_frame = tk.Frame(popup, bg=self.THEME['bg_chrome'])
        list_frame.grid(row=1, column=0, sticky='ew', padx=14)
        list_frame.columnconfigure(0, weight=1)

        items = []
        row_cards = []
        selected_idx = [0]

        def activate_item(item_num):
            close_picker()
            if item_num == 0:
                self.restore_previous_workspace()
            else:
                self.open_resort_confirm_modal(item_num)

        def update_highlight():
            for idx, info in enumerate(row_cards):
                active = idx == selected_idx[0]
                bg = self.THEME['bg_slot_hover'] if active else self.THEME['bg_slot']
                border = self.THEME['accent_solid'] if active else self.THEME['border_slot']
                kbg = self.THEME['keycap_active_bg'] if active else self.THEME['keycap_bg']
                kfg = self.THEME['text_on_accent'] if active else self.THEME['text_primary']
                info['card'].config(bg=bg, highlightbackground=border, highlightcolor=border)
                info['name'].config(bg=bg)
                info['count'].config(bg=bg)
                info['keycap'].config(bg=kbg, fg=kfg)

        for row_idx, (slot_num, path) in enumerate(connected):
            folder_name = os.path.basename(os.path.normpath(path)) or path
            photo_count = self._count_photos_in_folder(path)
            card = tk.Frame(
                list_frame,
                bg=self.THEME['bg_slot'],
                highlightbackground=self.THEME['border_slot'],
                highlightcolor=self.THEME['border_slot'],
                highlightthickness=1,
                cursor='hand2',
                padx=8,
                pady=6,
            )
            card.grid(row=row_idx, column=0, sticky='ew', pady=3)
            card.columnconfigure(1, weight=1)

            keycap = tk.Label(
                card,
                text=str(slot_num),
                bg=self.THEME['keycap_bg'],
                fg=self.THEME['text_primary'],
                font=self.FONTS['keycap'],
                width=3,
                pady=2,
            )
            keycap.grid(row=0, column=0, padx=(0, 8))

            name_lbl = tk.Label(
                card,
                text=folder_name,
                bg=self.THEME['bg_slot'],
                fg=self.THEME['text_primary'],
                font=self.FONTS['ui_bold'],
                anchor='w',
            )
            name_lbl.grid(row=0, column=1, sticky='ew')

            count_lbl = tk.Label(
                card,
                text=f"사진 {photo_count}장",
                bg=self.THEME['bg_slot'],
                fg=self.THEME['text_secondary'],
                font=self.FONTS['meta'],
                anchor='e',
            )
            count_lbl.grid(row=0, column=2, padx=(8, 0))

            for w in (card, keycap, name_lbl, count_lbl):
                w.bind('<Button-1>', lambda _e, sn=slot_num: activate_item(sn))
            self._add_tooltip((card, name_lbl), lambda p=path: p, font_key='ui')
            items.append(slot_num)
            row_cards.append({'card': card, 'keycap': keycap, 'name': name_lbl, 'count': count_lbl})

        next_row = len(connected)
        if has_recovery:
            if connected:
                tk.Frame(list_frame, bg=self.THEME['border_subtle'], height=1).grid(
                    row=next_row, column=0, sticky='ew', pady=(6, 6)
                )
                next_row += 1
            prev_name = os.path.basename(os.path.normpath(prev_src)) or prev_src
            card = tk.Frame(
                list_frame,
                bg=self.THEME['bg_slot'],
                highlightbackground=self.THEME['border_slot'],
                highlightcolor=self.THEME['border_slot'],
                highlightthickness=1,
                cursor='hand2',
                padx=8,
                pady=6,
            )
            card.grid(row=next_row, column=0, sticky='ew', pady=3)
            card.columnconfigure(1, weight=1)

            keycap = tk.Label(
                card,
                text="0",
                bg=self.THEME['keycap_bg'],
                fg=self.THEME['text_primary'],
                font=self.FONTS['keycap'],
                width=3,
                pady=2,
            )
            keycap.grid(row=0, column=0, padx=(0, 8))

            name_lbl = tk.Label(
                card,
                text=f"직전 폴더·설정으로 복귀 ({prev_name})",
                bg=self.THEME['bg_slot'],
                fg=self.THEME['status_info'],
                font=self.FONTS['ui_bold'],
                anchor='w',
            )
            name_lbl.grid(row=0, column=1, sticky='ew')

            count_lbl = tk.Label(
                card,
                text="되돌리기",
                bg=self.THEME['bg_slot'],
                fg=self.THEME['text_secondary'],
                font=self.FONTS['meta'],
                anchor='e',
            )
            count_lbl.grid(row=0, column=2, padx=(8, 0))

            for w in (card, keycap, name_lbl, count_lbl):
                w.bind('<Button-1>', lambda _e: activate_item(0))
            self._add_tooltip((card, name_lbl), lambda p=prev_src: p, font_key='ui')
            items.append(0)
            row_cards.append({'card': card, 'keycap': keycap, 'name': name_lbl, 'count': count_lbl})

        update_highlight()

        footer = tk.Frame(popup, bg=self.THEME['bg_chrome'])
        footer.grid(row=2, column=0, sticky='ew', padx=14, pady=(10, 12))
        self._make_button(footer, "닫기 (Esc)", close_picker, padx=12, pady=4).pack(side=tk.RIGHT)

        def on_key(event):
            key_sym = getattr(event, 'keysym', '')
            if key_sym == 'Escape':
                close_picker()
                return "break"
            if key_sym in ('Up', 'Left'):
                selected_idx[0] = (selected_idx[0] - 1) % len(items)
                update_highlight()
                return "break"
            if key_sym in ('Down', 'Right'):
                selected_idx[0] = (selected_idx[0] + 1) % len(items)
                update_highlight()
                return "break"
            if key_sym in ('Return', 'KP_Enter', 'space'):
                if key_sym == 'space' and isinstance(getattr(event, 'widget', None), tk.Button):
                    return
                activate_item(items[selected_idx[0]])
                return "break"
            digit = self._resolve_digit_from_event(event)
            if digit is not None:
                num = int(digit)
                if num in items:
                    activate_item(num)
                    return "break"
            return "break"

        popup.bind("<KeyPress>", on_key)
        self._fit_popup_geometry(popup, min_w=460, min_h=200, pref_w=500)
        popup.focus_set()

    def open_resort_confirm_modal(self, folder_number):
        if self._resort_confirm_popup is not None and self._resort_confirm_popup.winfo_exists():
            self._resort_confirm_popup.lift()
            self._resort_confirm_popup.focus_set()
            return
        target_folder = self.destination_folders.get(folder_number)
        if not target_folder or not os.path.isdir(target_folder):
            messagebox.showwarning("폴더 없음", f"분류 폴더 [{folder_number}] 경로를 찾을 수 없습니다.", parent=self.root)
            return

        folder_name = os.path.basename(os.path.normpath(target_folder)) or target_folder
        photo_count = self._count_photos_in_folder(target_folder)

        popup = Toplevel(self.root)
        popup.title("분류 폴더 재분류")
        popup.configure(bg=self.THEME['bg_chrome'])
        popup.transient(self.root)
        popup.grab_set()
        popup.columnconfigure(0, weight=1)
        self._resort_confirm_popup = popup
        self._resort_confirm_selected_index = 0

        close_confirm = lambda: self._close_resort_confirm_popup(popup)
        popup.protocol("WM_DELETE_WINDOW", close_confirm)

        tk.Label(
            popup,
            text=f"[{folder_number}] {folder_name} 폴더를 원본으로 열어 재분류할까요?",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_primary'],
            font=self.FONTS['empty_title'],
            anchor='w',
            wraplength=500,
        ).grid(row=0, column=0, sticky='ew', padx=16, pady=(14, 4))

        path_label = tk.Label(
            popup,
            text=f"{self._fit_path_px(target_folder, 420, 'meta')}  ·  사진 {photo_count}장",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['meta'],
            anchor='w',
        )
        path_label.grid(row=1, column=0, sticky='ew', padx=16, pady=(0, 10))
        self._add_tooltip(path_label, lambda p=target_folder: p, font_key='ui')

        options = [
            ('keep', '1', "기존 분류 폴더 유지", f"겹치는 [{folder_number}] {folder_name} 슬롯만 자동 해제합니다"),
            ('reset_preset', '2', "초기화 후 프리셋 적용 (2-1)", "분류 폴더를 비우고 하위 폴더 프리셋 창을 엽니다"),
            ('reset_settings', '3', "초기화 후 분류 폴더 설정창 (2-2)", "분류 폴더를 비우고 분류 폴더 선택 창을 엽니다"),
        ]

        cards_frame = tk.Frame(popup, bg=self.THEME['bg_chrome'])
        cards_frame.grid(row=2, column=0, sticky='ew', padx=16)
        cards_frame.columnconfigure(0, weight=1)
        option_widgets = []

        def confirm_mode(mode_key):
            close_confirm()
            self._perform_resort_transition(target_folder, mode_key)

        def update_option_highlight():
            sel = self._resort_confirm_selected_index
            for idx, item in enumerate(option_widgets):
                active = idx == sel
                bg = self.THEME['bg_slot_hover'] if active else self.THEME['bg_slot']
                border = self.THEME['accent_solid'] if active else self.THEME['border_slot']
                kbg = self.THEME['keycap_active_bg'] if active else self.THEME['keycap_bg']
                kfg = self.THEME['text_on_accent'] if active else self.THEME['text_primary']
                item['card'].config(bg=bg, highlightbackground=border, highlightcolor=border)
                item['text_box'].config(bg=bg)
                item['title'].config(bg=bg)
                item['desc'].config(bg=bg)
                item['keycap'].config(bg=kbg, fg=kfg)

        for idx, (mode_key, digit_text, title_text, desc_text) in enumerate(options):
            card = tk.Frame(
                cards_frame,
                bg=self.THEME['bg_slot'],
                highlightbackground=self.THEME['border_slot'],
                highlightcolor=self.THEME['border_slot'],
                highlightthickness=2 if idx == 0 else 2,
                cursor='hand2',
                padx=10,
                pady=8,
            )
            card.grid(row=idx, column=0, sticky='ew', pady=4)
            card.columnconfigure(1, weight=1)

            keycap = tk.Label(
                card,
                text=digit_text,
                bg=self.THEME['keycap_bg'],
                fg=self.THEME['text_primary'],
                font=self.FONTS['keycap'],
                width=3,
                pady=2,
            )
            keycap.grid(row=0, column=0, padx=(0, 10))

            text_box = tk.Frame(card, bg=self.THEME['bg_slot'])
            text_box.grid(row=0, column=1, sticky='ew')
            title_lbl = tk.Label(
                text_box,
                text=title_text,
                bg=self.THEME['bg_slot'],
                fg=self.THEME['text_primary'],
                font=self.FONTS['ui_bold'],
                anchor='w',
            )
            title_lbl.pack(fill=tk.X)
            desc_lbl = tk.Label(
                text_box,
                text=desc_text,
                bg=self.THEME['bg_slot'],
                fg=self.THEME['text_secondary'],
                font=self.FONTS['meta'],
                anchor='w',
            )
            desc_lbl.pack(fill=tk.X)

            for w in (card, keycap, text_box, title_lbl, desc_lbl):
                w.bind('<Button-1>', lambda _e, mk=mode_key: confirm_mode(mk))
                w.bind('<Enter>', lambda _e, i=idx: (setattr(self, '_resort_confirm_selected_index', i), update_option_highlight()))

            option_widgets.append({
                'mode': mode_key,
                'card': card,
                'keycap': keycap,
                'text_box': text_box,
                'title': title_lbl,
                'desc': desc_lbl,
            })

        update_option_highlight()

        footer = tk.Frame(popup, bg=self.THEME['bg_chrome'])
        footer.grid(row=3, column=0, sticky='ew', padx=16, pady=(10, 14))
        tk.Label(
            footer,
            text="←/→ 또는 ↑/↓ 선택 · Enter/Space 확인 · 1~3 바로 실행 · Esc 취소",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_muted'],
            font=self.FONTS['meta'],
            anchor='w',
        ).pack(side=tk.LEFT)
        self._make_button(footer, "취소", close_confirm, padx=10, pady=4).pack(side=tk.RIGHT)

        def on_key(event):
            key_sym = getattr(event, 'keysym', '')
            if key_sym == 'Escape':
                close_confirm()
                return "break"
            if key_sym in ('Left', 'Up'):
                self._resort_confirm_selected_index = (self._resort_confirm_selected_index - 1) % len(options)
                update_option_highlight()
                return "break"
            if key_sym in ('Right', 'Down'):
                self._resort_confirm_selected_index = (self._resort_confirm_selected_index + 1) % len(options)
                update_option_highlight()
                return "break"
            if key_sym in ('Return', 'KP_Enter', 'space'):
                if key_sym == 'space' and isinstance(getattr(event, 'widget', None), tk.Button):
                    return
                confirm_mode(options[self._resort_confirm_selected_index][0])
                return "break"
            digit = self._resolve_digit_from_event(event)
            if digit in ('1', '2', '3'):
                confirm_mode(options[int(digit) - 1][0])
                return "break"
            return "break"

        popup.bind("<KeyPress>", on_key)
        self._fit_popup_geometry(popup, min_w=500, min_h=300, pref_w=540)
        popup.focus_set()

    def _perform_resort_transition(self, target_folder, mode):
        self._end_peek(restore_display=False)
        self._render_cache.clear()
        self._previous_workspace_state = {
            'source_folder': self.source_folder,
            'destination_folders': dict(self.destination_folders),
        }
        if self.is_sorting_mode:
            self.is_sorting_mode = False
            self.update_sort_button()

        self.source_folder = target_folder
        folder_name = os.path.basename(os.path.normpath(target_folder)) or target_folder

        if mode == 'keep':
            cleared = self._clear_destination_overlaps_with_source(target_folder)
            self.load_photos(notify_empty=True)
            self.update_labels()
            self.save_settings()
            if cleared:
                joined = ', '.join(str(s) for s in cleared)
                self._set_feedback(f"재분류 전환: {folder_name} (겹치는 [{joined}] 해제됨)", 'info')
            else:
                self._set_feedback(f"재분류 전환: {folder_name}", 'info')
        elif mode == 'reset_preset':
            self.destination_folders.clear()
            self.load_photos(notify_empty=False)
            self.update_labels()
            self.save_settings()
            self._set_feedback(f"재분류 전환: {folder_name} · 적용할 프리셋을 선택하세요", 'info')
            self.open_presets_popup(parent=self.root, select_mode=True)
        elif mode == 'reset_settings':
            self.destination_folders.clear()
            self.load_photos(notify_empty=False)
            self.update_labels()
            self.save_settings()
            self._set_feedback(f"재분류 전환: {folder_name} · 분류 폴더를 새로 지정하세요", 'info')
            self.select_specific_destination_folders()

    def restore_previous_workspace(self):
        if not self._previous_workspace_state:
            self._set_feedback("되돌아갈 직전 작업 폴더 기록이 없습니다", 'info')
            return False
        prev_source = self._previous_workspace_state.get('source_folder', '')
        prev_dests = self._previous_workspace_state.get('destination_folders', {})
        if not prev_source or not os.path.isdir(prev_source):
            messagebox.showwarning("복귀 불가", "직전 원본 폴더를 찾을 수 없습니다.", parent=self.root)
            return False

        self._end_peek(restore_display=False)
        self._render_cache.clear()
        self._previous_workspace_state = {
            'source_folder': self.source_folder,
            'destination_folders': dict(self.destination_folders),
        }
        if self.is_sorting_mode:
            self.is_sorting_mode = False
            self.update_sort_button()

        self.source_folder = prev_source
        self.destination_folders = {
            int(k): v for k, v in prev_dests.items() if isinstance(v, str) and os.path.isdir(v)
        }
        self._clear_destination_overlaps_with_source(self.source_folder)
        self.load_photos(notify_empty=False)
        self.update_labels()
        self.save_settings()
        folder_name = os.path.basename(os.path.normpath(prev_source)) or prev_source
        self._set_feedback(f"직전 작업 폴더로 복귀됨: {folder_name}", 'info')
        return True

    def refresh_current_folder(self):
        if not self.source_folder:
            self._set_feedback("새로고침할 원본 폴더가 선택되지 않았습니다", 'info')
            return
        if not os.path.isdir(self.source_folder):
            if self.is_sorting_mode:
                self.is_sorting_mode = False
                self.update_sort_button()
            self.photo_list = []
            self.current_photo_index = 0
            self.display_photo()
            self.update_labels()
            self._set_feedback("원본 폴더를 찾을 수 없습니다", 'err')
            messagebox.showerror("폴더 없음", f"원본 폴더를 찾을 수 없습니다.\n{self.source_folder}", parent=self.root)
            return

        current_name = None
        if self.photo_list and 0 <= self.current_photo_index < len(self.photo_list):
            current_name = self.photo_list[self.current_photo_index]

        self.load_photos(notify_empty=False, preserve_filename=current_name)
        self.update_labels()
        self._set_feedback(f"폴더를 새로고침했습니다 ({len(self.photo_list)}장)", 'info')

    def toggle_sorting_mode(self):
        if not self.source_folder or not os.path.isdir(self.source_folder):
            messagebox.showwarning("원본 폴더 없음", "먼저 원본 폴더를 선택하세요.", parent=self.root)
            return
        if not self.destination_folders:
            messagebox.showwarning("분류 폴더 없음", "적어도 하나의 분류 폴더를 선택하세요.", parent=self.root)
            return
        if not self.is_sorting_mode and not any(os.path.isdir(p) for p in self.destination_folders.values()):
            messagebox.showwarning(
                "분류 폴더 없음",
                "연결된 분류 폴더를 찾을 수 없습니다. 분류 폴더를 다시 선택하세요.",
                parent=self.root,
            )
            return

        self.is_sorting_mode = not self.is_sorting_mode
        self.update_sort_button()  # 버튼 UI 업데이트
        self.root.focus_set()

        if self.is_sorting_mode:
            if self.photo_list:
                self.display_photo()
                self._set_feedback("분류 중 · 숫자 키(1~9) 또는 하단 폴더 카드로 이동하세요", 'info')
            else:
                messagebox.showinfo("사진이 없습니다", "더 이상 분류할 사진이 없습니다.", parent=self.root)
                self.is_sorting_mode = False
                self.update_sort_button()  # 버튼 UI 업데이트
                self._set_feedback("분류할 사진이 없습니다", 'secondary')
        else:
            self._set_feedback("분류 대기 상태로 전환했습니다", 'secondary')

    def update_sort_button(self):
        if self.is_sorting_mode:
            self.sort_button.config(
                text=self._format_button_with_shortcut("분류 중지", 'toggle_sorting_mode')
            )
            self._apply_button_variant(self.sort_button, 'danger')
        else:
            self.sort_button.config(
                text=self._format_button_with_shortcut("분류 시작", 'toggle_sorting_mode')
            )
            self._apply_button_variant(self.sort_button, 'primary')
        self._sync_mode_badge()
        self.update_destination_bar()

    def handle_keypress(self, event):
        if self._has_active_modal():
            if self._peek_mode is not None:
                self._end_peek(restore_display=True)
            return "break"

        key_sym = getattr(event, 'keysym', '')
        has_ctrl = self._has_ctrl_modifier(event)
        has_alt = self._has_alt_modifier(event)

        if has_ctrl and not has_alt:
            fallback_key = self._resolve_ime_fallback_keysym(event)
            if (
                (isinstance(key_sym, str) and key_sym.lower() == 'z')
                or getattr(event, 'keycode', None) == 90
                or fallback_key == 'z'
            ):
                self._end_peek(restore_display=False)
                self.undo_move()
                return "break"
            return None

        if has_alt:
            return None

        if key_sym == 'Escape':
            if self._peek_mode is not None:
                self._end_peek(restore_display=True)
                return "break"
            if self.is_sorting_mode:
                self.is_sorting_mode = False
                self.update_sort_button()
                self._set_feedback("분류 대기 상태로 전환했습니다 (Esc)", 'secondary')
                return "break"

        if key_sym == 'F5' and 'F5' not in self.shortcuts.values():
            self._end_peek(restore_display=False)
            self.refresh_current_folder()
            return "break"

        peek_match = self._resolve_peek_action_from_event(event)
        if peek_match is not None:
            self._start_peek(peek_match[0], peek_match[1], keycode=getattr(event, 'keycode', None))
            return "break"

        digit = self._resolve_digit_from_event(event)
        if self.is_sorting_mode and digit in ('1', '2', '3', '4', '5', '6', '7', '8', '9'):
            if self._peek_mode is not None:
                self._set_feedback("비교 미리보기 키를 뗀 뒤 분류하세요", 'info')
                return "break"
            folder_number = int(digit)
            if folder_number in self.destination_folders:
                self.move_photo(folder_number)
                return "break"

        resolved_key = self._resolve_ime_fallback_keysym(event)
        if resolved_key:
            for func_name, sc_key in self.shortcuts.items():
                if sc_key == resolved_key:
                    self.execute_shortcut(event, func_name)
                    return "break"

    def move_photo(self, folder_number):
        self._end_peek(restore_display=False)
        if self.current_photo_index >= len(self.photo_list):
            self.is_sorting_mode = False
            self.update_sort_button()
            self.display_photo()
            messagebox.showinfo("사진이 없습니다", "더 이상 분류할 사진이 없습니다.", parent=self.root)
            return

        if not self.source_folder or not os.path.isdir(self.source_folder):
            self.is_sorting_mode = False
            self.update_sort_button()
            self._set_feedback("원본 폴더를 찾을 수 없습니다", 'err')
            messagebox.showerror("폴더 없음", f"원본 폴더를 찾을 수 없습니다.\n{self.source_folder}", parent=self.root)
            return

        dest_dir = self.destination_folders.get(folder_number)
        if not dest_dir or not os.path.isdir(dest_dir):
            self._set_feedback(f"분류 폴더 [{folder_number}]을(를) 찾을 수 없습니다", 'err')
            messagebox.showerror(
                "분류 폴더 없음",
                f"분류 폴더 [{folder_number}] 경로를 찾을 수 없습니다.\n{dest_dir or ''}",
                parent=self.root,
            )
            return

        photo_to_move = self.photo_list[self.current_photo_index]
        source_path = os.path.join(self.source_folder, photo_to_move)
        if not os.path.isfile(source_path):
            self._set_feedback(f"원본 파일을 찾을 수 없습니다: {photo_to_move}", 'err')
            messagebox.showerror("파일 없음", f"원본 사진 파일을 찾을 수 없습니다.\n{source_path}", parent=self.root)
            return
        destination_path = os.path.join(dest_dir, photo_to_move)

        try:
            move_without_overwrite(source_path, destination_path)
        except OSError as error:
            self._set_feedback(f"이동 실패: {photo_to_move}", 'err')
            messagebox.showerror("이동 오류", str(error), parent=self.root)
            return

        self.move_history.append((source_path, destination_path, photo_to_move))
        del self.photo_list[self.current_photo_index]
        dest_name = os.path.basename(os.path.normpath(dest_dir)) or dest_dir
        finished = self.current_photo_index >= len(self.photo_list)
        if finished:
            self.is_sorting_mode = False
            self.update_sort_button()
        self.display_photo()
        self._update_shortcut_hints()
        self._set_feedback(f"이동됨: {photo_to_move} → [{folder_number}] {dest_name}", 'ok')
        if finished:
            messagebox.showinfo("완료", "모든 사진이 분류되었습니다.", parent=self.root)

    def undo_move(self):
        self._end_peek(restore_display=False)
        if not self.move_history:
            self._set_feedback("실행 취소할 이동 기록이 없습니다", 'info')
            messagebox.showinfo("실행 취소 불가", "실행 취소할 작업이 없습니다.", parent=self.root)
            return

        source_path, destination_path, photo_name = self.move_history[-1]
        if not os.path.lexists(destination_path):
            self._set_feedback(f"복원할 파일이 없습니다: {photo_name}", 'err')
            messagebox.showerror("실행 취소 오류", f"이동된 파일을 찾을 수 없습니다.\n{destination_path}", parent=self.root)
            return
        source_dir = os.path.dirname(source_path)
        if not source_dir or not os.path.isdir(source_dir):
            self._set_feedback("복원할 원본 폴더가 없습니다", 'err')
            messagebox.showerror("실행 취소 오류", f"원본 폴더를 찾을 수 없습니다.\n{source_dir}", parent=self.root)
            return

        try:
            move_without_overwrite(destination_path, source_path)
        except OSError as error:
            self._set_feedback(f"실행 취소 실패: {photo_name}", 'err')
            messagebox.showerror("실행 취소 오류", str(error), parent=self.root)
            return

        self.move_history.pop()
        if self.source_folder:
            original_folder = os.path.normcase(os.path.realpath(source_dir))
            current_folder = os.path.normcase(os.path.realpath(self.source_folder))
            if original_folder == current_folder and photo_name not in self.photo_list:
                insert_idx = min(self.current_photo_index, len(self.photo_list))
                self.current_photo_index = insert_idx
                self.photo_list.insert(insert_idx, photo_name)
                self.display_photo()
        self._update_shortcut_hints()
        self._set_feedback(f"실행 취소됨: {photo_name} 복원", 'info')

    def on_closing(self):
        # 대기 중인 타이머·비교 상태·툴팁을 정리한 뒤 설정을 저장하고 창 종료
        self._end_peek(restore_display=False)
        self._render_cache.clear()
        for attr in ('resize_job', '_layout_job', '_dest_popup_resize_job'):
            job_id = getattr(self, attr, None)
            if job_id is not None:
                try:
                    self.root.after_cancel(job_id)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        for tip in getattr(self, '_tooltips', []):
            try:
                tip._hide()
            except Exception:
                pass
        try:
            self.save_settings()
        except Exception:
            pass
        if self.root.winfo_exists():
            self.root.destroy()

    # 단축키 설정 기능 수정
    def set_shortcuts(self):
        if self._shortcut_popup is not None and self._shortcut_popup.winfo_exists():
            self._shortcut_popup.lift()
            self._shortcut_popup.focus_set()
            return

        popup = Toplevel(self.root)
        popup.title("단축키 설정")
        popup.configure(bg=self.THEME['bg_chrome'])
        popup.transient(self.root)
        popup.grab_set()
        popup.focus_set()
        popup.bind("<Escape>", lambda e: self._on_shortcuts_popup_escape(popup))  # 대기 중 Esc=입력 취소, 평소 Esc=창 닫기
        popup.protocol("WM_DELETE_WINDOW", lambda: self._close_shortcuts_popup(popup))
        popup.columnconfigure(1, weight=1)

        functions = [
            ('원본 폴더 선택', 'select_source_folder'),
            ('모든 분류 폴더 선택', 'select_all_destination_folders'),
            ('분류 폴더 선택', 'select_specific_destination_folders'),
            ('분류 폴더 재분류', 'resort_folder'),
            ('단축키 설정', 'set_shortcuts'),
            ('분류 시작', 'toggle_sorting_mode'),
            ('실행 취소', 'undo_move'),  # 실행 취소 추가
            ('직전 사진 비교 보조 (기본 ←)', 'peek_prev'),
            ('다음 사진 비교 보조 (기본 →)', 'peek_next'),
        ]

        self._shortcut_popup = popup
        self.waiting_for_key = None  # 현재 단축키를 기다리는 기능
        self.prompt_label = None

        tk.Label(
            popup,
            text="원하는 기능의 단축키를 지정하거나 해제하세요 (1~9 분류 전용 · ←/→ 비교 기본)",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['ui'],
            anchor='w',
        ).grid(row=0, column=0, columnspan=4, sticky='w', padx=14, pady=(12, 8))

        for idx, (label_text, func_name) in enumerate(functions):
            row_idx = idx + 1
            label = tk.Label(
                popup,
                text=label_text,
                bg=self.THEME['bg_chrome'],
                fg=self.THEME['text_primary'],
                font=self.FONTS['ui'],
                anchor='w',
            )
            label.grid(row=row_idx, column=0, sticky='w', padx=(14, 8), pady=6)

            key_label_text = self._format_shortcut_label(self.shortcuts.get(func_name))
            key_label = tk.Label(
                popup,
                text=f"현재 단축키: {key_label_text}",
                bg=self.THEME['bg_chrome'],
                fg=self.THEME['status_info'] if self.shortcuts.get(func_name) else self.THEME['text_muted'],
                font=self.FONTS['ui'],
                anchor='w',
            )
            key_label.grid(row=row_idx, column=1, sticky='ew', padx=6, pady=6)
            self.shortcut_key_labels[func_name] = key_label  # 레이블 저장

            set_button = self._make_button(
                popup,
                "설정",
                lambda fn=func_name, kl=key_label: self.wait_for_key(popup, fn, kl),
                padx=10,
                pady=3,
            )
            set_button.grid(row=row_idx, column=2, padx=4, pady=6)

            clear_button = self._make_button(
                popup,
                "해제",
                lambda fn=func_name, kl=key_label: self.clear_shortcut(fn, kl),
                padx=10,
                pady=3,
            )
            clear_button.grid(row=row_idx, column=3, padx=(4, 14), pady=6)

        popup.rowconfigure(len(functions) + 2, minsize=40)
        close_button = self._make_button(
            popup,
            "닫기",
            lambda: self._close_shortcuts_popup(popup),
            padx=12,
            pady=4,
        )
        close_button.grid(row=len(functions) + 2, column=2, columnspan=2, sticky='e', padx=14, pady=(12, 12))
        self._fit_popup_geometry(popup, min_w=540, min_h=440, pref_w=560)

    def clear_shortcut(self, func_name, key_label):
        prev_key = self.shortcuts.get(func_name)
        if prev_key and func_name not in self.HOLD_ACTION_KEYS:
            self._unbind_shortcut(prev_key)
        self.shortcuts[func_name] = None
        self._bound_shortcuts.pop(func_name, None)
        if key_label is not None and key_label.winfo_exists():
            key_label.config(text="현재 단축키: 없음", fg=self.THEME['text_muted'])
        self.save_settings()
        self._update_shortcut_hints()
        self._set_feedback("단축키 지정이 해제되었습니다", 'info')

    def _cancel_key_capture(self, popup):
        self.waiting_for_key = None
        if popup is not None and popup.winfo_exists():
            popup.unbind("<Key>")
            for child in popup.winfo_children():
                if isinstance(child, tk.Button):
                    child.config(state='normal')
        if self.prompt_label is not None and self.prompt_label.winfo_exists():
            self.prompt_label.destroy()
        self.prompt_label = None
        self._set_feedback("단축키 입력을 취소했습니다", 'secondary')

    def _on_shortcuts_popup_escape(self, popup):
        if self.waiting_for_key:
            self._cancel_key_capture(popup)
        else:
            self._close_shortcuts_popup(popup)
        return "break"

    def wait_for_key(self, popup, func_name, key_label):
        self._shortcut_popup = popup
        self.waiting_for_key = (func_name, key_label)
        # 안내 레이블 표시
        if self.prompt_label is not None and self.prompt_label.winfo_exists():
            self.prompt_label.destroy()
        self.prompt_label = tk.Label(
            popup,
            text="할당할 키를 눌러주세요... (Esc로 취소)",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['status_info'],
            font=self.FONTS['ui_bold'],
        )
        self.prompt_label.grid(row=len(self.function_map) + 2, column=0, columnspan=2, sticky='w', padx=14, pady=(12, 12))
        # 버튼 비활성화
        for child in popup.winfo_children():
            if isinstance(child, tk.Button):
                child.config(state='disabled')
        popup.focus_set()
        popup.bind("<Key>", self.capture_key)

    def capture_key(self, event):
        if self.waiting_for_key:
            func_name, key_label = self.waiting_for_key
            popup = self._shortcut_popup or event.widget
            if self._is_ignored_capture_key(event):
                return "break"

            key_sym = self._resolve_ime_fallback_keysym(event) or getattr(event, 'keysym', '')
            char = getattr(event, 'char', '')

            # Esc 키는 입력 대기를 깔끔하게 취소하고 창은 닫지 않음
            if key_sym == 'Escape':
                self._cancel_key_capture(popup)
                return "break"

            # 숫자 키(1-9)는 분류 기능 전용이므로 단축키로 사용할 수 없음
            if self._is_reserved_classification_key(key_sym, char):
                messagebox.showwarning(
                    "단축키 설정 불가",
                    "숫자 키(1-9)는 분류 기능 전용 키로 사용할 수 없습니다.",
                    parent=popup,
                )
                return "break"

            # ← / → 방향키는 비교 미리보기 기본 키로 예약되어 있음
            if self._is_reserved_peek_default_key(key_sym):
                messagebox.showwarning(
                    "단축키 설정 불가",
                    "← / → 방향키는 직전·다음 사진 비교 기본 키입니다. 다른 키(예: 넘패드 0/Ins, ./Del)를 눌러주세요.",
                    parent=popup,
                )
                return "break"

            # 잠금·제어·시스템 키는 다른 프로그램과 동일하게 단축키로 사용할 수 없음
            if key_sym in self.NON_BINDABLE_SYSTEM_KEYSYMS:
                messagebox.showwarning(
                    "단축키 설정 불가",
                    "잠금·제어·시스템 키(Caps Lock, Tab, Enter 등)는 단축키로 사용할 수 없습니다.",
                    parent=popup,
                )
                return "break"

            # 새 키 바인딩을 먼저 검증해 잘못된 keysym으로 기존 설정이 손상되지 않게 함
            try:
                self._bind_shortcut(func_name, key_sym)
            except tk.TclError:
                messagebox.showwarning(
                    "단축키 설정 불가",
                    "이 키는 단축키로 사용할 수 없습니다. 영문 입력 상태에서 다른 키를 눌러주세요.",
                    parent=popup,
                )
                return "break"

            # 이전에 동일한 키가 다른 기능에 할당되어 있는지 확인
            for fn, key in list(self.shortcuts.items()):
                if key == key_sym and fn != func_name:
                    if fn not in self.HOLD_ACTION_KEYS and func_name in self.HOLD_ACTION_KEYS:
                        self._unbind_shortcut(key)
                    self.shortcuts[fn] = None
                    self._bound_shortcuts.pop(fn, None)
                    # 다른 기능의 키 레이블 업데이트
                    key_label_to_update = self.shortcut_key_labels.get(fn)
                    if key_label_to_update and key_label_to_update.winfo_exists():
                        key_label_to_update.config(text="현재 단축키: 없음", fg=self.THEME['text_muted'])

            # 현재 기능에 할당된 이전 키의 바인딩 제거 (같은 키 재할당 및 홀드 액션 제외)
            prev_key = self.shortcuts.get(func_name)
            if prev_key and prev_key != key_sym and func_name not in self.HOLD_ACTION_KEYS:
                self._unbind_shortcut(prev_key)

            # 단축키 딕셔너리 업데이트 및 즉시 저장
            self.shortcuts[func_name] = key_sym
            key_label.config(text=f"현재 단축키: {self._format_shortcut_label(key_sym)}", fg=self.THEME['status_info'])
            self.save_settings()
            self._update_shortcut_hints()

            # 대기 상태 초기화 및 키 이벤트 바인딩 해제
            self.waiting_for_key = None
            popup.unbind("<Key>")

            # 안내 레이블 제거 및 버튼 활성화
            if self.prompt_label is not None and self.prompt_label.winfo_exists():
                self.prompt_label.destroy()
            self.prompt_label = None
            for child in popup.winfo_children():
                if isinstance(child, tk.Button):
                    child.config(state='normal')
            return "break"

    def execute_shortcut(self, event, func_name):
        if self._has_active_modal():
            return "break"
        if self._has_ctrl_modifier(event) or self._has_alt_modifier(event):
            return
        func = self.function_map.get(func_name)
        if func:
            func()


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

if __name__ == "__main__":
    root = tk.Tk()
    app = PhotoSorterApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_closing)  # 창 닫기 이벤트 처리
    root.mainloop()
