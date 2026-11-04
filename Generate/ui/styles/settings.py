"""Scoped styles and icons for the settings dialog."""
from pathlib import Path

from .theme import current_theme


SETTINGS_ICON_DIR = Path(__file__).with_name('icons')


def settings_dialog_qss():
    t = current_theme()
    arrow = (SETTINGS_ICON_DIR / 'chevron-down.svg').as_posix()
    return f'''
        QFrame#settingsCard {{
            background: {t.surface}; border: 1px solid {t.border};
            border-radius: 10px;
        }}
        QLabel#settingsCardTitle {{
            background: transparent; color: {t.text_strong};
            font-weight: 600; font-size: 11pt;
        }}
        QLineEdit, QComboBox {{
            background: {t.surface}; color: {t.text};
            border: 1px solid {t.border_strong}; border-radius: 6px;
            padding: 6px 8px; min-height: 20px;
            selection-background-color: {t.selection};
            selection-color: {t.text_strong};
        }}
        QLineEdit:focus, QComboBox:focus {{ border-color: {t.primary}; }}
        QComboBox {{ padding-right: 30px; }}
        QComboBox::drop-down {{
            subcontrol-origin: padding; subcontrol-position: top right;
            width: 28px; border: none; background: transparent;
        }}
        QComboBox::down-arrow {{ image: url("{arrow}"); width: 12px; height: 12px; }}
        QComboBox QAbstractItemView {{
            background: {t.surface}; color: {t.text};
            border: 1px solid {t.border}; padding: 4px;
            selection-background-color: {t.selection};
            selection-color: {t.text_strong}; outline: none;
        }}
        QPushButton {{
            background: {t.surface}; color: {t.text};
            border: 1px solid {t.border_strong}; border-radius: 6px;
            padding: 6px 14px; min-height: 20px;
        }}
        QPushButton:hover {{ background: {t.panel_hover}; border-color: {t.primary_border}; }}
        QPushButton:pressed {{ background: {t.selection}; }}
        QPushButton#settingsSave {{ background: #2563EB; border-color: #2563EB; color: #ffffff; }}
        QPushButton#settingsSave:hover {{ background: #1D4ED8; border-color: #1D4ED8; }}
        QPushButton#settingsSave:pressed {{ background: #1E40AF; border-color: #1E40AF; }}
        QPushButton#settingsDelete {{ color: {t.error_text}; border-color: {t.error_border}; }}
        QPushButton#settingsDelete:hover {{ background: {t.error_bg}; }}
        QPushButton#settingsDelete:pressed {{ background: {t.error_bg}; border-color: {t.error_text}; }}
        QPushButton:disabled, QPushButton#settingsDelete:disabled {{
            color: {t.muted}; background: {t.surface}; border-color: {t.border};
        }}
        QLineEdit QToolButton {{
            background: transparent; border: none; border-radius: 4px;
            padding: 0; margin: 0;
        }}
        QLineEdit QToolButton:hover {{ background: {t.panel_hover}; }}
    '''
