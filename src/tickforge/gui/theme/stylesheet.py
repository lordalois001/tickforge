"""Generates a global Qt Style Sheet from theme tokens.

Usage:
    from tickforge.gui.theme import build_stylesheet
    app.setStyleSheet(build_stylesheet())
"""

from __future__ import annotations

from .colors import colors as c
from .spacing import radii as r
from .spacing import spacing as s
from .typography import fonts as f


def build_stylesheet() -> str:
    """Build the global QSS stylesheet from theme tokens."""
    return f"""
    /* ─── Base ───────────────────────────────────────────────────── */
    QWidget {{
        background-color: {c.bg_primary};
        color: {c.text_primary};
        font-family: "{f.body.family}";
        font-size: {f.body.size_px}px;
        font-weight: {f.body.weight};
    }}

    QMainWindow, QDialog {{
        background-color: {c.bg_primary};
    }}

    /* ─── Panels & Frames ───────────────────────────────────────── */
    QFrame[panel="true"] {{
        background-color: {c.bg_secondary};
        border: 1px solid {c.border_subtle};
        border-radius: {r.md}px;
    }}

    QFrame[elevated="true"] {{
        background-color: {c.bg_elevated};
        border-radius: {r.md}px;
    }}

    /* ─── Buttons ───────────────────────────────────────────────── */
    QPushButton {{
        background-color: {c.bg_elevated};
        color: {c.text_primary};
        border: 1px solid {c.border_default};
        border-radius: {r.lg}px;
        padding: {s.sm}px {s.lg}px;
        font-weight: 500;
    }}
    QPushButton:hover {{
        background-color: {c.bg_hover};
        border-color: {c.border_accent};
    }}
    QPushButton:pressed {{
        background-color: {c.bg_selected};
    }}
    QPushButton:disabled {{
        color: {c.text_disabled};
        border-color: {c.border_subtle};
    }}

    QPushButton[primary="true"] {{
        background-color: {c.accent_primary};
        color: {c.text_inverse};
        border: none;
    }}
    QPushButton[primary="true"]:hover {{
        background-color: {c.accent_bright};
    }}

    QPushButton[primary="true"]:disabled {{
        background-color: {c.accent_muted};
        color: {c.text_secondary};
    }}
    QPushButton[preset="true"] {{
        padding: {s.xs}px {s.sm}px;
        border-radius: {r.md}px;
    }}

    QPushButton[ghost="true"] {{
        background-color: transparent;
        border: none;
        color: {c.text_secondary};
    }}
    QPushButton[ghost="true"]:hover {{
        background-color: {c.bg_hover};
        color: {c.text_primary};
    }}

    QPushButton[destructive="true"] {{
        background-color: {c.bearish};
        color: white;
        border: none;
    }}

    /* ─── Inputs ────────────────────────────────────────────────── */
    QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateEdit, QDateTimeEdit {{
        background-color: {c.bg_primary};
        color: {c.text_primary};
        border: 1px solid {c.border_subtle};
        border-radius: {r.md}px;
        padding: {s.xs + 2}px {s.sm + 2}px;
        selection-background-color: {c.accent_muted};
    }}
    QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
    QComboBox:focus, QDateEdit:focus {{
        border-color: {c.accent_primary};
    }}
    QLineEdit:disabled, QSpinBox:disabled {{
        color: {c.text_disabled};
        background-color: {c.bg_secondary};
    }}

    QComboBox::drop-down {{ border: none; width: 24px; }}
    QComboBox::down-arrow {{
        width: 10px; height: 10px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {c.bg_elevated};
        color: {c.text_primary};
        border: 1px solid {c.border_default};
        selection-background-color: {c.bg_selected};
        outline: none;
    }}

    /* ─── Labels ────────────────────────────────────────────────── */
    QLabel {{
        background: transparent;
        color: {c.text_primary};
    }}
    QLabel[secondary="true"] {{
        color: {c.text_secondary};
    }}
    QLabel[label="true"] {{
        color: {c.text_secondary};
        font-size: {f.label.size_px}px;
        font-weight: {f.label.weight};
        text-transform: uppercase;
        letter-spacing: 0.5px;
    }}
    QLabel[heading="true"] {{
        color: {c.text_primary};
        font-size: {f.heading.size_px}px;
        font-weight: {f.heading.weight};
    }}
    QLabel[mono="true"] {{
        font-family: "{f.mono.family}";
        font-size: {f.mono.size_px}px;
    }}
    QLabel[bullish="true"] {{ color: {c.bullish}; }}
    QLabel[bearish="true"] {{ color: {c.bearish}; }}

    /* ─── Tabs ──────────────────────────────────────────────────── */
    QTabWidget::pane {{
        background-color: {c.bg_primary};
        border: none;
        border-top: 1px solid {c.border_subtle};
    }}
    QTabBar::tab {{
        background-color: transparent;
        color: {c.text_secondary};
        padding: {s.sm}px {s.lg}px;
        border: none;
        border-bottom: 2px solid transparent;
        font-weight: 500;
    }}
    QTabBar::tab:hover {{
        color: {c.text_primary};
    }}
    QTabBar::tab:selected {{
        color: {c.accent_primary};
        border-bottom: 2px solid {c.accent_primary};
    }}

    /* ─── Tables ────────────────────────────────────────────────── */
    QTableView, QTreeView, QListView {{
        background-color: {c.bg_primary};
        alternate-background-color: {c.bg_primary};
        gridline-color: {c.border_subtle};
        border: 1px solid {c.border_subtle};
        border-radius: {r.md}px;
        outline: none;
        selection-background-color: {c.bg_selected};
        selection-color: {c.text_primary};
    }}
    QTableView::item, QTreeView::item, QListView::item {{
        padding: {s.xs}px {s.sm}px;
        border: none;
    }}
    QTableView::item:hover {{
        background-color: {c.bg_hover};
    }}
    QHeaderView::section {{
        background-color: {c.bg_secondary};
        color: {c.text_secondary};
        padding: {s.sm}px;
        border: none;
        border-bottom: 1px solid {c.border_default};
        font-size: {f.label.size_px}px;
        font-weight: 500;
        text-transform: uppercase;
        letter-spacing: 0.5px;
    }}

    /* ─── ScrollBars ────────────────────────────────────────────── */
    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 0;
    }}
    QScrollBar::handle:vertical {{
        background: {c.border_default};
        border-radius: 5px;
        min-height: 20px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {c.border_accent};
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 10px;
        margin: 0;
    }}
    QScrollBar::handle:horizontal {{
        background: {c.border_default};
        border-radius: 5px;
        min-width: 20px;
    }}
    QScrollBar::add-line, QScrollBar::sub-line {{
        background: none;
        border: none;
    }}
    QScrollBar::add-page, QScrollBar::sub-page {{
        background: none;
    }}

    /* ─── Menus ─────────────────────────────────────────────────── */
    QMenu {{
        background-color: {c.bg_elevated};
        color: {c.text_primary};
        border: 1px solid {c.border_default};
        border-radius: {r.md}px;
        padding: {s.xs}px;
    }}
    QMenu::item {{
        padding: {s.xs + 2}px {s.md}px;
        border-radius: {r.sm}px;
    }}
    QMenu::item:selected {{
        background-color: {c.bg_selected};
    }}
    QMenu::separator {{
        height: 1px;
        background: {c.border_subtle};
        margin: {s.xs}px {s.sm}px;
    }}

    /* ─── ToolTips ──────────────────────────────────────────────── */
    QToolTip {{
        background-color: {c.bg_elevated};
        color: {c.text_primary};
        border: 1px solid {c.border_default};
        border-radius: {r.md}px;
        padding: {s.xs + 2}px {s.sm}px;
    }}

    /* ─── Splitters ─────────────────────────────────────────────── */
    /* Handle width was 1 px which was effectively un-grabbable; 4 px
       gives a usable hit target while staying subtle, and the hover
       state brightens to accent-blue so the user can see the
       interactive zone before clicking. */
    QSplitter::handle {{
        background-color: {c.border_subtle};
    }}
    QSplitter::handle:hover {{
        background-color: {c.accent_primary};
    }}
    QSplitter::handle:horizontal {{ width: 4px; }}
    QSplitter::handle:vertical {{ height: 4px; }}

    /* ─── GroupBox ──────────────────────────────────────────────── */
    QGroupBox {{
        background-color: {c.bg_secondary};
        border: 1px solid {c.border_subtle};
        border-radius: {r.md}px;
        margin-top: {s.lg}px;
        padding-top: {s.md}px;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: {s.md}px;
        padding: 0 {s.xs}px;
        color: {c.text_secondary};
        font-size: {f.label.size_px}px;
        text-transform: uppercase;
        letter-spacing: 0.5px;
    }}

    /* ─── Top bar (segmented controls, search field, icon actions) ─ */
    QWidget[topBar="true"] {{
        background-color: {c.bg_secondary};
        border-bottom: 1px solid {c.border_subtle};
    }}
    QComboBox[searchField="true"] {{
        background-color: {c.bg_elevated};
        border: 1px solid {c.border_subtle};
        border-radius: {r.md}px;
        padding: {s.xs}px {s.md}px {s.xs}px {s.lg + 4}px;
    }}
    QComboBox[searchField="true"]:focus {{
        border-color: {c.accent_primary};
    }}
    QWidget[segmented="true"] QPushButton[timeframeButton="true"] {{
        background-color: {c.bg_elevated};
        color: {c.text_secondary};
        border: 1px solid {c.border_subtle};
        padding: {s.xs}px {s.md}px;
        margin: 0px;
        border-radius: 0px;
        min-width: 36px;
    }}
    QWidget[segmented="true"] QPushButton[timeframeButton="true"]:hover {{
        background-color: {c.bg_hover};
        color: {c.text_primary};
    }}
    QWidget[segmented="true"] QPushButton[timeframeButton="true"]:checked {{
        background-color: {c.accent_muted};
        color: {c.accent_bright};
        border-color: {c.accent_primary};
    }}
    QWidget[segmented="true"] QPushButton[timeframeButton="true"]:first-child {{
        border-top-left-radius: {r.md}px;
        border-bottom-left-radius: {r.md}px;
    }}
    QWidget[segmented="true"] QPushButton[timeframeButton="true"]:last-child {{
        border-top-right-radius: {r.md}px;
        border-bottom-right-radius: {r.md}px;
    }}
    QToolButton[topBarButton="true"] {{
        background-color: transparent;
        border: none;
        border-radius: {r.md}px;
        color: {c.text_secondary};
    }}
    QToolButton[topBarButton="true"]:hover {{
        background-color: {c.bg_hover};
        color: {c.text_primary};
    }}
    QToolButton[topBarButton="true"]:pressed {{
        background-color: {c.bg_selected};
    }}

    /* ─── Side toolbar (left rail) ──────────────────────────────── */
    QToolBar[sidebar="true"] {{
        background-color: {c.bg_secondary};
        border: none;
        border-right: 1px solid {c.border_subtle};
        spacing: 0px;
        padding: 0px;
    }}
    QToolButton[sidebarButton="true"] {{
        background-color: transparent;
        border: none;
        border-left: 3px solid transparent;
        color: {c.text_secondary};
        margin: 0px;
    }}
    QToolButton[sidebarButton="true"]:hover {{
        background-color: {c.bg_hover};
        color: {c.text_primary};
    }}
    QToolButton[sidebarButton="true"][active="true"] {{
        background-color: {c.bg_selected};
        border-left: 3px solid {c.accent_primary};
        color: {c.accent_primary};
    }}
    """
