import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sorter.cli import StartupSource, normalize_cli_path, resolve_startup_source
from sorter.fs_ops import (
    natural_sort_key,
    parse_preset_folder_names,
    sanitize_folder_presets,
    validate_folder_name,
)
from sorter.settings import load_settings_raw, save_settings_atomic
from sorter.state import AppMode, AppStateMachine, ModalKind


class CliArgumentTests(unittest.TestCase):
    def test_resolve_startup_source_handles_directory_file_quotes_and_missing(self):
        with TemporaryDirectory() as tmp:
            root_dir = Path(tmp) / '행사 사진'
            root_dir.mkdir()
            img_path = root_dir / 'IMG_002.jpg'
            img_path.write_bytes(b'stub')

            # Directory argument
            res_dir = resolve_startup_source([str(root_dir)])
            self.assertEqual(res_dir.folder, str(root_dir.resolve()))
            self.assertIsNone(res_dir.initial_filename)
            self.assertIsNone(res_dir.error)

            # Quoted directory argument
            res_quoted = resolve_startup_source([f'"{root_dir}"'])
            self.assertEqual(res_quoted.folder, str(root_dir.resolve()))
            self.assertIsNone(res_quoted.error)

            # Single file drop opens parent directory + remembers initial filename
            res_file = resolve_startup_source([str(img_path)])
            self.assertEqual(res_file.folder, str(root_dir.resolve()))
            self.assertEqual(res_file.initial_filename, 'IMG_002.jpg')
            self.assertIsNone(res_file.error)

            # Missing path returns non-fatal error without raising
            missing = Path(tmp) / 'does_not_exist_12345'
            res_missing = resolve_startup_source([str(missing)])
            self.assertIsNone(res_missing.folder)
            self.assertIn('찾을 수 없습니다', res_missing.error)

            # Empty / None args return blank StartupSource
            self.assertEqual(resolve_startup_source(None), StartupSource())
            self.assertEqual(resolve_startup_source(['   ', '']), StartupSource())

    def test_normalize_cli_path_handles_windows_drive_edge_cases(self):
        self.assertEqual(normalize_cli_path('  "C:\\Users"  '), os.path.abspath('C:\\Users'))
        self.assertEqual(normalize_cli_path('D:"'), os.path.abspath('D:\\'))
        self.assertEqual(normalize_cli_path('D:'), os.path.abspath('D:\\'))


class StateMachineTests(unittest.TestCase):
    def test_transitions_guards_nested_modals_and_reconciliation(self):
        sm = AppStateMachine()
        self.assertEqual(sm.mode, AppMode.IDLE)
        self.assertFalse(sm.is_sorting)
        self.assertFalse(sm.can_classify())
        self.assertTrue(sm.can_peek())
        self.assertTrue(sm.can_execute_global_shortcut())

        # Enter sorting
        sm.enter_sorting()
        self.assertEqual(sm.mode, AppMode.SORTING)
        self.assertTrue(sm.can_classify())

        # Enter peeking while sorting -> classification disabled, base_mode preserved
        self.assertTrue(sm.start_peek('prev'))
        self.assertEqual(sm.mode, AppMode.PEEKING)
        self.assertEqual(sm.peek_kind, 'prev')
        self.assertTrue(sm.is_sorting)
        self.assertFalse(sm.can_classify())

        # Ending peek restores SORTING cleanly
        self.assertTrue(sm.end_peek())
        self.assertEqual(sm.mode, AppMode.SORTING)
        self.assertTrue(sm.can_classify())

        # Nested modal stack automatically cancels peek and blocks shortcuts/peek/classify
        sm.start_peek('next')
        sm.push_modal(ModalKind.DEST_SETTINGS)
        self.assertIsNone(sm.peek_kind)
        self.assertEqual(sm.mode, AppMode.MODAL)
        self.assertEqual(sm.active_modal, ModalKind.DEST_SETTINGS)
        self.assertFalse(sm.can_peek())
        self.assertFalse(sm.can_classify())
        self.assertFalse(sm.can_execute_global_shortcut())
        self.assertFalse(sm.start_peek('prev'))

        sm.push_modal(ModalKind.PRESETS)
        sm.push_modal(ModalKind.PRESET_EDITOR)
        self.assertEqual(sm.active_modal, ModalKind.PRESET_EDITOR)

        sm.pop_modal(ModalKind.PRESET_EDITOR)
        self.assertEqual(sm.active_modal, ModalKind.PRESETS)

        # External destruction reconciliation prunes dead modals cleanly
        sm.reconcile_modals({ModalKind.SHORTCUTS, ModalKind.CAPTURING_KEY})
        self.assertTrue(sm.can_capture_key())
        self.assertEqual(sm.active_modal, ModalKind.CAPTURING_KEY)

        sm.reconcile_modals(set())
        self.assertFalse(sm.has_active_modal())
        self.assertEqual(sm.mode, AppMode.SORTING)


class FsAndSettingsUnitTests(unittest.TestCase):
    def test_natural_sort_validation_and_atomic_settings_io(self):
        names = ['IMG_10.jpg', 'img_2.jpg', 'IMG_1.jpg']
        self.assertEqual(sorted(names, key=natural_sort_key), ['IMG_1.jpg', 'img_2.jpg', 'IMG_10.jpg'])

        self.assertEqual(validate_folder_name('  베스트  '), ('베스트', None))
        self.assertIsNotNone(validate_folder_name('CON')[1])
        self.assertIsNotNone(validate_folder_name('bad:name')[1])
        self.assertIsNotNone(validate_folder_name('trailing.')[1])

        parsed, err = parse_preset_folder_names('무대, 인물\n단체')
        self.assertIsNone(err)
        self.assertEqual(parsed, ['무대', '인물', '단체'])
        self.assertTrue(sanitize_folder_presets([{'name': 'p1', 'folders': ['a', 'CON']}, {'name': 'ok', 'folders': ['a', 'b']}]) == [{'name': 'ok', 'folders': ['a', 'b']}])

        with TemporaryDirectory() as tmp:
            settings_path = os.path.join(tmp, 'settings.json')
            self.assertEqual(load_settings_raw(settings_path), (None, None))
            self.assertTrue(save_settings_atomic(settings_path, {'source_folder': '', 'shortcuts': {}}))
            data, backup = load_settings_raw(settings_path)
            self.assertIsNone(backup)
            self.assertEqual(data, {'source_folder': '', 'shortcuts': {}})

            Path(settings_path).write_text('{bad json', encoding='utf-8')
            recovered_data, backup_path = load_settings_raw(settings_path)
            self.assertIsNone(recovered_data)
            self.assertIsNotNone(backup_path)
            self.assertTrue(os.path.exists(backup_path))
