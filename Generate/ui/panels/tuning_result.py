from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from PyQt5.QtCore import QFileSystemWatcher, QThread, pyqtSignal
from PyQt5.QtCore import Qt
import html
import json
import os
from pathlib import Path

import core.paths  # noqa: F401 — 把仓库根目录加入 sys.path（motorai_config）
from core import result_summary as rsum
from motorai_config import get_llm_settings, load_settings
from widgets.chat import call_ui_chat_model
from styles.theme import current_theme, ghost_button_qss


class AgentAnalysisTranslator(QThread):
    """把调优 Agent 的英文分析译成中文；使用设置中保存的 API 方案（接口地址、模型、Key）。"""

    success = pyqtSignal(str, str, str)   # digest, translated, model
    failure = pyqtSignal(str, str)        # digest, error

    def __init__(self, digest: str, original: str, parent=None):
        super().__init__(parent)
        self.digest = digest
        self.original = original

    def run(self):
        try:
            llm = get_llm_settings(load_settings())
            if not llm.get('api_key'):
                raise RuntimeError('设置中没有 API Key，请在“设置 → API 配置方案”中填写')
            if not llm.get('base_url') or not llm.get('model'):
                raise RuntimeError('设置中没有接口地址或模型名称')
            translated = call_ui_chat_model(self.original, rsum.TRANSLATION_SYSTEM_PROMPT,
                                            temperature=llm.get('temperature', 0.2))
            if not str(translated or '').strip():
                raise RuntimeError('模型返回为空')
            self.success.emit(self.digest, str(translated), str(llm.get('model')))
        except Exception as exc:
            self.failure.emit(self.digest, str(exc))


def _short_id(candidate_id: str) -> str:
    """candidate_01 → C01"""
    import re
    m = re.match(r'candidate_(\d+)$', str(candidate_id))
    return f'C{m.group(1)}' if m else str(candidate_id)


