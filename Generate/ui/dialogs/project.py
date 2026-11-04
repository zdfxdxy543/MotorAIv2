from PyQt5.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QWidget,
    QVBoxLayout,
)
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
import json
import subprocess
import sys
from pathlib import Path

from core.paths import MOTORAI_ROOT
from motorai_config import (
    default_settings_path,
    get_gmp_root,
    get_llm_settings,
    get_output_root,
    load_settings,
    normalize_optimize_config,
    resolve_motorai_path,
    save_settings,
)
from styles.theme import current_theme
from styles.settings import SETTINGS_ICON_DIR, settings_dialog_qss
from Competition.competition_workspace import init_candidates


def sync_optimize_project_from_settings(project_json_path: Path) -> tuple[bool, str]:
    optimize_config = normalize_optimize_config(load_settings())
    config_project = Path(optimize_config['config_project'])
    if not config_project.exists():
        return False, f'未找到 Optimize 配置脚本：{config_project}'

    result = subprocess.run(
        [sys.executable, str(config_project), str(project_json_path)],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()
        return False, detail or f'Optimize 配置脚本退出码：{result.returncode}'
    return True, (result.stdout or '').strip()


class SettingsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('设置')
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.resize(600, 420)
        self.setObjectName('SettingsDialog')
        self.setStyleSheet(settings_dialog_qss())

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(20, 20, 20, 20)
        main_layout.setSpacing(16)
        general_group, form_layout = self._create_card('常规')

        gmp_root_row = QWidget()
        gmp_root_layout = QHBoxLayout(gmp_root_row)
        gmp_root_layout.setContentsMargins(0, 0, 0, 0)
        gmp_root_layout.setSpacing(6)
        self.gmp_root_edit = QLineEdit()
        self.gmp_root_edit.setPlaceholderText('请选择或输入 GMP 根目录')
        self.browse_btn = QPushButton('浏览...')
        self.browse_btn.clicked.connect(self.choose_gmp_root)
        gmp_root_layout.addWidget(self.gmp_root_edit)
        gmp_root_layout.addWidget(self.browse_btn)

        self.api_key_edit = QLineEdit()
        self.api_key_edit.setPlaceholderText('请输入 API Key')
        self.api_key_edit.setEchoMode(QLineEdit.Password)
        self.key_visibility_action = self.api_key_edit.addAction(
            QIcon(str(SETTINGS_ICON_DIR / 'eye.svg')), QLineEdit.TrailingPosition,
        )
        self.key_visibility_action.setCheckable(True)
        self.key_visibility_action.toggled.connect(self._set_key_visible)
        self._set_key_visible(False)

        self.model_name_edit = QLineEdit()
        self.model_name_edit.setPlaceholderText('请输入大模型名称')

        self.model_url_edit = QLineEdit()
        self.model_url_edit.setPlaceholderText('例如：https://api.deepseek.com')

        self.theme_combo = QComboBox()
        self.theme_combo.addItems(['浅色', '深色'])

        form_layout.addRow('GMP 根目录', gmp_root_row)
        form_layout.addRow('界面主题', self.theme_combo)

        api_group, api_layout = self._create_card('模型接口')
        profile_row = QWidget()
        profile_layout = QHBoxLayout(profile_row)
        profile_layout.setContentsMargins(0, 0, 0, 0)
        profile_layout.setSpacing(6)
        self.profile_combo = QComboBox()
        self.profile_combo.setMinimumWidth(180)
        self.profile_combo.setToolTip('选择方案，读取已保存的 API Key、接口地址和模型名称')
        self.profile_combo.currentIndexChanged.connect(self._select_profile)
        self.new_profile_btn = QPushButton('新建')
        self.new_profile_btn.clicked.connect(self.new_profile)
        self.delete_profile_btn = QPushButton('删除')
        self.delete_profile_btn.setObjectName('settingsDelete')
        self.delete_profile_btn.clicked.connect(self.delete_profile)
        profile_layout.addWidget(self.profile_combo, 1)
        profile_layout.addWidget(self.new_profile_btn)
        profile_layout.addWidget(self.delete_profile_btn)
        api_layout.addRow('配置方案', profile_row)
        api_layout.addRow('API Key', self.api_key_edit)
        api_layout.addRow('接口地址', self.model_url_edit)
        api_layout.addRow('模型名称', self.model_name_edit)
        hint = QLabel('选择方案即可读取；新建、修改和删除在点击“保存”后生效。')
        hint.setWordWrap(True)
        hint.setStyleSheet(f'color: {current_theme().muted}; font-size: 12px;')
        api_layout.addRow(hint)
        for layout in (form_layout, api_layout):
            for row in range(layout.rowCount()):
                label = layout.itemAt(row, QFormLayout.LabelRole)
                if label is not None:
                    label.widget().setMinimumWidth(80)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText('保存')
        buttons.button(QDialogButtonBox.Save).setObjectName('settingsSave')
        buttons.button(QDialogButtonBox.Cancel).setText('取消')
        buttons.accepted.connect(self.on_accept)
        buttons.rejected.connect(self.reject)

        main_layout.addWidget(general_group)
        main_layout.addWidget(api_group)
        main_layout.addWidget(buttons)

        self._settings_path = default_settings_path()
        self._profiles = {}
        self._active_profile = None
        self._load_failed = False
        self.load_settings()

    @staticmethod
    def _create_card(title):
        card = QFrame()
        card.setObjectName('settingsCard')
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 16, 20, 20)
        layout.setSpacing(16)
        heading = QLabel(title)
        heading.setObjectName('settingsCardTitle')
        layout.addWidget(heading)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(12)
        layout.addLayout(form)
        return card, form

    def _set_key_visible(self, visible):
        self.api_key_edit.setEchoMode(QLineEdit.Normal if visible else QLineEdit.Password)
        icon = 'eye-off.svg' if visible else 'eye.svg'
        label = '隐藏密钥' if visible else '显示密钥'
        self.key_visibility_action.setIcon(QIcon(str(SETTINGS_ICON_DIR / icon)))
        self.key_visibility_action.setText(label)
        self.key_visibility_action.setToolTip(label)

    def _api_fields(self):
        return {
            'api_key': self.api_key_edit.text().strip(),
            'model': self.model_name_edit.text().strip(),
            'base_url': self.model_url_edit.text().strip(),
        }

    def _set_api_fields(self, data):
        self.key_visibility_action.setChecked(False)
        self.api_key_edit.setText(data.get('api_key', ''))
        self.model_name_edit.setText(data.get('model', ''))
        self.model_url_edit.setText(data.get('base_url', ''))

    def _stash_profile(self):
        if self._active_profile in self._profiles:
            self._profiles[self._active_profile] = self._api_fields()

    def _rebuild_profiles(self, selected=None):
        self.profile_combo.blockSignals(True)
        try:
            self.profile_combo.clear()
            if not self._profiles:
                self.profile_combo.addItem('当前配置（未保存为方案）', None)
            for name in self._profiles:
                self.profile_combo.addItem(name, name)
            index = self.profile_combo.findData(selected)
            self.profile_combo.setCurrentIndex(max(0, index))
        finally:
            self.profile_combo.blockSignals(False)
        self._active_profile = self.profile_combo.currentData()
        if self._active_profile is not None:
            self._set_api_fields(self._profiles[self._active_profile])
        self.delete_profile_btn.setEnabled(self._active_profile is not None)

    def _select_profile(self, _index):
        self._stash_profile()
        self._active_profile = self.profile_combo.currentData()
        if self._active_profile is not None:
            self._set_api_fields(self._profiles[self._active_profile])
        self.delete_profile_btn.setEnabled(self._active_profile is not None)

    def new_profile(self):
        name, ok = QInputDialog.getText(
            self, '新建 API 方案', '方案名称（例如：DeepSeek 日常）',
            flags=Qt.Dialog | Qt.WindowTitleHint | Qt.WindowCloseButtonHint,
        )
        if not ok:
            return
        name = name.strip()
        if not name:
            QMessageBox.warning(self, '无法新建', '请输入方案名称。')
            return
        if name in self._profiles:
            QMessageBox.warning(self, '无法新建', '方案名称已存在，请使用其他名称。')
            return
        self._stash_profile()
        self._profiles[name] = {'api_key': '', 'model': '', 'base_url': ''}
        self._rebuild_profiles(name)
        self.api_key_edit.setFocus()

    def delete_profile(self):
        name = self._active_profile
        if name is None:
            return
        # Do not include credentials or user-entered names in confirmation text.
        answer = QMessageBox.question(
            self, '删除 API 方案', '删除当前方案？点击“保存”后生效。',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        del self._profiles[name]
        self._active_profile = None
        self._set_api_fields({})
        self._rebuild_profiles()

    def choose_gmp_root(self):
        folder = QFileDialog.getExistingDirectory(self, '选择 GMP 根目录')
        if folder:
            self.gmp_root_edit.setText(folder)

    def on_accept(self):
        if self.save_settings():
            self.accept()

    def load_settings(self):
        try:
            settings = load_settings(self._settings_path)
            llm_data = get_llm_settings(settings)

            self.gmp_root_edit.setText(get_gmp_root(settings))

            ui_cfg = settings.get('ui') if isinstance(settings.get('ui'), dict) else {}
            theme = str(ui_cfg.get('theme', 'light')).lower()
            self.theme_combo.setCurrentIndex(0 if theme == 'light' else 1)

            self._set_api_fields(llm_data)
            profiles = settings.get('llm_profiles', [])
            if isinstance(profiles, list):
                for profile in profiles:
                    if not isinstance(profile, dict):
                        continue
                    name = str(profile.get('name') or '').strip()
                    if name and name not in self._profiles:
                        self._profiles[name] = {
                            field: str(profile.get(field) or '').strip()
                            for field in ('api_key', 'model', 'base_url')
                        }
            selected = settings.get('active_llm_profile')
            stored_fields = {
                field: str(settings.get('llm', {}).get(field) or '').strip()
                for field in ('api_key', 'model', 'base_url')
            }
            if selected in self._profiles and self._profiles[selected] == stored_fields:
                self._set_api_fields(stored_fields)
            elif self._profiles or 'llm_profiles' not in settings:
                # Preserve the effective legacy/current settings even if an external
                # editor changed llm independently of the saved profile selection.
                name = '当前配置'
                suffix = 2
                while name in self._profiles:
                    name = f'当前配置 {suffix}'
                    suffix += 1
                if any(stored_fields.values()):
                    self._profiles[name] = stored_fields
                    selected = name
            self._rebuild_profiles(selected)
        except Exception:
            self._load_failed = True
            QMessageBox.warning(self, '设置读取失败', '无法读取本机配置，请检查配置文件后重新打开设置。')

    def save_settings(self):
        if self._load_failed:
            return False
        api_key = self.api_key_edit.text().strip()
        model_name = self.model_name_edit.text().strip()
        model_url = self.model_url_edit.text().strip()

        try:
            settings = load_settings(self._settings_path)
            paths = settings.setdefault('paths', {})
            paths['gmp_root'] = self.gmp_root_edit.text().strip()

            ui_cfg = settings.setdefault('ui', {})
            ui_cfg['theme'] = 'light' if self.theme_combo.currentIndex() == 0 else 'dark'

            llm_data = settings.setdefault('llm', {})
            llm_data['api_key'] = api_key
            llm_data['model'] = model_name
            llm_data['base_url'] = model_url
            self._stash_profile()
            settings['llm_profiles'] = [dict(name=name, **data) for name, data in self._profiles.items()]
            settings['active_llm_profile'] = self._active_profile
            save_settings(settings, self._settings_path)
            return True
        except Exception:
            # Exceptions from parsing/storage may contain sensitive configuration.
            QMessageBox.warning(self, '设置保存失败', '保存配置失败，请检查配置文件和目录权限后重试。')
            return False


class NewProjectDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('新建项目')
        self.resize(640, 240)
        self.setObjectName('NewProjectDialog')

        main_layout = QVBoxLayout(self)
        form_layout = QFormLayout()

        project_parent_row = QWidget()
        project_parent_layout = QHBoxLayout(project_parent_row)
        project_parent_layout.setContentsMargins(0, 0, 0, 0)
        project_parent_layout.setSpacing(6)
        self.project_parent_edit = QLineEdit()
        self.project_parent_edit.setPlaceholderText('请选择或输入项目保存路径')
        self.project_parent_edit.setText(str(self._get_project_parent_path()))
        self.project_parent_btn = QPushButton('浏览...')
        self.project_parent_btn.clicked.connect(self.choose_project_parent)
        project_parent_layout.addWidget(self.project_parent_edit)
        project_parent_layout.addWidget(self.project_parent_btn)

        self.project_name_edit = QLineEdit()
        self.project_name_edit.setPlaceholderText('请输入项目名')

        self.max_iter_spin = QSpinBox()
        self.max_iter_spin.setRange(1, 9999)
        self.max_iter_spin.setValue(4)

        self.candidate_count_spin = QSpinBox()
        self.candidate_count_spin.setRange(1, 16)
        self.candidate_count_spin.setValue(2)

        self.max_rounds_spin = QSpinBox()
        self.max_rounds_spin.setRange(1, 50)
        self.max_rounds_spin.setValue(2)
        self.max_rounds_spin.setToolTip('大轮按此数量运行；每个候选方案的小迭代达到停止条件后可提前结束')

        form_layout.addRow('项目保存路径', project_parent_row)
        form_layout.addRow('项目名', self.project_name_edit)
        form_layout.addRow('单轮最大调优次数', self.max_iter_spin)
        form_layout.addRow('候选工作区数量', self.candidate_count_spin)
        form_layout.addRow('最大迭代轮数', self.max_rounds_spin)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.on_accept)
        buttons.rejected.connect(self.reject)

        main_layout.addLayout(form_layout)
        main_layout.addWidget(buttons)

        self.project_root = None
        self.project_json_path = None

    def _read_gmp_root(self):
        return get_gmp_root(load_settings())

    def _get_project_parent_path(self):
        if hasattr(self, 'project_parent_edit'):
            raw_path = self.project_parent_edit.text().strip()
            if raw_path:
                return resolve_motorai_path(raw_path, raw_path)
        return get_output_root(load_settings())

    def choose_project_parent(self):
        current_path = str(self._get_project_parent_path())
        folder = QFileDialog.getExistingDirectory(self, '选择项目保存路径', current_path)
        if folder:
            self.project_parent_edit.setText(folder)

    def _get_template_project_path(self):
        return MOTORAI_ROOT / 'Generate' / 'Example' / 'mcs_pmsm_nt'

    def _save_output_root(self, project_parent: Path):
        settings = load_settings()
        paths = settings.setdefault('paths', {})
        paths['output_root'] = str(project_parent.resolve())
        save_settings(settings)

    def _build_project_data(self, project_root, template_root: Path, candidate_count: int):
        return {
            'schema_version': 1,
            'workspace_mode': 'competition',
            'candidate_count': int(candidate_count),
            'max_rounds': int(self.max_rounds_spin.value()),
            'template_project_path': str(template_root),
            'gmp_path': self._read_gmp_root(),
            'paths': {
                'candidates_dir': 'candidates',
                'common_dir': 'common',
                'record_file': 'record.json',
                'competition_file': 'competition.json',
            },
            'objective_text': '',
            'task_type': '',
            'max_iterations': int(self.max_iter_spin.value()),
            'objective': '',
            'available_signals': [],
            'signals': {},
            'targets': {},
            'events': {},
            'metrics': [],
            'tuning_policy': {},
            'stop_conditions': {},
            'selected_loops': [],
        }

    def on_accept(self):
        project_name = self.project_name_edit.text().strip()

        if not project_name:
            QMessageBox.warning(self, '提示', '请先填写项目名。')
            return

        gmp_root = self._read_gmp_root()
        if not gmp_root:
            QMessageBox.warning(self, '提示', '请先在“设置”中配置 GMP 根目录。')
            return

        project_parent = self._get_project_parent_path()
        if project_parent is None:
            QMessageBox.warning(self, '提示', '无法确定项目保存路径。')
            return
        project_parent = project_parent.expanduser()

        project_root = project_parent / project_name
        if project_root.exists():
            QMessageBox.warning(self, '提示', f'项目目录已存在：{project_root}')
            return

        template_root = self._get_template_project_path()
        if template_root is None or not template_root.exists():
            QMessageBox.warning(
                self,
                '提示',
                f'模板文件夹不存在：{template_root}',
            )
            return

        try:
            project_parent.mkdir(parents=True, exist_ok=True)
            project_root.mkdir(parents=True, exist_ok=False)
            self._save_output_root(project_parent)

            candidate_count = int(self.candidate_count_spin.value())
            project_data = self._build_project_data(project_root, template_root, candidate_count)
            self.project_json_path = project_root / f'{project_name}.json'
            with open(self.project_json_path, 'w', encoding='utf-8') as f:
                json.dump(project_data, f, ensure_ascii=False, indent=2)

            self.project_root = project_root
            competition_manifest = init_candidates(
                self.project_json_path,
                candidate_count,
                force=False,
                template_root=template_root,
            )
            QMessageBox.information(
                self,
                '完成',
                (
                    f'项目已创建：{self.project_json_path}\n'
                    f'候选工作区：{competition_manifest.get("candidate_count", candidate_count)} 个\n'
                    '每个候选的 project 下均包含 simulate 和 f280049c 工程\n'
                    f'候选策略文件：{project_root / "common" / "candidate_profiles.json"}'
                ),
            )
            self.accept()
        except Exception as exc:
            QMessageBox.critical(self, '错误', f'创建项目失败：{exc}')
