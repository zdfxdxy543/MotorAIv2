"""API profiles use isolated local settings; no requests or real credentials."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'Generate' / 'ui'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication, QLineEdit, QMessageBox
from dialogs import project
from motorai_config import get_llm_settings, load_settings


class ApiProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'motorai_settings.json'
        self.original = {
            'llm': {'api_key': 'test-only-original', 'model': 'old-model',
                    'base_url': 'https://old.example/v1', 'temperature': 0.6, 'timeout': 97},
            'paths': {'gmp_root': 'old-gmp', 'output_root': 'my-output'},
            'ui': {'theme': 'dark'}, 'custom': {'preserve': True},
        }
        self.path.write_text(json.dumps(self.original), encoding='utf-8')
        env = patch.dict(os.environ, {'MOTORAI_SETTINGS_PATH': str(self.path)})
        env.start()
        self.addCleanup(env.stop)

    def dialog(self):
        dialog = project.SettingsDialog()
        self.addCleanup(dialog.deleteLater)
        return dialog

    def create(self, dialog, name='备用接口'):
        with patch.object(project.QInputDialog, 'getText', return_value=(name, True)):
            dialog.new_profile()

    def fill(self, dialog, prefix='new'):
        dialog.api_key_edit.setText(f'test-only-{prefix}')
        dialog.model_name_edit.setText(f'{prefix}-model')
        dialog.model_url_edit.setText(f'https://{prefix}.example/v1')

    def test_legacy_settings_become_named_profile_without_writing_on_open(self):
        before = self.path.read_bytes()
        dialog = self.dialog()
        self.assertEqual(dialog.profile_combo.currentText(), '当前配置')
        self.assertEqual(dialog.api_key_edit.echoMode(), QLineEdit.Password)
        self.assertEqual(dialog.api_key_edit.text(), 'test-only-original')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(dialog._settings_path, self.path.resolve())

    def test_key_visibility_toggles_without_changing_or_saving_credentials(self):
        before = self.path.read_bytes()
        dialog = self.dialog()
        action = dialog.key_visibility_action
        self.assertEqual(action.toolTip(), '显示密钥')
        self.assertFalse(action.icon().isNull())
        action.trigger()
        self.assertEqual(dialog.api_key_edit.echoMode(), QLineEdit.Normal)
        self.assertEqual(action.toolTip(), '隐藏密钥')
        self.assertEqual(dialog.api_key_edit.text(), 'test-only-original')
        action.trigger()
        self.assertEqual(dialog.api_key_edit.echoMode(), QLineEdit.Password)
        self.assertEqual(self.path.read_bytes(), before)

    def test_switching_profile_masks_key_again_and_reopen_starts_masked(self):
        dialog = self.dialog()
        self.create(dialog)
        self.fill(dialog)
        dialog.key_visibility_action.trigger()
        self.assertEqual(dialog.api_key_edit.echoMode(), QLineEdit.Normal)
        dialog.profile_combo.setCurrentIndex(0)
        self.assertFalse(dialog.key_visibility_action.isChecked())
        self.assertEqual(dialog.api_key_edit.echoMode(), QLineEdit.Password)
        dialog.profile_combo.setCurrentIndex(1)
        self.assertEqual(dialog.api_key_edit.text(), 'test-only-new')
        dialog.key_visibility_action.trigger()
        self.assertTrue(dialog.save_settings())
        reopened = self.dialog()
        self.assertEqual(reopened.api_key_edit.echoMode(), QLineEdit.Password)
        self.assertFalse(reopened.key_visibility_action.isChecked())

    def test_new_profile_prompts_for_custom_name_without_context_help(self):
        dialog = self.dialog()
        self.assertFalse(dialog.windowFlags() & Qt.WindowContextHelpButtonHint)
        with patch.object(project.QInputDialog, 'getText', return_value=('  我的方案  ', True)) as prompt:
            dialog.new_profile_btn.click()
        flags = prompt.call_args.kwargs['flags']
        self.assertFalse(flags & Qt.WindowContextHelpButtonHint)
        self.assertTrue(flags & Qt.WindowCloseButtonHint)
        self.assertEqual(dialog.profile_combo.currentText(), '我的方案')

    def test_create_switch_save_reopen_and_runtime_compatibility(self):
        dialog = self.dialog()
        self.create(dialog)
        self.assertEqual(dialog.api_key_edit.text(), '')
        self.fill(dialog)
        dialog.profile_combo.setCurrentIndex(0)
        self.assertEqual(dialog.api_key_edit.text(), 'test-only-original')
        dialog.profile_combo.setCurrentIndex(1)
        self.assertEqual(dialog.api_key_edit.text(), 'test-only-new')
        self.assertTrue(dialog.save_settings())
        settings = load_settings(self.path)
        self.assertEqual(settings['active_llm_profile'], '备用接口')
        self.assertEqual(get_llm_settings(settings)['api_key'], 'test-only-new')
        self.assertEqual(settings['llm']['temperature'], 0.6)
        self.assertEqual(settings['llm']['timeout'], 97)
        self.assertEqual(settings['paths']['output_root'], 'my-output')
        self.assertEqual(settings['custom'], {'preserve': True})
        reopened = self.dialog()
        self.assertEqual(reopened.profile_combo.currentText(), '备用接口')
        reopened.profile_combo.setCurrentIndex(0)
        self.assertEqual(reopened.api_key_edit.text(), 'test-only-original')

    def test_cancel_discards_creation_edits_and_deletion(self):
        before = self.path.read_bytes()
        dialog = self.dialog()
        self.fill(dialog, 'edited')
        self.create(dialog)
        self.fill(dialog)
        with patch.object(project.QMessageBox, 'question', return_value=QMessageBox.Yes):
            dialog.delete_profile()
        dialog.reject()
        self.assertEqual(self.path.read_bytes(), before)

    def test_delete_selected_profile_persists_and_does_not_keep_deleted_key(self):
        dialog = self.dialog()
        self.create(dialog)
        self.fill(dialog)
        with patch.object(project.QMessageBox, 'question', return_value=QMessageBox.Yes):
            dialog.delete_profile()
        self.assertEqual(dialog.api_key_edit.text(), 'test-only-original')
        self.assertTrue(dialog.save_settings())
        self.assertNotIn('test-only-new', self.path.read_text(encoding='utf-8'))
        self.assertEqual(len(load_settings(self.path)['llm_profiles']), 1)

    def test_delete_last_profile_clears_credentials_and_can_create_again(self):
        dialog = self.dialog()
        with patch.object(project.QMessageBox, 'question', return_value=QMessageBox.Yes):
            dialog.delete_profile()
        self.assertEqual(dialog.api_key_edit.text(), '')
        self.assertFalse(dialog.delete_profile_btn.isEnabled())
        self.assertTrue(dialog.save_settings())
        reopened = self.dialog()
        self.assertEqual(reopened.api_key_edit.text(), '')
        self.assertIsNone(reopened.profile_combo.currentData())
        self.assertFalse(reopened.delete_profile_btn.isEnabled())
        self.assertNotIn('test-only-original', self.path.read_text(encoding='utf-8'))
        self.create(reopened)
        self.fill(reopened)
        self.assertTrue(reopened.save_settings())

    def test_incomplete_draft_profile_reopens_without_creating_duplicates(self):
        dialog = self.dialog()
        self.create(dialog)
        self.assertTrue(dialog.save_settings())
        reopened = self.dialog()
        self.assertEqual(reopened.profile_combo.currentText(), '备用接口')
        self.assertEqual(reopened.profile_combo.count(), 2)
        self.assertEqual(reopened.model_name_edit.text(), '')

    def test_duplicate_empty_and_cancelled_names_do_not_overwrite(self):
        dialog = self.dialog()
        with patch.object(project.QMessageBox, 'warning') as warning:
            self.create(dialog, '当前配置')
            self.create(dialog, '   ')
            self.assertEqual(warning.call_count, 2)
        with patch.object(project.QInputDialog, 'getText', return_value=('', False)):
            dialog.new_profile()
        self.assertEqual(dialog.profile_combo.count(), 1)
        self.assertEqual(dialog.api_key_edit.text(), 'test-only-original')
        with patch.object(project.QMessageBox, 'question', return_value=QMessageBox.No):
            dialog.delete_profile()
        self.assertEqual(dialog.profile_combo.count(), 1)

    def test_unreadable_settings_cannot_be_overwritten_and_errors_hide_secrets(self):
        self.path.write_text('{"api_key":"test-only-sensitive", broken}', encoding='utf-8')
        before = self.path.read_bytes()
        with patch.object(project.QMessageBox, 'warning') as warning:
            dialog = self.dialog()
            self.assertFalse(dialog.save_settings())
        self.assertNotIn('test-only-sensitive', str(warning.call_args))
        self.assertEqual(self.path.read_bytes(), before)

    def test_storage_errors_do_not_echo_credentials(self):
        dialog = self.dialog()
        with patch.object(project, 'save_settings', side_effect=OSError('test-only-sensitive')), \
                patch.object(project.QMessageBox, 'warning') as warning:
            self.assertFalse(dialog.save_settings())
        self.assertNotIn('test-only-sensitive', str(warning.call_args))

    def test_external_llm_edit_does_not_get_replaced_by_stale_profile(self):
        dialog = self.dialog()
        self.assertTrue(dialog.save_settings())
        settings = load_settings(self.path)
        settings['llm']['api_key'] = 'test-only-external'
        self.path.write_text(json.dumps(settings), encoding='utf-8')
        reopened = self.dialog()
        self.assertEqual(reopened.api_key_edit.text(), 'test-only-external')
        self.assertEqual(reopened.profile_combo.count(), 2)
        reopened.profile_combo.setCurrentIndex(0)
        self.assertEqual(reopened.api_key_edit.text(), 'test-only-original')


if __name__ == '__main__':
    unittest.main()
