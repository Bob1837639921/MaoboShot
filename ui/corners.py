"""Shared continuous corners for the application's painted surfaces."""
from PySide6.QtCore import QEvent, QObject, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QDialog, QHBoxLayout, QLabel, QMenu, QPlainTextEdit,
    QPushButton, QSizeGrip, QToolButton, QVBoxLayout,
)

WINDOW = 28
PANEL = 20
CONTROL = 14


def continuous_path(rect, radius, *, top_only=False):
    """Two mirrored cubics per corner, with zero curvature at the straight edges."""
    rect = QRectF(rect)
    r = max(0., min(radius, rect.width() / 2, rect.height() / 2))
    x, y, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
    path = QPainterPath()
    path.moveTo(x + r, y)

    def corner(cx, cy, dx, dy):
        # Local axes follow the incoming and outgoing edges. The first three
        # points are collinear at each end; the two halves meet at 45 degrees.
        def point(u, v):
            return cx + r * (dx * u - dy * v), cy + r * (dy * u + dx * v)

        path.lineTo(*point(-1, 0))
        path.cubicTo(*point(-.64, 0), *point(-.42, 0), *point(-.21, .21))
        path.cubicTo(*point(0, .42), *point(0, .64), *point(0, 1))

    corner(right, y, 1, 0)
    if top_only:
        path.lineTo(right, bottom)
        path.lineTo(x, bottom)
    else:
        corner(right, bottom, 0, 1)
        corner(x, bottom, -1, 0)
    corner(x, y, 0, -1)
    path.closeSubpath()
    return path


class _Surface(QObject):
    """Paint behind Qt's native content, preserving its input and focus handling."""

    def eventFilter(self, widget, event):
        if event.type() != QEvent.Paint:
            return False
        fill, stroke = self.fill, self.stroke
        if not widget.isEnabled():
            fill = self.disabled
        else:
            if isinstance(widget, QAbstractButton) and widget.isDown() and self.pressed:
                fill = self.pressed
            elif isinstance(widget, QAbstractButton) and widget.isChecked() and self.checked:
                fill = self.checked
                stroke = self.checked_border
            elif widget.underMouse() and self.hover:
                fill = self.hover
            if widget.hasFocus() and self.focus:
                stroke = self.focus
        if not fill and not stroke:
            return False
        painter = QPainter(widget)
        painter.setRenderHint(QPainter.Antialiasing)
        width = 2 if stroke and stroke == self.checked_border else 1
        inset = width / 2 if stroke else 0
        bounds = QRectF(widget.rect()).adjusted(inset, inset, -inset, -inset)
        square = (self.radius == WINDOW or self.top_only) and widget.window().isMaximized()
        radius = 0 if square else self.radius
        path = continuous_path(bounds, radius, top_only=self.top_only)
        if fill:
            painter.fillPath(path, QColor(fill) if isinstance(fill, str) else fill)
        if stroke:
            painter.strokePath(path, QPen(QColor(stroke), width))
        painter.end()
        return False


def surface(widget, fill, radius=CONTROL, stroke=None, *, hover=None, pressed=None,
            checked=None, checked_border=None, focus=None, top_only=False, disabled=None):
    layer = getattr(widget, "_corner_surface", None)
    if layer is None:
        layer = _Surface(widget)
        widget._corner_surface = layer
        widget.installEventFilter(layer)
    layer.fill, layer.stroke, layer.radius = fill, stroke, radius
    layer.hover, layer.pressed = hover, pressed
    layer.checked, layer.checked_border = checked, checked_border
    layer.focus, layer.top_only = focus, top_only
    layer.disabled = disabled if disabled is not None else fill
    widget.setAttribute(Qt.WA_Hover, bool(hover))
    widget.update()


