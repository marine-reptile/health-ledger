"""Small, reusable Qt layout primitives; no service or persistence dependencies."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout


def label(text: str, name: str = "muted") -> QLabel:
    result = QLabel(text)
    result.setObjectName(name)
    result.setWordWrap(True)
    result.setTextFormat(Qt.TextFormat.PlainText)
    return result


def button(text: str, handler, primary: bool = False) -> QPushButton:
    result = QPushButton(text)
    result.setProperty("primary", primary)
    result.clicked.connect(handler)
    return result


def card_layout() -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(22, 20, 22, 20)
    layout.setSpacing(14)
    return card, layout


class MetricCard(QFrame):
    def __init__(self, label: str, value: str = "—", detail: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        title = QLabel(label)
        title.setObjectName("metricLabel")
        self.value = QLabel(value)
        self.value.setObjectName("metricValue")
        self.value.setWordWrap(True)
        self.detail = QLabel(detail)
        self.detail.setObjectName("muted")
        self.detail.setWordWrap(True)
        for widget in (title, self.value, self.detail):
            widget.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(widget)
        self.setMinimumHeight(116)
