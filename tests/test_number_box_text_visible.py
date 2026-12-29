"""Number boxes have room to show their value.

PySide6 6.11.3 shrinks the line edit inside a stylesheet-padded spin box with
hidden step buttons (the Fluent style) to 1 px, so 3.9.0 shipped with every
number box blank while `value()` and `text()` stayed right.
"""
import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from ui.components.scroll_safe_spinbox import DoubleSpinBox, SpinBox
from ui.theme.styles import get_stylesheet


@pytest.fixture
def host():
    app = QApplication.instance() or QApplication([])
    widget = QWidget()
    widget.setStyleSheet(get_stylesheet())
    widget.setLayout(QVBoxLayout())
    widget.resize(400, 80)
    yield widget
    widget.close()
    widget.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.mark.parametrize("cls,value", [(SpinBox, 600), (DoubleSpinBox, 3600.0)])
def test_the_value_fits_in_the_text_field(host, cls, value):
    box = cls()
    box.setRange(0, 3600)
    box.setSuffix(" s")
    box.setValue(value)
    host.layout().addWidget(box)
    host.show()
    QApplication.processEvents()

    edit = box.lineEdit()
    assert edit.contentsRect().width() >= edit.fontMetrics().horizontalAdvance(box.text())