class ToolDialog(QDialog):
    def __init__(self, parent=None, flags=Qt.Dialog):
        super().__init__(parent, flags | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setSizeGripEnabled(True)
        self.findChild(QSizeGrip).setStyleSheet("background: transparent; image: none; border: none;")

    def add_header(self, layout, palette):
        surface(self, palette["window_bg"], WINDOW, palette["border"])
        header = QHBoxLayout()
        title = QLabel(self.windowTitle())
        title.setStyleSheet(f"color: {palette['text']}; font-size: 14px; font-weight: 600;")
        title.setAttribute(Qt.WA_TransparentForMouseEvents)
        header.addWidget(title, 1)
        close = QToolButton()
        close.setText("×")
        close.setAccessibleName("关闭")
        close.setToolTip("关闭")
        close.setFixedSize(28, 28)
        close.setStyleSheet(f"background: transparent; border: none; font-size: 20px; color: {palette['muted']};")
        surface(close, None, 12, hover=palette["active"])
        close.clicked.connect(self.close)
        header.addWidget(close)
        layout.addLayout(header)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and event.position().y() < 54:
            if self.windowHandle().startSystemMove():
                return
        super().mousePressEvent(event)


class RoundedMenu(QMenu):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowFlag(Qt.FramelessWindowHint)
        self.aboutToShow.connect(self.apply_theme)
        self.apply_theme()

    def apply_theme(self):
        from core.config import load_app_config
        from ui.theme import effective_theme, theme_palette
        colors = theme_palette(effective_theme(load_app_config()))
        surface(self, colors["surface"], PANEL, colors["border"])
        self.setStyleSheet(f"""
            QMenu {{ background: transparent; border: none; color: {colors['text']}; padding: 7px; }}
            QMenu::item {{ padding: 7px 18px; }}
            QMenu::item:selected {{ background: transparent; }}
            QMenu::item:disabled {{ color: {colors['muted']}; }}
            QMenu::separator {{ height: 1px; margin: 4px 8px; background: {colors['border']}; }}
        """)
        self.selection_color = QColor(colors["active"])

    def paintEvent(self, event):
        action = self.activeAction()
        if action and action.isEnabled() and not action.isSeparator():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.fillPath(continuous_path(self.actionGeometry(action), CONTROL - 3), self.selection_color)
            painter.end()
        super().paintEvent(event)


def text_dialog(parent, title, message, *, edit=None, rich=False):
    from core.config import load_app_config
    from ui.theme import effective_theme, theme_palette
    palette = theme_palette(effective_theme(load_app_config()))
    dialog = ToolDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(20, 14, 20, 18)
    layout.setSpacing(12)
    dialog.add_header(layout, palette)
    if len(message) > 160 and edit is None and not rich:
        body = QPlainTextEdit()
        body.setPlainText(message)
        body.setReadOnly(True)
        dialog.resize(540, 400)
    else:
        body = QLabel()
        body.setTextFormat(Qt.RichText if rich else Qt.PlainText)
        body.setText(message)
        body.setOpenExternalLinks(rich)
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        dialog.setMinimumWidth(360)
    body.setStyleSheet(f"background: transparent; border: none; color: {palette['text']}; font-size: 14px;")
    layout.addWidget(body)
    if edit is not None:
        editor = QPlainTextEdit()
        editor.setPlainText(edit)
        editor.setStyleSheet(f"background: transparent; color: {palette['text']}; border: none; padding: 10px;")
        surface(editor, palette["surface"], PANEL, palette["border"], focus=palette["primary"])
        layout.addWidget(editor)
        editor.setFocus()
        dialog.resize(520, 340)
    actions = QHBoxLayout()
    actions.addStretch()
    if edit is not None:
        cancel = QPushButton("取消")
        cancel.setStyleSheet(f"background: transparent; color: {palette['text']}; border: none; padding: 8px 18px;")
        surface(cancel, palette["surface"], stroke=palette["border"], hover=palette["active"])
        cancel.clicked.connect(dialog.reject)
        actions.addWidget(cancel)
    confirm = QPushButton("确定")
    confirm.setDefault(True)
    confirm.setStyleSheet("background: transparent; color: white; border: none; padding: 8px 18px;")
    surface(confirm, palette["primary"], hover=palette["primary_hover"])
    confirm.clicked.connect(dialog.accept)
    actions.addWidget(confirm)
    layout.addLayout(actions)
    accepted = dialog.exec() == QDialog.Accepted
    value = editor.toPlainText() if edit is not None else message
    dialog.deleteLater()
    return value, accepted
