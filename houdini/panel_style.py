"""Visual treatment for the native Surface Advisor panel. All styling stays inside the pane."""
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets


class Masthead(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
        self.setFixedHeight(116)
        picture = QtGui.QPixmap(str(Path(__file__).with_name("panel_assets") / "flow.png"))
        # Show only the artwork to the left of the controls in the supplied screenshot.
        self.art = picture.copy(0, 0, int(picture.width() * 0.77), picture.height())
        self.position = 0.5
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(22, 12, 12, 14)
        titles = QtWidgets.QVBoxLayout()
        titles.setSpacing(1)
        titles.addStretch()
        imprint = QtWidgets.QLabel("NB-FLIP   /   HOUDINI")
        imprint.setObjectName("imprint")
        titles.addWidget(imprint)
        self.title = QtWidgets.QLabel()
        self.title.setTextFormat(QtCore.Qt.TextFormat.RichText)
        titles.addWidget(self.title)
        titles.addStretch()
        layout.addLayout(titles)
        layout.addStretch()
        controls = QtWidgets.QVBoxLayout()
        self.language_box = QtWidgets.QHBoxLayout()
        controls.addLayout(self.language_box)
        controls.addStretch()
        layout.addLayout(controls)
        self.set_title("Surface Advisor")

    def set_title(self, text):
        self.setAccessibleName(text)
        left, right = ("Surface ", "Advisor") if text == "Surface Advisor" else ("液面", "重建顾问")
        self.title.setText(f'<span style="color:#f1efdf">{left}</span>'
                           f'<span style="color:#52cfc0">{right}</span>')
        self._size_title()

    def _size_title(self):
        font = QtGui.QFont(self.font())
        font.setFamilies(["Segoe UI Light", "Segoe UI", "Noto Sans", "Microsoft YaHei UI"])
        font.setWeight(QtGui.QFont.Weight.Light)
        font.setPixelSize(40 if self.width() >= 610 else 31)
        self.title.setFont(font)

    def resizeEvent(self, event):
        self._size_title()
        super().resizeEvent(event)

    def set_configuration(self, scale, adaptivity):
        # The crop is decorative. It never changes the candidate's preview.
        if scale is None or adaptivity is None:
            return
        position = 0.25 + 0.48 * (float(scale) / (1.0 + float(scale))) + min(0.15, float(adaptivity))
        if self.position != position:
            self.position = position
            self.update()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor("#080e0e"))
        width, height = self.width(), self.height()
        start = min(width * 0.61, max(215, width * 0.38))
        target = QtCore.QRectF(start, 0, width - start, height)
        if not self.art.isNull() and target.width() > 0:
            aspect = target.width() / height
            sw = min(self.art.width(), self.art.height() * aspect)
            sh = sw / aspect
            crop = QtCore.QRectF((self.art.width() - sw) * 0.5, (self.art.height() - sh) * self.position, sw, sh)
            painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(target, self.art, crop)
            fade = QtGui.QLinearGradient(start, 0, min(width, start + 140), 0)
            fade.setColorAt(0, QtGui.QColor("#080e0e"))
            fade.setColorAt(1, QtGui.QColor(8, 14, 14, 0))
            painter.fillRect(target, fade)
        painter.setPen(QtGui.QColor("#314845"))
        painter.drawLine(0, height - 1, width, height - 1)


def apply(widget):
    widget.setObjectName("surfaceAdvisor")
    widget.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
    palette = QtGui.QPalette(widget.palette())
    for role, hex_value in {
        "Window": "#101718", "Base": "#121b1b", "AlternateBase": "#162020",
        "Text": "#eeefe4", "WindowText": "#eeefe4", "Button": "#1d2b2b",
        "ButtonText": "#eeefe4", "Highlight": "#24534f", "HighlightedText": "#ffffff",
        "PlaceholderText": "#9ba9a5", "Light": "#445452", "Dark": "#0b1111",
    }.items():
        palette.setColor(getattr(QtGui.QPalette.ColorRole, role), QtGui.QColor(hex_value))
    widget.setPalette(palette)
    widget.setStyleSheet(_STYLE)


