import os
import tkinter as tk
from tkinter import Toplevel, messagebox

from sorter import fs_ops
from sorter.state import ModalKind


class PopupsMixin:
    """Modal popups (destination settings, presets, re-sort picker, warnings, shortcuts)."""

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

        self.update_labels()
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
        self._pop_modal(ModalKind.DEST_SETTINGS)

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
        popup.bind("<Escape>", lambda e: self._close_destination_popup(popup))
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

        folder_labels = []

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
            folder_labels.append(folder_label)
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
        self._push_modal(ModalKind.DEST_SETTINGS)
        self._fit_popup_geometry(popup, min_w=560, min_h=460, pref_w=700, owner=self.root)
        self._refresh_dest_popup_labels()
        popup.bind("<Configure>", lambda e, p=popup: self._on_dest_popup_configure(e, p))

    def _close_confirm_popup(self, popup, parent=None):
        if self._confirm_popup is popup:
            self._confirm_popup = None
        if popup.winfo_exists():
            popup.destroy()
        self._pop_modal(ModalKind.WARNING_CONFIRM)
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
        self._push_modal(ModalKind.WARNING_CONFIRM)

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
            self.update_labels()
            self.save_settings()
            folder_name = os.path.basename(os.path.normpath(folder)) or folder
            self._set_feedback(f"분류 폴더 [{folder_number}] 연결됨: {folder_name}", 'info')
        if parent is not None and parent.winfo_exists():
            parent.lift()
            parent.focus_set()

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
        self._pop_modal(ModalKind.PRESETS)
        self._restore_modal_parent(parent)

    def _close_preset_editor_popup(self, editor, parent=None):
        if self._preset_editor_popup is editor:
            self._preset_editor_popup = None
        if editor.winfo_exists():
            editor.destroy()
        self._pop_modal(ModalKind.PRESET_EDITOR)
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
        self._push_modal(ModalKind.PRESET_EDITOR)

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
        self._push_modal(ModalKind.PRESETS)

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
        self._pop_modal(ModalKind.RESORT_PICKER)
        self._restore_modal_parent(self.root)

    def _close_resort_confirm_popup(self, popup):
        if self._resort_confirm_popup is popup:
            self._resort_confirm_popup = None
        if popup.winfo_exists():
            popup.destroy()
        self._pop_modal(ModalKind.RESORT_CONFIRM)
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
        self._push_modal(ModalKind.RESORT_PICKER)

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
            photo_count = fs_ops.count_photos_in_folder(path, extensions=self.SUPPORTED_EXTENSIONS)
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
        self._fit_popup_geometry(popup, min_w=460, min_h=200, pref_w=500, owner=self.root)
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
        photo_count = fs_ops.count_photos_in_folder(target_folder, extensions=self.SUPPORTED_EXTENSIONS)

        popup = Toplevel(self.root)
        popup.title("분류 폴더 재분류")
        popup.configure(bg=self.THEME['bg_chrome'])
        popup.transient(self.root)
        popup.grab_set()
        popup.columnconfigure(0, weight=1)
        self._resort_confirm_popup = popup
        self._resort_confirm_selected_index = 0
        self._push_modal(ModalKind.RESORT_CONFIRM)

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
                highlightthickness=2,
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
        self._fit_popup_geometry(popup, min_w=500, min_h=300, pref_w=540, owner=self.root)
        popup.focus_set()

    def _close_shortcuts_popup(self, popup):
        if self._shortcut_popup is popup:
            self.waiting_for_key = None
            self._shortcut_popup = None
            self.prompt_label = None
        if popup.winfo_exists():
            popup.destroy()
        self._pop_modal(ModalKind.CAPTURING_KEY)
        self._pop_modal(ModalKind.SHORTCUTS)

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
        popup.bind("<Escape>", lambda e: self._on_shortcuts_popup_escape(popup))
        popup.protocol("WM_DELETE_WINDOW", lambda: self._close_shortcuts_popup(popup))
        popup.columnconfigure(1, weight=1)

        functions = [
            ('원본 폴더 선택', 'select_source_folder'),
            ('모든 분류 폴더 선택', 'select_all_destination_folders'),
            ('분류 폴더 선택', 'select_specific_destination_folders'),
            ('분류 폴더 재분류', 'resort_folder'),
            ('단축키 설정', 'set_shortcuts'),
            ('분류 시작', 'toggle_sorting_mode'),
            ('실행 취소', 'undo_move'),
            ('직전 사진 비교 보조 (기본 ←)', 'peek_prev'),
            ('다음 사진 비교 보조 (기본 →)', 'peek_next'),
        ]

        self._shortcut_popup = popup
        self.waiting_for_key = None
        self.prompt_label = None
        self._push_modal(ModalKind.SHORTCUTS)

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
            self.shortcut_key_labels[func_name] = key_label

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
        self._fit_popup_geometry(popup, min_w=540, min_h=440, pref_w=560, owner=self.root)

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
        self._pop_modal(ModalKind.CAPTURING_KEY)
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
        self._push_modal(ModalKind.CAPTURING_KEY)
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

            if key_sym == 'Escape':
                self._cancel_key_capture(popup)
                return "break"

            if self._is_reserved_classification_key(key_sym, char):
                messagebox.showwarning(
                    "단축키 설정 불가",
                    "숫자 키(1-9)는 분류 기능 전용 키로 사용할 수 없습니다.",
                    parent=popup,
                )
                return "break"

            if self._is_reserved_peek_default_key(key_sym):
                messagebox.showwarning(
                    "단축키 설정 불가",
                    "← / → 방향키는 직전·다음 사진 비교 기본 키입니다. 다른 키(예: 넘패드 0/Ins, ./Del)를 눌러주세요.",
                    parent=popup,
                )
                return "break"

            if key_sym in self.NON_BINDABLE_SYSTEM_KEYSYMS:
                messagebox.showwarning(
                    "단축키 설정 불가",
                    "잠금·제어·시스템 키(Caps Lock, Tab, Enter 등)는 단축키로 사용할 수 없습니다.",
                    parent=popup,
                )
                return "break"

            try:
                self._bind_shortcut(func_name, key_sym)
            except tk.TclError:
                messagebox.showwarning(
                    "단축키 설정 불가",
                    "이 키는 단축키로 사용할 수 없습니다. 영문 입력 상태에서 다른 키를 눌러주세요.",
                    parent=popup,
                )
                return "break"

            for fn, key in list(self.shortcuts.items()):
                if key == key_sym and fn != func_name:
                    if fn not in self.HOLD_ACTION_KEYS and func_name in self.HOLD_ACTION_KEYS:
                        self._unbind_shortcut(key)
                    self.shortcuts[fn] = None
                    self._bound_shortcuts.pop(fn, None)
                    key_label_to_update = self.shortcut_key_labels.get(fn)
                    if key_label_to_update and key_label_to_update.winfo_exists():
                        key_label_to_update.config(text="현재 단축키: 없음", fg=self.THEME['text_muted'])

            prev_key = self.shortcuts.get(func_name)
            if prev_key and prev_key != key_sym and func_name not in self.HOLD_ACTION_KEYS:
                self._unbind_shortcut(prev_key)

            self.shortcuts[func_name] = key_sym
            key_label.config(text=f"현재 단축키: {self._format_shortcut_label(key_sym)}", fg=self.THEME['status_info'])
            self.save_settings()
            self._update_shortcut_hints()

            self.waiting_for_key = None
            self._pop_modal(ModalKind.CAPTURING_KEY)
            popup.unbind("<Key>")

            if self.prompt_label is not None and self.prompt_label.winfo_exists():
                self.prompt_label.destroy()
            self.prompt_label = None
            for child in popup.winfo_children():
                if isinstance(child, tk.Button):
                    child.config(state='normal')
            return "break"
