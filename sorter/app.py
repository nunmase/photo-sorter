import datetime
import os
import queue
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

from sorter import cli, fs_ops, image_ops, settings as settings_store, shortcuts as shortcut_defs, ui_theme
from sorter.popups import PopupsMixin
from sorter.state import AppMode, AppStateMachine, ModalKind


class PhotoSorterApp(PopupsMixin):
    SUPPORTED_EXTENSIONS = fs_ops.SUPPORTED_EXTENSIONS
    MAX_PRESETS = fs_ops.MAX_PRESETS
    _GEOMETRY_RE = ui_theme.GEOMETRY_RE
    INVALID_FOLDER_CHARS = fs_ops.INVALID_FOLDER_CHARS
    WINDOWS_RESERVED_NAMES = fs_ops.WINDOWS_RESERVED_NAMES
    RESERVED_CLASSIFICATION_KEYS = shortcut_defs.RESERVED_CLASSIFICATION_KEYS
    RESERVED_PEEK_DEFAULT_KEYS = shortcut_defs.RESERVED_PEEK_DEFAULT_KEYS
    HOLD_ACTION_KEYS = shortcut_defs.HOLD_ACTION_KEYS
    PEEK_KEYSYM_ALIASES = shortcut_defs.PEEK_KEYSYM_ALIASES
    PEEK_KEYCODE_ALIASES = shortcut_defs.PEEK_KEYCODE_ALIASES
    IME_TOGGLE_KEYSYMS = shortcut_defs.IME_TOGGLE_KEYSYMS
    IME_TOGGLE_KEYCODES = shortcut_defs.IME_TOGGLE_KEYCODES
    IGNORED_MODIFIER_KEYSYMS = shortcut_defs.IGNORED_MODIFIER_KEYSYMS
    IGNORED_MODIFIER_KEYCODES = shortcut_defs.IGNORED_MODIFIER_KEYCODES
    NON_BINDABLE_SYSTEM_KEYSYMS = shortcut_defs.NON_BINDABLE_SYSTEM_KEYSYMS
    KOREAN_2BEOLSIK_TO_KEYSYM = shortcut_defs.KOREAN_2BEOLSIK_TO_KEYSYM
    THEME = ui_theme.THEME
    FONTS = ui_theme.FONTS

    def __init__(self, root, initial_source=None, enable_preload=False, async_file_ops=False):
        self.root = root
        self.root.title("사진 분류 프로그램 1.7")
        screen_w = max(640, self.root.winfo_screenwidth())
        screen_h = max(480, self.root.winfo_screenheight())
        init_w = min(1080, max(640, screen_w - 80))
        init_h = min(720, max(480, screen_h - 100))
        self._initial_width = init_w
        self._saved_window_geometry = None
        self._saved_window_state = 'normal'
        self.root.geometry(f"{init_w}x{init_h}")
        self.root.minsize(520, 400)
        self.root.configure(bg=self.THEME['bg_chrome'])

        self._tk_fonts = {k: tkfont.Font(root=self.root, font=v) for k, v in self.FONTS.items()}
        self._layout_job = None
        self._toolbar_wrapped = None
        self._dest_bar_cols = None
        self._dest_popup_resize_job = None
        self._tooltips = []
        self._full_photo_meta_text = ""

        self.state_machine = AppStateMachine()
        self.source_folder = ""
        self.destination_folders = {}
        self.folder_presets = []
        self._previous_workspace_state = None
        self.photo_list = []
        self.current_photo_index = 0
        self.current_photo_dimensions = None

        self.resize_job = None

        self.move_history = []
        self._peek_trigger_key = None
        self._peek_trigger_keycode = None
        self._peek_info = None
        self._pre_peek_feedback = None
        self._enable_preload = bool(enable_preload)
        self._async_file_ops = bool(async_file_ops)
        self._photo_render_cache = image_ops.PhotoRenderCache(max_entries=4)
        self._render_cache = self._photo_render_cache.cache
        self._preloader = image_ops.BackgroundPreloader(self._photo_render_cache, max_workers=2)
        self._file_op_worker = fs_ops.FileOpWorker()
        self._file_op_results = queue.Queue()
        self._file_op_poll_job = None

        self.shortcuts = {
            'select_source_folder': None,
            'select_all_destination_folders': None,
            'select_specific_destination_folders': None,
            'resort_folder': None,
            'set_shortcuts': None,
            'toggle_sorting_mode': None,
            'undo_move': None,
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
            'undo_move': self.undo_move,
            'peek_prev': lambda: None,
            'peek_next': lambda: None,
        }
        self.shortcut_key_labels = {}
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

        self.sort_options = list(fs_ops.SORT_OPTIONS)
        self.selected_sort_option = tk.StringVar()
        self.selected_sort_option.set(self.sort_options[0])

        self._configure_styles()
        self.setup_ui()

        startup = cli.resolve_startup_source(initial_source)
        self.load_settings(load_initial_photos=(startup.folder is None))
        if startup.folder:
            self._apply_startup_source(startup)
        elif startup.error:
            self._set_feedback(startup.error, 'err')

        self.update_labels()
        self.root.after_idle(self._refresh_responsive_layout)

    @property
    def is_sorting_mode(self):
        return self.state_machine.is_sorting

    @is_sorting_mode.setter
    def is_sorting_mode(self, value):
        self.state_machine.set_sorting(bool(value))

    @property
    def _peek_mode(self):
        return self.state_machine.peek_kind

    @_peek_mode.setter
    def _peek_mode(self, value):
        if value is None:
            self.state_machine.end_peek()
        else:
            self.state_machine.start_peek(value)

    def _apply_startup_source(self, startup):
        self.source_folder = startup.folder
        cleared_slots = self._clear_destination_overlaps_with_source(startup.folder)
        self.load_photos(notify_empty=False, preserve_filename=startup.initial_filename)
        folder_name = os.path.basename(os.path.normpath(startup.folder)) or startup.folder
        if cleared_slots:
            joined = ', '.join(str(s) for s in cleared_slots)
            self._set_feedback(f"실행 인자 폴더 열림: {folder_name} (겹치는 [{joined}] 해제됨)", 'info')
        elif startup.initial_filename and startup.initial_filename in self.photo_list:
            self._set_feedback(f"실행 인자 폴더 열림: {folder_name} · {startup.initial_filename}", 'info')

    def get_settings_path(self):
        return settings_store.get_settings_path()

    @staticmethod
    def _is_same_path(path_a, path_b):
        return fs_ops.is_same_path(path_a, path_b)

    def _is_rect_on_virtual_screen(self, x, y, w, h):
        vx, vy, vw, vh = ui_theme.get_virtual_screen_bounds(self.root)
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
        vx, vy, vw, vh = ui_theme.get_virtual_screen_bounds(self.root)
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
        payload = {
            'source_folder': self.source_folder,
            'destination_folders': self.destination_folders,
            'folder_presets': self.folder_presets,
            'shortcuts': self.shortcuts,
            'selected_sort_option': self.selected_sort_option.get(),
        }
        if self._saved_window_geometry is not None or self._saved_window_state == 'zoomed':
            payload['window_geometry'] = self._saved_window_geometry
            payload['window_state'] = self._saved_window_state

        ok = settings_store.save_settings_atomic(self.get_settings_path(), payload)
        if not ok and hasattr(self, 'feedback_label'):
            self._set_feedback("설정을 저장하지 못했습니다", 'err')
        return ok

    @staticmethod
    def _validate_folder_name(raw_name):
        return fs_ops.validate_folder_name(raw_name)

    @staticmethod
    def _parse_preset_folder_names(raw_text):
        return fs_ops.parse_preset_folder_names(raw_text)

    def _sanitize_folder_presets(self, raw_presets):
        return fs_ops.sanitize_folder_presets(raw_presets, max_presets=self.MAX_PRESETS)

    def load_settings(self, load_initial_photos=True):
        settings_path = self.get_settings_path()
        settings, backup_path = settings_store.load_settings_raw(settings_path)
        if settings is None:
            if backup_path is not None or os.path.exists(settings_path):
                self._clear_bound_shortcuts()
                self.source_folder = ''
                self.destination_folders = {}
                self.folder_presets = []
                self.shortcuts = self._default_shortcuts()
                self.selected_sort_option.set(self.sort_options[0])
                self.update_labels()
                self._set_feedback("설정 파일이 손상되어 백업 후 기본값으로 복구했습니다", 'err')
            return

        self.source_folder, self.destination_folders = settings_store.sanitize_loaded_paths(
            settings, self._is_same_path
        )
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

        self.update_labels()
        if load_initial_photos and self.source_folder:
            self.load_photos()

    def _default_shortcuts(self):
        return {func_name: None for func_name in self.function_map}

    @staticmethod
    def _format_shortcut_label(key_sym):
        return key_sym if key_sym else '없음'

    @classmethod
    def _is_reserved_classification_key(cls, key_sym, char=''):
        return shortcut_defs.is_reserved_classification_key(key_sym, char)

    @classmethod
    def _is_reserved_peek_default_key(cls, key_sym):
        return shortcut_defs.is_reserved_peek_default_key(key_sym)

    def _validate_keysym_with_tk(self, key_sym):
        self.root.bind_class('__PhotoSorterKeyProbe__', f'<KeyPress-{key_sym}>', 'break')
        self.root.unbind_class('__PhotoSorterKeyProbe__', f'<KeyPress-{key_sym}>')

    @classmethod
    def _is_ime_toggle_key(cls, event):
        return shortcut_defs.is_ime_toggle_key(event)

    @classmethod
    def _is_ignored_capture_key(cls, event):
        return shortcut_defs.is_ignored_capture_key(event)

    @classmethod
    def _resolve_ime_fallback_keysym(cls, event):
        return shortcut_defs.resolve_ime_fallback_keysym(event)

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
        tip = ui_theme.HoverTooltip(widgets, text_provider, self.THEME, self.FONTS.get(font_key, self.FONTS['ui']))
        self._tooltips.append(tip)
        return tip

    def _fit_popup_geometry(self, popup, min_w, min_h, pref_w=None, pref_h=None, owner=None):
        popup.update_idletasks()
        vx, vy, vw, vh = ui_theme.get_virtual_screen_bounds(popup)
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
        return ui_theme.shorten_path(path, max_len=max_len)

    @staticmethod
    def _shorten_name(name, max_len=12):
        return ui_theme.shorten_name(name, max_len=max_len)

    def setup_ui(self):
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
        self.root.bind("<Configure>", self.on_resize)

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

    @staticmethod
    def _unpack_history_entry(entry):
        if len(entry) >= 4:
            return entry[0], entry[1], entry[2], tuple(entry[3] or ())
        return entry[0], entry[1], entry[2], ()

    @staticmethod
    def _format_sidecar_suffix(sidecar_names):
        if not sidecar_names:
            return ""
        exts = []
        for name in sidecar_names:
            ext = os.path.splitext(name)[1].lstrip('.').upper()
            if ext and ext not in exts:
                exts.append(ext)
        if not exts:
            return ""
        return f" (+{', '.join(exts)})"

    def _schedule_file_op_poll(self):
        if self._file_op_poll_job is not None:
            return
        try:
            if self.root.winfo_exists():
                self._file_op_poll_job = self.root.after(10, self._poll_file_op_results)
        except Exception:
            self._file_op_poll_job = None

    def _poll_file_op_results(self):
        self._file_op_poll_job = None
        while True:
            try:
                callback, err = self._file_op_results.get_nowait()
            except queue.Empty:
                break
            try:
                callback(err)
            except Exception:
                pass
        if self.state_machine.is_busy:
            self._schedule_file_op_poll()

    def _notify_busy(self):
        self._set_feedback("파일 작업이 진행 중입니다. 잠시만 기다려주세요", 'info')

    def _schedule_preload(self, frame_width, frame_height):
        if not self._enable_preload or not self.source_folder:
            return
        candidates = []
        if self.photo_list:
            for offset in (1, 2):
                idx = self.current_photo_index + offset
                if 0 <= idx < len(self.photo_list):
                    candidates.append(os.path.join(self.source_folder, self.photo_list[idx]))
        if self.move_history:
            _, prev_dest_path, _, _ = self._unpack_history_entry(self.move_history[-1])
            if prev_dest_path:
                candidates.append(prev_dest_path)
        if candidates:
            self._preloader.schedule(candidates, frame_width, frame_height)

    def _update_photo_meta(self):
        if self._peek_mode is not None and self._peek_info is not None:
            self._update_peek_meta()
            return
        if self.photo_list and 0 <= self.current_photo_index < len(self.photo_list):
            filename = self.photo_list[self.current_photo_index]
            sidecars = fs_ops.find_photo_sidecars(self.source_folder, filename)
            badge_tags = fs_ops.format_photo_badge_tags(filename, sidecars)
            display_title = f"{filename}{badge_tags}"
            idx_part = f"{self.current_photo_index + 1} / {len(self.photo_list)}  ·  "
            dim_part = (
                f"  ·  {self.current_photo_dimensions[0]}×{self.current_photo_dimensions[1]}"
                if self.current_photo_dimensions
                else ""
            )
            full_text = f"{idx_part}{display_title}{dim_part}"
            self._full_photo_meta_text = (
                f"{full_text}  ·  동반 파일: {', '.join(sidecars)}" if sidecars else full_text
            )
            inner_w = self._get_container_width(getattr(self, 'meta_inner', None), fallback_pad=28)
            photo_budget = max(220, int(inner_w * 0.45))
            if self._measure_text(full_text, 'meta') <= photo_budget:
                shown_text = full_text
            else:
                fixed_w = self._measure_text(f"{idx_part}{badge_tags}{dim_part}", 'meta')
                name_budget = max(48, photo_budget - fixed_w)
                shown_text = f"{idx_part}{self._fit_text_px(filename, name_budget, 'meta')}{badge_tags}{dim_part}"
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
        if self.state_machine.is_busy:
            self._notify_busy()
            return
        if self.state_machine.mode == AppMode.PEEKING:
            self._set_feedback("비교 미리보기 키를 뗀 뒤 분류하세요", 'info')
            return
        if folder_number not in self.destination_folders:
            self.select_destination_folder_slot(folder_number)
            return
        if self.state_machine.can_classify():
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
        if self.state_machine.is_busy:
            self._notify_busy()
            return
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
        if self.state_machine.is_busy:
            self._notify_busy()
            return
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
        if self.state_machine.is_busy:
            self._notify_busy()
            return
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
        if self.state_machine.is_busy:
            self._notify_busy()
            return
        options = {'title': "원본 폴더 선택", 'parent': self.root}
        initialdir = self._get_source_initialdir()
        if initialdir:
            options['initialdir'] = initialdir
        folder = filedialog.askdirectory(**options)
        if folder:
            self._end_peek(restore_display=False)
            self._preloader.invalidate()
            self._photo_render_cache.clear()
            if self.is_sorting_mode:
                self.is_sorting_mode = False
                self.update_sort_button()
            self.source_folder = folder
            cleared_slots = self._clear_destination_overlaps_with_source(folder)
            self.load_photos()
            self.update_labels()
            self.save_settings()
            if cleared_slots:
                joined = ', '.join(str(s) for s in cleared_slots)
                self._set_feedback(f"새 원본 폴더와 겹치는 분류 폴더 [{joined}] 연결을 해제했습니다", 'info')

    def _count_photos_in_folder(self, folder_path):
        return fs_ops.count_photos_in_folder(folder_path, extensions=self.SUPPORTED_EXTENSIONS)

    @staticmethod
    def _safe_getmtime(file_path):
        return fs_ops.safe_getmtime(file_path)

    def load_photos(self, notify_empty=True, preserve_filename=None):
        self._end_peek(restore_display=False)
        self._preloader.invalidate()
        try:
            photo_files = fs_ops.list_photo_files(self.source_folder, extensions=self.SUPPORTED_EXTENSIONS)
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

        sort_option = self.selected_sort_option.get()
        is_exif_sort = sort_option in ('촬영 날짜 오름차순', '촬영 날짜 내림차순')
        if is_exif_sort:
            try:
                self.root.config(cursor='watch')
                self.root.update_idletasks()
            except tk.TclError:
                pass
        try:
            self.photo_list = fs_ops.sort_photo_files(
                self.source_folder, photo_files, sort_option, self.get_taken_date_safe
            )
        finally:
            if is_exif_sort:
                try:
                    self.root.config(cursor='')
                except tk.TclError:
                    pass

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
        return image_ops.get_taken_date_safe(photo_path)

    def _get_stage_dimensions(self):
        self.root.update_idletasks()
        frame_width = self.image_frame.winfo_width()
        frame_height = self.image_frame.winfo_height()
        if frame_width < 10 or frame_height < 10:
            return 800, 600
        return frame_width, frame_height

    def _load_and_render_photo(self, photo_path, frame_width, frame_height):
        return self._photo_render_cache.load_and_render(
            photo_path, frame_width, frame_height, master=self.root
        )

    def _sync_mode_badge(self):
        if not hasattr(self, 'mode_badge') or not self.mode_badge.winfo_exists():
            return
        if self.state_machine.mode == AppMode.MOVING:
            busy_text = "복원 중" if self.state_machine.busy_op == 'undo' else "이동 중"
            self.mode_badge.config(
                text=busy_text,
                bg=self.THEME['badge_busy_bg'],
                fg=self.THEME['badge_busy_fg'],
            )
        elif self._peek_mode == 'prev':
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
        badge_tags = info.get('badge_tags', '')
        dims = info.get('dimensions')
        dim_part = f"  ·  {dims[0]}×{dims[1]}" if dims else ""
        if info['mode'] == 'prev':
            prefix = f"[직전 · {info['folder_label']}]  ·  "
        else:
            prefix = f"[다음 · {info['index'] + 1} / {len(self.photo_list)}]  ·  "
        full_text = f"{prefix}{filename}{badge_tags}{dim_part}"
        self._full_photo_meta_text = full_text
        inner_w = self._get_container_width(getattr(self, 'meta_inner', None), fallback_pad=28)
        photo_budget = max(220, int(inner_w * 0.45))
        if self._measure_text(full_text, 'meta') <= photo_budget:
            shown_text = full_text
        else:
            name_budget = max(48, photo_budget - self._measure_text(f"{prefix}{badge_tags}{dim_part}", 'meta'))
            shown_text = f"{prefix}{self._fit_text_px(filename, name_budget, 'meta')}{badge_tags}{dim_part}"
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
        if not self.state_machine.can_peek() or self._peek_mode == mode:
            return

        frame_w, frame_height = self._get_stage_dimensions()
        if mode == 'prev':
            if not self.move_history:
                self._set_feedback("비교할 직전 분류 사진이 없습니다", 'info')
                return
            _, dest_path, photo_name, sidecar_pairs = self._unpack_history_entry(self.move_history[-1])
            if not os.path.isfile(dest_path):
                self._set_feedback("직전 분류 사진 파일을 찾을 수 없습니다", 'err')
                return
            try:
                rendered_img, oriented_size = self._load_and_render_photo(dest_path, frame_w, frame_height)
            except Exception:
                self._set_feedback("직전 분류 사진을 불러올 수 없습니다", 'err')
                return
            sidecar_names = [os.path.basename(sc_dst) for _, sc_dst in sidecar_pairs]
            peek_info = {
                'mode': 'prev',
                'path': dest_path,
                'name': photo_name,
                'badge_tags': fs_ops.format_photo_badge_tags(photo_name, sidecar_names),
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
                    next_sidecars = fs_ops.find_photo_sidecars(self.source_folder, next_name)
                    peek_info = {
                        'mode': 'next',
                        'path': next_path,
                        'name': next_name,
                        'badge_tags': fs_ops.format_photo_badge_tags(next_name, next_sidecars),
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
        self.state_machine.end_peek()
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

    @classmethod
    def _matches_configured_peek_key(cls, configured_key, effective_keysym, keycode, char):
        return shortcut_defs.matches_configured_peek_key(configured_key, effective_keysym, keycode, char)

    def _resolve_peek_action_from_event(self, event):
        return shortcut_defs.resolve_peek_action_from_event(event, self.shortcuts)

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
        self._preloader.invalidate()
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
                self._schedule_preload(frame_width, frame_height)
                return
            except Exception:
                self.current_photo_index += 1
                if self.current_photo_index >= len(self.photo_list):
                    self.current_photo_dimensions = None
                    self.photo_image = None
                    self.image_label.config(image='')
                    self.is_sorting_mode = False
                    self.update_sort_button()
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
        if self.resize_job is not None:
            self.root.after_cancel(self.resize_job)
        self.resize_job = self.root.after(200, self._redraw_after_resize)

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
        return shortcut_defs.resolve_digit_from_event(event)

    @staticmethod
    def _event_state_bits(event):
        return shortcut_defs.event_state_bits(event)

    @classmethod
    def _has_ctrl_modifier(cls, event):
        return shortcut_defs.has_ctrl_modifier(event)

    @classmethod
    def _has_alt_modifier(cls, event):
        return shortcut_defs.has_alt_modifier(event)

    def _push_modal(self, kind):
        if self._peek_mode is not None:
            self._end_peek(restore_display=True)
        self.state_machine.push_modal(kind)

    def _pop_modal(self, kind=None):
        self.state_machine.pop_modal(kind)
        self._sync_modal_state()

    def _sync_modal_state(self):
        live = set()
        mapping = (
            ('_dest_popup', ModalKind.DEST_SETTINGS),
            ('_shortcut_popup', ModalKind.SHORTCUTS),
            ('_preset_popup', ModalKind.PRESETS),
            ('_preset_editor_popup', ModalKind.PRESET_EDITOR),
            ('_resort_popup', ModalKind.RESORT_PICKER),
            ('_resort_confirm_popup', ModalKind.RESORT_CONFIRM),
            ('_confirm_popup', ModalKind.WARNING_CONFIRM),
        )
        for attr, kind in mapping:
            win = getattr(self, attr, None)
            if win is not None:
                try:
                    if win.winfo_exists():
                        live.add(kind)
                except tk.TclError:
                    pass
        if self.waiting_for_key and ModalKind.SHORTCUTS in live:
            live.add(ModalKind.CAPTURING_KEY)
        self.state_machine.reconcile_modals(live)
        return self.state_machine.has_active_modal()

    def _has_active_modal(self):
        return self._sync_modal_state()

    def _perform_resort_transition(self, target_folder, mode):
        self._end_peek(restore_display=False)
        self._preloader.invalidate()
        self._photo_render_cache.clear()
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
        self._preloader.invalidate()
        self._photo_render_cache.clear()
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
        if self.state_machine.is_busy:
            self._notify_busy()
            return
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
        if self.state_machine.is_busy:
            self._notify_busy()
            return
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
        self.update_sort_button()
        self.root.focus_set()

        if self.is_sorting_mode:
            if self.photo_list:
                self.display_photo()
                self._set_feedback("분류 중 · 숫자 키(1~9) 또는 하단 폴더 카드로 이동하세요", 'info')
            else:
                messagebox.showinfo("사진이 없습니다", "더 이상 분류할 사진이 없습니다.", parent=self.root)
                self.is_sorting_mode = False
                self.update_sort_button()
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
        if self.state_machine.is_busy:
            self._notify_busy()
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
            if self.state_machine.mode == AppMode.PEEKING:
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
            if not self.state_machine.can_classify():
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
        if self.state_machine.is_busy:
            self._notify_busy()
            return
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

        sidecar_names = fs_ops.find_photo_sidecars(self.source_folder, photo_to_move)
        sidecar_pairs = [
            (os.path.join(self.source_folder, sc), os.path.join(dest_dir, sc))
            for sc in sidecar_names
        ]
        pairs = [(source_path, destination_path)] + sidecar_pairs
        sidecar_suffix = self._format_sidecar_suffix(sidecar_names)
        dest_name = os.path.basename(os.path.normpath(dest_dir)) or dest_dir

        def _finish_move(error=None):
            if self.state_machine.is_busy:
                self.state_machine.end_busy()
                try:
                    if self.root.winfo_exists():
                        self._sync_mode_badge()
                except Exception:
                    pass
            try:
                if not self.root.winfo_exists():
                    return
            except Exception:
                return
            if error is not None:
                self._set_feedback(f"이동 실패: {photo_to_move}", 'err')
                messagebox.showerror("이동 오류", str(error), parent=self.root)
                return

            self.move_history.append(
                (source_path, destination_path, photo_to_move, tuple(sidecar_pairs))
            )
            if (
                self.current_photo_index < len(self.photo_list)
                and self.photo_list[self.current_photo_index] == photo_to_move
            ):
                del self.photo_list[self.current_photo_index]
            elif photo_to_move in self.photo_list:
                self.photo_list.remove(photo_to_move)

            finished = self.current_photo_index >= len(self.photo_list)
            if finished:
                self.is_sorting_mode = False
                self.update_sort_button()
            self.display_photo()
            self._update_shortcut_hints()
            self._set_feedback(
                f"이동됨: {photo_to_move}{sidecar_suffix} → [{folder_number}] {dest_name}",
                'ok',
            )
            if finished:
                messagebox.showinfo("완료", "모든 사진이 분류되었습니다.", parent=self.root)

        if self._async_file_ops:
            self.state_machine.start_busy('move')
            self._sync_mode_badge()
            self._set_feedback(
                f"이동 중: {photo_to_move}{sidecar_suffix} → [{folder_number}] {dest_name}",
                'info',
            )
            self._file_op_worker.submit(
                lambda: fs_ops.move_bundle_without_overwrite(pairs),
                lambda err: self._file_op_results.put((_finish_move, err)),
            )
            self._schedule_file_op_poll()
            return

        move_err = None
        try:
            fs_ops.move_bundle_without_overwrite(pairs)
        except OSError as error:
            move_err = error
        _finish_move(move_err)

    def undo_move(self):
        if self.state_machine.is_busy:
            self._notify_busy()
            return
        self._end_peek(restore_display=False)
        if not self.move_history:
            self._set_feedback("실행 취소할 이동 기록이 없습니다", 'info')
            messagebox.showinfo("실행 취소 불가", "실행 취소할 작업이 없습니다.", parent=self.root)
            return

        source_path, destination_path, photo_name, sidecar_pairs = self._unpack_history_entry(
            self.move_history[-1]
        )
        if not os.path.lexists(destination_path):
            self._set_feedback(f"복원할 파일이 없습니다: {photo_name}", 'err')
            messagebox.showerror("실행 취소 오류", f"이동된 파일을 찾을 수 없습니다.\n{destination_path}", parent=self.root)
            return
        source_dir = os.path.dirname(source_path)
        if not source_dir or not os.path.isdir(source_dir):
            self._set_feedback("복원할 원본 폴더가 없습니다", 'err')
            messagebox.showerror("실행 취소 오류", f"원본 폴더를 찾을 수 없습니다.\n{source_dir}", parent=self.root)
            return

        active_sidecar_pairs = [
            (sc_dst, sc_src) for sc_src, sc_dst in sidecar_pairs if os.path.lexists(sc_dst)
        ]
        reverse_pairs = [(destination_path, source_path)] + active_sidecar_pairs
        restored_names = [os.path.basename(sc_src) for _, sc_src in active_sidecar_pairs]
        sidecar_suffix = self._format_sidecar_suffix(restored_names)

        def _finish_undo(error=None):
            if self.state_machine.is_busy:
                self.state_machine.end_busy()
                try:
                    if self.root.winfo_exists():
                        self._sync_mode_badge()
                except Exception:
                    pass
            try:
                if not self.root.winfo_exists():
                    return
            except Exception:
                return
            if error is not None:
                self._set_feedback(f"실행 취소 실패: {photo_name}", 'err')
                messagebox.showerror("실행 취소 오류", str(error), parent=self.root)
                return

            if self.move_history:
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
            self._set_feedback(f"실행 취소됨: {photo_name}{sidecar_suffix} 복원", 'info')

        if self._async_file_ops:
            self.state_machine.start_busy('undo')
            self._sync_mode_badge()
            self._set_feedback(f"복원 중: {photo_name}{sidecar_suffix}", 'info')
            self._file_op_worker.submit(
                lambda: fs_ops.move_bundle_without_overwrite(reverse_pairs),
                lambda err: self._file_op_results.put((_finish_undo, err)),
            )
            self._schedule_file_op_poll()
            return

        undo_err = None
        try:
            fs_ops.move_bundle_without_overwrite(reverse_pairs)
        except OSError as error:
            undo_err = error
        _finish_undo(undo_err)

    def on_closing(self):
        self._end_peek(restore_display=False)
        self._preloader.shutdown()
        self._file_op_worker.shutdown(wait=True, timeout=2.0)
        self._photo_render_cache.clear()
        self.state_machine.reset()
        for attr in ('resize_job', '_layout_job', '_dest_popup_resize_job', '_file_op_poll_job'):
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

    def execute_shortcut(self, event, func_name):
        if self._has_active_modal():
            return "break"
        if self.state_machine.is_busy:
            self._notify_busy()
            return "break"
        if not self.state_machine.can_execute_global_shortcut():
            return "break"
        if self._has_ctrl_modifier(event) or self._has_alt_modifier(event):
            return
        func = self.function_map.get(func_name)
        if func:
            func()
