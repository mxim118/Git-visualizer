"""Small, owner-bound text loader; the actual task remains in its controller.

The diagonal five-stop sheen and 1.4-second phrase rhythm follow the approved
"Перелив по этапам" sketch. Only the displayed phrase changes: QLabel.text()
and accessibility retain the authoritative status, not fabricated progress.
"""
from __future__ import annotations

from PySide6.QtCore import QElapsedTimer, QRect, QTimer, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import QFrame, QLabel

from git_visualizer.presentation.accent import mix_color
from git_visualizer.presentation.theme import colors
from git_visualizer.presentation.typography import mono_font


class ShimmerLabel(QLabel):
    PHASE_MS = 1400
    DELAY_MS = 150
    FRAME_MS = 16

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._phrases: tuple[str, ...] = ()
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(self.FRAME_MS)
        self._timer.timeout.connect(self._tick)
        self._glyph_key = None
        self._dirty_rect = QRect()
        self._glyphs = QPainterPath()

    @property
    def loading(self) -> bool:
        return bool(self._phrases)

    @property
    def animating(self) -> bool:
        return self._timer.isActive()

    def start_loading(self, status: str, *phrases: str) -> None:
        """Explicit indeterminate state; only supplied truthful phrases are used."""
        supplied = tuple(p for p in phrases if p) or (status,)
        # The canonical text is retained in full; animated display phrases are
        # deliberately short even for a status containing an enormous path.
        phrases = tuple(dict.fromkeys(p if len(p)<=100 else p[:99]+"…" for p in supplied))
        if self._phrases == phrases and self.text() == status:
            return
        self._phrases = phrases
        super().setText(status)
        self._glyph_key = None
        self._dirty_rect = QRect()
        self.updateGeometry()
        if self.isVisible():
            self._clock.start()
            self._timer.start()
        self.update()

    def stop_loading(self) -> None:
        if not getattr(self,"_phrases",()):
            return
        self._phrases = ()
        self._timer.stop()
        self._clock.invalidate()
        self._glyph_key = None
        self._dirty_rect = QRect()
        self.updateGeometry()
        self.update()

    def setText(self, text):  # noqa: N802 (Qt API)
        # All existing actual results/errors/cancellations remain ordinary labels.
        self.stop_loading()
        super().setText(text)

    def clear(self):
        self.stop_loading()
        super().clear()

    def showEvent(self, event):  # noqa: N802 (Qt API)
        super().showEvent(event)
        if self.loading and not self._timer.isActive():
            self._clock.start()
            self._timer.start()

    def hideEvent(self, event):  # noqa: N802 (Qt API)
        # A hidden tab/overlay consumes no animation ticks. If it is still
        # loading when shown again, start a fresh continuous forward sweep.
        self._timer.stop()
        self._clock.invalidate()
        super().hideEvent(event)

    def _tick(self):
        if not self.loading or not self.isVisible():
            self._timer.stop()
            self._clock.invalidate()
            return
        if self._clock.isValid() and self._clock.elapsed() >= self.DELAY_MS:
            # Even a full-size DiffView repaints only the strip occupied by
            # text, never the entire message page for each animation frame.
            self.update(self._dirty_rect if self._dirty_rect.isValid() else self.contentsRect())

    def _animation_font(self):
        return mono_font(self.font(), weight=QFont.Weight.Medium)

    def sizeHint(self):  # noqa: N802 (Qt API)
        hint = QSize(super().sizeHint())
        if getattr(self,"_phrases",()):
            fm = QFontMetrics(self._animation_font(),self)
            margins = self.contentsMargins()
            outer = margins.left() + margins.right() + 2*self.margin()
            hint.setWidth(max(hint.width(),max(fm.horizontalAdvance(p) for p in self._phrases)+outer))
            hint.setHeight(max(hint.height(),fm.height()+margins.top()+margins.bottom()+2*self.margin()))
        return hint

    def _phase(self):
        elapsed = self._clock.elapsed() if self._clock.isValid() else 0
        active = max(0,elapsed-self.DELAY_MS)
        index, fraction = divmod(active,self.PHASE_MS)
        return self._phrases[index%len(self._phrases)], fraction/self.PHASE_MS, elapsed>=self.DELAY_MS

    def _text_region(self,rect,fm,align,y):
        width = min(rect.width(),max(fm.horizontalAdvance(p) for p in self._phrases))
        x = rect.left()
        if align & Qt.AlignmentFlag.AlignHCenter:
            x += (rect.width()-width)/2
        elif align & Qt.AlignmentFlag.AlignRight:
            x += rect.width()-width
        return QRect(int(x)-2,int(y)-fm.ascent()-3,width+5,fm.height()+6).intersected(self.rect())

    def paintEvent(self, event):  # noqa: N802 (Qt API)
        if not self.loading:
            super().paintEvent(event)
            return
        QFrame.paintEvent(self,event)
        rect = self.contentsRect().adjusted(self.margin(),self.margin(),-self.margin(),-self.margin())
        if rect.width()<=0 or rect.height()<=0:
            return
        phrase,phase,shining = self._phase()
        font = self._animation_font()
        fm = QFontMetrics(font,self)
        phrase = fm.elidedText(phrase,Qt.TextElideMode.ElideRight,rect.width())
        width = fm.horizontalAdvance(phrase)
        if not width:
            return
        key = (font.toString(),phrase,self.logicalDpiY(),self.devicePixelRatioF())
        if key != self._glyph_key:
            glyphs = QPainterPath()
            glyphs.addText(0,0,font,phrase)
            self._glyphs,self._glyph_key = glyphs,key

        align = self.alignment()
        x = rect.left()
        if align & Qt.AlignmentFlag.AlignHCenter:
            x += (rect.width()-width)/2
        elif align & Qt.AlignmentFlag.AlignRight:
            x += rect.width()-width
        y = rect.top()+fm.ascent()
        if align & Qt.AlignmentFlag.AlignVCenter:
            y += (rect.height()-fm.height())/2
        elif align & Qt.AlignmentFlag.AlignBottom:
            y += rect.height()-fm.height()

        self._dirty_rect = self._text_region(rect,fm,align,y)

        c = colors()
        ink,gleam = QColor(c["text"]),QColor(c["accent"])
        edge = QColor(mix_color(c["text"],c["accent"],.56))
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setClipRect(rect)
        p.translate(x,y)
        if not shining:
            p.fillPath(self._glyphs,ink)
        else:
            # One forward, diagonal sweep; both ends are outside the path
            # before the next phase. No alpha/gradient tweening of the layout.
            eased = phase*phase*(3-2*phase)
            span = max(20,width*.75)
            center = -span + (width+2*span)*eased
            slope = span*.268
            gradient = QLinearGradient(center-span,-fm.ascent()-slope,
                                       center+span,-fm.ascent()+slope)
            for position,color in ((0,ink),(.32,ink),(.41,edge),(.5,gleam),
                                   (.59,edge),(.68,ink),(1,ink)):
                gradient.setColorAt(position,color)
            # Match the sketch's fade/vertical transition, scaled down for a
            # compact toolbar (only a couple of pixels, never a blank frame).
            if len(self._phrases)>1:
                enter=min(1,phase/.15)
                leave=min(1,(1-phase)/.15)
                edge_fade=min(enter,leave)
                soft=edge_fade*edge_fade*(3-2*edge_fade)
                shift=min(3,fm.height()*.18)
                p.translate(0,(leave-enter)*shift)
                p.setOpacity(.35+.65*soft)
            p.fillPath(self._glyphs,gradient)
        p.end()