class TuningResultPanel(QWidget):
    def __init__(self, project_json_getter=None, parent=None):
        super().__init__(parent)
        self.project_json_getter = project_json_getter
        self._competition_details_data = {}
        self._last_source_path = ''
        # Agent 分析：原文、译文、是否展开、翻译线程
        self._agent_original = ''
        self._agent_digest = ''
        self._agent_translation = ''
        self._agent_model = ''
        self._agent_error = ''
        self._agent_show_original = False
        self._agent_worker = None
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(self._on_watch_triggered)
        self._watcher.directoryChanged.connect(self._on_watch_triggered)
        self._watched_paths = set()
        t = current_theme()
        self.setObjectName('tuningResultPanel')
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(f'QWidget#tuningResultPanel{{background:{t.panel};border:none;}}')

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        title_row = QWidget()
        title_row.setAttribute(Qt.WA_StyledBackground, True)
        title_row.setStyleSheet(f'background:{t.panel};border:none;')
        title_layout = QHBoxLayout(title_row)
        title_layout.setContentsMargins(8, 4, 8, 4)
        title_label = QLabel('调优结果')
        title_label.setStyleSheet(f'font-size:14px;font-weight:600;color:{t.muted};')
        title_layout.addWidget(title_label)
        title_layout.addStretch()
        self.open_best_btn = QPushButton('打开最优方案')
        self.open_best_btn.setStyleSheet(ghost_button_qss(padding='4px 10px'))
        self.open_best_btn.clicked.connect(self._open_best_candidate_folder)
        title_layout.addWidget(self.open_best_btn)
        refresh_btn = QPushButton('刷新结果')
        refresh_btn.setStyleSheet(ghost_button_qss(padding='4px 10px'))
        refresh_btn.clicked.connect(self.refresh_from_project)
        title_layout.addWidget(refresh_btn)

        self.result_scroll = QScrollArea()
        self.result_scroll.setWidgetResizable(True)
        self.result_scroll.setFrameShape(QFrame.NoFrame)
        self.result_scroll.setStyleSheet(
            f'QScrollArea{{background:{t.panel};border:none;}}'
            f'QScrollArea > QWidget > QWidget{{background:{t.panel};}}'
        )

        result_body = QWidget()
        result_body.setStyleSheet(f'background:{t.panel};border:none;')
        result_layout = QVBoxLayout(result_body)
        result_layout.setContentsMargins(8, 8, 8, 8)
        result_layout.setSpacing(8)

        self.score_card = QFrame()
        self.score_card.setObjectName('scoreCard')
        self.score_card.setStyleSheet(self._card_qss('scoreCard'))
        score_layout = QHBoxLayout(self.score_card)
        score_layout.setContentsMargins(12, 10, 12, 10)
        score_text_layout = QVBoxLayout()
        score_text_layout.setSpacing(2)
        score_caption = QLabel('综合评分')
        score_caption.setStyleSheet(f'font-size:12px;color:{t.muted};')
        score_text_layout.addWidget(score_caption)
        score_value_row = QHBoxLayout()
        score_value_row.setSpacing(4)
        self.score_label = QLabel('—')
        self.score_label.setStyleSheet(f'font-size:28px;font-weight:700;color:{t.text_strong};')
        score_value_row.addWidget(self.score_label)
        score_unit = QLabel('/ 100')
        score_unit.setStyleSheet(f'font-size:12px;color:{t.muted};padding-top:10px;')
        score_value_row.addWidget(score_unit)
        score_value_row.addStretch()
        score_text_layout.addLayout(score_value_row)
        score_layout.addLayout(score_text_layout, 1)
        self.status_badge = QLabel()
        self.status_badge.setAlignment(Qt.AlignCenter)
        self.status_badge.hide()
        score_layout.addWidget(self.status_badge, 0, Qt.AlignTop)
        result_layout.addWidget(self.score_card)

        self.summary_card = QFrame()
        self.summary_card.setObjectName('summaryCard')
        self.summary_card.setStyleSheet(self._card_qss('summaryCard'))
        summary_layout = QVBoxLayout(self.summary_card)
        summary_layout.setContentsMargins(12, 10, 12, 12)
        summary_layout.setSpacing(8)
        summary_title = QLabel('结果摘要')
        summary_title.setStyleSheet(f'font-size:12px;font-weight:600;color:{t.text_strong};')
        summary_layout.addWidget(summary_title)
        self.summary_label = QLabel('等待生成调优结果…')
        self.summary_label.setTextFormat(Qt.RichText)
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.summary_label.setStyleSheet(f'font-size:13px;color:{t.text};line-height:1.6;')
        summary_layout.addWidget(self.summary_label)
        self.reason_title = QLabel('胜出原因')
        self.reason_title.setStyleSheet(f'font-size:12px;font-weight:600;color:{t.muted};padding-top:4px;')
        self.reason_label = QLabel()
        self.reason_label.setWordWrap(True)
        self.reason_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.reason_label.setStyleSheet(f'font-size:13px;color:{t.text};')
        summary_layout.addWidget(self.reason_title)
        summary_layout.addWidget(self.reason_label)
        self.reason_title.hide()
        self.reason_label.hide()
        result_layout.addWidget(self.summary_card)

        self.agent_card = QFrame()
        self.agent_card.setObjectName('agentCard')
        self.agent_card.setStyleSheet(self._card_qss('agentCard'))
        agent_layout = QVBoxLayout(self.agent_card)
        agent_layout.setContentsMargins(12, 8, 12, 8)
        agent_layout.setSpacing(6)
        agent_header = QHBoxLayout()
        agent_header.setSpacing(6)
        self.agent_toggle = QPushButton('▸ Agent 分析')
        self.agent_toggle.setCheckable(True)
        self.agent_toggle.setCursor(Qt.PointingHandCursor)
        self.agent_toggle.setToolTip('调优 Agent 最后一次迭代后的分析（英文原文）。展开后用设置中的模型翻译，译文会缓存。')
        self.agent_toggle.setStyleSheet(
            f'QPushButton{{font-size:12px;font-weight:600;color:{t.text_strong};background:transparent;'
            f'border:none;padding:0;text-align:left;}}'
            f'QPushButton:hover{{color:{t.primary};}}'
        )
        self.agent_toggle.toggled.connect(self._on_agent_toggled)
        agent_header.addWidget(self.agent_toggle)
        agent_header.addStretch()
        self.agent_status = QLabel('')
        self.agent_status.setStyleSheet(f'font-size:11px;color:{t.muted};')
        agent_header.addWidget(self.agent_status)
        self.agent_switch_btn = QPushButton('查看原文')
        self.agent_switch_btn.setStyleSheet(ghost_button_qss(padding='2px 8px'))
        self.agent_switch_btn.clicked.connect(self._on_agent_switch)
        self.agent_switch_btn.hide()
        agent_header.addWidget(self.agent_switch_btn)
        agent_layout.addLayout(agent_header)
        self.agent_label = QLabel()
        self.agent_label.setTextFormat(getattr(Qt, 'MarkdownText', Qt.PlainText))
        self.agent_label.setWordWrap(True)
        self.agent_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.agent_label.setStyleSheet(f'font-size:13px;color:{t.text};')
        self.agent_label.hide()
        agent_layout.addWidget(self.agent_label)
        self.agent_card.hide()
        result_layout.addWidget(self.agent_card)

        self.candidates_card = QFrame()
        self.candidates_card.setObjectName('candidatesCard')
        self.candidates_card.setStyleSheet(self._card_qss('candidatesCard'))
        candidates_layout = QVBoxLayout(self.candidates_card)
        candidates_layout.setContentsMargins(12, 10, 12, 12)
        candidates_layout.setSpacing(8)
        candidates_title = QLabel('候选方案')
        candidates_title.setStyleSheet(f'font-size:12px;font-weight:600;color:{t.text_strong};')
        candidates_layout.addWidget(candidates_title)
        self.candidates_table = QTableWidget(0, 4)
        self.candidates_table.setHorizontalHeaderLabels(('方案', '得分', '状态', '停止原因'))
        self.candidates_table.verticalHeader().hide()
        self.candidates_table.setShowGrid(False)
        self.candidates_table.setAlternatingRowColors(True)
        self.candidates_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.candidates_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.candidates_table.setFocusPolicy(Qt.NoFocus)
        self.candidates_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.candidates_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.candidates_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.candidates_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.candidates_table.setStyleSheet(
            f'QTableWidget{{background:{t.surface};alternate-background-color:{t.panel};border:none;'
            f'color:{t.text};font-size:12px;}}'
            f'QHeaderView::section{{background:{t.panel};color:{t.muted};border:none;'
            f'border-bottom:1px solid {t.border};padding:5px 6px;font-weight:600;}}'
            f'QTableWidget::item{{border:none;padding:4px 6px;}}'
        )
        candidates_layout.addWidget(self.candidates_table)
        self.candidates_card.hide()
        result_layout.addWidget(self.candidates_card)
        result_layout.addStretch()
        self.result_scroll.setWidget(result_body)

        self.source_label = QLabel('来源：未加载项目')
        self.source_label.setStyleSheet(
            f'font-size:11px;color:{t.subtle};background:{t.panel};border:none;padding:4px 8px 8px 8px;'
        )
        self.source_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        layout.addWidget(title_row)
        layout.addWidget(self.result_scroll, 1)
        layout.addWidget(self.source_label)

        self.refresh_from_project()

    @staticmethod
    def _card_qss(object_name):
        t = current_theme()
        return (
            f'QFrame#{object_name}{{background:{t.surface};border:1px solid {t.border};border-radius:8px;}}'
            f'QFrame#{object_name} QLabel{{background:transparent;border:none;}}'
        )

    def _project_json_path(self):
        if callable(self.project_json_getter):
            return self.project_json_getter()
        return None

    @staticmethod
    def _format_score(value):
        if value is None:
            return '—'
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)

    def _tuning_result_path(self):
        project_json = self._project_json_path()
        if not project_json:
            return None
        try:
            return Path(project_json).parent / 'tuning_result.json'
        except Exception:
            return None

    def _project_dir(self):
        project_json = self._project_json_path()
        if not project_json:
            return None
        try:
            return Path(project_json).parent
        except Exception:
            return None

    @staticmethod
    def _read_json(path: Path):
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)

    def _competition_result_path(self):
        project_dir = self._project_dir()
        if project_dir is None:
            return None
        for name in ('competition_run_result.json', 'competition_dry_run_result.json'):
            path = project_dir / name
            if path.exists():
                return path
        return None

    def _competition_details(self, competition_payload):
        if not isinstance(competition_payload, dict):
            return {}
        scoreboard = competition_payload.get('scoreboard')
        scoreboard_list = [item for item in scoreboard if isinstance(item, dict)] if isinstance(scoreboard, list) else []

        # 从 scoreboard 最高分推导 winner_id，而非盲信 competition_run_result 的
        # winner 字段（winner 只代表最后一轮胜者，可能比前轮最高分低）。
        best_id = ''
        best_score = None
        for item in scoreboard_list:
            score = item.get('overall_score')
            if isinstance(score, (int, float)):
                if best_score is None or float(score) > best_score:
                    best_score = float(score)
                    best_id = str(item.get('candidate_id') or '')

        # 检查 iteration_summary.json 是否有跨轮全局最优
        winner_reason = str(competition_payload.get('winner_reason') or '').strip()
        iteration_summary_path = self._iteration_summary_path()
        global_best_round: int | None = None
        if iteration_summary_path is not None:
            try:
                summary = self._read_json(iteration_summary_path)
            except Exception:
                summary = {}
            overview = summary.get('overview') if isinstance(summary, dict) else {}
            overview = overview if isinstance(overview, dict) else {}
            global_cid = str(overview.get('best_score_candidate', '') or '')
            global_round = overview.get('best_score_round')
            global_score = overview.get('best_score_overall')
            if global_cid and isinstance(global_round, int) and isinstance(global_score, (int, float)):
                if best_score is None or float(global_score) > best_score:
                    best_score = float(global_score)
                    best_id = global_cid
                    global_best_round = global_round
                    best_round_name = f'第 {global_round} 轮'
                    if not winner_reason:
                        winner_reason = f'全局最优来自 {best_round_name} 的 {global_cid}（{best_score:.2f} 分）。'
                    else:
                        winner_reason = (
                            f'[全局最优：{best_round_name} {global_cid}（{best_score:.2f} 分）]\n{winner_reason}'
                        )

        # ── 当全局最优在历史轮次时，加载该轮的 scoreboard ──────────
        #    competition_run_result.json 只含最后一轮的 scoreboard，
        #    历史轮次的数据需从 rounds/round_N/round_feedback.json 读取。
        if global_best_round is not None:
            project_dir = self._project_dir()
            if project_dir is not None:
                fb_path = project_dir / 'rounds' / f'round_{global_best_round:02d}' / 'round_feedback.json'
                if fb_path.exists():
                    try:
                        fb = self._read_json(fb_path)
                    except Exception:
                        fb = {}
                    fb_scoreboard = fb.get('scoreboard')
                    fb_candidates = {
                        c['candidate_id']: c
                        for c in (fb.get('candidates') or [])
                        if isinstance(c, dict) and c.get('candidate_id')
                    }
                    if isinstance(fb_scoreboard, list) and fb_scoreboard:
                        enriched = []
                        for item in fb_scoreboard:
                            if not isinstance(item, dict):
                                continue
                            cid = str(item.get('candidate_id') or '')
                            cand = fb_candidates.get(cid, {})
                            fe = cand.get('final_evaluation') if isinstance(cand.get('final_evaluation'), dict) else {}
                            enriched.append({
                                'candidate_id': cid,
                                'overall_score': item.get('overall_score'),
                                'status': fe.get('status', 'completed'),
                                'stop_reason': '历史轮次最优',
                            })
                        if enriched:
                            scoreboard_list = enriched
                            # 重新确认 best_id（以防 round_feedback 与
                            # iteration_summary 不一致）
                            enriched.sort(key=lambda x: float(x.get('overall_score') or 0), reverse=True)
                            best_id = str(enriched[0].get('candidate_id') or best_id)

        return {
            'winner_reason': winner_reason,
            'requirement_satisfied': competition_payload.get('requirement_satisfied'),
            'scoreboard': scoreboard_list,
            'winner_id': best_id,
        }

    def _iteration_summary_path(self):
        project_dir = self._project_dir()
        if project_dir is None:
            return None
        path = project_dir / 'rounds' / 'iteration_summary.json'
        return path if path.exists() else None

    def _candidate_result_from_competition(self, competition_payload):
        if not isinstance(competition_payload, dict):
            return None

        best_from_scoreboard: tuple[float, Path] | None = None
        fallback_items = []

        # ── 1. 当前轮 scoreboard 中取最高分 ──────────────────────────
        scoreboard = competition_payload.get('scoreboard')
        if isinstance(scoreboard, list):
            scored_items = []
            fallback_items = []
            for item in scoreboard:
                if not isinstance(item, dict):
                    continue
                path_text = item.get('tuning_result')
                if not path_text:
                    continue
                path = Path(str(path_text))
                if not path.exists():
                    continue
                score = item.get('overall_score')
                if isinstance(score, (int, float)):
                    scored_items.append((float(score), path))
                else:
                    fallback_items.append(path)
            if scored_items:
                scored_items.sort(key=lambda pair: pair[0], reverse=True)
                best_from_scoreboard = scored_items[0]

        # ── 2. 检查 iteration_summary.json 是否有跨轮全局最优 ──────
        #    前几轮的 candidate 可能比当前轮最高分更高，且其
        #    tuning_result.json 保留在 rounds/ 备份目录中。
        global_best_path: Path | None = None
        global_best_score: float | None = None
        iteration_summary_path = self._iteration_summary_path()
        if iteration_summary_path is not None:
            try:
                summary = self._read_json(iteration_summary_path)
            except Exception:
                summary = {}
            overview = summary.get('overview') if isinstance(summary, dict) else {}
            overview = overview if isinstance(overview, dict) else {}
            candidate_id = str(overview.get('best_score_candidate', '') or '')
            best_round = overview.get('best_score_round')
            score_val = overview.get('best_score_overall')
            if candidate_id and isinstance(best_round, int) and isinstance(score_val, (int, float)):
                project_dir = self._project_dir()
                if project_dir is not None:
                    candidate_tuning = (
                        project_dir / 'rounds' / f'round_{best_round:02d}'
                        / 'candidates' / candidate_id / 'tuning_result.json'
                    )
                    if not candidate_tuning.exists():
                        candidate_tuning = candidate_tuning.parent / 'log/optimize/tuning_result.json'
                    if candidate_tuning.exists():
                        global_best_score = float(score_val)
                        global_best_path = candidate_tuning

        # ── 3. 选分数更高的返回 ──────────────────────────────────────
        if global_best_path is not None and global_best_score is not None:
            if best_from_scoreboard is None or global_best_score > best_from_scoreboard[0]:
                return global_best_path
        if best_from_scoreboard is not None:
            return best_from_scoreboard[1]

        if fallback_items:
            return fallback_items[0]

        # ── 4. 回退：winner / optimize 产物 ─────────────────────────
        winner = competition_payload.get('winner')
        if isinstance(winner, dict):
            winner_path = winner.get('tuning_result')
            if winner_path:
                path = Path(str(winner_path))
                if path.exists():
                    return path

        optimize_items = competition_payload.get('optimize')
        if isinstance(optimize_items, list):
            for item in optimize_items:
                if not isinstance(item, dict):
                    continue
                outputs = item.get('outputs')
                if not isinstance(outputs, dict):
                    continue
                path_text = outputs.get('tuning_result')
                if path_text:
                    path = Path(str(path_text))
                    if path.exists():
                        return path
        return None

    def _open_best_candidate_folder(self):
        """打开全局最优候选方案的文件夹。"""
        candidate_dir = self._best_candidate_dir()
        if candidate_dir is None:
            return
        os.startfile(str(candidate_dir))

    def _best_candidate_dir(self) -> Path | None:
        """从 competition_run_result.json 中解析最优候选方案的目录。"""
        competition_path = self._competition_result_path()
        if competition_path is None:
            return None
        try:
            payload = self._read_json(competition_path)
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None

        result_path = self._candidate_result_from_competition(payload)
        if result_path is None:
            return None
        return result_path.parents[2] if result_path.parent.name == 'optimize' else result_path.parent

    def _resolve_result_source(self):
        root_result = self._tuning_result_path()
        if root_result is not None and root_result.exists():
            return root_result, None

        competition_path = self._competition_result_path()
        if competition_path is None:
            return None, None

        try:
            competition_payload = self._read_json(competition_path)
        except Exception:
            return None, None

        candidate_result = self._candidate_result_from_competition(competition_payload)
        return candidate_result, competition_payload

    def _clear_watch_paths(self):
        paths = list(self._watched_paths)
        if paths:
            try:
                self._watcher.removePaths(paths)
            except Exception:
                pass
        self._watched_paths.clear()

    def _set_watch_path(self, path: Path | None):
        if path is None:
            return
        path_text = str(path)
        if path_text not in self._watched_paths and path.exists():
            try:
                if self._watcher.addPath(path_text):
                    self._watched_paths.add(path_text)
            except Exception:
                pass

    def _sync_watch_paths(self):
        tuning_result_path = self._tuning_result_path()
        competition_result_path = self._competition_result_path()
        competition_candidate_result_path = None
        project_json = self._project_json_path()
        project_dir = None
        if project_json:
            try:
                project_dir = Path(project_json).parent
            except Exception:
                project_dir = None

        desired_paths = set()
        if project_dir is not None:
            desired_paths.add(str(project_dir))
        if tuning_result_path is not None and tuning_result_path.exists():
            desired_paths.add(str(tuning_result_path))
        summary_path = self._iteration_summary_path()
        if summary_path is not None:
            desired_paths.add(str(summary_path))
        if competition_result_path is not None and competition_result_path.exists():
            desired_paths.add(str(competition_result_path))
            try:
                competition_payload = self._read_json(competition_result_path)
                candidate_result = self._candidate_result_from_competition(competition_payload)
                if candidate_result is not None and candidate_result.exists():
                    competition_candidate_result_path = candidate_result
                    desired_paths.add(str(candidate_result))
            except Exception:
                pass

        current_paths = set(self._watched_paths)
        to_remove = list(current_paths - desired_paths)
        if to_remove:
            try:
                self._watcher.removePaths(to_remove)
            except Exception:
                pass
            for path_text in to_remove:
                self._watched_paths.discard(path_text)

        if summary_path is not None:
            self._set_watch_path(summary_path)
        if project_dir is not None:
            self._set_watch_path(project_dir)
        if tuning_result_path is not None and tuning_result_path.exists():
            self._set_watch_path(tuning_result_path)
        if competition_result_path is not None and competition_result_path.exists():
            self._set_watch_path(competition_result_path)
        if competition_candidate_result_path is not None and competition_candidate_result_path.exists():
            self._set_watch_path(competition_candidate_result_path)

    def _on_watch_triggered(self, _path: str):
        self.refresh_from_project()

    def _set_status_badge(self, text, kind='neutral'):
        t = current_theme()
        palettes = {
            'success': (t.success_bg, t.success_border, t.success_text),
            'error': (t.error_bg, t.error_border, t.error_text),
            'neutral': (t.primary_soft, t.primary_border, t.primary_text),
        }
        background, border, color = palettes.get(kind, palettes['neutral'])
        self.status_badge.setText(text)
        self.status_badge.setStyleSheet(
            f'font-size:11px;font-weight:600;color:{color};background:{background};'
            f'border:1px solid {border};border-radius:9px;padding:3px 8px;'
        )
        self.status_badge.show()

    def _hide_status_badge(self):
        self.status_badge.clear()
        self.status_badge.hide()

    @staticmethod
    def _display_status(value):
        text = str(value or '').strip()
        aliases = {
            'completed': '已完成',
            'complete': '已完成',
            'success': '成功',
            'succeeded': '成功',
            'failed': '失败',
            'error': '异常',
            'running': '运行中',
            'pending': '等待中',
            'skipped': '已跳过',
            'stopped': '已停止',
        }
        return aliases.get(text.lower(), text or '—')

    @staticmethod
    def _display_stop_reason(value):
        text = str(value or '').strip()
        aliases = {
            'requirement_satisfied': '已满足需求',
            'max_iterations': '达到最大迭代次数',
            'completed': '正常完成',
            'failed': '运行失败',
            'cancelled': '已取消',
            'canceled': '已取消',
            'timeout': '运行超时',
        }
        return aliases.get(text.lower(), text or '—')

    def _populate_candidates(self, details):
        scoreboard = details.get('scoreboard') if isinstance(details, dict) else []
        scoreboard = scoreboard if isinstance(scoreboard, list) else []
        self.candidates_table.setRowCount(len(scoreboard))
        winner_id = str(details.get('winner_id') or '') if isinstance(details, dict) else ''
        t = current_theme()
        for row, item in enumerate(scoreboard):
            candidate_id = str(item.get('candidate_id') or '—')
            is_winner = bool(winner_id and candidate_id == winner_id)
            short = _short_id(candidate_id)
            values = (
                f'{short}（最佳）' if is_winner else short,
                self._format_score(item.get('overall_score')),
                self._display_status(item.get('status')),
                self._display_stop_reason(item.get('stop_reason')),
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setTextAlignment(Qt.AlignCenter)
                if is_winner:
                    cell.setBackground(QColor(t.primary_soft))
                    cell.setForeground(QColor(t.primary_text))
                self.candidates_table.setItem(row, column, cell)
            self.candidates_table.setRowHeight(row, 30)

        if scoreboard:
            table_height = self.candidates_table.horizontalHeader().height() + min(len(scoreboard), 4) * 30 + 2
            self.candidates_table.setFixedHeight(table_height)
            self.candidates_card.show()
        else:
            self.candidates_card.hide()

    # ── 结果摘要 ──────────────────────────────────────────────────────

    @staticmethod
    def _summary_colors():
        t = current_theme()
        return {'text': t.text, 'muted': t.muted, 'good': t.success_text, 'bad': t.error_text}

    def _render(self, score_value, summary_html, source_path, all_met=None, details=None, message=''):
        details = details if isinstance(details, dict) else {}
        if isinstance(score_value, (int, float)):
            self.score_label.setText(rsum._fmt_score(float(score_value)))
        else:
            self.score_label.setText('—')

        if score_value is None:
            self._hide_status_badge()
        elif all_met is True or (all_met is None and details.get('requirement_satisfied') is True):
            self._set_status_badge('满足需求', 'success')
        elif all_met is False or details.get('requirement_satisfied') is False:
            self._set_status_badge('继续调优')
        else:
            self._set_status_badge('调优完成', 'success')

        if summary_html:
            self.summary_label.setText(summary_html)
        else:
            self.summary_label.setText(html.escape(
                message or '运行调优后，这里将显示评分、结果摘要和候选方案对比。'))

        reason = str(details.get('winner_reason') or '').strip()
        self.reason_label.setText(reason)
        self.reason_title.setVisible(bool(reason))
        self.reason_label.setVisible(bool(reason))
        self._populate_candidates(details)

        if source_path:
            source_path = Path(source_path)
            project_dir = self._project_dir()
            try:
                shown = source_path.relative_to(project_dir) if project_dir else source_path.name
            except ValueError:
                shown = source_path.name
            self.source_label.setText(f'来源：{shown}')
            self.source_label.setToolTip(str(source_path))
        else:
            self.source_label.setText('来源：尚无调优结果')
            self.source_label.setToolTip('')

    def refresh_from_project(self):
        """全部由本地文件生成，不调用大模型，打开即显示。"""
        self._sync_watch_paths()
        tuning_result_path, competition_payload = self._resolve_result_source()
        details = self._competition_details(competition_payload)
        self._competition_details_data = details
        project_dir = self._project_dir()
        project_json = self._project_json_path()
        project_json = Path(project_json) if project_json else None

        payload, read_error = {}, ''
        if tuning_result_path is not None and tuning_result_path.exists():
            try:
                payload = self._read_json(tuning_result_path)
            except Exception as exc:
                read_error = f'读取 {tuning_result_path.name} 失败：{exc}'

        summary = None
        if project_dir is not None:
            try:
                summary = rsum.build_summary(project_dir, project_json)
            except Exception as exc:  # 摘要出错时退回到 tuning_result.json
                read_error = read_error or f'生成结果摘要失败：{type(exc).__name__}: {exc}'
        if summary is None:
            final_eval = payload.get('final_evaluation') if isinstance(payload, dict) else None
            if isinstance(final_eval, dict) and final_eval:
                summary = rsum.build_summary_from_evaluation(final_eval, project_json)

        agent_source = tuning_result_path
        if summary is not None and summary.best is not None:
            best_path = rsum.best_tuning_result_path(summary.best)
            if best_path is not None and best_path != tuning_result_path:
                agent_source = best_path
                try:
                    agent_payload = self._read_json(best_path)
                except Exception:
                    agent_payload = payload
            else:
                agent_payload = payload
            source = summary.best.iteration.folder
        else:
            agent_payload = payload
            source = tuning_result_path if tuning_result_path is not None and tuning_result_path.exists() else None
        self._last_source_path = str(agent_source or '')
        self._set_agent_original(rsum.agent_analysis_from_payload(agent_payload))

        if summary is None:
            self._render(None, '', source, None, details,
                         read_error or ('还没有成功评价的迭代。' if source else ''))
            return
        self._render(summary.score, rsum.summary_html(summary, self._summary_colors()), source,
                     summary.all_met, details)

    # ── Agent 分析（折叠，展开时才翻译，译文缓存在 log/ui）────────────

    def _set_agent_original(self, text):
        text = (text or '').strip()
        if not text:
            self._agent_original = self._agent_digest = ''
            self._agent_translation = ''
            self.agent_card.hide()
            return
        self.agent_card.show()
        digest = rsum.text_digest(text)
        if digest == self._agent_digest:
            return
        self._agent_original, self._agent_digest = text, digest
        self._agent_translation, self._agent_model, self._agent_error = '', '', ''
        self._agent_show_original = False
        project_dir = self._project_dir()
        cached = rsum.cached_translation(project_dir, text) if project_dir is not None else None
        if cached:
            self._agent_translation = cached['text']
            self._agent_model = str(cached.get('model') or '')
        if self.agent_toggle.isChecked():
            self._ensure_agent_translation()
        self._update_agent_view()

    def _on_agent_toggled(self, checked):
        self.agent_toggle.setText(('▾ ' if checked else '▸ ') + 'Agent 分析')
        if checked:
            self._ensure_agent_translation()
        self._update_agent_view()

    def _agent_worker_running(self, digest=None):
        worker = self._agent_worker
        if worker is None or not worker.isRunning():
            return False
        return digest is None or worker.digest == digest

    def _ensure_agent_translation(self):
        if self._agent_translation or not self._agent_original or self._agent_worker_running():
            return
        self._agent_error = ''
        worker = AgentAnalysisTranslator(self._agent_digest, self._agent_original, self)
        worker.project_dir = self._project_dir()
        try:
            worker.model_hint = str(get_llm_settings(load_settings()).get('model') or '')
        except Exception:
            worker.model_hint = ''
        worker.success.connect(self._on_agent_translated)
        worker.failure.connect(self._on_agent_failed)
        worker.finished.connect(self._on_agent_worker_finished)
        self._agent_worker = worker
        worker.start()

    def _on_agent_translated(self, digest, text, model):
        worker = self.sender()
        project_dir = getattr(worker, 'project_dir', None)
        original = getattr(worker, 'original', '')
        if project_dir is not None and original:
            try:
                rsum.save_translation(project_dir, original, text, model)
            except OSError:
                pass
        if digest != self._agent_digest:
            return
        self._agent_translation = text.strip()
        self._agent_model = model
        self._update_agent_view()

    def _on_agent_failed(self, digest, error):
        if digest != self._agent_digest:
            return
        self._agent_error = error
        self._update_agent_view()

    def _on_agent_worker_finished(self):
        self._agent_worker = None
        # 翻译期间原文变了（例如又完成了一次迭代）：展开状态下接着翻译新原文
        if self.agent_toggle.isChecked() and not self._agent_translation and not self._agent_error:
            self._ensure_agent_translation()
        self._update_agent_view()

    def _on_agent_switch(self):
        self._agent_show_original = not self._agent_show_original
        self._update_agent_view()

    def _update_agent_view(self):
        expanded = self.agent_toggle.isChecked()
        self.agent_label.setVisible(expanded)
        self.agent_switch_btn.setVisible(expanded and bool(self._agent_translation))
        self.agent_status.setToolTip('')
        if self._agent_translation:
            self.agent_switch_btn.setText('查看译文' if self._agent_show_original else '查看原文')
            body = self._agent_original if self._agent_show_original else self._agent_translation
            status = f'译文 · {self._agent_model}' if self._agent_model else '译文'
            if self._agent_show_original:
                status = '英文原文'
        elif self._agent_worker_running(self._agent_digest):
            model = getattr(self._agent_worker, 'model_hint', '')
            body = self._agent_original
            status = f'正在用 {model} 翻译…' if model else '正在翻译…'
        elif self._agent_error:
            body = self._agent_original
            short = self._agent_error if len(self._agent_error) <= 40 else self._agent_error[:40] + '…'
            status = f'翻译失败：{short}（收起再展开可重试）'
            self.agent_status.setToolTip(self._agent_error)
        else:
            body = self._agent_original
            status = '英文原文'
        if not expanded:
            status = '已有译文' if self._agent_translation else '点击展开后翻译'
        self.agent_status.setText(status)
        self.agent_label.setText(body)
