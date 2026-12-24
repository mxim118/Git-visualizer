"""FR-UI-01 key decoding and protected editor scope."""
import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QComboBox, QLineEdit, QPlainTextEdit, QTextBrowser, QWidget
from git_visualizer.presentation.windows.action_registry import action_for_key, is_editor

CTRL = Qt.KeyboardModifier.ControlModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
NONE = Qt.KeyboardModifier.NoModifier


@pytest.mark.parametrize("key, mods, text, expected", [
    (Qt.Key.Key_O,CTRL,"","open"), (ord("Щ"),CTRL,"щ","open"),
    (Qt.Key.Key_W,CTRL,"","close"), (ord("Ц"),CTRL,"ц","close"),
    (Qt.Key.Key_F,CTRL,"","search"), (ord("А"),CTRL,"а","search"),
    (Qt.Key.Key_Tab,CTRL,"","next"), (Qt.Key.Key_Backtab,CTRL|SHIFT,"","previous"),
    (Qt.Key.Key_Tab,CTRL|SHIFT,"","previous"), (Qt.Key.Key_Backtab,CTRL,"","previous"),
    (Qt.Key.Key_F5,NONE,"","refresh"),
    (Qt.Key.Key_C,CTRL,"",None), (Qt.Key.Key_0,CTRL,"",None),
    (Qt.Key.Key_Escape,NONE,"",None), (Qt.Key.Key_Tab,NONE,"",None),
    (ord("Щ"),NONE,"щ",None), (Qt.Key.Key_O,CTRL|SHIFT,"",None),
    (Qt.Key.Key_O,CTRL|Qt.KeyboardModifier.AltModifier,"",None),
    (Qt.Key.Key_F5,CTRL,"",None),
])
def test_decode_exact_chords(key,mods,text,expected):
    event = QKeyEvent(QEvent.Type.KeyPress,key,mods,text)
    assert action_for_key(event) == expected


@pytest.mark.parametrize("native, expected",[(0x4F,"open"),(0x57,"close"),(0x46,"search")])
def test_windows_native_virtual_key_fallback(native,expected):
    event=QKeyEvent(QEvent.Type.KeyPress,Qt.Key.Key_unknown,CTRL,0,native,0,"")
    assert action_for_key(event)==expected


def test_editors_and_nested_editor_widgets_are_protected(qt_app):
    host=QWidget()
    line=QLineEdit(host)
    plain=QPlainTextEdit(host)
    browser=QTextBrowser(host)
    combo=QComboBox(host)
    combo.setEditable(True)
    assert all(is_editor(w,host) for w in (line,plain,plain.viewport(),browser,browser.viewport(),combo,combo.lineEdit()))
    assert not is_editor(QWidget(host),host)
