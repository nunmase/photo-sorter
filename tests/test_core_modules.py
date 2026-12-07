import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from PIL import Image

from sorter.cli import StartupSource, normalize_cli_path, resolve_startup_source
from sorter.fs_ops import (
    find_photo_sidecars,
    format_photo_badge_tags,
    list_photo_files,
    move_bundle_without_overwrite,
    natural_sort_key,
    parse_preset_folder_names,
    sanitize_folder_presets,
    validate_folder_name,
)
from sorter.image_ops import (
    HEIF_AVAILABLE,
    PhotoRenderCache,
    extract_embedded_jpeg,
    get_taken_date,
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


class V17CoreUnitTests(unittest.TestCase):
    def test_state_machine_moving_mode_guards(self):
        sm = AppStateMachine()
        sm.enter_sorting()
        sm.start_peek('prev')
        sm.start_busy('move')
        self.assertEqual(sm.mode, AppMode.MOVING)
        self.assertTrue(sm.is_busy)
        self.assertIsNone(sm.peek_kind)
        self.assertFalse(sm.can_classify())
        self.assertFalse(sm.can_peek())
        self.assertFalse(sm.can_execute_global_shortcut())
        self.assertFalse(sm.start_peek('next'))

        # Modal still outranks MOVING if somehow pushed, and end_busy restores SORTING
        sm.push_modal(ModalKind.WARNING_CONFIRM)
        self.assertEqual(sm.mode, AppMode.MODAL)
        sm.pop_modal(ModalKind.WARNING_CONFIRM)
        self.assertEqual(sm.mode, AppMode.MOVING)
        sm.end_busy()
        self.assertFalse(sm.is_busy)
        self.assertEqual(sm.mode, AppMode.SORTING)
        self.assertTrue(sm.can_classify())

    def test_sidecars_filtering_badges_and_atomic_bundle_rollback(self):
        with TemporaryDirectory() as tmp:
            src = Path(tmp) / 'src'
            dst = Path(tmp) / 'dst'
            src.mkdir()
            dst.mkdir()

            main_heic = src / 'IMG_1234.HEIC'
            sc_mov = src / 'img_1234.mov'
            sc_aae = src / 'IMG_1234.AAE'
            solo_mov = src / 'CLIP_9999.MOV'
            for p in (main_heic, sc_mov, sc_aae, solo_mov):
                p.write_bytes(p.name.encode('ascii'))

            # Standalone .MOV is never listed as a photo
            self.assertEqual(list_photo_files(str(src)), ['IMG_1234.HEIC'])
            self.assertEqual(
                find_photo_sidecars(str(src), 'IMG_1234.HEIC'),
                ['IMG_1234.AAE', 'img_1234.mov'],
            )
            self.assertEqual(format_photo_badge_tags('plain.jpg', ()), '')
            self.assertEqual(
                format_photo_badge_tags('IMG_1234.HEIC', ['img_1234.mov', 'IMG_1234.AAE']),
                ' [LIVE+AAE]',
            )
            self.assertEqual(format_photo_badge_tags('SHOT_01.dng', ['shot_01.mov']), ' [RAW · LIVE]')

            pairs = [
                (str(main_heic), str(dst / main_heic.name)),
                (str(sc_mov), str(dst / sc_mov.name)),
                (str(sc_aae), str(dst / sc_aae.name)),
            ]

            # Destination collision on a sidecar stops before moving the primary photo
            conflict_mov = dst / sc_mov.name
            conflict_mov.write_bytes(b'existing-video')
            with self.assertRaises(FileExistsError):
                move_bundle_without_overwrite(pairs)
            self.assertTrue(main_heic.exists())
            self.assertFalse((dst / main_heic.name).exists())
            conflict_mov.unlink()

            # Mid-bundle OSError rolls back already-moved files on disk
            from sorter import fs_ops as real_fs_ops
            real_single_move = real_fs_ops.move_without_overwrite
            call_count = 0

            def failing_third_move(src_p, dst_p):
                nonlocal call_count
                call_count += 1
                if call_count == 3:
                    raise OSError('disk full')
                return real_single_move(src_p, dst_p)

            with patch('sorter.fs_ops.move_without_overwrite', side_effect=failing_third_move):
                with self.assertRaises(OSError):
                    move_bundle_without_overwrite(pairs)
            self.assertTrue(main_heic.exists())
            self.assertTrue(sc_mov.exists())
            self.assertTrue(sc_aae.exists())
            self.assertFalse((dst / main_heic.name).exists())
            self.assertFalse((dst / sc_mov.name).exists())

            # Successful atomic bundle move
            move_bundle_without_overwrite(pairs)
            self.assertFalse(main_heic.exists())
            self.assertFalse(sc_mov.exists())
            self.assertFalse(sc_aae.exists())
            self.assertTrue((dst / 'IMG_1234.HEIC').exists())
            self.assertTrue((dst / 'img_1234.mov').exists())
            self.assertTrue((dst / 'IMG_1234.AAE').exists())
            self.assertTrue(solo_mov.exists())

    def test_heic_and_raw_embedded_jpeg_decode_and_exif(self):
        with TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # Synthetic DNG wrapper carrying a real embedded JPEG thumbnail
            buf = io.BytesIO()
            img_for_raw = Image.new('RGB', (160, 100), color=(40, 120, 200))
            img_for_raw.save(buf, format='JPEG')
            embedded_jpg = buf.getvalue()
            raw_payload = b'II*\x00\x08\x00\x00\x00' + b'\x00' * 64 + embedded_jpg + b'\x00' * 16
            extracted = extract_embedded_jpeg(raw_payload)
            self.assertIsNotNone(extracted)
            self.assertEqual(extracted[:3], b'\xff\xd8\xff')

            dng_path = tmp_dir / 'sample.dng'
            dng_path.write_bytes(raw_payload)
            cache = PhotoRenderCache(max_entries=2, pil_max_entries=2)
            pil_raw, oriented_raw = cache.decode_and_resize_pil(str(dng_path), 80, 80)
            self.assertEqual(oriented_raw, (160, 100))
            self.assertEqual(pil_raw.size, (80, 50))

            if HEIF_AVAILABLE:
                heic_path = tmp_dir / 'IMG_1001.heic'
                exif = Image.Exif()
                exif[36867] = '2026:11:24 14:35:00'
                Image.new('RGB', (120, 80), color=(220, 90, 60)).save(
                    heic_path,
                    format='HEIF',
                    exif=exif.tobytes(),
                )
                self.assertEqual(get_taken_date(str(heic_path)), '2026:11:24 14:35:00')
                pil_heic, oriented_heic = cache.decode_and_resize_pil(str(heic_path), 60, 60)
                self.assertEqual(oriented_heic, (120, 80))
                self.assertEqual(pil_heic.size, (60, 40))
