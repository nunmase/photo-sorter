import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageTk

from photo_sorter import PhotoSorterApp


class PhotoSorterTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        base = Path(workspace.name)
        self.source = base / 'source'
        self.destination = base / 'destination'
        self.source.mkdir()
        self.destination.mkdir()
        self.original = self.source / 'photo.png'
        self.sorted = self.destination / 'photo.png'
        Image.new('RGB', (8, 8), 'red').save(self.original)

        self.enterContext(patch.dict(os.environ, {'APPDATA': str(base / 'settings')}))
        self.errors = self.enterContext(patch('photo_sorter.messagebox.showerror'))
        self.enterContext(patch('photo_sorter.messagebox.showinfo'))
        root = tk.Tk()
        self.addCleanup(self.close_root, root)
        root.withdraw()
        self.app = PhotoSorterApp(root)
        self.app.source_folder = str(self.source)
        self.app.destination_folders = {1: str(self.destination)}
        self.app.load_photos()

    @staticmethod
    def close_root(root):
        root.unbind('<Configure>')
        for callback in root.tk.splitlist(root.tk.call('after', 'info')):
            root.after_cancel(callback)
        root.destroy()

    def test_moving_keeps_both_files_when_a_name_is_taken(self):
        original = self.original.read_bytes()
        Image.new('RGB', (8, 8), 'blue').save(self.sorted)
        existing = self.sorted.read_bytes()

        self.app.move_photo(1)
        self.app.root.update()

        self.assertTrue(self.original.exists(), 'The source photo was removed')
        self.assertEqual(self.original.read_bytes(), original)
        self.assertEqual(self.sorted.read_bytes(), existing)
        self.assertEqual(self.app.photo_list, ['photo.png'])
        self.errors.assert_called_once()

    def test_moving_does_not_nest_under_a_same_name_directory(self):
        self.sorted.mkdir()

        self.app.move_photo(1)
        self.app.root.update()

        self.assertTrue(self.original.exists(), 'The source photo was removed')
        self.assertEqual(list(self.sorted.iterdir()), [])
        self.errors.assert_called_once()

    def test_move_and_undo_restore_the_photo(self):
        original = self.original.read_bytes()
        self.app.toggle_sorting_mode()
        self.app.handle_keypress(SimpleNamespace(char='1'))
        self.app.root.update()
        self.assertFalse(self.original.exists())
        self.assertEqual(self.sorted.read_bytes(), original)

        self.app.undo_move()

        self.assertEqual(self.original.read_bytes(), original)
        self.assertFalse(self.sorted.exists())
        self.assertEqual(self.app.photo_list, ['photo.png'])

    def test_undo_cannot_overwrite_a_new_source_photo_and_can_retry(self):
        original = self.original.read_bytes()
        self.app.move_photo(1)
        self.app.root.update()
        Image.new('RGB', (8, 8), 'blue').save(self.original)
        replacement = self.original.read_bytes()

        self.app.undo_move()

        self.assertEqual(self.original.read_bytes(), replacement)
        self.assertEqual(self.sorted.read_bytes(), original)
        self.errors.assert_called_once()
        self.original.unlink()
        self.app.undo_move()
        self.assertEqual(self.original.read_bytes(), original)
        self.assertFalse(self.sorted.exists())

    def test_undo_after_switching_source_keeps_the_current_preview(self):
        self.app.move_photo(1)
        self.app.root.update()
        second_source = self.source.parent / 'second'
        second_source.mkdir()
        Image.new('RGB', (8, 8), 'green').save(second_source / 'other.png')
        self.app.source_folder = str(second_source)
        self.app.load_photos()

        self.app.undo_move()

        self.assertTrue(self.original.exists())
        self.assertFalse(self.sorted.exists())
        self.assertEqual(self.app.photo_list, ['other.png'])


class ShortcutRegressionTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        base = Path(workspace.name)
        self.appdata = base / 'settings'
        self.source = base / 'source'
        self.destination = base / 'destination'
        self.source.mkdir()
        self.destination.mkdir()
        self.original = self.source / 'photo.png'
        self.sorted = self.destination / 'photo.png'
        Image.new('RGB', (16, 16), 'red').save(self.original)

        self.enterContext(patch.dict(os.environ, {'APPDATA': str(self.appdata)}))
        self.errors = self.enterContext(patch('photo_sorter.messagebox.showerror'))
        self.infos = self.enterContext(patch('photo_sorter.messagebox.showinfo'))
        self.warnings = self.enterContext(patch('photo_sorter.messagebox.showwarning'))

    @staticmethod
    def close_root(root):
        try:
            exists = root.winfo_exists()
        except tk.TclError:
            exists = False
        if not exists:
            return
        root.unbind('<Configure>')
        for callback in root.tk.splitlist(root.tk.call('after', 'info')):
            root.after_cancel(callback)
        root.destroy()

    def _new_app(self):
        root = tk.Tk()
        self.addCleanup(self.close_root, root)
        root.geometry('800x600+-2000+-2000')
        root.update_idletasks()
        return PhotoSorterApp(root)

    @staticmethod
    def _get_popup(root):
        popup = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
        popup.geometry('400x350+-2000+-2000')
        root.update()
        return popup

    def test_unset_shortcuts_display_eopseum_instead_of_none(self):
        app = self._new_app()
        app.set_shortcuts()
        app.root.update()

        labels = {k: v.cget('text') for k, v in app.shortcut_key_labels.items()}
        self.assertEqual(len(labels), 9)
        for text in labels.values():
            self.assertEqual(text, '현재 단축키: 없음')
            self.assertNotIn('None', text)

        app.save_settings()
        self.close_root(app.root)

        restarted = self._new_app()
        restarted.set_shortcuts()
        restarted.root.update()
        for text in (v.cget('text') for v in restarted.shortcut_key_labels.values()):
            self.assertEqual(text, '현재 단축키: 없음')

    def test_shortcut_capture_saves_immediately_and_persists_across_restart(self):
        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(self.destination)}
        app.load_photos()

        app.set_shortcuts()
        popup = self._get_popup(app.root)
        app.wait_for_key(popup, 'undo_move', app.shortcut_key_labels['undo_move'])
        popup.focus_force()
        app.root.update()
        popup.event_generate('<KeyPress-z>', keysym='z')
        app.root.update()

        settings_path = Path(app.get_settings_path())
        self.assertTrue(settings_path.exists())
        saved = json.loads(settings_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['shortcuts']['undo_move'], 'z')
        self.assertEqual(app.shortcut_key_labels['undo_move'].cget('text'), '현재 단축키: z')

        # Simulate exit without going through on_closing()
        self.close_root(app.root)

        restarted = self._new_app()
        restarted.set_shortcuts()
        popup2 = self._get_popup(restarted.root)
        self.assertEqual(restarted.shortcut_key_labels['undo_move'].cget('text'), '현재 단축키: z')
        for fn, label in restarted.shortcut_key_labels.items():
            if fn != 'undo_move':
                self.assertEqual(label.cget('text'), '현재 단축키: 없음')
        restarted._close_shortcuts_popup(popup2)
        restarted.root.update()

        undo_calls = []
        orig_undo = restarted.undo_move

        def spy_undo():
            undo_calls.append('undo')
            return orig_undo()

        restarted.function_map['undo_move'] = spy_undo
        restarted.toggle_sorting_mode()
        restarted.handle_keypress(SimpleNamespace(char='1'))
        restarted.root.update()
        self.assertFalse(self.original.exists())
        self.assertTrue(self.sorted.exists())

        restarted.root.focus_force()
        restarted.root.update()
        restarted.root.event_generate('<KeyPress-z>', keysym='z')
        restarted.root.update()

        self.assertEqual(undo_calls, ['undo'])
        self.assertTrue(self.original.exists())
        self.assertFalse(self.sorted.exists())
        self.assertEqual(restarted.photo_list, ['photo.png'])

    def test_reassignment_unbinds_old_key_resolves_conflict_and_executes_once(self):
        app = self._new_app()
        calls = []
        app.function_map['undo_move'] = lambda: calls.append('undo_move')
        app.function_map['toggle_sorting_mode'] = lambda: calls.append('toggle_sorting_mode')

        app.set_shortcuts()
        popup = self._get_popup(app.root)

        app.wait_for_key(popup, 'undo_move', app.shortcut_key_labels['undo_move'])
        popup.focus_force()
        app.root.update()
        popup.event_generate('<KeyPress-z>', keysym='z')
        app.root.update()
        self.assertEqual(calls, [])

        # Reassigning 'z' to toggle_sorting_mode clears undo_move and must not trigger undo_move
        app.wait_for_key(popup, 'toggle_sorting_mode', app.shortcut_key_labels['toggle_sorting_mode'])
        popup.focus_force()
        app.root.update()
        popup.event_generate('<KeyPress-z>', keysym='z')
        app.root.update()
        self.assertEqual(calls, [])
        self.assertIsNone(app.shortcuts['undo_move'])
        self.assertEqual(app.shortcuts['toggle_sorting_mode'], 'z')
        self.assertEqual(app.shortcut_key_labels['undo_move'].cget('text'), '현재 단축키: 없음')

        # Reassigning toggle_sorting_mode from 'z' to 'u' must unbind 'z'
        app.wait_for_key(popup, 'toggle_sorting_mode', app.shortcut_key_labels['toggle_sorting_mode'])
        popup.focus_force()
        app.root.update()
        popup.event_generate('<KeyPress-u>', keysym='u')
        app.root.update()

        app._close_shortcuts_popup(popup)
        app.root.update()

        app.set_shortcuts()
        popup_reopened = self._get_popup(app.root)
        self.assertEqual(app.shortcut_key_labels['undo_move'].cget('text'), '현재 단축키: 없음')
        self.assertEqual(app.shortcut_key_labels['toggle_sorting_mode'].cget('text'), '현재 단축키: u')
        app._close_shortcuts_popup(popup_reopened)
        app.root.update()

        app.root.focus_force()
        app.root.update()
        app.root.event_generate('<KeyPress-z>', keysym='z')
        app.root.update()
        self.assertEqual(calls, [])

        app.root.event_generate('<KeyPress-u>', keysym='u')
        app.root.update()
        self.assertEqual(calls, ['toggle_sorting_mode'])

        # Capturing when event.widget is a child button still cleans up popup <Key> and re-enables buttons
        app.set_shortcuts()
        popup2 = self._get_popup(app.root)
        buttons = [c for c in popup2.winfo_children() if isinstance(c, tk.Button)]
        app.wait_for_key(popup2, 'undo_move', app.shortcut_key_labels['undo_move'])
        app.capture_key(SimpleNamespace(keysym='k', char='k', widget=buttons[0]))
        self.assertEqual(app.shortcuts['undo_move'], 'k')
        self.assertEqual(popup2.bind('<Key>'), '')
        self.assertTrue(all(str(btn.cget('state')) == 'normal' for btn in buttons))

    def test_digit_keys_legacy_settings_and_invalid_keysym_handling(self):
        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(self.destination)}
        app.load_photos()

        app.set_shortcuts()
        popup = self._get_popup(app.root)
        app.wait_for_key(popup, 'undo_move', app.shortcut_key_labels['undo_move'])
        for digit in [str(n) for n in range(1, 10)]:
            app.capture_key(SimpleNamespace(keysym=digit, char=digit, widget=popup))
            self.assertIsNone(app.shortcuts['undo_move'])
            self.assertIsNotNone(app.waiting_for_key)
        self.assertEqual(self.warnings.call_count, 9)

        popup.focus_force()
        app.root.update()
        popup.event_generate('<KeyPress-z>', keysym='z')
        app.root.update()
        self.assertEqual(app.shortcuts['undo_move'], 'z')

        # Korean IME '??' keysym should warn cleanly without corrupting 'z'
        app.wait_for_key(popup, 'undo_move', app.shortcut_key_labels['undo_move'])
        app.capture_key(SimpleNamespace(keysym='??', char='', widget=popup))
        self.assertEqual(self.warnings.call_count, 10)
        self.assertEqual(app.shortcuts['undo_move'], 'z')
        self.assertIsNotNone(app.waiting_for_key)
        saved_mid = json.loads(Path(app.get_settings_path()).read_text(encoding='utf-8'))
        self.assertEqual(saved_mid['shortcuts']['undo_move'], 'z')

        popup.focus_force()
        app.root.update()
        popup.event_generate('<KeyPress-u>', keysym='u')
        app.root.update()
        self.assertEqual(app.shortcuts['undo_move'], 'u')
        app._close_shortcuts_popup(popup)
        app.root.update()

        # Numeric classification key 1 still moves photos in sorting mode
        app.toggle_sorting_mode()
        app.handle_keypress(SimpleNamespace(char='1'))
        app.root.update()
        self.assertTrue(self.sorted.exists())
        self.close_root(app.root)

        # Legacy v1.0-style settings + bad keys in JSON should load safely without error
        settings_path = self.appdata / 'PhotoSorter' / 'settings.json'
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        legacy_settings = {
            'source_folder': '',
            'destination_folders': {},
            'shortcuts': {
                'select_source_folder': 'o',
                'set_shortcuts': '??',
                'toggle_sorting_mode': '1',
            },
            'selected_sort_option': '파일 이름 오름차순',
        }
        settings_path.write_text(json.dumps(legacy_settings, ensure_ascii=False), encoding='utf-8')

        legacy_app = self._new_app()
        self.assertEqual(legacy_app.shortcuts['select_source_folder'], 'o')
        self.assertIsNone(legacy_app.shortcuts['set_shortcuts'])
        self.assertIsNone(legacy_app.shortcuts['toggle_sorting_mode'])
        self.assertIsNone(legacy_app.shortcuts['undo_move'])
        self.assertFalse(legacy_app.root.bind_all('<Button-1>'))

        legacy_app.set_shortcuts()
        self._get_popup(legacy_app.root)
        self.assertEqual(legacy_app.shortcut_key_labels['select_source_folder'].cget('text'), '현재 단축키: o')
        self.assertEqual(legacy_app.shortcut_key_labels['set_shortcuts'].cget('text'), '현재 단축키: 없음')
        self.assertEqual(legacy_app.shortcut_key_labels['toggle_sorting_mode'].cget('text'), '현재 단축키: 없음')
        self.assertEqual(legacy_app.shortcut_key_labels['undo_move'].cget('text'), '현재 단축키: 없음')

    def test_ime_toggle_keys_are_ignored_without_warning_during_capture(self):
        app = self._new_app()
        app.set_shortcuts()
        popup = self._get_popup(app.root)
        app.wait_for_key(popup, 'undo_move', app.shortcut_key_labels['undo_move'])

        ime_toggle_events = [
            SimpleNamespace(keysym='Hangul', keycode=21, char='', widget=popup),
            SimpleNamespace(keysym='??', keycode=21, char='', widget=popup),
            SimpleNamespace(keysym='Hangul_Hanja', keycode=25, char='', widget=popup),
            SimpleNamespace(keysym='??', keycode=229, char='', widget=popup),
        ]
        for event in ime_toggle_events:
            result = app.capture_key(event)
            self.assertEqual(result, 'break')
            self.assertIsNone(app.shortcuts['undo_move'])
            self.assertIsNotNone(app.waiting_for_key)

        self.assertEqual(self.warnings.call_count, 0)

    def test_korean_ime_letter_auto_maps_to_english_on_capture_and_runtime(self):
        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(self.destination)}
        app.load_photos()

        app.set_shortcuts()
        popup = self._get_popup(app.root)

        # Windows Korean IME pressing physical Z sends keysym='??', keycode=90
        app.wait_for_key(popup, 'undo_move', app.shortcut_key_labels['undo_move'])
        app.capture_key(SimpleNamespace(keysym='??', keycode=90, char='', widget=popup))
        self.assertEqual(app.shortcuts['undo_move'], 'z')
        self.assertEqual(app.shortcut_key_labels['undo_move'].cget('text'), '현재 단축키: z')
        saved = json.loads(Path(app.get_settings_path()).read_text(encoding='utf-8'))
        self.assertEqual(saved['shortcuts']['undo_move'], 'z')
        self.assertEqual(self.warnings.call_count, 0)

        # Fallback via 2-beolsik Hangul character 'ㅕ' -> 'u' when keycode is VK_PROCESSKEY (229)
        app.wait_for_key(popup, 'toggle_sorting_mode', app.shortcut_key_labels['toggle_sorting_mode'])
        app.capture_key(SimpleNamespace(keysym='??', keycode=229, char='ㅕ', widget=popup))
        self.assertEqual(app.shortcuts['toggle_sorting_mode'], 'u')
        self.assertEqual(self.warnings.call_count, 0)

        # Reserved digit via keycode=49 ('1') is still rejected
        app.wait_for_key(popup, 'select_source_folder', app.shortcut_key_labels['select_source_folder'])
        app.capture_key(SimpleNamespace(keysym='??', keycode=49, char='', widget=popup))
        self.assertIsNone(app.shortcuts['select_source_folder'])
        self.assertIsNotNone(app.waiting_for_key)
        self.assertEqual(self.warnings.call_count, 1)

        app._close_shortcuts_popup(popup)
        app.root.update()

        undo_calls = []
        orig_undo = app.undo_move

        def spy_undo():
            undo_calls.append('undo')
            return orig_undo()

        app.function_map['undo_move'] = spy_undo
        app.toggle_sorting_mode()
        app.handle_keypress(SimpleNamespace(char='1', keysym='1', keycode=49))
        app.root.update()
        self.assertFalse(self.original.exists())
        self.assertTrue(self.sorted.exists())

        # Undo pressed while Korean IME is active (keysym='??', keycode=90, char='ㅋ')
        app.handle_keypress(SimpleNamespace(keysym='??', keycode=90, char='ㅋ'))
        app.root.update()
        self.assertEqual(undo_calls, ['undo'])
        self.assertTrue(self.original.exists())
        self.assertFalse(self.sorted.exists())

        # Move again and trigger undo in English mode (must execute once, not twice)
        app.toggle_sorting_mode()
        app.handle_keypress(SimpleNamespace(char='1', keysym='1', keycode=49))
        app.root.update()
        self.assertTrue(self.sorted.exists())

        app.root.focus_force()
        app.root.update()
        app.root.event_generate('<KeyPress-z>', keysym='z')
        app.root.update()
        self.assertEqual(undo_calls, ['undo', 'undo'])
        self.assertTrue(self.original.exists())
        self.assertFalse(self.sorted.exists())

    def test_modifier_keys_ignored_and_system_keys_rejected_during_capture(self):
        app = self._new_app()
        app.set_shortcuts()
        popup = self._get_popup(app.root)
        app.wait_for_key(popup, 'undo_move', app.shortcut_key_labels['undo_move'])

        # Bare modifier keys are silently ignored without warning
        modifier_events = [
            SimpleNamespace(keysym='Shift_L', keycode=16, char='', widget=popup),
            SimpleNamespace(keysym='Control_L', keycode=17, char='', widget=popup),
            SimpleNamespace(keysym='Alt_L', keycode=18, char='', widget=popup),
            SimpleNamespace(keysym='Win_L', keycode=91, char='', widget=popup),
            SimpleNamespace(keysym='Super_L', keycode=91, char='', widget=popup),
            SimpleNamespace(keysym='Meta_L', keycode=18, char='', widget=popup),
            SimpleNamespace(keysym='??', keycode=16, char='', widget=popup),
        ]
        for event in modifier_events:
            self.assertEqual(app.capture_key(event), 'break')
            self.assertIsNone(app.shortcuts['undo_move'])
            self.assertIsNotNone(app.waiting_for_key)
        self.assertEqual(self.warnings.call_count, 0)

        # Universal lock/system/dialog keys (excluding Esc which cancels capture) and numpad 1-9 warn
        rejected_keys = [
            'Caps_Lock', 'Num_Lock', 'Scroll_Lock',
            'Tab', 'Return', 'KP_Enter',
            'Print', 'Pause', 'Menu', 'App',
            'KP_1', 'KP_9',
        ]
        for key_sym in rejected_keys:
            result = app.capture_key(SimpleNamespace(keysym=key_sym, char='', widget=popup))
            self.assertEqual(result, 'break')
            self.assertIsNone(app.shortcuts['undo_move'])
            self.assertIsNotNone(app.waiting_for_key)
        self.assertEqual(self.warnings.call_count, len(rejected_keys))

        # Esc during key capture cancels waiting cleanly WITHOUT warning and keeps popup open
        result = app.capture_key(SimpleNamespace(keysym='Escape', char='\x1b', widget=popup))
        self.assertEqual(result, 'break')
        self.assertEqual(self.warnings.call_count, len(rejected_keys))
        self.assertIsNone(app.waiting_for_key)
        self.assertIsNone(app.prompt_label)
        self.assertEqual(popup.bind('<Key>'), '')
        self.assertTrue(popup.winfo_exists())
        buttons = [c for c in popup.winfo_children() if isinstance(c, tk.Button)]
        self.assertTrue(all(str(btn.cget('state')) == 'normal' for btn in buttons))

        # Real <KeyPress-Escape> event while waiting cancels capture; next Esc closes popup
        app.wait_for_key(popup, 'undo_move', app.shortcut_key_labels['undo_move'])
        popup.focus_force()
        app.root.update()
        popup.event_generate('<KeyPress-Escape>', keysym='Escape')
        app.root.update()
        self.assertEqual(self.warnings.call_count, len(rejected_keys))
        self.assertIsNone(app.waiting_for_key)
        self.assertTrue(popup.winfo_exists())
        self.assertEqual(app.shortcuts['undo_move'], None)

        app.wait_for_key(popup, 'undo_move', app.shortcut_key_labels['undo_move'])

        # Common allowed keys like BackSpace and F2 still bind and save cleanly
        popup.focus_force()
        app.root.update()
        popup.event_generate('<KeyPress-BackSpace>', keysym='BackSpace')
        app.root.update()
        self.assertEqual(app.shortcuts['undo_move'], 'BackSpace')
        self.assertEqual(app.shortcut_key_labels['undo_move'].cget('text'), '현재 단축키: BackSpace')

        app.wait_for_key(popup, 'toggle_sorting_mode', app.shortcut_key_labels['toggle_sorting_mode'])
        popup.focus_force()
        app.root.update()
        popup.event_generate('<KeyPress-F2>', keysym='F2')
        app.root.update()
        self.assertEqual(app.shortcuts['toggle_sorting_mode'], 'F2')
        saved = json.loads(Path(app.get_settings_path()).read_text(encoding='utf-8'))
        self.assertEqual(saved['shortcuts']['undo_move'], 'BackSpace')
        self.assertEqual(saved['shortcuts']['toggle_sorting_mode'], 'F2')

        # Now that key capture is idle, Esc closes the shortcuts popup
        popup.focus_force()
        app.root.update()
        popup.event_generate('<KeyPress-Escape>', keysym='Escape')
        app.root.update()
        self.assertFalse(popup.winfo_exists())

    def test_load_settings_ignores_non_bindable_system_and_modifier_keys(self):
        settings_path = self.appdata / 'PhotoSorter' / 'settings.json'
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_data = {
            'source_folder': '',
            'destination_folders': {},
            'shortcuts': {
                'select_source_folder': 'Control_L',
                'select_all_destination_folders': 'Caps_Lock',
                'select_specific_destination_folders': 'Return',
                'resort_folder': 'Escape',
                'set_shortcuts': 'Tab',
                'toggle_sorting_mode': 'KP_1',
                'undo_move': 'BackSpace',
                'peek_prev': 'Left',
                'peek_next': 'Right',
            },
            'selected_sort_option': '파일 이름 오름차순',
        }
        settings_path.write_text(json.dumps(settings_data, ensure_ascii=False), encoding='utf-8')

        app = self._new_app()
        self.assertIsNone(app.shortcuts['select_source_folder'])
        self.assertIsNone(app.shortcuts['select_all_destination_folders'])
        self.assertIsNone(app.shortcuts['select_specific_destination_folders'])
        self.assertIsNone(app.shortcuts['resort_folder'])
        self.assertIsNone(app.shortcuts['set_shortcuts'])
        self.assertIsNone(app.shortcuts['toggle_sorting_mode'])
        self.assertEqual(app.shortcuts['undo_move'], 'BackSpace')
        self.assertIsNone(app.shortcuts['peek_prev'])
        self.assertIsNone(app.shortcuts['peek_next'])

        for blocked in ('Control_L', 'Caps_Lock', 'Return', 'Escape', 'Tab', 'KP_1', 'Left', 'Right'):
            self.assertFalse(app.root.bind_all(f'<KeyPress-{blocked}>'))
        self.assertTrue(app.root.bind_all('<KeyPress-BackSpace>'))

        app.set_shortcuts()
        self._get_popup(app.root)
        self.assertEqual(app.shortcut_key_labels['undo_move'].cget('text'), '현재 단축키: BackSpace')
        for fn in (
            'select_source_folder',
            'select_all_destination_folders',
            'select_specific_destination_folders',
            'set_shortcuts',
            'toggle_sorting_mode',
        ):
            self.assertEqual(app.shortcut_key_labels[fn].cget('text'), '현재 단축키: 없음')


class PreviewOrientationTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        base = Path(workspace.name)
        self.appdata = base / 'settings'
        self.source = base / 'source'
        self.destination = base / 'destination'
        self.source.mkdir()
        self.destination.mkdir()

        self.enterContext(patch.dict(os.environ, {'APPDATA': str(self.appdata)}))
        self.enterContext(patch('photo_sorter.messagebox.showerror'))
        self.enterContext(patch('photo_sorter.messagebox.showinfo'))

    @staticmethod
    def close_root(root):
        try:
            exists = root.winfo_exists()
        except tk.TclError:
            exists = False
        if not exists:
            return
        root.unbind('<Configure>')
        for callback in root.tk.splitlist(root.tk.call('after', 'info')):
            root.after_cancel(callback)
        root.destroy()

    def _new_app(self):
        root = tk.Tk()
        self.addCleanup(self.close_root, root)
        root.geometry('800x600+-2000+-2000')
        root.update_idletasks()
        return PhotoSorterApp(root)

    @staticmethod
    def _make_asymmetric(width, height):
        img = Image.new('RGB', (width, height))
        pixels = img.load()
        for y in range(height):
            for x in range(width):
                if y < height // 2 and x < width // 2:
                    pixels[x, y] = (255, 0, 0)
                elif y < height // 2 and x >= width // 2:
                    pixels[x, y] = (0, 255, 0)
                elif y >= height // 2 and x < width // 2:
                    pixels[x, y] = (0, 0, 255)
                else:
                    pixels[x, y] = (255, 255, 0)
        return img

    @staticmethod
    def _save_exif_jpeg(path, visual_img, orientation):
        if orientation == 1:
            stored = visual_img
        elif orientation == 3:
            stored = visual_img.transpose(Image.Transpose.ROTATE_180)
        elif orientation == 6:
            stored = visual_img.transpose(Image.Transpose.ROTATE_90)
        elif orientation == 8:
            stored = visual_img.transpose(Image.Transpose.ROTATE_270)
        else:
            raise ValueError(orientation)
        exif = Image.Exif()
        exif[274] = orientation
        stored.save(path, format='JPEG', quality=95, exif=exif.tobytes())

    @staticmethod
    def _inspect_preview(photo_image):
        pil = ImageTk.getimage(photo_image).convert('RGB')
        w, h = pil.size
        palette = {
            'R': (255, 0, 0),
            'G': (0, 255, 0),
            'B': (0, 0, 255),
            'Y': (255, 255, 0),
        }

        def nearest(rgb):
            return min(palette, key=lambda name: sum((a - b) ** 2 for a, b in zip(rgb, palette[name])))

        corners = {
            'TL': nearest(pil.getpixel((w // 4, h // 4))),
            'TR': nearest(pil.getpixel((3 * w // 4, h // 4))),
            'BL': nearest(pil.getpixel((w // 4, 3 * h // 4))),
            'BR': nearest(pil.getpixel((3 * w // 4, 3 * h // 4))),
        }
        return w, h, corners

    def test_preview_orientation_and_aspect_ratio_without_modifying_originals(self):
        cases = [
            ('1_plain_landscape.jpg', 160, 80, None, 2.0),
            ('2_plain_portrait.jpg', 80, 160, None, 0.5),
            ('3_exif_ori1.jpg', 160, 80, 1, 2.0),
            ('4_exif_ori3.jpg', 160, 80, 3, 2.0),
            ('5_exif_ori6.jpg', 80, 160, 6, 0.5),
            ('6_exif_ori8.jpg', 80, 160, 8, 0.5),
        ]
        original_bytes = {}
        original_orientations = {}
        for filename, vw, vh, ori, _ in cases:
            path = self.source / filename
            img = self._make_asymmetric(vw, vh)
            if ori is None:
                img.save(path, format='JPEG', quality=95)
            else:
                self._save_exif_jpeg(path, img, ori)
            original_bytes[filename] = path.read_bytes()
            with Image.open(path) as raw:
                original_orientations[filename] = raw.getexif().get(274)

        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(self.destination)}
        app.load_photos()
        app.root.update()

        expected_corners = {'TL': 'R', 'TR': 'G', 'BL': 'B', 'BR': 'Y'}
        for idx, (filename, vw, vh, _, expected_ratio) in enumerate(cases):
            app.current_photo_index = idx
            app.display_photo()
            app.root.update()

            w, h, corners = self._inspect_preview(app.photo_image)
            if expected_ratio > 1.0:
                self.assertGreater(w, h, filename)
            else:
                self.assertGreater(h, w, filename)
            self.assertAlmostEqual(w / h, expected_ratio, delta=0.05, msg=filename)
            self.assertEqual(corners, expected_corners, filename)

            path = self.source / filename
            self.assertEqual(path.read_bytes(), original_bytes[filename], filename)
            with Image.open(path) as raw_after:
                self.assertEqual(raw_after.getexif().get(274), original_orientations[filename], filename)

        # Ensure displayed EXIF file is not locked on Windows and moves byte-for-byte intact
        ori6_index = app.photo_list.index('5_exif_ori6.jpg')
        app.current_photo_index = ori6_index
        app.display_photo()
        app.root.update()
        app.move_photo(1)
        app.root.update()
        moved_path = self.destination / '5_exif_ori6.jpg'
        self.assertTrue(moved_path.exists())
        self.assertEqual(moved_path.read_bytes(), original_bytes['5_exif_ori6.jpg'])

    def test_window_resize_preserves_exif_orientation_and_aspect_ratio(self):
        target = self.source / 'portrait_ori6.jpg'
        self._save_exif_jpeg(target, self._make_asymmetric(80, 160), 6)

        app = self._new_app()
        app.source_folder = str(self.source)
        app.load_photos()
        app.root.update()

        observed_sizes = []
        for gw, gh in [(800, 500), (320, 680), (900, 420)]:
            previous_image = app.photo_image
            app.root.geometry(f'{gw}x{gh}+-2000+-2000')
            app.root.update()
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                app.root.update()
                if app.resize_job is None or app.photo_image is not previous_image:
                    # Wait past the 200ms debounce so the resize redraw definitely completed
                    if app.photo_image is not previous_image:
                        break
                time.sleep(0.02)

            # Pump slightly more in case multiple <Configure> events rescheduled the 200ms job
            end_settle = time.monotonic() + 0.25
            while time.monotonic() < end_settle:
                app.root.update()
                time.sleep(0.02)

            frame_w = app.image_frame.winfo_width()
            frame_h = app.image_frame.winfo_height()
            w, h, corners = self._inspect_preview(app.photo_image)
            observed_sizes.append((w, h))
            self.assertLessEqual(w, frame_w + 1)
            self.assertLessEqual(h, frame_h + 1)
            self.assertGreater(h, w)
            self.assertAlmostEqual(w / h, 0.5, delta=0.05)
            self.assertEqual(corners, {'TL': 'R', 'TR': 'G', 'BL': 'B', 'BR': 'Y'})

        self.assertGreaterEqual(len(set(observed_sizes)), 2)


class UiLayoutAndControlsTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        base = Path(workspace.name)
        self.base = base
        self.appdata = base / 'settings'
        self.source = base / 'source'
        self.source.mkdir()

        self.enterContext(patch.dict(os.environ, {'APPDATA': str(self.appdata)}))
        self.enterContext(patch('photo_sorter.messagebox.showerror'))
        self.enterContext(patch('photo_sorter.messagebox.showinfo'))
        self.enterContext(patch('photo_sorter.messagebox.showwarning'))

    @staticmethod
    def close_root(root):
        try:
            exists = root.winfo_exists()
        except tk.TclError:
            exists = False
        if not exists:
            return
        root.unbind('<Configure>')
        for callback in root.tk.splitlist(root.tk.call('after', 'info')):
            root.after_cancel(callback)
        root.destroy()

    def _new_app(self):
        root = tk.Tk()
        self.addCleanup(self.close_root, root)
        root.geometry('1080x720+-2000+-2000')
        root.update_idletasks()
        return PhotoSorterApp(root)

    @staticmethod
    def _get_popup(root):
        popup = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
        popup.geometry('520x380+-2000+-2000')
        root.update()
        return popup

    def test_destination_bar_displays_folders_and_slot_click_moves_photo(self):
        dest_stage = self.base / '무대'
        dest_stage.mkdir()
        sample = self.source / 'sample.jpg'
        Image.new('RGB', (40, 20), 'red').save(sample, format='JPEG')

        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(dest_stage)}
        app.update_labels()
        app.load_photos()
        app.root.update()

        self.assertEqual(app.dest_slot_widgets[1]['name'].cget('text'), '무대')
        self.assertEqual(app.dest_slot_widgets[2]['name'].cget('text'), '미지정')

        # Clicking slot in idle mode should guide without moving
        app.on_destination_slot_click(1)
        app.root.update()
        self.assertTrue(sample.exists())
        self.assertFalse((dest_stage / 'sample.jpg').exists())
        self.assertIn('[분류 시작]', app.feedback_label.cget('text'))

        # Clicking slot in sorting mode moves the photo and updates feedback/history
        app.toggle_sorting_mode()
        app.root.update()
        self.assertIn('분류 중', app.mode_badge.cget('text'))
        self.assertEqual(app.sort_button.cget('text'), '분류 중지')

        app.on_destination_slot_click(1)
        app.root.update()
        self.assertFalse(sample.exists())
        self.assertTrue((dest_stage / 'sample.jpg').exists())
        self.assertIn('sample.jpg', app.feedback_label.cget('text'))
        self.assertIn('무대', app.feedback_label.cget('text'))
        self.assertIn('1건', app.history_label.cget('text'))

    def test_photo_meta_and_empty_state_track_oriented_dimensions_and_progress(self):
        dest_dir = self.base / '인물'
        dest_dir.mkdir()
        Image.new('RGB', (120, 60), 'blue').save(self.source / '01_land.jpg', format='JPEG')
        exif = Image.Exif()
        exif[274] = 6
        Image.new('RGB', (160, 80), 'green').save(
            self.source / '02_port_ori6.jpg',
            format='JPEG',
            exif=exif.tobytes(),
        )

        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(dest_dir)}
        app.update_labels()
        app.load_photos()
        app.root.update()

        self.assertEqual(app.photo_meta_label.cget('text'), '1 / 2  ·  01_land.jpg  ·  120×60')

        app.move_photo(1)
        app.root.update()
        self.assertEqual(app.photo_meta_label.cget('text'), '1 / 1  ·  02_port_ori6.jpg  ·  80×160')

        app.move_photo(1)
        app.root.update()
        self.assertEqual(app.photo_meta_label.cget('text'), '사진 없음')
        self.assertIn('분류할 사진이 없습니다', app.image_label.cget('text'))

        app.undo_move()
        app.root.update()
        self.assertEqual(app.photo_meta_label.cget('text'), '1 / 1  ·  02_port_ori6.jpg  ·  80×160')
        self.assertIn('02_port_ori6.jpg', app.feedback_label.cget('text'))

    def test_clear_shortcut_and_clear_specific_folder_persist_and_sync_ui(self):
        dest_1 = self.base / '첫폴더'
        dest_2 = self.base / '둘폴더'
        dest_1.mkdir()
        dest_2.mkdir()

        app = self._new_app()
        app.set_shortcuts()
        popup = self._get_popup(app.root)
        app.wait_for_key(popup, 'undo_move', app.shortcut_key_labels['undo_move'])
        popup.focus_force()
        app.root.update()
        popup.event_generate('<KeyPress-z>', keysym='z')
        app.root.update()

        self.assertEqual(app.undo_button.cget('text'), '실행 취소 (z)')
        self.assertIn('z', app.history_label.cget('text'))

        app.clear_shortcut('undo_move', app.shortcut_key_labels['undo_move'])
        app.root.update()
        self.assertIsNone(app.shortcuts['undo_move'])
        self.assertEqual(app.shortcut_key_labels['undo_move'].cget('text'), '현재 단축키: 없음')
        self.assertFalse(app.root.bind_all('<KeyPress-z>'))
        saved = json.loads(Path(app.get_settings_path()).read_text(encoding='utf-8'))
        self.assertIsNone(saved['shortcuts']['undo_move'])
        self.assertEqual(app.undo_button.cget('text'), '실행 취소')
        app._close_shortcuts_popup(popup)
        app.root.update()

        app.destination_folders = {1: str(dest_1), 2: str(dest_2)}
        app.update_labels()
        app.select_specific_destination_folders()
        popup2 = next(w for w in app.root.winfo_children() if isinstance(w, tk.Toplevel))
        popup2.geometry('640x480+-2000+-2000')
        app.root.update()

        clear_buttons = [
            w for w in popup2.winfo_children()
            if isinstance(w, tk.Button) and w.cget('text') == '비우기'
        ]
        self.assertEqual(len(clear_buttons), 9)
        clear_buttons[0].invoke()
        app.root.update()

        self.assertNotIn(1, app.destination_folders)
        self.assertEqual(app.destination_folders.get(2), str(dest_2))
        saved2 = json.loads(Path(app.get_settings_path()).read_text(encoding='utf-8'))
        self.assertEqual(saved2['destination_folders'], {'2': str(dest_2)})
        self.assertEqual(app.dest_slot_widgets[1]['name'].cget('text'), '미지정')
        self.assertEqual(app.dest_slot_widgets[2]['name'].cget('text'), '둘폴더')

    def test_all_toolbar_buttons_reflect_assigned_and_cleared_shortcuts(self):
        dest_dir = self.base / '무대'
        dest_dir.mkdir()
        Image.new('RGB', (40, 20), 'red').save(self.source / 'sample.jpg', format='JPEG')

        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(dest_dir)}
        app.update_labels()
        app.load_photos()

        app.set_shortcuts()
        popup = self._get_popup(app.root)
        app.wait_for_key(popup, 'select_source_folder', app.shortcut_key_labels['select_source_folder'])
        app.capture_key(SimpleNamespace(keysym='o', char='o', widget=popup))
        app.wait_for_key(popup, 'toggle_sorting_mode', app.shortcut_key_labels['toggle_sorting_mode'])
        app.capture_key(SimpleNamespace(keysym='s', char='s', widget=popup))
        app.root.update()

        self.assertEqual(app.source_folder_button.cget('text'), '원본 폴더 (o)')
        self.assertEqual(app.sort_button.cget('text'), '분류 시작 (s)')

        app.toggle_sorting_mode()
        app.root.update()
        self.assertEqual(app.sort_button.cget('text'), '분류 중지 (s)')
        app.toggle_sorting_mode()
        app.root.update()
        self.assertEqual(app.sort_button.cget('text'), '분류 시작 (s)')

        # Reassigning 's' to undo_move removes hint from sort_button and displays on undo_button
        app.wait_for_key(popup, 'undo_move', app.shortcut_key_labels['undo_move'])
        app.capture_key(SimpleNamespace(keysym='s', char='s', widget=popup))
        app.root.update()
        self.assertEqual(app.sort_button.cget('text'), '분류 시작')
        self.assertEqual(app.undo_button.cget('text'), '실행 취소 (s)')

        # Clearing select_source_folder restores base button label
        app.clear_shortcut('select_source_folder', app.shortcut_key_labels['select_source_folder'])
        app.root.update()
        self.assertEqual(app.source_folder_button.cget('text'), '원본 폴더')

    def test_batch_selection_moved_into_destination_popup_and_syncs_labels_and_shortcut(self):
        sub1 = self.source / '무대'
        sub2 = self.source / '인물'
        sub1.mkdir()
        sub2.mkdir()

        app = self._new_app()
        app.source_folder = str(self.source)
        app.update_labels()
        app.root.update()

        self.assertFalse(hasattr(app, 'all_dest_button'))
        toolbar_button_texts = [
            w.cget('text')
            for w in app.button_frame.winfo_children()
            if isinstance(w, tk.Button)
        ]
        self.assertTrue(all('일괄 선택' not in text for text in toolbar_button_texts))

        app.set_shortcuts()
        popup_keys = self._get_popup(app.root)
        app.wait_for_key(
            popup_keys,
            'select_all_destination_folders',
            app.shortcut_key_labels['select_all_destination_folders'],
        )
        app.capture_key(SimpleNamespace(keysym='b', char='b', widget=popup_keys))
        app._close_shortcuts_popup(popup_keys)
        app.root.update()

        app.select_specific_destination_folders()
        popup_dest = app._dest_popup
        popup_dest.geometry('660x500+-2000+-2000')
        app.root.update()

        self.assertEqual(app._dest_batch_button.cget('text'), '순서대로 일괄 선택 (b)')
        footer_texts = [
            w.cget('text')
            for w in app._dest_batch_button.master.winfo_children()
            if isinstance(w, tk.Button)
        ]
        self.assertIn('모든 분류 폴더 초기화', footer_texts)
        self.assertIn('닫기', footer_texts)

        with patch('photo_sorter.filedialog.askdirectory', side_effect=[str(sub1), str(sub2), '']):
            app._dest_batch_button.invoke()
        app.root.update()

        self.assertEqual(app.destination_folders, {1: str(sub1), 2: str(sub2)})
        self.assertEqual(app._dest_folder_labels[0].cget('text'), f'분류 폴더 1: {sub1}')
        self.assertEqual(app._dest_folder_labels[1].cget('text'), f'분류 폴더 2: {sub2}')
        self.assertEqual(app._dest_folder_labels[2].cget('text'), '분류 폴더 3: 선택되지 않음')
        self.assertEqual(app.dest_slot_widgets[1]['name'].cget('text'), '무대')
        self.assertEqual(app.dest_slot_widgets[2]['name'].cget('text'), '인물')
        saved = json.loads(Path(app.get_settings_path()).read_text(encoding='utf-8'))
        self.assertEqual(saved['destination_folders'], {'1': str(sub1), '2': str(sub2)})

        with patch('photo_sorter.messagebox.showinfo') as mock_showinfo, \
             patch('photo_sorter.filedialog.askdirectory', side_effect=['']):
            app._dest_batch_button.invoke()
        app.root.update()

        self.assertEqual(app.destination_folders, {1: str(sub1), 2: str(sub2)})
        mock_showinfo.assert_not_called()
        self.assertIn('취소', app.feedback_label.cget('text'))

    def test_destination_directory_pickers_start_at_source_folder_and_batch_tracks_parent(self):
        sub_stage = self.source / '무대'
        sub_person = self.source / '인물'
        external = self.base / '외부'
        ext_a = external / 'A'
        ext_b = external / 'B'
        for folder in (sub_stage, sub_person, ext_a, ext_b):
            folder.mkdir(parents=True)

        app = self._new_app()
        app.source_folder = str(self.source)
        app.update_labels()
        app.root.update()

        with patch('photo_sorter.filedialog.askdirectory', return_value=str(sub_stage)) as mock_ask:
            app.select_destination_folder_slot(1)
        self.assertEqual(mock_ask.call_args.kwargs.get('initialdir'), str(self.source))

        app.select_specific_destination_folders()
        popup_dest = app._dest_popup
        popup_dest.geometry('660x500+-2000+-2000')
        app.root.update()

        with patch('photo_sorter.filedialog.askdirectory', return_value=str(sub_person)) as mock_ask:
            app.update_specific_folder(2, app._dest_folder_labels[1])
        self.assertEqual(mock_ask.call_args.kwargs.get('initialdir'), str(self.source))
        self.assertIs(mock_ask.call_args.kwargs.get('parent'), popup_dest)

        app._close_destination_popup(popup_dest)
        app.root.update()

        with patch('photo_sorter.filedialog.askdirectory', side_effect=[str(sub_stage), str(sub_person), '']) as mock_ask:
            app.function_map['select_all_destination_folders']()
        self.assertEqual(mock_ask.call_args_list[0].kwargs.get('initialdir'), str(self.source))
        self.assertEqual(mock_ask.call_args_list[1].kwargs.get('initialdir'), str(self.source))

        with patch('photo_sorter.filedialog.askdirectory', side_effect=[str(ext_a), str(ext_b), '']) as mock_ask:
            app.function_map['select_all_destination_folders']()
        self.assertEqual(mock_ask.call_args_list[0].kwargs.get('initialdir'), str(self.source))
        self.assertEqual(mock_ask.call_args_list[1].kwargs.get('initialdir'), str(external))

        with patch('photo_sorter.filedialog.askdirectory', return_value='') as mock_ask:
            app.select_source_folder()
        self.assertEqual(mock_ask.call_args.kwargs.get('title'), '원본 폴더 선택')
        self.assertEqual(mock_ask.call_args.kwargs.get('initialdir'), str(self.source.parent))

        for empty_or_missing in ('', str(self.base / 'missing_dir')):
            app.source_folder = empty_or_missing
            with patch('photo_sorter.filedialog.askdirectory', return_value='') as mock_ask:
                app.select_source_folder()
            self.assertNotIn('initialdir', mock_ask.call_args.kwargs)
            with patch('photo_sorter.filedialog.askdirectory', return_value='') as mock_ask:
                app.select_destination_folder_slot(3)
            self.assertNotIn('initialdir', mock_ask.call_args.kwargs)

        app.source_folder = ''
        with patch('photo_sorter.filedialog.askdirectory', side_effect=[str(ext_a), str(ext_b), '']) as mock_ask:
            app.select_all_destination_folders()
        self.assertNotIn('initialdir', mock_ask.call_args_list[0].kwargs)
        self.assertEqual(mock_ask.call_args_list[1].kwargs.get('initialdir'), str(external))

    def test_responsive_path_truncation_toolbar_wrap_and_dest_bar_reflow(self):
        long_nested = (
            self.base
            / 'very_long_event_archive_folder_name'
            / 'nested_day_one_session'
            / 'sub_gallery_alpha'
            / 'source_photos'
        )
        long_nested.mkdir(parents=True)
        Image.new('RGB', (40, 20), 'red').save(long_nested / 'sample_photo_file.jpg', format='JPEG')
        dest1 = self.base / '긴분류폴더이름테스트용'
        dest1.mkdir()

        app = self._new_app()
        app.source_folder = str(long_nested)
        app.destination_folders = {1: str(dest1)}
        app.load_photos()
        app.update_labels()

        app.root.geometry('1400x720+-2000+-2000')
        app.root.update()
        app._refresh_responsive_layout()
        app.root.update()

        self.assertEqual(int(app._toolbar_left.grid_info()['row']), 0)
        self.assertEqual(int(app._toolbar_right.grid_info()['row']), 0)
        self.assertEqual(app._dest_bar_cols, 9)
        self.assertEqual(int(app.dest_slot_widgets[6]['card'].grid_info()['row']), 0)
        wide_info_text = app.info_label.cget('text')
        self.assertIn(str(long_nested), wide_info_text)
        self.assertLessEqual(
            app.photo_meta_label.winfo_x() + app.photo_meta_label.winfo_width(),
            app.root.winfo_width(),
        )

        app.root.geometry('600x520+-2000+-2000')
        app.root.update()
        app._refresh_responsive_layout()
        app.root.update()

        self.assertEqual(int(app._toolbar_left.grid_info()['row']), 0)
        self.assertEqual(int(app._toolbar_right.grid_info()['row']), 1)
        self.assertEqual(app._dest_bar_cols, 5)
        self.assertEqual(int(app.dest_slot_widgets[5]['card'].grid_info()['row']), 0)
        self.assertEqual(int(app.dest_slot_widgets[6]['card'].grid_info()['row']), 1)
        self.assertEqual(int(app.dest_slot_widgets[6]['card'].grid_info()['column']), 0)
        narrow_info_text = app.info_label.cget('text')
        self.assertGreater(len(wide_info_text), len(narrow_info_text))
        self.assertLessEqual(
            app.photo_meta_label.winfo_x() + app.photo_meta_label.winfo_width(),
            app.root.winfo_width(),
        )
        self.assertLessEqual(
            app.history_label.winfo_x() + app.history_label.winfo_width(),
            app.root.winfo_width(),
        )

    def test_destination_popup_long_path_does_not_clip_action_buttons(self):
        very_long_dest = self.base / ('folder_segment_' * 6 + 'end') / 'final_target'
        very_long_dest.mkdir(parents=True)

        app = self._new_app()
        app.destination_folders = {1: str(very_long_dest)}
        app.update_labels()
        app.select_specific_destination_folders()
        popup = app._dest_popup
        popup.geometry('560x500+-2000+-2000')
        app.root.update()
        app._refresh_dest_popup_labels()
        app.root.update()

        label_text = app._dest_folder_labels[0].cget('text')
        self.assertIn('...', label_text)
        self.assertTrue(label_text.endswith('final_target'))
        popup_width = popup.winfo_width()
        row_buttons = [
            w for w in popup.winfo_children()
            if isinstance(w, tk.Button) and w.cget('text') in ('선택', '비우기')
        ]
        self.assertEqual(len(row_buttons), 18)
        for btn in row_buttons:
            self.assertGreaterEqual(btn.winfo_x(), 0)
            self.assertLessEqual(btn.winfo_x() + btn.winfo_width(), popup_width)

    def test_source_folder_reselect_starts_at_parent_and_clears_self_overlap(self):
        dest_stage = self.base / '무대'
        dest_keep = self.base / '인물'
        dest_stage.mkdir()
        dest_keep.mkdir()
        Image.new('RGB', (40, 20), 'red').save(dest_stage / 'stage.jpg', format='JPEG')

        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(dest_stage), 2: str(dest_keep)}
        app.update_labels()
        app.root.update()

        with patch('photo_sorter.filedialog.askdirectory', return_value=str(dest_stage)) as mock_ask:
            app.select_source_folder()
        app.root.update()

        self.assertEqual(mock_ask.call_args.kwargs.get('initialdir'), str(self.base))
        self.assertEqual(app.source_folder, str(dest_stage))
        self.assertNotIn(1, app.destination_folders)
        self.assertEqual(app.destination_folders, {2: str(dest_keep)})
        self.assertEqual(app.photo_list, ['stage.jpg'])
        saved = json.loads(Path(app.get_settings_path()).read_text(encoding='utf-8'))
        self.assertEqual(saved['source_folder'], str(dest_stage))
        self.assertEqual(saved['destination_folders'], {'2': str(dest_keep)})

    def test_folder_presets_dynamic_crud_persistence_and_apply_creates_or_reuses(self):
        existing_stage = self.source / '무대'
        existing_stage.mkdir()
        kept_photo = existing_stage / 'already_here.jpg'
        Image.new('RGB', (20, 20), 'blue').save(kept_photo, format='JPEG')
        old_dest = self.base / '이전폴더'
        old_dest.mkdir()

        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {9: str(old_dest)}
        app.update_labels()

        # Initially 0 presets -> presets popup shows 0 Apply buttons
        app.open_presets_popup()
        preset_popup = app._preset_popup
        preset_popup.geometry('580x280+-2000+-2000')
        app.root.update()
        self.assertEqual(len(app.folder_presets), 0)

        def find_widgets(widget, cls):
            found = []
            for child in widget.winfo_children():
                if isinstance(child, cls):
                    found.append(child)
                found.extend(find_widgets(child, cls))
            return found

        self.assertEqual(
            [b for b in find_widgets(preset_popup, tk.Button) if b.cget('text') == '적용'],
            [],
        )

        # Add preset via editor UI
        add_btn = next(b for b in find_widgets(preset_popup, tk.Button) if b.cget('text') == '+ 프리셋 추가')
        add_btn.invoke()
        app.root.update()
        editor = app._preset_editor_popup
        editor.geometry('450x300+-2000+-2000')
        app.root.update()

        entry = next(w for w in find_widgets(editor, tk.Entry))
        text_box = next(w for w in find_widgets(editor, tk.Text))
        entry.insert(0, '행사 기본')
        text_box.insert('1.0', '무대, 인물, 단체')
        save_btn = next(b for b in find_widgets(editor, tk.Button) if b.cget('text') == '저장')
        save_btn.invoke()
        app.root.update()

        self.assertEqual(len(app.folder_presets), 1)
        self.assertEqual(app.folder_presets[0], {'name': '행사 기본', 'folders': ['무대', '인물', '단체']})

        # Add 8 more -> reaches cap of 9 and disables + button
        for idx in range(2, 10):
            app.folder_presets.append({'name': f'프리셋{idx}', 'folders': [f'폴더{idx}']})
        app.save_settings()
        app._close_presets_popup(preset_popup, app.root)
        app.root.update()

        app.open_presets_popup()
        preset_popup2 = app._preset_popup
        preset_popup2.geometry('580x500+-2000+-2000')
        app.root.update()
        add_btn2 = next(b for b in find_widgets(preset_popup2, tk.Button) if b.cget('text') == '+ 프리셋 추가')
        self.assertEqual(str(add_btn2.cget('state')), 'disabled')
        self.assertEqual(
            len([b for b in find_widgets(preset_popup2, tk.Button) if b.cget('text') == '적용']),
            9,
        )

        # Press digit '1' on presets popup to apply preset 0 (reuses 무대, creates 인물 & 단체)
        preset_popup2.focus_force()
        app.root.update()
        preset_popup2.event_generate('<KeyPress-1>', keysym='1')
        app.root.update()

        self.assertIsNone(app._preset_popup)
        self.assertTrue((self.source / '무대').is_dir())
        self.assertTrue(kept_photo.exists())
        self.assertTrue((self.source / '인물').is_dir())
        self.assertTrue((self.source / '단체').is_dir())
        self.assertEqual(
            app.destination_folders,
            {
                1: str(self.source / '무대'),
                2: str(self.source / '인물'),
                3: str(self.source / '단체'),
            },
        )
        self.assertNotIn(9, app.destination_folders)

        # File name collision aborts preset creation cleanly without changing destination_folders
        (self.source / '충돌파일').write_text('not a dir', encoding='utf-8')
        app.folder_presets.append({'name': 'dummy', 'folders': ['x']})  # should sanitize away beyond 9
        app.folder_presets[1] = {'name': '충돌테스트', 'folders': ['정상새폴더', '충돌파일']}
        app.save_settings()
        self.assertFalse(app.apply_folder_preset(1))
        self.assertEqual(
            app.destination_folders,
            {
                1: str(self.source / '무대'),
                2: str(self.source / '인물'),
                3: str(self.source / '단체'),
            },
        )
        self.close_root(app.root)

        # Persistence across restart
        restarted = self._new_app()
        self.assertEqual(len(restarted.folder_presets), 9)
        self.assertEqual(restarted.folder_presets[0], {'name': '행사 기본', 'folders': ['무대', '인물', '단체']})

    def test_resort_keyboard_picker_confirm_modal_modes_and_workspace_restore(self):
        dest_stage = self.base / '무대'
        dest_person = self.base / '인물'
        dest_extra = self.base / '기타'
        for folder in (dest_stage, dest_person, dest_extra):
            folder.mkdir()
        root_photo = self.source / 'root_sample.jpg'
        person_photo = dest_person / 'person_01.jpg'
        stage_photo = dest_stage / 'stage_01.jpg'
        Image.new('RGB', (40, 20), 'red').save(root_photo, format='JPEG')
        Image.new('RGB', (40, 20), 'green').save(person_photo, format='JPEG')
        Image.new('RGB', (40, 20), 'blue').save(stage_photo, format='JPEG')

        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(dest_stage), 2: str(dest_person), 3: str(dest_extra)}
        app.folder_presets = [{'name': '베스트 선별', 'folders': ['베스트', '보류']}]
        app.load_photos()
        app.update_labels()
        app.root.update()

        # Assign 'r' shortcut to resort_folder and activate sorting mode to verify modal digit isolation
        app.set_shortcuts()
        key_popup = self._get_popup(app.root)
        app.wait_for_key(key_popup, 'resort_folder', app.shortcut_key_labels['resort_folder'])
        app.capture_key(SimpleNamespace(keysym='r', char='r', widget=key_popup))
        app._close_shortcuts_popup(key_popup)
        app.root.update()

        app.toggle_sorting_mode()
        app.root.focus_force()
        app.root.update()

        # Press 'r' -> opens Re-sort Picker, press '2' -> opens Confirm Modal for [2] 인물
        app.root.event_generate('<KeyPress-r>', keysym='r')
        app.root.update()
        picker = app._resort_popup
        self.assertIsNotNone(picker)
        picker.geometry('500x280+-2000+-2000')
        picker.focus_force()
        app.root.update()
        picker.event_generate('<KeyPress-2>', keysym='2')
        app.root.update()

        self.assertIsNone(app._resort_popup)
        confirm = app._resort_confirm_popup
        self.assertIsNotNone(confirm)
        confirm.geometry('540x320+-2000+-2000')
        confirm.focus_force()
        app.root.update()

        # Navigate arrows + Esc cancels cleanly WITHOUT moving root_sample.jpg
        self.assertEqual(app._resort_confirm_selected_index, 0)
        confirm.event_generate('<KeyPress-Right>', keysym='Right')
        app.root.update()
        self.assertEqual(app._resort_confirm_selected_index, 1)
        confirm.event_generate('<KeyPress-Escape>', keysym='Escape')
        app.root.update()
        self.assertIsNone(app._resort_confirm_popup)
        self.assertTrue(root_photo.exists())
        self.assertEqual(app.source_folder, str(self.source))

        # Mode [1] 'keep': enter confirm via right-click handler, stay with arrows+Return -> clears [2] 인물, keeps [1] & [3]
        app.on_destination_slot_right_click(2)
        app.root.update()
        confirm = app._resort_confirm_popup
        confirm.geometry('540x320+-2000+-2000')
        confirm.focus_force()
        app.root.update()
        confirm.event_generate('<KeyPress-Return>', keysym='Return')
        app.root.update()

        self.assertFalse(app.is_sorting_mode)
        self.assertEqual(app.source_folder, str(dest_person))
        self.assertEqual(app.photo_list, ['person_01.jpg'])
        self.assertEqual(app.destination_folders, {1: str(dest_stage), 3: str(dest_extra)})
        self.assertTrue(root_photo.exists())

        # Recovery [0] via Re-sort Picker restores original workspace
        app.open_resort_picker()
        picker2 = app._resort_popup
        picker2.geometry('500x300+-2000+-2000')
        picker2.focus_force()
        app.root.update()
        picker2.event_generate('<KeyPress-0>', keysym='0')
        app.root.update()
        self.assertEqual(app.source_folder, str(self.source))
        self.assertEqual(app.destination_folders, {1: str(dest_stage), 2: str(dest_person), 3: str(dest_extra)})

        # Mode [2] 'reset_preset' (2-1): navigate Right once + space -> clears slots & opens presets popup -> press '1'
        app.on_destination_slot_right_click(1)
        app.root.update()
        confirm2 = app._resort_confirm_popup
        confirm2.geometry('540x320+-2000+-2000')
        confirm2.focus_force()
        app.root.update()
        confirm2.event_generate('<KeyPress-Right>', keysym='Right')
        confirm2.event_generate('<KeyPress-space>', keysym='space')
        app.root.update()

        self.assertEqual(app.source_folder, str(dest_stage))
        self.assertEqual(app.destination_folders, {})
        preset_sel = app._preset_popup
        self.assertIsNotNone(preset_sel)
        preset_sel.geometry('580x280+-2000+-2000')
        preset_sel.focus_force()
        app.root.update()
        preset_sel.event_generate('<KeyPress-1>', keysym='1')
        app.root.update()

        self.assertTrue((dest_stage / '베스트').is_dir())
        self.assertTrue((dest_stage / '보류').is_dir())
        self.assertEqual(
            app.destination_folders,
            {1: str(dest_stage / '베스트'), 2: str(dest_stage / '보류')},
        )

        # Mode [3] 'reset_settings' (2-2): restore back first, then pick [1] with '3' -> clears slots & opens dest settings popup
        app.restore_previous_workspace()
        app.root.update()
        app.on_destination_slot_right_click(1)
        app.root.update()
        confirm3 = app._resort_confirm_popup
        confirm3.geometry('540x320+-2000+-2000')
        confirm3.focus_force()
        app.root.update()
        confirm3.event_generate('<KeyPress-3>', keysym='3')
        app.root.update()

        self.assertEqual(app.source_folder, str(dest_stage))
        self.assertEqual(app.destination_folders, {})
        self.assertIsNotNone(app._dest_popup)
        app._dest_popup.geometry('700x500+-2000+-2000')
        app.root.update()

    def test_middle_click_clear_and_reset_warning_modals_cancel_on_escape(self):
        d1 = self.base / '무대'
        d2 = self.base / '인물'
        d1.mkdir()
        d2.mkdir()
        sample = self.source / 'sample.jpg'
        Image.new('RGB', (40, 20), 'red').save(sample, format='JPEG')

        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(d1), 2: str(d2)}
        app.load_photos()
        app.update_labels()
        app.toggle_sorting_mode()
        app.root.update()

        # Middle-click slot 2 -> warning confirmation modal opens (default cancel); ESC cancels without clearing
        app.on_destination_slot_middle_click(2)
        app.root.update()
        confirm = app._confirm_popup
        self.assertIsNotNone(confirm)
        self.assertEqual(app._confirm_selected_index, 0)
        confirm.geometry('480x185+-2000+-2000')
        confirm.focus_force()
        app.root.update()
        confirm.event_generate('<KeyPress-Escape>', keysym='Escape')
        app.root.update()

        self.assertIsNone(app._confirm_popup)
        self.assertEqual(app.destination_folders, {1: str(d1), 2: str(d2)})
        self.assertTrue(sample.exists())

        # Middle-click slot 2 again -> Right moves selection to confirm, Return disconnects slot 2
        app.on_destination_slot_middle_click(2)
        app.root.update()
        confirm2 = app._confirm_popup
        confirm2.geometry('480x185+-2000+-2000')
        confirm2.focus_force()
        app.root.update()
        confirm2.event_generate('<KeyPress-Right>', keysym='Right')
        self.assertEqual(app._confirm_selected_index, 1)
        confirm2.event_generate('<KeyPress-Return>', keysym='Return')
        app.root.update()

        self.assertIsNone(app._confirm_popup)
        self.assertEqual(app.destination_folders, {1: str(d1)})
        self.assertEqual(app.dest_slot_widgets[2]['name'].cget('text'), '미지정')
        saved = json.loads(Path(app.get_settings_path()).read_text(encoding='utf-8'))
        self.assertEqual(saved['destination_folders'], {'1': str(d1)})

        # Middle-clicking empty slot 2 does not open modal
        app.on_destination_slot_middle_click(2)
        app.root.update()
        self.assertIsNone(app._confirm_popup)
        self.assertIn('비어', app.feedback_label.cget('text'))

        # Destination popup '모든 분류 폴더 초기화' also supports ESC cancel and Right+Space confirm
        app.select_specific_destination_folders()
        dest_popup = app._dest_popup
        dest_popup.geometry('700x500+-2000+-2000')
        app.root.update()

        def find_reset_btn(widget):
            for child in widget.winfo_children():
                if isinstance(child, tk.Button) and child.cget('text') == '모든 분류 폴더 초기화':
                    return child
                nested = find_reset_btn(child)
                if nested is not None:
                    return nested
            return None

        reset_btn = find_reset_btn(dest_popup)
        self.assertIsNotNone(reset_btn)
        reset_btn.invoke()
        app.root.update()
        reset_confirm = app._confirm_popup
        self.assertIsNotNone(reset_confirm)
        reset_confirm.geometry('480x185+-2000+-2000')
        reset_confirm.focus_force()
        app.root.update()
        reset_confirm.event_generate('<KeyPress-Escape>', keysym='Escape')
        app.root.update()

        self.assertIsNone(app._confirm_popup)
        self.assertEqual(app.destination_folders, {1: str(d1)})
        self.assertTrue(dest_popup.winfo_exists())

        reset_btn.invoke()
        app.root.update()
        reset_confirm2 = app._confirm_popup
        reset_confirm2.geometry('480x185+-2000+-2000')
        reset_confirm2.focus_force()
        app.root.update()
        reset_confirm2.event_generate('<KeyPress-Right>', keysym='Right')
        reset_confirm2.event_generate('<KeyPress-space>', keysym='space')
        app.root.update()

        self.assertEqual(app.destination_folders, {})
        self.assertFalse(app.is_sorting_mode)
        self.assertEqual(app._dest_folder_labels[0].cget('text'), '분류 폴더 1: 선택되지 않음')
        saved2 = json.loads(Path(app.get_settings_path()).read_text(encoding='utf-8'))
        self.assertEqual(saved2['destination_folders'], {})


class DesktopConventionsAndReliabilityTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        base = Path(workspace.name)
        self.base = base
        self.appdata = base / 'settings'
        self.source = base / 'source'
        self.dest = base / 'dest'
        self.source.mkdir()
        self.dest.mkdir()

        self.enterContext(patch.dict(os.environ, {'APPDATA': str(self.appdata)}))
        self.errors = self.enterContext(patch('photo_sorter.messagebox.showerror'))
        self.infos = self.enterContext(patch('photo_sorter.messagebox.showinfo'))
        self.warnings = self.enterContext(patch('photo_sorter.messagebox.showwarning'))

    @staticmethod
    def close_root(root):
        try:
            exists = root.winfo_exists()
        except tk.TclError:
            exists = False
        if not exists:
            return
        root.unbind('<Configure>')
        for callback in root.tk.splitlist(root.tk.call('after', 'info')):
            root.after_cancel(callback)
        root.destroy()

    def _new_app(self, geometry='1080x720+-2000+-2000'):
        root = tk.Tk()
        self.addCleanup(self.close_root, root)
        root.geometry(geometry)
        root.update_idletasks()
        return PhotoSorterApp(root)

    def test_settings_atomic_save_and_corrupt_json_backup_recovery(self):
        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(self.dest)}
        self.assertTrue(app.save_settings())
        settings_dir = Path(app.get_settings_path()).parent
        self.assertEqual(list(settings_dir.glob('*.tmp')), [])
        self.close_root(app.root)

        # Corrupt JSON should back up and recover cleanly without startup crash
        settings_path = Path(app.get_settings_path())
        settings_path.write_text('{corrupted json', encoding='utf-8')
        recovered = self._new_app()
        self.assertEqual(recovered.source_folder, '')
        self.assertEqual(recovered.destination_folders, {})
        self.assertEqual(recovered.folder_presets, [])
        self.assertTrue(list(settings_dir.glob('settings.json.corrupt.*.bak')))
        self.assertIn('복구', recovered.feedback_label.cget('text'))
        self.close_root(recovered.root)

        # Non-directory paths, bad slot keys, self-overlap, and invalid sort option are sanitized
        not_a_dir = self.base / 'regular_file.txt'
        not_a_dir.write_text('file', encoding='utf-8')
        bad_schema = {
            'source_folder': str(self.source),
            'destination_folders': {
                'bad': str(self.dest),
                '10': str(self.dest),
                '1': str(not_a_dir),
                '2': str(self.source),
                '3': str(self.dest),
            },
            'selected_sort_option': '없는정렬기준',
        }
        settings_path.write_text(json.dumps(bad_schema, ensure_ascii=False), encoding='utf-8')
        sanitized = self._new_app()
        self.assertEqual(sanitized.destination_folders, {3: str(self.dest)})
        self.assertEqual(sanitized.selected_sort_option.get(), sanitized.sort_options[0])

    def test_exif_taken_date_closes_file_handle_and_parses_variants(self):
        from PIL import ExifTags

        p_new = self.source / 'b_newer.jpg'
        p_old = self.source / 'a_older.jpg'

        exif_old = Image.Exif()
        exif_old.get_ifd(ExifTags.IFD.Exif)[36867] = '2023:05:01 08:30:00\x00'
        Image.new('RGB', (20, 20), 'red').save(p_old, format='JPEG', exif=exif_old.tobytes())

        exif_new = Image.Exif()
        exif_new.get_ifd(ExifTags.IFD.Exif)[36868] = '2024-06-15 19:45:10'
        Image.new('RGB', (20, 20), 'blue').save(p_new, format='JPEG', exif=exif_new.tobytes())

        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(self.dest)}
        app.selected_sort_option.set('촬영 날짜 내림차순')
        app.load_photos()
        self.assertEqual(app.photo_list, ['b_newer.jpg', 'a_older.jpg'])

        # File handle from EXIF scan must be closed so Windows immediate move succeeds
        app.move_photo(1)
        app.root.update()
        self.assertFalse(p_new.exists())
        self.assertTrue((self.dest / 'b_newer.jpg').exists())

    def test_natural_filename_sorting_extensions_and_sort_option_persistence(self):
        for name in ('IMG_10.jpg', 'IMG_2.jpg', 'img_1.jfif', 'B_02.tif', '.hidden.jpg'):
            if name.endswith('.tif') or name.endswith('.jpg') or name.endswith('.jfif'):
                fmt = 'TIFF' if name.endswith('.tif') else 'JPEG'
                Image.new('RGB', (16, 16), 'green').save(self.source / name, format=fmt)

        app = self._new_app()
        app.source_folder = str(self.source)
        app.load_photos()
        self.assertEqual(app.photo_list, ['B_02.tif', 'img_1.jfif', 'IMG_2.jpg', 'IMG_10.jpg'])

        app.selected_sort_option.set('파일 이름 내림차순')
        app.on_sort_option_changed()
        self.assertEqual(app.photo_list, ['IMG_10.jpg', 'IMG_2.jpg', 'img_1.jfif', 'B_02.tif'])
        saved = json.loads(Path(app.get_settings_path()).read_text(encoding='utf-8'))
        self.assertEqual(saved['selected_sort_option'], '파일 이름 내림차순')

    def test_display_photo_iterative_skip_corrupt_files_and_cmyk_conversion(self):
        # >1000 corrupt files exceeds Python recursion depth if display_photo recursed
        for idx in range(1, 1051):
            (self.source / f'bad_{idx:04d}.jpg').write_bytes(b'not-an-image' if idx % 2 else b'')
        valid_cmyk = self.source / 'zz_valid_cmyk.jpg'
        Image.new('CMYK', (60, 40), (0, 255, 255, 0)).save(valid_cmyk, format='JPEG')

        app = self._new_app()
        app.source_folder = str(self.source)
        app.load_photos()
        self.assertEqual(app.current_photo_index, 1050)
        self.assertEqual(app.current_photo_dimensions, (60, 40))
        self.assertIsNotNone(app.photo_image)
        self.assertEqual(self.errors.call_count, 0)

        # When all remaining images are corrupt, sorting mode stops with a single error dialog
        valid_cmyk.unlink()
        app.is_sorting_mode = True
        app.load_photos()
        self.assertFalse(app.is_sorting_mode)
        self.assertIsNone(app.photo_image)
        self.assertEqual(self.errors.call_count, 1)

    def test_self_destination_rejected_and_missing_folder_guards(self):
        other_dest = self.base / 'other_dest'
        other_dest.mkdir()
        sample = self.source / 'sample.png'
        Image.new('RGB', (20, 20), 'red').save(sample)

        app = self._new_app()
        app.source_folder = str(self.source)
        app.load_photos()

        with patch('photo_sorter.filedialog.askdirectory', return_value=str(self.source)):
            app.select_destination_folder_slot(1)
        self.assertEqual(app.destination_folders, {})
        self.assertEqual(self.warnings.call_count, 1)

        with patch('photo_sorter.filedialog.askdirectory', side_effect=[str(self.source), str(other_dest), '']):
            app.select_all_destination_folders()
        self.assertEqual(app.destination_folders, {2: str(other_dest)})
        self.assertEqual(self.warnings.call_count, 2)

        app.select_specific_destination_folders()
        dest_popup = app._dest_popup
        dest_popup.geometry('700x500+-2000+-2000')
        with patch('photo_sorter.filedialog.askdirectory', return_value=str(self.source)):
            app.update_specific_folder(1, app._dest_folder_labels[0])
        self.assertNotIn(1, app.destination_folders)
        self.assertEqual(self.warnings.call_count, 3)
        app._close_destination_popup(dest_popup)

        # Deleted destination folder fails move cleanly without popping photo_list
        other_dest.rmdir()
        app.move_photo(2)
        self.assertEqual(self.errors.call_count, 1)
        self.assertTrue(sample.exists())
        self.assertEqual(app.move_history, [])

        # undo_move when source_folder was cleared restores file on disk without bad realpath('')
        self.dest.mkdir(exist_ok=True)
        app.destination_folders = {1: str(self.dest)}
        app.move_photo(1)
        app.source_folder = ''
        app.photo_list = []
        app.undo_move()
        self.assertTrue(sample.exists())
        self.assertEqual(app.photo_list, [])

    def test_modal_blocks_shortcuts_ctrl_alt_ignored_numlock_allowed(self):
        app = self._new_app()
        calls = []
        app.function_map['toggle_sorting_mode'] = lambda: calls.append('toggle')

        # Windows Tk state=0x0008 (NumLock) allows bare shortcut; Ctrl (0x0004) and Alt (0x20000) block it
        app.execute_shortcut(SimpleNamespace(state=0x0008), 'toggle_sorting_mode')
        app.execute_shortcut(SimpleNamespace(state=0x0004), 'toggle_sorting_mode')
        app.execute_shortcut(SimpleNamespace(state=0x20000), 'toggle_sorting_mode')
        self.assertEqual(calls, ['toggle'])

        # Open _dest_popup and _shortcut_popup both block global shortcuts
        app.select_specific_destination_folders()
        app._dest_popup.geometry('700x500+-2000+-2000')
        self.assertTrue(app._has_active_modal())
        self.assertEqual(app.execute_shortcut(SimpleNamespace(state=0), 'toggle_sorting_mode'), 'break')
        app._close_destination_popup(app._dest_popup)

        app.set_shortcuts()
        app._shortcut_popup.geometry('520x380+-2000+-2000')
        self.assertTrue(app._has_active_modal())
        self.assertEqual(app.execute_shortcut(SimpleNamespace(state=0), 'toggle_sorting_mode'), 'break')
        app._close_shortcuts_popup(app._shortcut_popup)
        self.assertEqual(calls, ['toggle'])

    def test_builtin_ctrl_z_f5_esc_exit_sorting_and_numpad_classification(self):
        p1 = self.source / '01_first.png'
        Image.new('RGB', (20, 20), 'red').save(p1)

        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(self.dest)}
        app.load_photos()
        app.toggle_sorting_mode()

        # Numpad KP_1 classifies photo when sorting
        app.handle_keypress(SimpleNamespace(keysym='KP_1', char='', keycode=97, state=0))
        self.assertFalse(p1.exists())
        self.assertTrue((self.dest / '01_first.png').exists())

        # Built-in Ctrl+Z undoes even when custom undo_move shortcut is None
        self.assertIsNone(app.shortcuts['undo_move'])
        app.handle_keypress(SimpleNamespace(keysym='z', char='\x1a', keycode=90, state=0x0004))
        self.assertTrue(p1.exists())
        self.assertFalse((self.dest / '01_first.png').exists())

        # Also assigning 'z' to undo_move still executes undo ONCE on Ctrl+Z (Korean IME & real event)
        orig_undo = app.undo_move
        app.shortcuts['undo_move'] = 'z'
        app._bind_shortcut('undo_move', 'z')
        app.toggle_sorting_mode()
        app.handle_keypress(SimpleNamespace(keysym='KP_1', char='', keycode=97, state=0))
        app.toggle_sorting_mode()
        with patch.object(app, 'undo_move', wraps=orig_undo) as spy_undo:
            app.function_map['undo_move'] = spy_undo
            app.handle_keypress(SimpleNamespace(keysym='??', char='', keycode=90, state=0x0004))
            self.assertEqual(spy_undo.call_count, 1)
        self.assertTrue(p1.exists())

        app.toggle_sorting_mode()
        app.handle_keypress(SimpleNamespace(keysym='KP_1', char='', keycode=97, state=0))
        app.toggle_sorting_mode()
        with patch.object(app, 'undo_move', wraps=orig_undo) as spy_undo2:
            app.function_map['undo_move'] = spy_undo2
            app.root.focus_force()
            app.root.update()
            app.root.event_generate('<Control-KeyPress-z>', keysym='z', state=0x0004)
            app.root.update()
            self.assertEqual(spy_undo2.call_count, 1)
        self.assertTrue(p1.exists())
        app.function_map['undo_move'] = orig_undo

        # F5 refreshes current folder while keeping selected file
        p2 = self.source / '02_second.png'
        Image.new('RGB', (20, 20), 'blue').save(p2)
        app.handle_keypress(SimpleNamespace(keysym='F5', char='', keycode=116, state=0))
        self.assertEqual(app.photo_list, ['01_first.png', '02_second.png'])
        self.assertEqual(app.current_photo_index, 0)

        # Esc on main window exits sorting mode cleanly
        if not app.is_sorting_mode:
            app.toggle_sorting_mode()
        self.assertTrue(app.is_sorting_mode)
        app.handle_keypress(SimpleNamespace(keysym='Escape', char='\x1b', state=0))
        self.assertFalse(app.is_sorting_mode)

    def test_popup_centering_window_geometry_clamping_preset_editor_keys_and_cleanup(self):
        # Off-screen saved geometry is clamped safely within virtual desktop bounds
        settings_path = self.appdata / 'PhotoSorter' / 'settings.json'
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(
            json.dumps({'window_geometry': '900x580+99999+99999', 'window_state': 'normal'}),
            encoding='utf-8',
        )
        root = tk.Tk()
        self.addCleanup(self.close_root, root)
        root.withdraw()
        app_withdrawn = PhotoSorterApp(root)
        restored = app_withdrawn._compute_restored_window_geometry('900x580+99999+99999')
        self.assertIsNotNone(restored)
        rw, rh, rx, ry = restored
        self.assertEqual((rw, rh), (900, 580))
        self.assertLess(rx, 99999)
        self.assertLess(ry, 99999)
        self.assertEqual(app_withdrawn._saved_window_geometry, f'{rw}x{rh}{rx:+d}{ry:+d}')
        self.close_root(root)

        # Use mapped off-screen app for tooltip pruning + preset editor keyboard tests
        app = self._new_app()

        # Tooltip pruning: repeatedly opening/closing destination popup prunes dead entries
        base_tips = len(app._tooltips)
        for _ in range(3):
            app.select_specific_destination_folders()
            dp = app._dest_popup
            dp.geometry('700x500+-2000+-2000')
            app.root.update()
            app._close_destination_popup(dp)
            app.root.update()
        self.assertEqual(len(app._tooltips), base_tips + 9)

        # Preset editor Enter moves focus to Text, Ctrl+Enter saves immediately without inserting newline
        app.open_presets_popup()
        preset_popup = app._preset_popup
        preset_popup.geometry('580x320+-2000+-2000')
        app._open_preset_editor(preset_popup)
        editor = app._preset_editor_popup
        editor.geometry('450x300+-2000+-2000')
        app.root.update()

        entry = next(w for w in editor.winfo_children() if isinstance(w, tk.Entry))
        text_box = next(w for w in editor.winfo_children() if isinstance(w, tk.Text))
        entry.insert(0, '키보드프리셋')
        entry.focus_force()
        app.root.update()
        entry.event_generate('<KeyPress-Return>', keysym='Return')
        app.root.update()
        self.assertEqual(editor.focus_get(), text_box)
        text_box.insert('1.0', '하나, 둘')
        text_box.event_generate('<Control-Return>', keysym='Return')
        app.root.update()
        self.assertIsNone(app._preset_editor_popup)
        self.assertEqual(app.folder_presets, [{'name': '키보드프리셋', 'folders': ['하나', '둘']}])
        app._close_presets_popup(preset_popup, app.root)

        # Popup centering over an on-screen owner positions child inside owner bounds
        if settings_path.exists():
            settings_path.unlink()
        center_root = tk.Tk()
        self.addCleanup(self.close_root, center_root)
        center_root.geometry('900x600+120+80')
        center_root.update()
        center_app = PhotoSorterApp(center_root)
        center_root.update_idletasks()
        ox = center_root.winfo_rootx()
        oy = center_root.winfo_rooty()
        ow = center_root.winfo_width()
        oh = center_root.winfo_height()
        center_app.set_shortcuts()
        sc_popup = center_app._shortcut_popup
        center_root.update_idletasks()
        geom_match = PhotoSorterApp._GEOMETRY_RE.match(sc_popup.geometry())
        self.assertIsNotNone(geom_match)
        pw, ph, px, py = (int(g) for g in geom_match.groups())
        self.assertGreaterEqual(px, ox)
        self.assertGreaterEqual(py, oy)
        self.assertLessEqual(px + pw, ox + ow)
        self.assertLessEqual(py + ph, oy + oh)
        center_app._close_shortcuts_popup(sc_popup)

        # on_closing survives OSError from save_settings and destroys root cleanly
        center_app.resize_job = center_app.root.after(5000, lambda: None)
        with patch.object(center_app, 'save_settings', side_effect=OSError('disk full')):
            center_app.on_closing()
        try:
            still_exists = bool(center_root.winfo_exists())
        except tk.TclError:
            still_exists = False
        self.assertFalse(still_exists)


class HoldToPeekComparisonTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        base = Path(workspace.name)
        self.base = base
        self.appdata = base / 'settings'
        self.source = base / 'source'
        self.dest_stage = base / '무대'
        self.source.mkdir()
        self.dest_stage.mkdir()

        self.enterContext(patch.dict(os.environ, {'APPDATA': str(self.appdata)}))
        self.errors = self.enterContext(patch('photo_sorter.messagebox.showerror'))
        self.infos = self.enterContext(patch('photo_sorter.messagebox.showinfo'))
        self.warnings = self.enterContext(patch('photo_sorter.messagebox.showwarning'))

    @staticmethod
    def close_root(root):
        try:
            exists = root.winfo_exists()
        except tk.TclError:
            exists = False
        if not exists:
            return
        root.unbind('<Configure>')
        for callback in root.tk.splitlist(root.tk.call('after', 'info')):
            root.after_cancel(callback)
        root.destroy()

    def _new_app(self):
        root = tk.Tk()
        self.addCleanup(self.close_root, root)
        root.geometry('1080x720+-2000+-2000')
        root.update_idletasks()
        return PhotoSorterApp(root)

    def test_hold_left_and_right_peek_prev_and_next_without_mutating_files_or_index(self):
        p1 = self.source / '01.jpg'
        p2 = self.source / '02.jpg'
        p3 = self.source / '03.jpg'
        Image.new('RGB', (40, 20), 'red').save(p1, format='JPEG')
        Image.new('RGB', (60, 30), 'green').save(p2, format='JPEG')
        Image.new('RGB', (80, 40), 'blue').save(p3, format='JPEG')

        app = self._new_app()
        app.source_folder = str(self.source)
        app.destination_folders = {1: str(self.dest_stage)}
        app.load_photos()
        app.toggle_sorting_mode()

        # Left with empty move_history shows feedback without entering peek
        app.handle_keypress(SimpleNamespace(keysym='Left', char='', keycode=37, state=0))
        self.assertIsNone(app._peek_mode)
        self.assertEqual(app.mode_badge.cget('text'), '분류 중')

        # Move 01.jpg to slot 1 ([1] 무대); current becomes 02.jpg
        app.move_photo(1)
        app.root.update()
        self.assertEqual(app.photo_list, ['02.jpg', '03.jpg'])
        self.assertEqual(app.current_photo_index, 0)
        self.assertEqual(app.current_photo_dimensions, (60, 30))

        # Hold Left -> peeks 01.jpg in [1] 무대; auto-repeat & release hit cache with single decode total
        with patch('photo_sorter.Image.open', wraps=Image.open) as mock_open:
            app.handle_keypress(SimpleNamespace(keysym='Left', char='', keycode=37, state=0))
            app.handle_keypress(SimpleNamespace(keysym='Left', char='', keycode=37, state=0))
            self.assertEqual(app._peek_mode, 'prev')
            self.assertEqual(app.mode_badge.cget('text'), '◀ 직전 비교')
            self.assertIn('01.jpg', app.photo_meta_label.cget('text'))
            self.assertIn('[1] 무대', app.photo_meta_label.cget('text'))
            self.assertEqual(app.current_photo_index, 0)

            # Pressing digit 1 while holding peek must NOT move 02.jpg
            app.handle_keypress(SimpleNamespace(keysym='1', char='1', keycode=49, state=0))
            self.assertTrue(p2.exists())
            self.assertFalse((self.dest_stage / '02.jpg').exists())

            # Release Left -> restores 02.jpg from cache and exits peek cleanly
            app.handle_keyrelease(SimpleNamespace(keysym='Left', char='', keycode=37, state=0))
            self.assertIsNone(app._peek_mode)
            self.assertEqual(app.mode_badge.cget('text'), '분류 중')
            self.assertEqual(app.current_photo_dimensions, (60, 30))
            self.assertIn('02.jpg', app.photo_meta_label.cget('text'))
            self.assertEqual(mock_open.call_count, 1)

        # Hold Right -> peeks next queued photo (03.jpg) without moving or advancing index; release restores from cache
        app.handle_keypress(SimpleNamespace(keysym='Right', char='', keycode=39, state=0))
        self.assertEqual(app._peek_mode, 'next')
        self.assertEqual(app.mode_badge.cget('text'), '▶ 다음 비교')
        self.assertIn('03.jpg', app.photo_meta_label.cget('text'))
        self.assertEqual(app.current_photo_index, 0)
        self.assertTrue(p2.exists())
        self.assertTrue(p3.exists())

        with patch('photo_sorter.Image.open', wraps=Image.open) as mock_open2:
            app.handle_keyrelease(SimpleNamespace(keysym='Right', char='', keycode=39, state=0))
            self.assertIsNone(app._peek_mode)
            self.assertEqual(app.current_photo_dimensions, (60, 30))
            self.assertEqual(mock_open2.call_count, 0)

        # FocusOut on root exits active peek cleanly
        app.handle_keypress(SimpleNamespace(keysym='Right', char='', keycode=39, state=0))
        self.assertEqual(app._peek_mode, 'next')
        app._on_root_focus_out(SimpleNamespace(widget=app.root))
        self.assertIsNone(app._peek_mode)
        self.assertEqual(app.current_photo_dimensions, (60, 30))

        # Move 02.jpg so only 03.jpg remains; Right reports no next photo cleanly
        app.move_photo(1)
        app.handle_keypress(SimpleNamespace(keysym='Right', char='', keycode=39, state=0))
        self.assertIsNone(app._peek_mode)

        # Undo restores 02.jpg; insert a corrupt file between 02.jpg and 03.jpg -> Right skips corrupt in peek
        app.undo_move()
        corrupt = self.source / '02_corrupt.jpg'
        corrupt.write_bytes(b'broken')
        app.load_photos()
        self.assertEqual(app.photo_list, ['02.jpg', '02_corrupt.jpg', '03.jpg'])
        app.handle_keypress(SimpleNamespace(keysym='Right', char='', keycode=39, state=0))
        self.assertEqual(app._peek_mode, 'next')
        self.assertIn('03.jpg', app.photo_meta_label.cget('text'))
        self.assertEqual(app.current_photo_index, 0)
        app.handle_keyrelease(SimpleNamespace(keysym='Right', char='', keycode=39, state=0))

    def test_peek_sub_shortcuts_numpad_0_and_period_capture_persist_and_conflict(self):
        p1 = self.source / '01.jpg'
        p2 = self.source / '02.jpg'
        p3 = self.source / '03.jpg'
        Image.new('RGB', (40, 20), 'red').save(p1, format='JPEG')
        Image.new('RGB', (60, 30), 'green').save(p2, format='JPEG')
        Image.new('RGB', (80, 40), 'blue').save(p3, format='JPEG')

        app = self._new_app()
        app.set_shortcuts()
        popup = next(w for w in app.root.winfo_children() if isinstance(w, tk.Toplevel))
        popup.geometry('560x440+-2000+-2000')
        app.root.update()

        # Reserved Left / Right arrows warn and cannot be overwritten as sub-shortcuts
        app.wait_for_key(popup, 'peek_prev', app.shortcut_key_labels['peek_prev'])
        self.assertEqual(app.capture_key(SimpleNamespace(keysym='Left', char='', keycode=37, widget=popup)), 'break')
        self.assertEqual(app.capture_key(SimpleNamespace(keysym='Right', char='', keycode=39, widget=popup)), 'break')
        self.assertEqual(self.warnings.call_count, 2)
        self.assertIsNone(app.shortcuts['peek_prev'])

        # Assign 'q' to undo_move first (binds bind_all('<KeyPress-q>')), then reassign 'q' to peek_prev -> must unbind!
        app.wait_for_key(popup, 'undo_move', app.shortcut_key_labels['undo_move'])
        app.capture_key(SimpleNamespace(keysym='q', char='q', keycode=81, widget=popup))
        self.assertTrue(app.root.bind_all('<KeyPress-q>'))

        app.wait_for_key(popup, 'peek_prev', app.shortcut_key_labels['peek_prev'])
        app.capture_key(SimpleNamespace(keysym='q', char='q', keycode=81, widget=popup))
        self.assertIsNone(app.shortcuts['undo_move'])
        self.assertEqual(app.shortcuts['peek_prev'], 'q')
        self.assertFalse(app.root.bind_all('<KeyPress-q>'))

        # Assign Numpad 0 ('0', keycode=96) and Numpad '.' ('period', keycode=110) as peek sub-shortcuts
        app.wait_for_key(popup, 'peek_prev', app.shortcut_key_labels['peek_prev'])
        app.capture_key(SimpleNamespace(keysym='0', char='0', keycode=96, widget=popup))
        app.wait_for_key(popup, 'peek_next', app.shortcut_key_labels['peek_next'])
        app.capture_key(SimpleNamespace(keysym='period', char='.', keycode=110, widget=popup))
        app._close_shortcuts_popup(popup)

        self.assertEqual(app.shortcuts['peek_prev'], '0')
        self.assertEqual(app.shortcuts['peek_next'], 'period')
        self.assertFalse(app.root.bind_all('<KeyPress-0>'))
        self.assertFalse(app.root.bind_all('<KeyPress-period>'))
        self.close_root(app.root)

        # Persistence across restart
        restarted = self._new_app()
        restarted.source_folder = str(self.source)
        restarted.destination_folders = {1: str(self.dest_stage)}
        restarted.load_photos()
        self.assertEqual(restarted.shortcuts['peek_prev'], '0')
        self.assertEqual(restarted.shortcuts['peek_next'], 'period')
        self.assertFalse(restarted.root.bind_all('<KeyPress-0>'))
        self.assertFalse(restarted.root.bind_all('<KeyPress-period>'))

        restarted.move_photo(1)
        restarted.toggle_sorting_mode()

        # Hold & release Numpad 0 (including Korean IME keycode 96) and Numpad '.' (keycode 110)
        restarted.handle_keypress(SimpleNamespace(keysym='KP_0', char='0', keycode=96, state=0))
        self.assertEqual(restarted._peek_mode, 'prev')
        self.assertIn('01.jpg', restarted.photo_meta_label.cget('text'))
        restarted.handle_keyrelease(SimpleNamespace(keysym='??', char='', keycode=96, state=0))
        self.assertIsNone(restarted._peek_mode)
        self.assertEqual(restarted.current_photo_dimensions, (60, 30))

        restarted.handle_keypress(SimpleNamespace(keysym='??', char='.', keycode=110, state=0))
        self.assertEqual(restarted._peek_mode, 'next')
        self.assertIn('03.jpg', restarted.photo_meta_label.cget('text'))
        restarted.handle_keyrelease(SimpleNamespace(keysym='KP_Decimal', char='.', keycode=110, state=0))
        self.assertIsNone(restarted._peek_mode)
        self.assertEqual(restarted.current_photo_dimensions, (60, 30))

        # NumLock-off Insert/Delete sub-shortcuts work too
        restarted.shortcuts['peek_prev'] = 'Insert'
        restarted.shortcuts['peek_next'] = 'Delete'
        restarted.handle_keypress(SimpleNamespace(keysym='KP_Insert', char='', keycode=45, state=0))
        self.assertEqual(restarted._peek_mode, 'prev')
        restarted.handle_keyrelease(SimpleNamespace(keysym='Insert', char='', keycode=45, state=0))
        self.assertIsNone(restarted._peek_mode)

        restarted.handle_keypress(SimpleNamespace(keysym='Delete', char='', keycode=46, state=0))
        self.assertEqual(restarted._peek_mode, 'next')
        restarted.handle_keyrelease(SimpleNamespace(keysym='KP_Delete', char='', keycode=46, state=0))
        self.assertIsNone(restarted._peek_mode)


class StartupCliAndStateIntegrationTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        base = Path(workspace.name)
        self.base = base
        self.appdata = base / 'settings'
        self.saved_source = base / 'saved_source'
        self.cli_source = base / 'cli_source'
        self.other_dest = base / 'other_dest'
        for d in (self.saved_source, self.cli_source, self.other_dest):
            d.mkdir(parents=True, exist_ok=True)

        Image.new('RGB', (30, 20), 'gray').save(self.saved_source / 'old_only.jpg', format='JPEG')
        Image.new('RGB', (40, 20), 'red').save(self.cli_source / 'IMG_01.jpg', format='JPEG')
        Image.new('RGB', (60, 30), 'green').save(self.cli_source / 'IMG_02.jpg', format='JPEG')
        Image.new('RGB', (80, 40), 'blue').save(self.cli_source / 'IMG_03.jpg', format='JPEG')

        settings_path = self.appdata / 'PhotoSorter' / 'settings.json'
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(
            json.dumps(
                {
                    'source_folder': str(self.saved_source),
                    'destination_folders': {
                        '1': str(self.cli_source),
                        '2': str(self.other_dest),
                    },
                    'folder_presets': [{'name': '기본', 'folders': ['선별', '보류']}],
                    'shortcuts': {'toggle_sorting_mode': 'a'},
                    'selected_sort_option': '파일 이름 오름차순',
                },
                ensure_ascii=False,
            ),
            encoding='utf-8',
        )

        self.enterContext(patch.dict(os.environ, {'APPDATA': str(self.appdata)}))
        self.errors = self.enterContext(patch('photo_sorter.messagebox.showerror'))
        self.infos = self.enterContext(patch('photo_sorter.messagebox.showinfo'))
        self.warnings = self.enterContext(patch('photo_sorter.messagebox.showwarning'))

    @staticmethod
    def close_root(root):
        try:
            exists = root.winfo_exists()
        except tk.TclError:
            exists = False
        if not exists:
            return
        root.unbind('<Configure>')
        for callback in root.tk.splitlist(root.tk.call('after', 'info')):
            root.after_cancel(callback)
        root.destroy()

    def _new_app(self, initial_source=None):
        root = tk.Tk()
        self.addCleanup(self.close_root, root)
        root.geometry('1080x720+-2000+-2000')
        root.update_idletasks()
        return PhotoSorterApp(root, initial_source=initial_source)

    def test_cli_folder_file_and_invalid_path_startup(self):
        from sorter import fs_ops as real_fs_ops

        # CLI folder overrides saved source_folder WITHOUT listing saved_source first
        with patch('sorter.app.fs_ops.list_photo_files', wraps=real_fs_ops.list_photo_files) as spy_list:
            app = self._new_app(initial_source=str(self.cli_source))
        scanned_paths = [os.path.normcase(os.path.realpath(c.args[0])) for c in spy_list.call_args_list]
        self.assertEqual(scanned_paths, [os.path.normcase(os.path.realpath(self.cli_source))])

        self.assertEqual(app.source_folder, str(self.cli_source))
        self.assertEqual(app.photo_list, ['IMG_01.jpg', 'IMG_02.jpg', 'IMG_03.jpg'])
        self.assertEqual(app.current_photo_index, 0)
        self.assertNotIn(1, app.destination_folders)
        self.assertEqual(app.destination_folders, {2: str(self.other_dest)})
        self.assertEqual(app.folder_presets, [{'name': '기본', 'folders': ['선별', '보류']}])
        self.assertEqual(app.shortcuts['toggle_sorting_mode'], 'a')
        self.close_root(app.root)

        # CLI specific image file starts right on that photo inside its parent folder
        app_file = self._new_app(initial_source=str(self.cli_source / 'IMG_02.jpg'))
        self.assertEqual(app_file.source_folder, str(self.cli_source))
        self.assertEqual(app_file.current_photo_index, 1)
        self.assertEqual(app_file.current_photo_dimensions, (60, 30))
        self.close_root(app_file.root)

        # Non-existent CLI path falls back safely to saved settings with error feedback
        app_missing = self._new_app(initial_source=str(self.base / 'missing_folder_xyz'))
        self.assertEqual(app_missing.source_folder, str(self.saved_source))
        self.assertIn('찾을 수 없습니다', app_missing.feedback_label.cget('text'))

    def test_live_state_machine_tracks_sorting_peeking_and_nested_modals(self):
        from photo_sorter import AppMode, ModalKind

        app = self._new_app(initial_source=str(self.cli_source))
        self.assertEqual(app.state_machine.mode, AppMode.IDLE)

        app.toggle_sorting_mode()
        self.assertEqual(app.state_machine.mode, AppMode.SORTING)
        self.assertTrue(app.state_machine.can_classify())

        # Peek while sorting moves state machine to PEEKING and returns to SORTING on release
        app.handle_keypress(SimpleNamespace(keysym='Right', char='', keycode=39, state=0))
        self.assertEqual(app.state_machine.mode, AppMode.PEEKING)
        self.assertFalse(app.state_machine.can_classify())
        app.handle_keyrelease(SimpleNamespace(keysym='Right', char='', keycode=39, state=0))
        self.assertEqual(app.state_machine.mode, AppMode.SORTING)

        # Nested modals: DEST_SETTINGS -> PRESETS -> WARNING_CONFIRM -> unwind back to SORTING
        app.select_specific_destination_folders()
        app._dest_popup.geometry('700x500+-2000+-2000')
        self.assertEqual(app.state_machine.mode, AppMode.MODAL)
        self.assertEqual(app.state_machine.active_modal, ModalKind.DEST_SETTINGS)

        app.open_presets_popup(parent=app._dest_popup)
        app._preset_popup.geometry('580x320+-2000+-2000')
        self.assertEqual(app.state_machine.active_modal, ModalKind.PRESETS)

        app._open_warning_confirm_modal(
            title='테스트',
            message='확인',
            confirm_text='확인',
            on_confirm=lambda: None,
            parent=app._preset_popup,
        )
        app._confirm_popup.geometry('480x180+-2000+-2000')
        self.assertEqual(app.state_machine.active_modal, ModalKind.WARNING_CONFIRM)

        app._close_confirm_popup(app._confirm_popup, app._preset_popup)
        self.assertEqual(app.state_machine.active_modal, ModalKind.PRESETS)

        app._close_presets_popup(app._preset_popup, app._dest_popup)
        self.assertEqual(app.state_machine.active_modal, ModalKind.DEST_SETTINGS)

        app._close_destination_popup(app._dest_popup)
        self.assertEqual(app.state_machine.mode, AppMode.SORTING)

        # Shortcuts + key capture modal state transitions
        app.set_shortcuts()
        sc = app._shortcut_popup
        sc.geometry('560x440+-2000+-2000')
        self.assertEqual(app.state_machine.active_modal, ModalKind.SHORTCUTS)
        app.wait_for_key(sc, 'undo_move', app.shortcut_key_labels['undo_move'])
        self.assertTrue(app.state_machine.can_capture_key())
        app._cancel_key_capture(sc)
        self.assertEqual(app.state_machine.active_modal, ModalKind.SHORTCUTS)
        app._close_shortcuts_popup(sc)
        self.assertEqual(app.state_machine.mode, AppMode.SORTING)


class V17FormatsPreloadAndAsyncTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.base = Path(workspace.name)
        self.appdata = self.base / 'appdata'
        self.appdata.mkdir()
        self.enterContext(patch.dict(os.environ, {'APPDATA': str(self.appdata)}))
        self.errors = self.enterContext(patch('photo_sorter.messagebox.showerror'))
        self.infos = self.enterContext(patch('photo_sorter.messagebox.showinfo'))
        self.warnings = self.enterContext(patch('photo_sorter.messagebox.showwarning'))

    @staticmethod
    def close_app(app):
        try:
            app._preloader.shutdown()
        except Exception:
            pass
        try:
            app._file_op_worker.shutdown(wait=True, timeout=2.0)
        except Exception:
            pass
        try:
            exists = app.root.winfo_exists()
        except tk.TclError:
            exists = False
        if not exists:
            return
        app.root.unbind('<Configure>')
        for callback in app.root.tk.splitlist(app.root.tk.call('after', 'info')):
            try:
                app.root.after_cancel(callback)
            except tk.TclError:
                pass
        app.root.destroy()

    def _new_app(self, initial_source=None, enable_preload=False, async_file_ops=False):
        root = tk.Tk()
        root.geometry('1080x720+-2000+-2000')
        root.update_idletasks()
        app = PhotoSorterApp(
            root,
            initial_source=initial_source,
            enable_preload=enable_preload,
            async_file_ops=async_file_ops,
        )
        self.addCleanup(self.close_app, app)
        return app

    @staticmethod
    def _pump_until(root, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            root.update()
            if predicate():
                return True
            time.sleep(0.01)
        root.update()
        return predicate()

    def test_live_photo_heic_sidecars_move_collision_guard_and_undo(self):
        from photo_sorter import HEIF_AVAILABLE

        src = self.base / 'live_src'
        dest_1 = self.base / 'live_dest1'
        src.mkdir()
        dest_1.mkdir()

        ext = 'heic' if HEIF_AVAILABLE else 'jpg'
        fmt = 'HEIF' if HEIF_AVAILABLE else 'JPEG'
        primary_name = f'IMG_0001.{ext}'
        primary_path = src / primary_name
        Image.new('RGB', (120, 80), color=(30, 140, 210)).save(primary_path, format=fmt)
        mov_path = src / 'IMG_0001.MOV'
        aae_path = src / 'IMG_0001.AAE'
        solo_mov = src / 'solo_clip.MOV'
        mov_path.write_bytes(b'ftypqt-live-video')
        aae_path.write_bytes(b'<plist>edit</plist>')
        solo_mov.write_bytes(b'standalone-video')

        app = self._new_app(initial_source=str(src))
        app.destination_folders = {1: str(dest_1)}
        app.update_labels()
        app.toggle_sorting_mode()

        self.assertEqual(app.photo_list, [primary_name])
        self.assertEqual(app.current_photo_dimensions, (120, 80))
        self.assertIn('[LIVE+AAE]', app.photo_meta_label.cget('text'))
        self.assertIn('동반 파일:', app._full_photo_meta_text)

        # Colliding sidecar at destination aborts whole bundle move before touching primary photo
        conflict_mov = dest_1 / 'IMG_0001.MOV'
        conflict_mov.write_bytes(b'existing')
        app.move_photo(1)
        self.assertTrue(self.errors.called)
        self.assertTrue(primary_path.exists())
        self.assertTrue(mov_path.exists())
        self.assertTrue(aae_path.exists())
        self.assertFalse((dest_1 / primary_name).exists())
        conflict_mov.unlink()

        # Clean bundle move relocates photo + MOV + AAE while leaving solo video untouched
        app.move_photo(1)
        self.assertFalse(primary_path.exists())
        self.assertFalse(mov_path.exists())
        self.assertFalse(aae_path.exists())
        self.assertTrue((dest_1 / primary_name).exists())
        self.assertTrue((dest_1 / 'IMG_0001.MOV').exists())
        self.assertTrue((dest_1 / 'IMG_0001.AAE').exists())
        self.assertTrue(solo_mov.exists())

        # Undo restores full bundle
        app.undo_move()
        self.assertTrue(primary_path.exists())
        self.assertTrue(mov_path.exists())
        self.assertTrue(aae_path.exists())
        self.assertFalse((dest_1 / primary_name).exists())
        self.assertFalse((dest_1 / 'IMG_0001.MOV').exists())
        self.assertEqual(app.photo_list, [primary_name])

    def test_background_preload_warms_pil_cache_without_locking_files(self):
        src = self.base / 'preload_src'
        dest_1 = self.base / 'preload_dest1'
        src.mkdir()
        dest_1.mkdir()
        for idx, color in enumerate(((200, 40, 40), (40, 200, 40), (40, 40, 200)), start=1):
            Image.new('RGB', (100, 60), color=color).save(src / f'0{idx}.jpg', format='JPEG')

        app = self._new_app(initial_source=str(src), enable_preload=True)
        app.destination_folders = {1: str(dest_1)}
        app._preloader.wait_idle(timeout=5.0)

        fw, fh = app._get_stage_dimensions()
        key2 = app._photo_render_cache.make_cache_key(str(src / '02.jpg'), fw, fh)
        key3 = app._photo_render_cache.make_cache_key(str(src / '03.jpg'), fw, fh)
        self.assertTrue(app._photo_render_cache.has_pil_cached(key2))
        self.assertTrue(app._photo_render_cache.has_pil_cached(key3))

        # Moving 01.jpg succeeds without file locks and displaying preloaded 02.jpg does not re-decode it
        from sorter import image_ops as real_image_ops
        app.toggle_sorting_mode()
        with patch('sorter.image_ops._decode_image_from_bytes', wraps=real_image_ops._decode_image_from_bytes) as spy_decode:
            app.move_photo(1)
            app._preloader.wait_idle(timeout=5.0)
        decoded_names = [os.path.basename(call.args[0]) for call in spy_decode.call_args_list]
        self.assertNotIn('02.jpg', decoded_names)
        self.assertTrue((dest_1 / '01.jpg').exists())
        self.assertEqual(app.photo_list, ['02.jpg', '03.jpg'])
        self.assertIn('02.jpg', app.photo_meta_label.cget('text'))

    def test_async_move_and_undo_lock_inputs_and_complete_on_ui_thread(self):
        import threading
        from photo_sorter import AppMode
        from sorter import fs_ops as real_fs_ops

        src = self.base / 'async_src'
        dest_1 = self.base / 'async_dest1'
        dest_2 = self.base / 'async_dest2'
        for p in (src, dest_1, dest_2):
            p.mkdir()
        for name in ('01.jpg', '02.jpg', '03.jpg'):
            Image.new('RGB', (90, 60), color=(80, 90, 200)).save(src / name, format='JPEG')

        app = self._new_app(initial_source=str(src), async_file_ops=True)
        app.destination_folders = {1: str(dest_1), 2: str(dest_2)}
        app.update_labels()
        app.toggle_sorting_mode()

        move_started = threading.Event()
        move_release = threading.Event()
        real_move = real_fs_ops.move_bundle_without_overwrite

        def slow_move(pairs):
            move_started.set()
            move_release.wait(timeout=5.0)
            return real_move(pairs)

        with patch('sorter.app.fs_ops.move_bundle_without_overwrite', side_effect=slow_move):
            app.move_photo(1)
            self.assertTrue(move_started.wait(timeout=3.0))
            self.assertEqual(app.state_machine.mode, AppMode.MOVING)
            self.assertEqual(app.mode_badge.cget('text'), '이동 중')

            # Duplicate keypresses & slot clicks while MOVING must be blocked
            app.handle_keypress(SimpleNamespace(keysym='2', char='2', keycode=50, state=0))
            app.on_destination_slot_click(2)
            self.assertEqual(list(dest_2.iterdir()), [])

            move_release.set()
            self.assertTrue(self._pump_until(app.root, lambda: not app.state_machine.is_busy))

        self.assertEqual(app.state_machine.mode, AppMode.SORTING)
        self.assertEqual(app.mode_badge.cget('text'), '분류 중')
        self.assertFalse((src / '01.jpg').exists())
        self.assertTrue((dest_1 / '01.jpg').exists())
        self.assertEqual(app.photo_list, ['02.jpg', '03.jpg'])

        # Async undo restores photo cleanly on UI thread
        app.undo_move()
        self.assertTrue(self._pump_until(app.root, lambda: not app.state_machine.is_busy))
        self.assertTrue((src / '01.jpg').exists())
        self.assertFalse((dest_1 / '01.jpg').exists())
        self.assertEqual(app.photo_list, ['01.jpg', '02.jpg', '03.jpg'])