_STYLE = """
QWidget#surfaceAdvisor, QTabWidget::pane, QScrollArea, QScrollArea > QWidget > QWidget {
    background: #101718; border: 0;
}
QLabel { color: #eeefe4; background: transparent; }
QLabel#imprint { color: #f3b675; font-size: 10px; font-weight: bold; }
QLabel#sectionTitle { color: #f5f0df; font-size: 17px; font-weight: 600; }
QLabel#plateTitle { color: #e8ece5; font-size: 15px; font-weight: 600;
    border-left: 3px solid #eea666; padding-left: 8px; }
QLabel#metaText { color: #adbcb7; }
QLabel#statusMessage { color: #f0bc89; }
QFrame#sectionCard { background: #161f20; border: 1px solid #31403e; border-radius: 8px; }
QLabel#previewPlate { background: #101010; color: #a7b4b0;
    border: 1px solid #30413f; border-radius: 4px; }
QTabBar { background: #101718; }
QTabBar::tab { background: #101718; color: #a5b2ad; border: 0;
    border-bottom: 2px solid #26332f; padding: 7px 16px; margin-right: 2px; }
QTabBar::tab:selected { color: #f4f0e1; border-bottom-color: #4dc5b7; }
QTabBar::tab:hover { color: #8cdacb; }
QPushButton, QToolButton, QComboBox { color: #f0eee2; background: #1b2929;
    border: 1px solid #465653; border-radius: 5px; padding: 5px 10px; }
QPushButton:hover, QToolButton:hover, QComboBox:hover { background: #253a37; border-color: #609488; }
QPushButton:pressed, QToolButton:pressed { background: #2b4741; }
QPushButton#primaryAction { background: #8bddd0; color: #0d2421; border: 1px solid #8bddd0;
    padding: 7px 14px; font-weight: 600; }
QPushButton#primaryAction:hover { background: #abeee1; border-color: #abeee1; }
QPushButton#linkAction { background: transparent; border-color: #344743; color: #bfe1d9; }
QPushButton#roleShortcut { background: #172928; color: #c5e5dd;
    border: 1px solid #3d5a54; border-radius: 8px; padding: 3px 8px; }
QPushButton#roleShortcut:hover, QPushButton#linkAction:hover { background: #26403c; }
QPushButton:focus, QToolButton:focus, QComboBox:focus,
QLineEdit:focus, QAbstractSpinBox:focus { border-color: #7ccfc0; }
QPushButton:disabled, QPushButton#primaryAction:disabled, QPushButton#roleShortcut:disabled,
QToolButton:disabled { background: #1d2424; border-color: #35403e; color: #84908d; }
QComboBox { padding-right: 24px; }
QComboBox QAbstractItemView { background: #1b2827; color: #eeefe4; selection-background-color: #30514c; }
QLineEdit, QAbstractSpinBox { background: #0e1616; color: #f0efe4;
    selection-background-color: #35675f; border: 1px solid #42504d; border-radius: 4px; padding: 5px; }
QCheckBox { color: #e7e8df; spacing: 7px; }
QTableWidget { background: #121b1b; alternate-background-color: #182221;
    color: #eeefe4; selection-background-color: #284943; selection-color: #ffffff;
    border: 1px solid #31403e; border-radius: 5px; gridline-color: transparent; }
QTableWidget::item { border: 0; padding: 1px 3px; }
QTableWidget::item:selected { background: #284943; color: #ffffff; }
QHeaderView { background: #182120; }
QHeaderView::section { background: #1b2826; color: #bdd1c9; border: 0;
    border-bottom: 1px solid #465650; padding: 5px 3px; }
QSplitter::handle { background: #2c3c38; }
QSplitter::handle:hover { background: #799990; }
QProgressBar { background: #182422; border: 1px solid #3b524b; border-radius: 3px;
    color: #f1f4ef; text-align: center; }
QProgressBar::chunk { background: #366c62; }
"""
