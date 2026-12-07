import errno
import os
import shutil
import stat
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import filedialog, messagebox, Toplevel, ttk
from PIL import Image, ImageOps, ImageTk, ExifTags
import json
import sys
import datetime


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


class PhotoSorterApp:
    RESERVED_CLASSIFICATION_KEYS = frozenset(
        {str(n) for n in range(1, 10)} | {f'KP_{n}' for n in range(1, 10)}
    )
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
        self.root.title("사진 분류 프로그램 1.51")
        self.root.geometry("1080x720")  # 창 크기 조정
        self.root.configure(bg=self.THEME['bg_chrome'])

        self.source_folder = ""
        self.destination_folders = {}
        self.photo_list = []
        self.current_photo_index = 0  # 현재 사진 인덱스
        self.current_photo_dimensions = None

        self.is_sorting_mode = False

        self.resize_job = None  # resize_job 초기화

        self.move_history = []  # 이동 기록을 저장할 스택

        # 단축키 관련 변수 초기화
        self.shortcuts = {
            'select_source_folder': None,
            'select_all_destination_folders': None,
            'select_specific_destination_folders': None,
            'set_shortcuts': None,
            'toggle_sorting_mode': None,
            'undo_move': None  # 실행 취소 단축키 추가
        }
        self.function_map = {
            'select_source_folder': self.select_source_folder,
            'select_all_destination_folders': self.select_all_destination_folders,
            'select_specific_destination_folders': self.select_specific_destination_folders,
            'set_shortcuts': self.set_shortcuts,
            'toggle_sorting_mode': self.toggle_sorting_mode,
            'undo_move': self.undo_move  # 실행 취소 함수 매핑
        }
        self.shortcut_key_labels = {}  # 단축키 레이블 저장
        self._bound_shortcuts = {}
        self.waiting_for_key = None
        self._shortcut_popup = None
        self._dest_popup = None
        self._dest_folder_labels = None
        self._dest_batch_button = None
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

    def get_settings_path(self):
        # 실행 파일의 경로를 안전하게 가져오기 위해 수정
        if getattr(sys, 'frozen', False):
            # PyInstaller로 빌드된 실행 파일인 경우
            application_path = os.path.dirname(sys.executable)
        else:
            # 일반 스크립트 실행인 경우
            application_path = os.path.dirname(__file__)

        if sys.platform.startswith('win'):
            # Windows인 경우
            appdata = os.getenv('APPDATA')
            settings_dir = os.path.join(appdata, 'PhotoSorter')
        elif sys.platform == 'darwin':
            # macOS인 경우
            home_dir = os.path.expanduser('~')
            settings_dir = os.path.join(home_dir, 'Library', 'Application Support', 'PhotoSorter')
        else:
            # Linux 등 다른 OS인 경우
            home_dir = os.path.expanduser('~')
            settings_dir = os.path.join(home_dir, '.config', 'PhotoSorter')

        # 디렉토리가 없으면 생성
        if not os.path.exists(settings_dir):
            os.makedirs(settings_dir)

        settings_path = os.path.join(settings_dir, 'settings.json')
        return settings_path

    def save_settings(self):
        settings = {
            'source_folder': self.source_folder,
            'destination_folders': self.destination_folders,
            'shortcuts': self.shortcuts,
            'selected_sort_option': self.selected_sort_option.get()
        }
        with open(self.get_settings_path(), 'w', encoding='utf-8') as f:
            json.dump(settings, f, ensure_ascii=False, indent=4)

    def load_settings(self):
        settings_path = self.get_settings_path()
        if os.path.exists(settings_path):
            with open(settings_path, 'r', encoding='utf-8') as f:
                settings = json.load(f)
                self.source_folder = settings.get('source_folder', '')
                # 원본 폴더 존재 여부 확인
                if not os.path.exists(self.source_folder):
                    self.source_folder = ''

                # 분류 폴더 로드 시 키를 정수로 변환
                self.destination_folders = {int(k): v for k, v in settings.get('destination_folders', {}).items()}
                # 분류 폴더 존재 여부 확인
                self.destination_folders = {k: v for k, v in self.destination_folders.items() if os.path.exists(v)}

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
                            merged_shortcuts[previous_owner] = None
                            self._bound_shortcuts.pop(previous_owner, None)
                        key_owner[key_sym] = func_name
                        merged_shortcuts[func_name] = key_sym
                self.shortcuts = merged_shortcuts
                selected_sort_option = settings.get('selected_sort_option', self.sort_options[0])
                self.selected_sort_option.set(selected_sort_option)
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

    def _resolve_ime_fallback_keysym(self, event):
        if getattr(event, 'keysym', '') not in ('', '??'):
            return None
        keycode = getattr(event, 'keycode', None)
        if isinstance(keycode, int):
            if 65 <= keycode <= 90:
                return chr(keycode).lower()
            if 48 <= keycode <= 57:
                return chr(keycode)
        char = getattr(event, 'char', '')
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
        ):
            raise tk.TclError(f"Unsupported shortcut keysym: {key_sym!r}")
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
        # 1단: 상단 헤더 (핵심 액션 + 메타 정보 바)
        self.button_frame = tk.Frame(self.root, bg=self.THEME['bg_chrome'])
        self.button_frame.pack(fill=tk.X, padx=14, pady=(10, 8))

        self.source_folder_button = self._make_button(self.button_frame, "원본 폴더", self.select_source_folder)
        self.source_folder_button.pack(side=tk.LEFT, padx=(0, 6))
        self.specific_dest_button = self._make_button(self.button_frame, "분류 폴더", self.select_specific_destination_folders)
        self.specific_dest_button.pack(side=tk.LEFT, padx=(0, 6))
        self.shortcuts_button = self._make_button(self.button_frame, "단축키", self.set_shortcuts)
        self.shortcuts_button.pack(side=tk.LEFT, padx=(0, 10))

        tk.Frame(self.button_frame, bg=self.THEME['border_subtle'], width=1, height=22).pack(side=tk.LEFT, padx=(0, 10))

        tk.Label(
            self.button_frame,
            text="정렬",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['ui'],
        ).pack(side=tk.LEFT, padx=(0, 6))
        self.sort_option_menu = ttk.Combobox(
            self.button_frame,
            textvariable=self.selected_sort_option,
            values=self.sort_options,
            state='readonly',
            width=15,
            style='Dark.TCombobox',
            font=self.FONTS['ui'],
        )
        self.sort_option_menu.pack(side=tk.LEFT)
        self.sort_option_menu.bind('<<ComboboxSelected>>', self.on_sort_option_changed)

        self.sort_button = self._make_button(
            self.button_frame,
            "분류 시작",
            self.toggle_sorting_mode,
            variant='primary',
            padx=14,
            font=self.FONTS['ui_bold'],
        )
        self.sort_button.pack(side=tk.RIGHT)

        self.undo_button = self._make_button(
            self.button_frame,
            "실행 취소",
            self.undo_move,
            padx=12,
        )
        self.undo_button.pack(side=tk.RIGHT, padx=(0, 8))

        self.shortcut_action_buttons = {
            'select_source_folder': (self.source_folder_button, "원본 폴더"),
            'select_specific_destination_folders': (self.specific_dest_button, "분류 폴더"),
            'set_shortcuts': (self.shortcuts_button, "단축키"),
            'undo_move': (self.undo_button, "실행 취소"),
        }

        tk.Frame(self.root, bg=self.THEME['border_subtle'], height=1).pack(fill=tk.X)

        self.meta_bar = tk.Frame(self.root, bg=self.THEME['bg_meta'])
        self.meta_bar.pack(fill=tk.X)
        meta_inner = tk.Frame(self.meta_bar, bg=self.THEME['bg_meta'])
        meta_inner.pack(fill=tk.X, padx=14, pady=5)

        self.mode_badge = tk.Label(
            meta_inner,
            text="대기",
            bg=self.THEME['badge_idle_bg'],
            fg=self.THEME['badge_idle_fg'],
            font=self.FONTS['ui_bold'],
            padx=8,
            pady=2,
        )
        self.mode_badge.pack(side=tk.LEFT, padx=(0, 10))

        self.info_label = tk.Label(
            meta_inner,
            text="원본 폴더: 없음  ·  분류 폴더: 0/9",
            bg=self.THEME['bg_meta'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['meta'],
            anchor='w',
        )
        self.info_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.photo_meta_label = tk.Label(
            meta_inner,
            text="사진 없음",
            bg=self.THEME['bg_meta'],
            fg=self.THEME['text_primary'],
            font=self.FONTS['meta'],
            anchor='e',
        )
        self.photo_meta_label.pack(side=tk.RIGHT)

        tk.Frame(self.root, bg=self.THEME['border_subtle'], height=1).pack(fill=tk.X)

        # 2단보다 먼저 하단 1~9 분류 바를 BOTTOM에 고정해 사진 크기에 의해 하단이 잘리지 않게 함
        self.bottom_frame = tk.Frame(self.root, bg=self.THEME['bg_chrome'])
        self.bottom_frame.pack(side=tk.BOTTOM, fill=tk.X)

        tk.Frame(self.bottom_frame, bg=self.THEME['border_subtle'], height=1).pack(fill=tk.X)

        self.dest_bar_frame = tk.Frame(self.bottom_frame, bg=self.THEME['bg_chrome'])
        self.dest_bar_frame.pack(fill=tk.X, padx=12, pady=(8, 6))

        for idx in range(9):
            slot_num = idx + 1
            self.dest_bar_frame.columnconfigure(idx, weight=1, uniform='dest_slot')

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
            card.grid(row=0, column=idx, sticky='ew', padx=3)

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
                widget.bind('<Enter>', on_slot_enter)
                widget.bind('<Leave>', on_slot_leave)

        self.status_bar = tk.Frame(self.bottom_frame, bg=self.THEME['bg_status'])
        self.status_bar.pack(fill=tk.X)
        status_inner = tk.Frame(self.status_bar, bg=self.THEME['bg_status'])
        status_inner.pack(fill=tk.X, padx=14, pady=6)

        self.feedback_label = tk.Label(
            status_inner,
            text=self.last_feedback[0],
            bg=self.THEME['bg_status'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['meta'],
            anchor='w',
        )
        self.feedback_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.history_label = tk.Label(
            status_inner,
            text="되돌리기 가능: 0건",
            bg=self.THEME['bg_status'],
            fg=self.THEME['text_muted'],
            font=self.FONTS['meta'],
            anchor='e',
        )
        self.history_label.pack(side=tk.RIGHT)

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
        )
        self.image_label.pack(expand=True, fill=tk.BOTH)

        self.root.bind("<KeyPress>", self.handle_keypress)
        self.root.bind("<Configure>", self.on_resize)  # 창 크기 변경 이벤트 바인딩

    def _set_feedback(self, message, tone='secondary'):
        self.last_feedback = (message, tone)
        color_map = {
            'ok': self.THEME['status_ok'],
            'info': self.THEME['status_info'],
            'err': self.THEME['status_err'],
            'secondary': self.THEME['text_secondary'],
        }
        if hasattr(self, 'feedback_label') and self.feedback_label.winfo_exists():
            self.feedback_label.config(text=message, fg=color_map.get(tone, self.THEME['text_secondary']))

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

    def _update_photo_meta(self):
        if self.photo_list and 0 <= self.current_photo_index < len(self.photo_list):
            filename = self.photo_list[self.current_photo_index]
            dim_part = (
                f"  ·  {self.current_photo_dimensions[0]}×{self.current_photo_dimensions[1]}"
                if self.current_photo_dimensions
                else ""
            )
            self.photo_meta_label.config(
                text=f"{self.current_photo_index + 1} / {len(self.photo_list)}  ·  {filename}{dim_part}",
                fg=self.THEME['text_primary'],
            )
        else:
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

    def update_destination_bar(self):
        for slot_num, slot in self.dest_slot_widgets.items():
            folder_path = self.destination_folders.get(slot_num)
            if folder_path:
                folder_name = os.path.basename(os.path.normpath(folder_path)) or folder_path
                display_name = self._shorten_name(folder_name)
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
        folder = self._ask_destination_directory(f"분류 폴더 {folder_number} 선택")
        if folder:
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

    def update_labels(self):
        source_text = self._shorten_path(self.source_folder) if self.source_folder else '없음'
        dest_count = len(self.destination_folders)
        self.info_label.config(text=f"원본 폴더: {source_text}  ·  분류 폴더: {dest_count}/9")
        self.update_destination_bar()
        self._update_shortcut_hints()
        self._update_photo_meta()

    def select_source_folder(self):
        folder = filedialog.askdirectory(title="원본 폴더 선택")
        if folder:
            self.source_folder = folder
            self.load_photos()
            self.update_labels()  # 레이블 업데이트

    def load_photos(self):
        # 지원하는 이미지 파일 확장자 정의
        supported_extensions = ('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff', '.webp')
        # 원본 폴더에서 이미지 파일 리스트 로드
        photo_files = [
            f for f in os.listdir(self.source_folder)
            if os.path.isfile(os.path.join(self.source_folder, f))
            and not f.startswith('.')
            and f.lower().endswith(supported_extensions)
        ]

        # 정렬 옵션에 따라 정렬
        sort_option = self.selected_sort_option.get()

        if sort_option == '파일 이름 오름차순':
            self.photo_list = sorted(photo_files)
        elif sort_option == '파일 이름 내림차순':
            self.photo_list = sorted(photo_files, reverse=True)
        elif sort_option == '수정 날짜 오름차순':
            self.photo_list = sorted(photo_files, key=lambda x: os.path.getmtime(os.path.join(self.source_folder, x)))
        elif sort_option == '수정 날짜 내림차순':
            self.photo_list = sorted(photo_files, key=lambda x: os.path.getmtime(os.path.join(self.source_folder, x)), reverse=True)
        elif sort_option == '촬영 날짜 오름차순':
            self.photo_list = sorted(photo_files, key=lambda x: self.get_taken_date_safe(os.path.join(self.source_folder, x)) or datetime.datetime.min)
        elif sort_option == '촬영 날짜 내림차순':
            self.photo_list = sorted(photo_files, key=lambda x: self.get_taken_date_safe(os.path.join(self.source_folder, x)) or datetime.datetime.min, reverse=True)
        else:
            self.photo_list = photo_files  # 기본값

        self.current_photo_index = 0
        if self.photo_list:
            print(f"{len(self.photo_list)}개의 이미지 파일을 찾았습니다.")
            self.display_photo()
            self._set_feedback(f"{len(self.photo_list)}장의 사진을 불러왔습니다", 'info')
        else:
            self.display_photo()
            self._set_feedback("선택한 원본 폴더에 사진이 없습니다", 'secondary')
            messagebox.showinfo("사진이 없습니다", "선택한 원본 폴더에 사진이 없습니다.")

    def get_taken_date_safe(self, photo_path):
        date_str = get_taken_date(photo_path)
        if date_str:
            try:
                # 날짜 문자열을 datetime 객체로 변환
                return datetime.datetime.strptime(date_str, '%Y:%m:%d %H:%M:%S')
            except ValueError as e:
                print(f"날짜 형식 변환 오류 ({photo_path}): {e}")
        return None

    def display_photo(self):
        if self.photo_list and 0 <= self.current_photo_index < len(self.photo_list):
            photo_path = os.path.join(self.source_folder, self.photo_list[self.current_photo_index])
            try:
                with Image.open(photo_path) as verify_img:
                    verify_img.verify()  # 이미지 파일 유효성 검증

                with Image.open(photo_path) as raw_img:
                    img = ImageOps.exif_transpose(raw_img)
                    try:
                        oriented_size = (img.width, img.height)
                        # 창 크기에 따라 이미지 크기 조정
                        self.root.update_idletasks()  # 최신 윈도우 크기 정보를 가져오기 위해 업데이트

                        # 이미지 표시 영역의 크기 가져오기
                        frame_width = self.image_frame.winfo_width()
                        frame_height = self.image_frame.winfo_height()

                        # 윈도우 크기가 아직 설정되지 않은 경우 기본값 사용
                        if frame_width < 10 or frame_height < 10:
                            frame_width = 800
                            frame_height = 600

                        # 이미지의 가로세로 비율 계산
                        img_ratio = img.width / img.height
                        frame_ratio = frame_width / frame_height

                        if img_ratio > frame_ratio:
                            # 이미지가 프레임보다 더 넓은 경우
                            new_width = frame_width
                            new_height = frame_width / img_ratio
                        else:
                            # 이미지가 프레임보다 더 높은 경우
                            new_height = frame_height
                            new_width = frame_height * img_ratio

                        # 이미지 크기 조정
                        resized = img.resize(
                            (max(1, int(new_width)), max(1, int(new_height))),
                            Image.LANCZOS,
                        )
                        try:
                            self.photo_image = ImageTk.PhotoImage(resized)
                        finally:
                            resized.close()
                    finally:
                        if img is not raw_img:
                            img.close()

                self.current_photo_dimensions = oriented_size
                self.image_label.config(image=self.photo_image, text='')
                self._update_photo_meta()
            except Exception as e:
                print(f"이미지 로드 오류 {photo_path}: {e}")
                # 이미지 로드에 실패하면 다음 이미지로 넘어감
                self.current_photo_index += 1
                if self.current_photo_index >= len(self.photo_list):
                    self.current_photo_dimensions = None
                    self.photo_image = None
                    self.image_label.config(image='')
                    self.is_sorting_mode = False
                    self.update_sort_button()  # 버튼 UI 업데이트
                    self._update_photo_meta()
                    messagebox.showerror("오류", "유효한 이미지 파일을 찾을 수 없습니다.")
                    return
                else:
                    self.display_photo()
        else:
            self.current_photo_dimensions = None
            self.photo_image = None
            self.image_label.config(image='')
            self._update_photo_meta()

    def on_resize(self, event):
        if event.widget is not self.root:
            return
        # 이전에 예약된 작업이 있으면 취소
        if self.resize_job is not None:
            self.root.after_cancel(self.resize_job)
        # 200밀리초 후에 display_photo 호출
        self.resize_job = self.root.after(200, self.display_photo)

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
            for idx, label in enumerate(folder_labels, start=1):
                if label is not None and label.winfo_exists():
                    path = self.destination_folders.get(idx)
                    label.config(
                        text=f"분류 폴더 {idx}: {path if path else '선택되지 않음'}",
                        fg=self.THEME['text_primary'] if path else self.THEME['text_muted'],
                    )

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

    def _close_destination_popup(self, popup):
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
        popup.geometry("660x500")
        popup.minsize(520, 460)
        popup.configure(bg=self.THEME['bg_chrome'])
        popup.transient(self.root)
        popup.grab_set()
        popup.focus_set()
        popup.bind("<Escape>", lambda e: self._close_destination_popup(popup))  # ESC 키로 창 닫기
        popup.protocol("WM_DELETE_WINDOW", lambda: self._close_destination_popup(popup))
        popup.columnconfigure(1, weight=1)

        tk.Label(
            popup,
            text="1~9번 숫자 키에 연결할 분류 폴더를 선택하거나 비우세요.",
            bg=self.THEME['bg_chrome'],
            fg=self.THEME['text_secondary'],
            font=self.FONTS['ui'],
            anchor='w',
        ).grid(row=0, column=0, columnspan=4, sticky='w', padx=14, pady=(12, 8))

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
                text=f"분류 폴더 {i}: {self.destination_folders.get(i, '선택되지 않음')}",
                bg=self.THEME['bg_chrome'],
                fg=self.THEME['text_primary'] if i in self.destination_folders else self.THEME['text_muted'],
                font=self.FONTS['ui'],
                anchor='w',
            )
            folder_label.grid(row=i, column=1, sticky='ew', padx=4, pady=5)
            folder_labels.append(folder_label)  # 레이블 저장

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

        batch_button = self._make_button(
            footer_frame,
            self._format_button_with_shortcut("순서대로 일괄 선택", 'select_all_destination_folders'),
            lambda: self.select_all_destination_folders(folder_labels, parent=popup),
            padx=12,
            pady=5,
        )
        batch_button.pack(side=tk.LEFT, padx=(0, 8))

        reset_button = self._make_button(
            footer_frame,
            "모든 분류 폴더 초기화",
            lambda: self.reset_destination_folders(folder_labels),
            variant='danger',
            padx=12,
            pady=5,
        )
        reset_button.pack(side=tk.LEFT)

        close_button = self._make_button(
            footer_frame,
            "닫기",
            lambda: self._close_destination_popup(popup),
            padx=12,
            pady=5,
        )
        close_button.pack(side=tk.RIGHT)

        self._dest_popup = popup
        self._dest_folder_labels = folder_labels
        self._dest_batch_button = batch_button

    def clear_specific_folder(self, folder_number, folder_label):
        self.destination_folders.pop(folder_number, None)
        if folder_label is not None and folder_label.winfo_exists():
            folder_label.config(
                text=f"분류 폴더 {folder_number}: 선택되지 않음",
                fg=self.THEME['text_muted'],
            )
        self.update_labels()
        self.save_settings()
        self._set_feedback(f"분류 폴더 [{folder_number}] 연결을 비웠습니다", 'info')

    def reset_destination_folders(self, folder_labels):
        ask_kwargs = {'icon': 'warning'}
        if self._dest_popup is not None and self._dest_popup.winfo_exists():
            ask_kwargs['parent'] = self._dest_popup
        result = messagebox.askquestion("분류 폴더 초기화", "모든 분류 폴더를 초기화하시겠습니까?", **ask_kwargs)
        if result == 'yes':
            self.destination_folders.clear()
            # 폴더 레이블 업데이트
            for i, label in enumerate(folder_labels, start=1):
                if label is not None and label.winfo_exists():
                    label.config(
                        text=f"분류 폴더 {i}: 선택되지 않음",
                        fg=self.THEME['text_muted'],
                    )
            self.update_labels()  # 메인 윈도우의 레이블 업데이트
            self.save_settings()  # 설정 저장
            self._set_feedback("모든 분류 폴더를 초기화했습니다", 'info')
        if self._dest_popup is not None and self._dest_popup.winfo_exists():
            self._dest_popup.lift()
            self._dest_popup.focus_set()

    def update_specific_folder(self, folder_number, folder_label):
        parent = None
        if folder_label is not None and folder_label.winfo_exists():
            parent = folder_label.winfo_toplevel()
        folder = self._ask_destination_directory(
            f"분류 폴더 {folder_number} 선택",
            parent=parent,
        )
        if folder:
            self.destination_folders[folder_number] = folder
            if folder_label is not None and folder_label.winfo_exists():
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

    def toggle_sorting_mode(self):
        if not self.source_folder:
            messagebox.showwarning("원본 폴더 없음", "먼저 원본 폴더를 선택하세요.")
            return
        if not self.destination_folders:
            messagebox.showwarning("분류 폴더 없음", "적어도 하나의 분류 폴더를 선택하세요.")
            return

        self.is_sorting_mode = not self.is_sorting_mode
        self.update_sort_button()  # 버튼 UI 업데이트
        self.root.focus_set()

        if self.is_sorting_mode:
            if self.photo_list:
                self.display_photo()
                self._set_feedback("분류 중 · 숫자 키(1~9) 또는 하단 폴더 카드로 이동하세요", 'info')
            else:
                messagebox.showinfo("사진이 없습니다", "더 이상 분류할 사진이 없습니다.")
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
            if hasattr(self, 'mode_badge') and self.mode_badge.winfo_exists():
                self.mode_badge.config(
                    text="분류 중",
                    bg=self.THEME['badge_active_bg'],
                    fg=self.THEME['badge_active_fg'],
                )
        else:
            self.sort_button.config(
                text=self._format_button_with_shortcut("분류 시작", 'toggle_sorting_mode')
            )
            self._apply_button_variant(self.sort_button, 'primary')
            if hasattr(self, 'mode_badge') and self.mode_badge.winfo_exists():
                self.mode_badge.config(
                    text="대기",
                    bg=self.THEME['badge_idle_bg'],
                    fg=self.THEME['badge_idle_fg'],
                )
        self.update_destination_bar()

    def handle_keypress(self, event):
        char = getattr(event, 'char', '')
        if self.is_sorting_mode and char.isdecimal():
            folder_number = int(char)
            if folder_number in self.destination_folders:
                self.move_photo(folder_number)
                return

        resolved_key = self._resolve_ime_fallback_keysym(event)
        if resolved_key:
            for func_name, key_sym in self.shortcuts.items():
                if key_sym == resolved_key:
                    self.execute_shortcut(event, func_name)
                    return "break"

    def move_photo(self, folder_number):
        if self.current_photo_index >= len(self.photo_list):
            self.is_sorting_mode = False
            self.update_sort_button()
            self.display_photo()
            messagebox.showinfo("사진이 없습니다", "더 이상 분류할 사진이 없습니다.")
            return

        photo_to_move = self.photo_list[self.current_photo_index]
        source_path = os.path.join(self.source_folder, photo_to_move)
        destination_path = os.path.join(self.destination_folders[folder_number], photo_to_move)

        try:
            move_without_overwrite(source_path, destination_path)
        except OSError as error:
            self._set_feedback(f"이동 실패: {photo_to_move}", 'err')
            messagebox.showerror("이동 오류", str(error))
            return

        self.move_history.append((source_path, destination_path, photo_to_move))
        del self.photo_list[self.current_photo_index]
        dest_name = os.path.basename(os.path.normpath(self.destination_folders[folder_number])) or self.destination_folders[folder_number]
        finished = self.current_photo_index >= len(self.photo_list)
        if finished:
            self.is_sorting_mode = False
            self.update_sort_button()
        self.display_photo()
        self._update_shortcut_hints()
        self._set_feedback(f"이동됨: {photo_to_move} → [{folder_number}] {dest_name}", 'ok')
        if finished:
            messagebox.showinfo("완료", "모든 사진이 분류되었습니다.")

    def undo_move(self):
        if not self.move_history:
            self._set_feedback("실행 취소할 이동 기록이 없습니다", 'info')
            messagebox.showinfo("실행 취소 불가", "실행 취소할 작업이 없습니다.")
            return

        source_path, destination_path, photo_name = self.move_history[-1]

        try:
            move_without_overwrite(destination_path, source_path)
        except OSError as error:
            self._set_feedback(f"실행 취소 실패: {photo_name}", 'err')
            messagebox.showerror("실행 취소 오류", str(error))
            return

        self.move_history.pop()
        original_folder = os.path.normcase(os.path.realpath(os.path.dirname(source_path)))
        current_folder = os.path.normcase(os.path.realpath(self.source_folder))
        if original_folder == current_folder and photo_name not in self.photo_list:
            self.photo_list.insert(self.current_photo_index, photo_name)
            self.display_photo()
        self._update_shortcut_hints()
        self._set_feedback(f"실행 취소됨: {photo_name} 복원", 'info')

    def on_closing(self):
        # 프로그램 종료 시 설정 저장
        self.save_settings()
        self.root.destroy()

    # 단축키 설정 기능 수정
    def set_shortcuts(self):
        if self._shortcut_popup is not None and self._shortcut_popup.winfo_exists():
            self._shortcut_popup.lift()
            self._shortcut_popup.focus_set()
            return

        popup = Toplevel(self.root)
        popup.title("단축키 설정")
        popup.geometry("500x370")
        popup.configure(bg=self.THEME['bg_chrome'])
        popup.transient(self.root)
        popup.grab_set()
        popup.focus_set()
        popup.bind("<Escape>", lambda e: self._close_shortcuts_popup(popup))  # ESC 키로 창 닫기
        popup.protocol("WM_DELETE_WINDOW", lambda: self._close_shortcuts_popup(popup))
        popup.columnconfigure(1, weight=1)

        functions = [
            ('원본 폴더 선택', 'select_source_folder'),
            ('모든 분류 폴더 선택', 'select_all_destination_folders'),
            ('분류 폴더 선택', 'select_specific_destination_folders'),
            ('단축키 설정', 'set_shortcuts'),
            ('분류 시작', 'toggle_sorting_mode'),
            ('실행 취소', 'undo_move')  # 실행 취소 추가
        ]

        self._shortcut_popup = popup
        self.waiting_for_key = None  # 현재 단축키를 기다리는 기능
        self.prompt_label = None

        tk.Label(
            popup,
            text="원하는 기능의 단축키를 지정하거나 해제하세요 (1~9는 분류 전용)",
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

        close_button = self._make_button(
            popup,
            "닫기",
            lambda: self._close_shortcuts_popup(popup),
            padx=12,
            pady=4,
        )
        close_button.grid(row=len(functions) + 2, column=2, columnspan=2, sticky='e', padx=14, pady=(12, 12))

    def clear_shortcut(self, func_name, key_label):
        prev_key = self.shortcuts.get(func_name)
        if prev_key:
            self._unbind_shortcut(prev_key)
        self.shortcuts[func_name] = None
        self._bound_shortcuts.pop(func_name, None)
        if key_label is not None and key_label.winfo_exists():
            key_label.config(text="현재 단축키: 없음", fg=self.THEME['text_muted'])
        self.save_settings()
        self._update_shortcut_hints()
        self._set_feedback("단축키 지정이 해제되었습니다", 'info')

    def wait_for_key(self, popup, func_name, key_label):
        self._shortcut_popup = popup
        self.waiting_for_key = (func_name, key_label)
        # 안내 레이블 표시
        if self.prompt_label is not None and self.prompt_label.winfo_exists():
            self.prompt_label.destroy()
        self.prompt_label = tk.Label(
            popup,
            text="할당할 키를 눌러주세요...",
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

            # 숫자 키(1-9)는 분류 기능 전용이므로 단축키로 사용할 수 없음
            if self._is_reserved_classification_key(key_sym, char):
                messagebox.showwarning("단축키 설정 불가", "숫자 키(1-9)는 분류 기능 전용 키로 사용할 수 없습니다.")
                return "break"

            # 잠금·제어·시스템 키는 다른 프로그램과 동일하게 단축키로 사용할 수 없음
            if key_sym in self.NON_BINDABLE_SYSTEM_KEYSYMS:
                messagebox.showwarning(
                    "단축키 설정 불가",
                    "잠금·제어·시스템 키(Caps Lock, Tab, Enter, Esc 등)는 단축키로 사용할 수 없습니다.",
                )
                return "break"

            # 새 키 바인딩을 먼저 검증해 잘못된 keysym으로 기존 설정이 손상되지 않게 함
            try:
                self._bind_shortcut(func_name, key_sym)
            except tk.TclError:
                messagebox.showwarning("단축키 설정 불가", "이 키는 단축키로 사용할 수 없습니다. 영문 입력 상태에서 다른 키를 눌러주세요.")
                return "break"

            # 이전에 동일한 키가 다른 기능에 할당되어 있는지 확인
            for fn, key in list(self.shortcuts.items()):
                if key == key_sym and fn != func_name:
                    self.shortcuts[fn] = None
                    self._bound_shortcuts.pop(fn, None)
                    # 다른 기능의 키 레이블 업데이트
                    key_label_to_update = self.shortcut_key_labels.get(fn)
                    if key_label_to_update and key_label_to_update.winfo_exists():
                        key_label_to_update.config(text="현재 단축키: 없음", fg=self.THEME['text_muted'])

            # 현재 기능에 할당된 이전 키의 바인딩 제거 (같은 키 재할당 시에는 유지)
            prev_key = self.shortcuts.get(func_name)
            if prev_key and prev_key != key_sym:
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
        if self.waiting_for_key and self._shortcut_popup is not None and self._shortcut_popup.winfo_exists():
            return "break"
        func = self.function_map.get(func_name)
        if func:
            func()

def get_taken_date(photo_path):
    try:
        img = Image.open(photo_path)
        exif_data = img._getexif()
        if exif_data:
            # EXIF 태그의 키와 이름 매핑 생성
            exif = {
                ExifTags.TAGS.get(k, k): v
                for k, v in exif_data.items()
            }
            taken_date = exif.get('DateTimeOriginal')
            if taken_date:
                # 날짜 형식을 통일하기 위해 반환
                return taken_date
    except Exception as e:
        print(f"EXIF 데이터 추출 오류 ({photo_path}): {e}")
    return None

if __name__ == "__main__":
    root = tk.Tk()
    app = PhotoSorterApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_closing)  # 창 닫기 이벤트 처리
    root.mainloop()
