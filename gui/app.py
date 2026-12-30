# SPDX-License-Identifier: GPL-2.0-or-later
"""TLoU Mod Tool: browse the game's characters, models and textures, export them, make mods, start the game."""
import hashlib
import os
import random
import re
import shutil
import subprocess
import sys
import struct
import time
import traceback
import zipfile

from PySide6.QtCore import (QAbstractListModel, QFile, QModelIndex, QObject, QPointF, QProcess, QProcessEnvironment,
                            QRectF, QRunnable, QSize, Qt, QThreadPool, QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QColor, QDesktopServices, QFont, QFontDatabase, QFontMetrics, QGuiApplication, QIcon,
                           QImage, QKeySequence, QOffscreenSurface, QOpenGLContext, QPainter, QPainterPath, QPen, QPixmap, QSurfaceFormat)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListView, QMainWindow, QMenuBar,
                               QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy,
                               QStackedLayout, QStyle, QStyledItemDelegate, QToolButton, QVBoxLayout, QWidget)

from . import library as lib
from .library import tlmt
from .viewer import ImageView, ModelView, Snapshots, surface_format

TITLE, APP = 'TLoU Mod Tool', 'tlou-modtools'
HERE = os.path.dirname(os.path.abspath(__file__))
SERIF, MONO, SANS = 'Lora', 'Space Mono', 'DM Sans'
BG, PANEL, RAISED, LINE = '#15171b', '#1b1e23', '#262a31', '#2c313a'
TEXT, MUTED, FAINT, ACCENT, BLUE = '#eceae5', '#949ca8', '#646c78', '#b4c27f', '#86a3bb'

STYLE = f'''
* {{ font-family: "{SANS}"; font-size: 14px; color: {TEXT}; outline: none; }}
#window, QDialog, QMessageBox {{ background: {BG}; }}
#bar {{ background: {PANEL}; border-bottom: 1px solid {LINE}; }}
#side, #inspector {{ background: {PANEL}; }}
#side {{ border-right: 1px solid {LINE}; }}
#inspector {{ border-left: 1px solid {LINE}; }}
#brand {{ font-family: "{SERIF}"; font-size: 17px; }}
#name {{ font-family: "{SERIF}"; font-size: 25px; }}
#mono {{ font-family: "{MONO}"; font-size: 11px; color: {MUTED}; }}
#small {{ font-size: 12px; color: {MUTED}; }}
#small[bad="true"] {{ color: #e39b83; }}
#section {{ font-size: 12px; font-weight: 600; color: {MUTED}; }}
#message {{ font-size: 15px; color: {MUTED}; }}
QMenuBar {{ background: transparent; }}
QMenuBar::item {{ padding: 5px 11px; background: transparent; color: {MUTED}; border-radius: 6px; }}
QMenuBar::item:selected {{ background: {RAISED}; color: {TEXT}; }}
QMenu {{ background: #20242a; border: 1px solid #363c46; padding: 5px; border-radius: 8px; }}
QMenu::item {{ padding: 7px 30px 7px 13px; border-radius: 5px; }}
QMenu::item:selected {{ background: #323843; }}
QMenu::item:disabled {{ color: {FAINT}; }}
QMenu::separator {{ height: 1px; background: #323843; margin: 5px 8px; }}
QLineEdit {{ background: {BG}; border: 1px solid {LINE}; border-radius: 8px; padding: 7px 10px; selection-background-color: #4b6377; }}
QLineEdit:focus {{ border-color: {BLUE}; }}
#search {{ padding-left: 32px; }}
QListView {{ background: transparent; border: none; }}
QFileDialog QListView, QFileDialog QTreeView {{ background: {BG}; color: #e6e3dc; border: 1px solid {LINE}; border-radius: 8px;
    selection-background-color: #323843; }}
QFileDialog QTreeView::item {{ padding: 3px; }}
QFileDialog QTreeView::item:selected, QFileDialog QListView::item:selected {{ background: #323843; color: #ffffff; }}
QHeaderView, QHeaderView::section {{ background: {BG}; color: #9aa1ab; border: none; padding: 4px 6px; }}
QScrollArea, #plain {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 11px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #3b414c; border-radius: 3px; min-height: 36px; margin: 2px 3px 2px 2px; }}
QScrollBar::handle:vertical:hover {{ background: #59626f; }}
QScrollBar:horizontal {{ background: transparent; height: 11px; }}
QScrollBar::handle:horizontal {{ background: #3b414c; border-radius: 3px; min-width: 36px; margin: 2px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; width: 0; }}
QPushButton {{ background: {RAISED}; border: 1px solid #363c46; border-radius: 8px; padding: 8px 14px; }}
QPushButton:hover {{ background: #303640; border-color: #465060; }}
QPushButton:pressed {{ background: #22262c; }}
QPushButton:focus {{ border-color: {BLUE}; }}
QPushButton:disabled {{ color: {FAINT}; background: #1f2227; border-color: #282c33; }}
#main {{ background: {ACCENT}; border-color: {ACCENT}; color: #1a1f0d; font-weight: 600; }}
#main:hover {{ background: #c6d392; border-color: #c6d392; }}
#main:pressed {{ background: #99a868; }}
#main:focus {{ border-color: #ffffff; }}
#main:disabled {{ background: #3b3f33; border-color: #3b3f33; color: #8f967d; }}
#link {{ background: transparent; border: none; padding: 2px 0; color: {BLUE}; text-align: left; }}
#link:hover {{ color: #b3cbdf; }}
#link:focus {{ color: #ffffff; }}
#icon {{ background: transparent; border: none; border-radius: 6px; color: {MUTED}; font-size: 15px; padding: 0; }}
#icon:hover {{ background: #343a45; color: {TEXT}; }}
#icon:focus {{ background: #343a45; }}
#shut {{ background: transparent; border: none; border-radius: 6px; color: {MUTED}; font-size: 15px; }}
#shut:hover {{ background: #c8553d; color: #ffffff; }}
#tools {{ background: rgba(24, 27, 32, 225); border: 1px solid #343a45; border-radius: 12px; }}
#tool {{ background: transparent; border: none; border-radius: 8px; padding: 7px 13px; color: {MUTED}; }}
#tool:hover {{ color: {TEXT}; background: #2b3038; }}
#tool:checked {{ color: {TEXT}; background: #39414d; }}
#tool:focus {{ color: #ffffff; }}
#part {{ background: #21252b; border: 1px solid #2b3038; border-radius: 9px; }}
QComboBox {{ background: {BG}; border: 1px solid {LINE}; border-radius: 8px; padding: 7px 11px; }}
QComboBox:focus {{ border-color: {BLUE}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox QAbstractItemView {{ background: #20242a; selection-background-color: #323843; border: 1px solid #363c46; padding: 4px; }}
QPlainTextEdit {{ background: #101215; border: 1px solid {LINE}; border-radius: 8px; padding: 6px; font-family: "{MONO}"; font-size: 12px; }}
QToolTip {{ background: #2b3038; color: {TEXT}; border: 1px solid #434b58; padding: 5px 7px; font-size: 12px; }}
'''


def count(n, what):
    return f'{n:,} {what}' + ('' if n == 1 else 's')


def font(family, size, weight=QFont.Weight.Normal):
    f = QFont(family)
    f.setPixelSize(size)
    f.setWeight(weight)
    return f


def draw_switch(p, r, on, enabled=True):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor((ACCENT if on else '#3b424d') if enabled else '#2a2e35'))
    p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
    d = r.height() - 6
    x = r.right() - d - 2 if on else r.left() + 3
    p.setBrush(QColor('#ffffff' if on else '#aab2be' if enabled else '#4a505a'))
    p.drawEllipse(QRectF(x, r.top() + 3, d, d))


class Switch(QAbstractButton):
    def __init__(self, on=False, tip=''):
        super().__init__(checkable=True, checked=on, toolTip=tip)
        self.setFixedSize(34, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_switch(p, QRectF(1, 1, 32, 18), self.isChecked(), self.isEnabled())
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(BLUE), 1.2))
            p.drawRoundedRect(QRectF(0.6, 0.6, 32.8, 18.8), 9.4, 9.4)


class Segments(QWidget):
    """A row of choices with a lit background under the chosen one."""
    chosen = Signal(str)

    def __init__(self, items, stretch=False):
        super().__init__()
        self.items, self.current, self.hover, self.stretch = items, items[0][0], None, stretch
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedHeight(34)
        self.font_ = font(SANS, 13, QFont.Weight.Medium)
        self.setMinimumWidth(self.sizeHint().width())

    def sizeHint(self):
        return QSize(sum(QFontMetrics(self.font_).horizontalAdvance(t) + 24 for _, t in self.items) + 6, 34)

    def boxes(self):
        fm = QFontMetrics(self.font_)
        widths = [fm.horizontalAdvance(t) + 24 for _, t in self.items]
        more = (self.width() - 6 - sum(widths)) / len(widths) if self.stretch else 0
        x, out = 3.0, []
        for w in widths:
            out.append(QRectF(x, 3, w + more, self.height() - 6))
            x += w + more
        return out

    def set(self, key):
        self.current = key
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(BLUE if self.hasFocus() else LINE), 1))
        p.setBrush(QColor(BG))
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 9, 9)
        p.setFont(self.font_)
        for (key, text), r in zip(self.items, self.boxes()):
            if key == self.current:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor('#343b46'))
                p.drawRoundedRect(r, 7, 7)
            p.setPen(QColor(TEXT if key in (self.current, self.hover) else MUTED))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)

    def at(self, pos):
        return next((k for (k, _), r in zip(self.items, self.boxes()) if r.contains(pos)), None)

    def mouseMoveEvent(self, e):
        self.hover = self.at(e.position())
        self.update()

    def leaveEvent(self, _e):
        self.hover = None
        self.update()

    def mousePressEvent(self, e):
        self.choose(self.at(e.position()))

    def choose(self, key):
        if key and key != self.current:
            self.set(key)
            self.chosen.emit(key)

    def keyPressEvent(self, e):
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(e.key())
        if step is None:
            return super().keyPressEvent(e)
        keys = [k for k, _ in self.items]
        self.choose(keys[max(0, min(len(keys) - 1, keys.index(self.current) + step))])


class Choice(QComboBox):
    """A combo box with its arrow (style sheets drop the usual one)."""

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(MUTED), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        x, y = self.width() - 19, self.height() // 2 - 2
        p.drawLine(x, y, x + 4, y + 4)
        p.drawLine(x + 4, y + 4, x + 8, y)


class SearchBox(QLineEdit):
    def __init__(self, **more):
        super().__init__(objectName='search', clearButtonEnabled=True, **more)

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(MUTED), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        y = self.height() / 2
        p.drawEllipse(QPointF(16.5, y - 1), 4.8, 4.8)
        p.drawLine(QPointF(20.2, y + 2.7), QPointF(23.6, y + 6.1))


class Logo(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(26, 26)
        self.svg = QSvgRenderer(os.path.join(HERE, 'icon.svg'))

    def paintEvent(self, _e):
        self.svg.render(QPainter(self))


# ---- the list on the left -------------------------------------------------------------------------------------------

KIND, NAME, ITEM = Qt.ItemDataRole.UserRole, Qt.ItemDataRole.UserRole + 1, Qt.ItemDataRole.UserRole + 2
class Entries(QAbstractListModel):
    """Everything of the chosen tab (rows), and what of it matches the search (shown)."""

    def __init__(self):
        super().__init__()
        self.rows, self.shown, self.on = [], [], set()

    def fill(self, rows, text=''):
        self.rows = rows           # (kind, name, item, title)
        self.search(text)

    def search(self, text):
        words = text.lower().split()

        def fits(row):
            t = f'{row[1]} {row[3]}'.lower()
            if row[0] == 'character':
                t += ' ' + row[2]['also']
            return all(w in t for w in words)
        self.beginResetModel()
        self.shown = [r for r in self.rows if fits(r)] if words else self.rows
        self.endResetModel()

    def rowCount(self, _p=QModelIndex()):
        return len(self.shown)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        kind, name, item, title = self.shown[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return title
        if role == Qt.ItemDataRole.ToolTipRole:
            return name
        return {KIND: kind, NAME: name, ITEM: item}.get(role)


class Row(QStyledItemDelegate):
    """A picture, the name, and below it the name the game uses."""
    HEIGHT = 62

    def __init__(self, view, window):
        super().__init__(view)
        self.window, self.top, self.sub = window, font(SANS, 14, QFont.Weight.Medium), font(MONO, 11)

    def sizeHint(self, _option, _index):
        return QSize(100, self.HEIGHT)

    def switch_box(self, r):
        return QRectF(r.right() - 48, r.center().y() - 9, 32, 18)

    def paint(self, p, option, index):
        kind, name, item = index.data(KIND), index.data(NAME), index.data(ITEM)
        r = QRectF(option.rect).adjusted(8, 2, -4, -2)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        chosen = bool(option.state & QStyle.StateFlag.State_Selected)
        if chosen or option.state & QStyle.StateFlag.State_MouseOver:
            p.setBrush(QColor('#323a46' if chosen else '#22262d'))
            p.drawRoundedRect(r, 10, 10)
        if chosen:
            p.setBrush(QColor(ACCENT))
            p.drawRoundedRect(QRectF(r.left(), r.center().y() - 11, 3, 22), 1.5, 1.5)
        box = QRectF(r.left() + 8, r.center().y() - 23, 46, 46)
        shape = QPainterPath()
        shape.addRoundedRect(box, 8, 8)
        p.fillPath(shape, QColor('#2a2f37'))
        pix = self.window.thumbs.get(kind, name, item)
        if pix:
            p.setClipPath(shape)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(box, pix, QRectF(pix.rect()))
            p.setClipping(False)
        left, right = box.right() + 11, r.right() - (56 if kind == 'mod' else 8)
        under = name if kind == 'character' else ''
        if kind == 'mod':
            under = item.error and 'damaged' or ', '.join(x for x in (
                item.meshes and count(len(item.models()), 'model'), item.textures and count(len(item.textures), 'texture')) if x)
        if kind == 'texture':
            under = f'{item["size"][0]}x{item["size"][1]}  ' + (tlmt.FORMATS[item['fmt']][0] if item['fmt'] in tlmt.FORMATS else '')
        if kind == 'model':
            under = count(len(item['pieces']), 'piece') if len(item['pieces']) > 1 else ''
        for text, f, color, y in ((index.data(), self.top, TEXT, 11 if under else 20), (under, self.sub, MUTED, 31)):
            if text:
                p.setFont(f)
                p.setPen(QColor(color))
                line = QFontMetrics(f).elidedText(text, Qt.TextElideMode.ElideMiddle, int(right - left))
                p.drawText(QRectF(left, r.top() + y - 2, right - left, 20), Qt.AlignmentFlag.AlignVCenter, line)
        if kind == 'mod':
            draw_switch(p, self.switch_box(option.rect), name in self.window.entries.on, item.usable)
        p.restore()

    def editorEvent(self, event, model, option, index):
        if index.data(KIND) == 'mod' and event.type() == event.Type.MouseButtonRelease and \
                self.switch_box(option.rect).adjusted(-8, -10, 14, 10).contains(event.position()):
            self.window.toggle_mod(index.data(NAME), index.data(NAME) not in model.on)
            return True
        return super().editorEvent(event, model, option, index)


class Thumbs(QObject):
    """Small pictures for the list: read in the background, drawn when there is a moment, kept in the cache folder."""
    SIZE, VERSION = 112, 2

    def __init__(self, window):
        super().__init__(window)
        self.window, self.ready, self.wanted, self.busy, self.shots = window, {}, [], None, None
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.library, self.folder = None, os.path.join(lib.cache_dir(), 'pictures')
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.next)

    def open(self, game_dir):
        self.library, self.ready, self.wanted = lib.Library(game_dir), {}, []

    def get(self, kind, name, item):
        if self.library is None or kind == 'mod' and not (item.usable and self.window.index['models']):
            return None
        key = (kind, name) + ((item.stamp,) if kind == 'mod' else ())
        if key not in self.ready:
            self.ready[key] = None
            pix = QPixmap(self.file(key))
            if not pix.isNull():
                self.ready[key] = pix
            else:
                self.wanted.append((key, item))
                if not self.timer.isActive():
                    self.timer.start(60)
        return self.ready[key]

    def file(self, key):
        return os.path.join(self.folder, hashlib.md5(f'{self.VERSION}{key}'.encode()).hexdigest() + '.png')

    def next(self):
        if self.busy or not self.wanted:
            return
        while len(self.wanted) > 40:                       # scrolled past long ago: asked for again when seen again
            self.ready.pop(self.wanted.pop(0)[0], None)
        key, item = self.wanted.pop()
        kind, name = key[:2]
        library, window = self.library, self.window
        parts, person = [], False
        if kind == 'texture':

            def work(_t):
                return library.texture(item, size=128)[0]
        elif kind == 'mod':
            shown = window.mod_preview(item)
            if not shown:
                changed = window.texture_of(item)
                if changed is None:
                    self.timer.start(5)
                    return
                kind = 'texture'

                def work(_t):
                    return library.texture(changed, lib.Patches([item.file]), size=128)[0]
                parts, person = [], False
            else:
                parts, person = shown, True

                def work(_t):
                    return library.model(parts, lib.Patches([item.file]), size=128)
        else:
            c = lib.of_model(name, item) if kind == 'model' else item
            parts, person = window.files_of(tlmt.chosen(c['tree'])), c['human']

            def work(_t):
                return library.model(parts, size=128)

        def done(result):
            self.busy = None
            image = None
            if kind == 'texture':
                h, w = result.shape[:2]
                rgb = result.copy()
                rgb[..., 3] = 255
                k = min(w, h)
                image = QImage(rgb.tobytes(), w, h, w * 4, QImage.Format.Format_RGBA8888).copy((w - k) // 2, (h - k) // 2, k, k)
                image = image.scaled(self.SIZE, self.SIZE, mode=Qt.TransformationMode.SmoothTransformation)
            elif result and result['parts']:
                if self.shots is None:
                    self.shots = Snapshots(self.SIZE)
                image = self.shots.take(result, person)
            if image is not None:
                self.ready[key] = QPixmap.fromImage(image)
                os.makedirs(self.folder, exist_ok=True)
                image.save(self.file(key))
                window.list.viewport().update()
            self.timer.start(5)

        def failed(_e):
            self.busy = None
            self.timer.start(5)
        self.busy = Task(work, done, failed, quiet=True)
        self.pool.start(self.busy)

    def close(self):
        self.wanted = []
        if self.busy:
            self.busy.cancelled = True
        self.pool.waitForDone(3000)
        if self.shots:
            self.shots.close()


# ---- background work --------------------------------------------------------------------------------------------------

class Signals(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(str, int, int)


class Task(QRunnable):
    def __init__(self, work, done, failed, progress=None, quiet=False):
        super().__init__()
        self.setAutoDelete(False)
        self.work, self.signals, self.cancelled, self.quiet = work, Signals(), False, quiet
        self.signals.done.connect(done)
        self.signals.failed.connect(failed)
        if progress:
            self.signals.progress.connect(progress)

    def run(self):
        if self.cancelled:
            return
        try:
            result = self.work(self)
        except (Exception, SystemExit) as e:
            if not self.quiet:
                traceback.print_exc()
            if not self.cancelled:
                self.signals.failed.emit(str(e) or type(e).__name__)
            return
        if not self.cancelled:
            self.signals.done.emit(result)


class Job(QDialog):
    """Runs tlmt.py commands one after the other and shows what they print."""

    def __init__(self, parent, title, commands):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(760, 380)
        box = QVBoxLayout(self)
        self.head = QLabel(title + ' …')
        self.head.setStyleSheet('font-size: 17px;')
        self.out = QPlainTextEdit(readOnly=True)
        self.button = QPushButton('Cancel')
        self.button.clicked.connect(self.stop)
        self.problem = QLabel(wordWrap=True, textInteractionFlags=Qt.TextInteractionFlag.TextSelectableByMouse)
        self.problem.setStyleSheet('font-size: 15px;')
        self.problem.hide()
        self.copy = QPushButton('Copy text', toolTip='Everything written here, to ask somebody about it')
        self.copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.out.toPlainText()))
        self.copy.hide()
        self.log_title = QLabel('What the tool did until then:', objectName='small')
        self.log_title.hide()
        row = QHBoxLayout()
        row.addWidget(self.copy)
        row.addStretch()
        row.addWidget(self.button)
        box.addWidget(self.head)
        box.addWidget(self.problem)
        box.addWidget(self.log_title)
        box.addWidget(self.out, 1)
        box.addLayout(row)
        self.title, self.todo, self.ok, self.quiet = title, list(commands), False, True
        self.p = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert('PYTHONUNBUFFERED', '1')
        env.insert('PYTHONIOENCODING', 'utf-8')
        self.p.setProcessEnvironment(env)
        self.p.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.p.readyReadStandardOutput.connect(self.read)
        self.p.finished.connect(self.next)
        self.p.errorOccurred.connect(lambda _e: self.finish(False) if self.p.state() == QProcess.ProcessState.NotRunning else None)
        self.start()

    def start(self):
        self.p.start(sys.executable, ['-s', '-X', 'utf8', os.path.join(lib.ROOT, 'tlmt.py'), *self.todo.pop(0)])

    def read(self):
        text = bytes(self.p.readAllStandardOutput()).decode('utf-8', 'replace')
        self.out.moveCursor(self.out.textCursor().MoveOperation.End)
        self.out.insertPlainText(text)

    def next(self, code, _status):
        self.read()
        if code == 0 and self.todo:
            self.start()
        else:
            self.finish(code == 0)

    def finish(self, ok):
        self.ok = ok
        self.head.setText(self.title + (': done' if ok else ': did not work'))
        self.button.setText('Close')
        if not ok:
            log, message = explain(self.out.toPlainText())
            self.problem.setText(message)
            self.problem.show()
            self.log_title.setVisible(bool(log))
            self.out.setVisible(bool(log))
            self.copy.show()
            self.resize(820, 640 if log else 380)
        elif '!' in self.out.toPlainText():
            self.head.setText(self.title + ': done, but read the lines with a !')
        if ok and '!' not in self.out.toPlainText():
            QTimer.singleShot(500, self.accept)            # nothing to read: no click needed

    def stop(self):
        if self.p.state() != QProcess.ProcessState.NotRunning:
            self.p.finished.disconnect()
            self.p.kill()
            self.p.waitForFinished(2000)
        self.accept() if self.ok else self.reject()

    def closeEvent(self, _e):
        self.stop()


def explain(text):
    """(what was printed before, the error) of a command that failed."""
    log, found, message = text.partition('\nERROR: ')
    if found:
        return log.strip(), message.strip()
    log = text.strip()
    if 'Traceback (most recent call last)' in log:
        last = log.split('\n')[-1]
        for name, what, steps in (
                ('MemoryError', 'The computer ran out of memory.', ['Close other programs (the game, Blender) and try again.']),
                ('No space left', 'The disk is full.', ['Make some room (a few hundred MB) and try again.']),
                ('PermissionError', f'A file or folder cannot be written or read: {last.split(": ", 1)[-1]}',
                 ['Check that the folder belongs to you, or save somewhere else.'])):
            if name in last:
                break
        else:
            what = f'The tool itself made a mistake here: {last}'
            steps = ['This is not your fault. Press "Copy text" and send it to whoever looks after the tool, best together with the file '
                     'you used.', 'Until then, a smaller step may work: import only one changed object, to see which one it is.']
        return log, str(tlmt.Stop(what, *steps))
    if not log:
        return '', str(tlmt.Stop('The tool stopped without a word.', 'Try it again. If it stays like that, start the app from a terminal '
                                 '(bash modtool.sh) and look at what is printed there.'))
    lines = log.split('\n')
    return '\n'.join(lines[:-1]), lines[-1]


class ImportDialog(QDialog):
    """Asks which mod an edited file goes into, and what missing objects mean."""

    def __init__(self, parent, what, mods, suggestion, missing=(), pictures=False, outfits=False):
        super().__init__(parent)
        self.setWindowTitle('Add to a mod')
        self.setMinimumWidth(560)
        form = QVBoxLayout(self)
        form.setSpacing(10)
        head = QLabel(what)
        head.setStyleSheet('font-size: 17px;')
        head.setWordWrap(True)
        form.addWidget(head)
        self.names = [m.name for m in mods]
        self.choice = Choice()
        self.choice.addItem('New mod')
        self.choice.addItems(self.names)
        self.name = QLineEdit(suggestion)
        self.name.setPlaceholderText('Name of the mod')
        row = QGridLayout()
        row.addWidget(QLabel('Mod'), 0, 0)
        row.addWidget(self.choice, 0, 1)
        self.name_label = QLabel('Name')
        row.addWidget(self.name_label, 1, 0)
        row.addWidget(self.name, 1, 1)
        row.setColumnStretch(1, 1)
        form.addLayout(row)
        self.note = QLabel()
        self.note.setObjectName('small')
        self.note.setWordWrap(True)
        form.addWidget(self.note)
        self.missing = []
        if missing:                    # [(id for --keep, what it is)]
            text = QLabel('These parts are not in your file. The ones switched on are removed in the game too, the others stay '
                          'as they are:', wordWrap=True)
            form.addWidget(text)
            area, holder = QScrollArea(widgetResizable=True), QWidget(objectName='plain')
            rows = QVBoxLayout(holder)
            rows.setContentsMargins(0, 0, 6, 0)
            rows.setSpacing(6)
            for key, label in missing:
                line = QHBoxLayout()
                line.addWidget(QLabel(label), 1)
                switch = Switch(True, 'Remove it in the game')
                line.addWidget(switch)
                rows.addLayout(line)
                self.missing.append((key, switch))
            rows.addStretch()
            area.setWidget(holder)
            area.setFixedHeight(min(28 * len(missing) + 8, 190))
            form.addWidget(area)
        self.files, self.outfits = [], None
        if outfits:
            line = QHBoxLayout()
            line.addWidget(QLabel('Also in place of the other outfits of this character', wordWrap=True), 1)
            self.outfits = Switch(True)
            line.addWidget(self.outfits)
            form.addLayout(line)
        if pictures:
            line = QHBoxLayout()
            add = QPushButton('Add textures…')
            self.listed = QLabel('Optional: PNGs named like the textures of the model (ellie-shirt-color.png)')
            self.listed.setObjectName('small')
            self.listed.setWordWrap(True)
            add.clicked.connect(self.pick)
            line.addWidget(add)
            line.addWidget(self.listed, 1)
            form.addLayout(line)
        buttons = QDialogButtonBox()
        self.ok = buttons.addButton('Make mod', QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.setObjectName('main')
        buttons.addButton('Cancel', QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addWidget(buttons)
        self.choice.currentIndexChanged.connect(self.check)
        self.name.textChanged.connect(self.check)
        same = [i for i, n in enumerate(self.names) if n.lower() == suggestion.lower()]
        if same:                       # (the same file once more: it goes into the mod it made before)
            self.choice.setCurrentIndex(same[0] + 1)
        self.check()

    def offer(self, fitted, files):
        """The images that belong to a character made with fit_character.py come along by themselves."""
        if files:
            self.files = files
            self.listed.setText('Found and added: ' + ', '.join(os.path.basename(f) for f in files))
        elif fitted:
            self.listed.setText('This character has its own textures, but they are not in the folder of the .glb. '
                                'Add them here, or it will look wrong in the game.')
            self.listed.setProperty('bad', True)
            self.listed.style().unpolish(self.listed)
            self.listed.style().polish(self.listed)

    def pick(self):
        start = self.parent().settings['last_open']
        files, _ = QFileDialog.getOpenFileNames(self, 'Textures', start, 'Images (*.png *.jpg *.jpeg *.tga *.bmp)')
        if files:
            self.files = files
            self.listed.setText(', '.join(os.path.basename(f) for f in files))

    def check(self):
        new = self.choice.currentIndex() == 0
        self.name.setVisible(new)
        self.name_label.setVisible(new)
        name = lib.valid_name(self.name.text())
        taken = name.lower() in [n.lower() for n in self.names] or os.path.exists(os.path.join(lib.mods_dir(), name + '.tlmod'))
        if new:
            self.note.setText('A mod with this name exists: choose it in the list above, or take another name.' if name and taken
                              else f'Saved as mods/{name}.tlmod' if name else '')
        else:
            self.note.setText('Added to this mod. The same model or texture in it is replaced by the new version.')
        self.ok.setEnabled(not new or bool(name) and not taken)

    def result_name(self):
        return lib.valid_name(self.name.text()) if self.choice.currentIndex() == 0 else self.choice.currentText()

    def kept(self):
        return [key for key, switch in self.missing if not switch.isChecked()]


class PickModel(QDialog):
    """Another model to show and save together with the current one."""

    def __init__(self, window, rows):
        super().__init__(window)
        self.setWindowTitle('Add a part')
        self.resize(420, 620)
        box = QVBoxLayout(self)
        box.setSpacing(10)
        box.addWidget(QLabel('Another model shown and saved together with this one'))
        search = SearchBox(placeholderText='Search')
        box.addWidget(search)
        self.entries = Entries()
        self.entries.fill(rows)
        self.view = make_list(self.entries, window)
        search.textChanged.connect(self.entries.search)
        self.view.doubleClicked.connect(self.accept)
        box.addWidget(self.view, 1)
        b = QDialogButtonBox()
        b.addButton('Add', QDialogButtonBox.ButtonRole.AcceptRole).setObjectName('main')
        b.addButton('Cancel', QDialogButtonBox.ButtonRole.RejectRole)
        b.accepted.connect(self.accept)
        b.rejected.connect(self.reject)
        box.addWidget(b)
        search.setFocus()

    def chosen(self):
        i = self.view.currentIndex()
        return i.data(NAME) if i.isValid() else None


def make_list(entries, window):
    view = QListView()
    view.setModel(entries)
    view.setItemDelegate(Row(view, window))
    view.setUniformItemSizes(True)
    view.setMouseTracking(True)
    view.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
    view.verticalScrollBar().setSingleStep(31)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return view


class SettingsDialog(QDialog):
    def __init__(self, parent, settings):
        super().__init__(parent)
        self.setWindowTitle('Folders')
        self.setMinimumWidth(680)
        box = QVBoxLayout(self)
        form = QFormLayout()
        self.game, self.port = QLineEdit(settings['game_dir']), QLineEdit(settings['port_dir'])
        if not lib.is_game_dir(settings['game_dir']):
            hello = QLabel('Where is your game? The app only reads from it; mods are kept in a folder of their own.', wordWrap=True)
            hello.setStyleSheet('font-size: 17px; padding-bottom: 8px;')
            box.addWidget(hello)
        self.lights = {}
        for label, edit, test, hint in (
                ('Game folder', self.game, lib.is_game_dir, 'the one with eboot.bin and build (CUSA00552)'),
                ('PC port', self.port, lib.is_port_dir, f'the one with {tlmt.PORT_GAME}')):
            line = QHBoxLayout()
            line.addWidget(edit, 1)
            b = QPushButton('Choose…')
            b.clicked.connect(lambda _=0, e=edit, t=label: self.browse(e, t))
            line.addWidget(b)
            form.addRow(label, line)
            light = QLabel(objectName='small')
            form.addRow('', light)
            self.lights[edit] = (light, test, hint)
            edit.textChanged.connect(self.check)
        box.addLayout(form)
        b = QDialogButtonBox()
        self.ok = b.addButton('OK', QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.setObjectName('main')
        b.addButton('Cancel', QDialogButtonBox.ButtonRole.RejectRole)
        b.accepted.connect(self.accept)
        b.rejected.connect(self.reject)
        box.addWidget(b)
        self.check()

    def browse(self, edit, title):
        d = QFileDialog.getExistingDirectory(self, title, edit.text())
        if d:
            edit.setText(os.path.normpath(d))

    def check(self):
        for edit, (light, test, hint) in self.lights.items():
            good = test(edit.text().strip())
            light.setText('found' if good else 'not found: ' + hint)
            light.setProperty('bad', not good)
            light.style().unpolish(light)
            light.style().polish(light)
        self.ok.setEnabled(lib.is_game_dir(self.game.text().strip()))


# ---- the window -------------------------------------------------------------------------------------------------------

TABS = (('characters', 'Characters'), ('models', 'Models'), ('textures', 'Textures'), ('mods', 'My mods'))


class Window(QMainWindow):
    EDGE = 6

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.setWindowTitle(TITLE)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setMinimumSize(1180, 640)
        self.resize(1360, 840)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.task = self.scan = None
        self.index = {'characters': [], 'models': {}, 'textures': {}}
        self.library = None
        self.thumbs = Thumbs(self)
        self.tab, self.searches, self.switching = 'characters', {}, False
        self.current = None            # (kind, name)
        self.item = self.character = None
        self.choice, self.extra = {}, []    # what differs from what the game shows (tlmt.look_rows); further models added by hand
        self.game_process = None
        self.build()
        self.refresh_mods()
        QTimer.singleShot(0, self.first_start)

    # ---- layout
    def build(self):
        root = QWidget(objectName='window')
        root.setMouseTracking(True)
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.bar = QFrame(objectName='bar')
        self.bar.setFixedHeight(58)
        top = QGridLayout(self.bar)
        top.setContentsMargins(16, 0, 12, 0)
        left, right = QHBoxLayout(), QHBoxLayout()
        self.menus = QMenuBar()
        self.menus.setNativeMenuBar(False)
        self.menus.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Maximum)
        left.addWidget(Logo())
        left.addSpacing(6)
        left.addWidget(QLabel(TITLE, objectName='brand'))
        left.addSpacing(10)
        left.addWidget(self.menus, 0, Qt.AlignmentFlag.AlignVCenter)
        left.addStretch()
        self.mod_state = QLabel(objectName='small')
        self.launch = QPushButton('Launch Game', objectName='main')
        self.launch.clicked.connect(lambda: self.launch_game())
        right.addStretch()
        right.addWidget(self.mod_state)
        right.addSpacing(10)
        right.addWidget(self.launch)
        right.addSpacing(14)
        for text, tip, what in (('–', 'Minimize', self.showMinimized), ('▢', 'Maximize', self.toggle_max), ('✕', 'Close', self.close)):
            b = QToolButton(objectName='shut' if tip == 'Close' else 'icon', text=text, toolTip=tip)
            b.setFixedSize(28, 28)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(what)
            right.addWidget(b)
        top.addLayout(left, 0, 0)
        top.addLayout(right, 0, 2)
        top.setColumnStretch(0, 1)
        top.setColumnStretch(2, 1)
        self.bar.installEventFilter(self)
        outer.addWidget(self.bar)
        body = QHBoxLayout()
        body.setSpacing(0)
        outer.addLayout(body, 1)

        side = QFrame(objectName='side')
        side.setFixedWidth(352)
        s = QVBoxLayout(side)
        s.setContentsMargins(12, 14, 6, 6)
        s.setSpacing(10)
        self.tabs = Segments(list(TABS), True)
        self.tabs.chosen.connect(self.show_tab)
        self.search = SearchBox(placeholderText='Search')
        self.search.textChanged.connect(self.search_changed)
        head = QVBoxLayout()
        head.setContentsMargins(0, 0, 6, 0)
        head.setSpacing(10)
        head.addWidget(self.tabs)
        head.addWidget(self.search)
        line = QHBoxLayout()
        line.setContentsMargins(4, 0, 4, 0)
        self.found = QLabel(objectName='small')
        self.show_all = QPushButton('Show all', objectName='link')
        self.show_all.clicked.connect(self.search.clear)
        self.show_all.hide()
        line.addWidget(self.found, 1)
        line.addWidget(self.show_all)
        head.addLayout(line)
        s.addLayout(head)
        self.entries = Entries()
        self.list = make_list(self.entries, self)
        self.list.selectionModel().currentChanged.connect(self.select)
        s.addWidget(self.list, 1)
        body.addWidget(side)

        stage = QWidget()
        grid = QGridLayout(stage)
        grid.setContentsMargins(0, 0, 0, 0)
        views = QWidget()
        self.views = QStackedLayout(views)
        self.message = QLabel(objectName='message')
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message.setWordWrap(True)
        self.model_view, self.image_view = ModelView(), ImageView()
        self.model_view.failed.connect(self.say)
        for v in (self.message, self.model_view, self.image_view):
            self.views.addWidget(v)
        grid.addWidget(views, 0, 0)
        self.tools = QFrame(stage, objectName='tools')
        t = QHBoxLayout(self.tools)
        t.setContentsMargins(5, 5, 5, 5)
        t.setSpacing(3)

        def tool(text, tip, what, on=None):
            b = QPushButton(text, objectName='tool', toolTip=tip, checkable=on is not None, checked=bool(on))
            (b.clicked if on is None else b.toggled).connect(what)
            t.addWidget(b)
            return b
        self.textures = tool('Textures', 'Show the model with its textures', self.model_view.set_textured, True)
        self.with_mods = tool('Mods', 'Show it with the mods that are switched on', lambda _on: self.reload(True), False)
        self.spin = tool('Spin', 'Turn the model slowly', self.model_view.set_spin, False)
        self.center = tool('Reset view', 'Drag: turn · right drag: move · wheel: zoom · double-click: reset',
                           lambda: self.model_view.reset_view())
        self.toast = QLabel(stage, objectName='tools')
        self.toast.setContentsMargins(14, 9, 14, 9)
        self.toast.hide()
        self.stage = stage
        stage.installEventFilter(self)
        body.addWidget(stage, 1)

        self.inspector = QFrame(objectName='inspector')
        self.inspector.setFixedWidth(314)
        i = QVBoxLayout(self.inspector)
        i.setContentsMargins(18, 18, 18, 18)
        i.setSpacing(6)
        self.name = QLabel(objectName='name', wordWrap=True)
        self.ident = QLabel(objectName='mono', wordWrap=True)
        self.ident.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.facts = QLabel(objectName='small', wordWrap=True)
        for w in (self.name, self.ident):
            i.addWidget(w)
        i.addSpacing(4)
        i.addWidget(self.facts)
        self.whole = QPushButton('Show the whole character', objectName='link')
        self.whole.clicked.connect(self.show_whole)
        i.addWidget(self.whole)
        i.addSpacing(8)
        row = QHBoxLayout()
        self.parts_title = QLabel('Parts', objectName='section')
        self.shuffle = QPushButton('Shuffle', objectName='link', toolTip='The game picks these parts at random: another mix')
        self.shuffle.clicked.connect(self.mix)
        row.addWidget(self.parts_title, 1)
        row.addWidget(self.shuffle)
        i.addLayout(row)
        self.scroll = QScrollArea(widgetResizable=True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget(objectName='plain')
        self.parts_list = QVBoxLayout(holder)
        self.parts_list.setContentsMargins(0, 0, 4, 0)
        self.parts_list.setSpacing(6)
        self.scroll.setWidget(holder)
        i.addWidget(self.scroll, 1)
        i.addSpacing(6)

        def button(text, what, tip='', main=False):
            b = QPushButton(text, toolTip=tip)
            if main:
                b.setObjectName('main')
            b.clicked.connect(what)
            i.addWidget(b)
            return b
        self.b_glb = button('Save as .glb', self.save_glb, 'With skeleton and textures, for Blender', True)
        self.b_import = button('Import edited .glb…', self.import_model, 'Put a model edited in Blender into a mod')
        self.b_replace = button('Replace image…', self.replace_texture, 'Put your own image into a mod', True)
        self.b_png = button('Save as .png', lambda: self.save_texture('png'))
        self.b_dds = button('Save as .dds', lambda: self.save_texture('dds'))
        self.b_share = button('Save .tlmod as…', self.share_mod, 'One file you can share', True)
        self.b_folder = button('Open folder', self.open_mod_folder)
        self.b_delete = button('Delete…', self.delete_mod)
        self.kind_buttons = {'character': (self.b_import, self.b_glb), 'model': (self.b_import, self.b_glb),
                             'texture': (self.b_replace, self.b_png, self.b_dds),
                             'mod': (self.b_share, self.b_folder, self.b_delete)}
        body.addWidget(self.inspector)
        self.show_kind(None)
        self.build_menus()

    def place_overlays(self):
        self.tools.adjustSize()
        self.tools.move((self.stage.width() - self.tools.width()) // 2, self.stage.height() - self.tools.height() - 18)
        self.tools.raise_()
        self.toast.setMaximumWidth(max(self.stage.width() - 40, 200))
        self.toast.adjustSize()
        self.toast.move((self.stage.width() - self.toast.width()) // 2, 18)
        self.toast.raise_()

    def build_menus(self):
        def add(menu, text, what, keys=None):
            a = QAction(text, self)
            a.triggered.connect(lambda _=False: what())
            if keys:
                a.setShortcut(QKeySequence(keys))
            menu.addAction(a)
            return a
        f = self.menus.addMenu('File')
        self.a_import = add(f, 'Import edited .glb…', self.import_model, 'Ctrl+I')
        add(f, 'Install .tlmod…', self.install_mod, 'Ctrl+O')
        f.addSeparator()
        self.a_save = add(f, 'Save selected…', self.save_current, 'Ctrl+S')
        f.addSeparator()
        add(f, 'Open mods folder', lambda: self.open_path(lib.mods_dir()))
        add(f, 'Open saved models folder', lambda: self.open_path(os.path.join(tlmt.DATA, 'models')))
        f.addSeparator()
        add(f, 'Launch game', self.launch_game, 'F5')
        add(f, "Open the port's launcher", lambda: self.launch_game(True))
        add(f, 'Quit', self.close, 'Ctrl+Q')
        e = self.menus.addMenu('Edit')
        add(e, 'Search', lambda: (self.search.setFocus(), self.search.selectAll()), 'Ctrl+F')
        add(e, 'Switch all mods off', lambda: self.set_enabled([]))
        e.addSeparator()
        add(e, 'Folders…', self.edit_settings)
        add(e, 'Read game files again', self.load_game)
        e.addSeparator()
        add(e, 'Blender scripts for new characters', lambda: self.open_path(os.path.join(lib.ROOT, 'blender')))
        add(e, 'Guide (README)', lambda: self.open_path(os.path.join(lib.ROOT, 'README.md')))
        add(e, 'Log of the last game run', self.show_log)
        if os.name != 'nt':
            add(e, 'Add this app to the application menu', self.add_to_menu)

    # ---- frameless window: moving and resizing
    def toggle_max(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def eventFilter(self, thing, e):
        if e.type() == e.Type.Resize and thing is getattr(self, 'stage', None):
            self.place_overlays()
        if thing is self.bar:
            if e.type() == e.Type.MouseButtonPress and e.button() == Qt.MouseButton.LeftButton:
                if not self.edges(self.mapFromGlobal(e.globalPosition().toPoint())):
                    self.windowHandle().startSystemMove()
                    return True
            elif e.type() == e.Type.MouseButtonDblClick:
                self.toggle_max()
                return True
        return super().eventFilter(thing, e)

    def edges(self, pos):
        if self.isMaximized():
            return Qt.Edge(0)
        out = Qt.Edge(0)
        if pos.x() < self.EDGE:
            out |= Qt.Edge.LeftEdge
        if pos.x() >= self.width() - self.EDGE:
            out |= Qt.Edge.RightEdge
        if pos.y() < self.EDGE:
            out |= Qt.Edge.TopEdge
        if pos.y() >= self.height() - self.EDGE:
            out |= Qt.Edge.BottomEdge
        return out

    def mouseMoveEvent(self, e):
        E = Qt.Edge
        edge = self.edges(e.position().toPoint())
        if edge in (E.LeftEdge, E.RightEdge):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif edge in (E.TopEdge, E.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        elif edge in (E.LeftEdge | E.TopEdge, E.RightEdge | E.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif edge:
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        else:
            self.unsetCursor()

    def mousePressEvent(self, e):
        edge = self.edges(e.position().toPoint())
        if edge and e.button() == Qt.MouseButton.LeftButton:
            self.windowHandle().startSystemResize(edge)

    def leaveEvent(self, _e):
        self.unsetCursor()

    # ---- the game's files
    def first_start(self):
        if not lib.is_game_dir(self.settings['game_dir']):
            self.say('Choose your game folder first.')
            self.edit_settings()
        else:
            self.load_game()

    def edit_settings(self):
        d = SettingsDialog(self, self.settings)
        if d.exec():
            self.settings['game_dir'], self.settings['port_dir'] = d.game.text().strip(), d.port.text().strip()
            self.settings.save()
            self.load_game()

    def load_game(self):
        folder = self.settings['game_dir']
        if not lib.is_game_dir(folder):
            return
        if self.scan:
            self.scan.cancelled = True
        self.library = None
        self.index = {'characters': [], 'models': {}, 'textures': {}}
        self.fill_list()
        self.clear_view('Reading the game files …')

        def done(result):
            self.scan = None
            self.library, self.index = result
            self.thumbs.open(folder)
            self.fill_list()
            if self.tab != 'mods' and self.entries.shown:
                self.list.setCurrentIndex(self.entries.index(0))
            else:
                self.say('Select something on the left')

        def progress(what, i, n):
            self.say(f'{what} … {i * 100 // max(n, 1)}%\n(only the first time)')

        def work(t):
            library = lib.Library(folder)
            return library, lib.load_index(library.game, t.signals.progress.emit)
        self.scan = Task(work, done, lambda e: self.say(str(tlmt.Stop(
            'The game files could not be read: ' + e, 'Edit > Folders: the game folder must be the dump with the update in it '
            '(CUSA00552, with eboot.bin and build/).', 'If a file is called damaged, copy the dump again.'))), progress)
        self.pool.start(self.scan)

    def rows_of(self, tab):
        if tab == 'characters':
            return [('character', c['id'], c, c['title']) for c in self.index['characters'] if c['human']]
        if tab == 'models':
            # (vehicles and the like that the game puts together from several pieces are listed with the models)
            made = [('character', c['id'], c, c['title']) for c in self.index['characters'] if not c['human']
                    and (c['id'] not in self.index['models'] or len(tlmt.chosen(c['tree'])) > 1)]
            ids = {r[1] for r in made}
            return sorted(made + [('model', n, x, n) for n, x in self.index['models'].items() if n not in ids], key=lambda r: r[1])
        if tab == 'textures':
            return [('texture', n, e, n) for n, e in sorted(self.index['textures'].items())]
        return [('mod', x.name, x, x.name) for x in self.mods]

    def fill_list(self, keep=None):
        keep = keep or self.current
        self.entries.on = set(self.settings['enabled'])
        self.quietly(lambda: self.entries.fill(self.rows_of(self.tab), self.search.text()))
        self.show_count()
        if keep:
            self.point_at(keep)

    def quietly(self, change):
        self.list.selectionModel().blockSignals(True)
        change()
        self.list.selectionModel().blockSignals(False)

    def show_count(self):
        n, all_ = len(self.entries.shown), len(self.entries.rows)
        what = {'characters': 'character', 'models': 'model', 'textures': 'texture', 'mods': 'mod'}[self.tab]
        text = self.search.text().strip()
        self.found.setText(f'{n:,} of {all_:,} match “{text}”' if text else count(all_, what))
        self.show_all.setVisible(bool(text))

    def point_at(self, what):
        for i, row in enumerate(self.entries.shown):
            if row[:2] == what:
                j = self.entries.index(i)
                self.list.setCurrentIndex(j)
                self.list.scrollTo(j)
                return True
        return False

    def show_tab(self, tab):
        """Every tab has its own search, so what was typed in one does not hide things in another."""
        self.searches[self.tab] = self.search.text()
        self.tab = tab
        self.tabs.set(tab)
        self.switching = True              # (blocked signals would leave the box's clear button as it was)
        self.search.setText(self.searches.get(tab, ''))
        self.switching = False
        self.fill_list()
        if not (self.current and self.list.currentIndex().isValid()):
            self.list.scrollToTop()
        if tab == 'mods' and not self.mods:
            self.clear_view('No mods yet.\nSave a character or texture, edit it, and import it again.')

    def search_changed(self, text):
        if self.switching:
            return
        self.quietly(lambda: self.entries.search(text))
        self.show_count()
        self.list.scrollToTop()

    # ---- showing things
    def say(self, text):
        self.message.setText(text)
        self.views.setCurrentWidget(self.message)
        self.tools.hide()

    def clear_view(self, text):
        self.current = self.item = self.character = None
        self.show_kind(None)
        self.say(text)

    def show_kind(self, kind):
        for buttons in self.kind_buttons.values():
            for b in buttons:
                b.hide()
        for b in self.kind_buttons.get(kind, ()):
            b.show()
        model = kind in ('character', 'model')
        self.textures.setVisible(kind != 'texture')
        self.spin.setVisible(kind != 'texture')
        self.center.setVisible(kind != 'texture')
        self.with_mods.setVisible(kind != 'mod')
        self.parts_title.setText('Parts' if model else 'Used by' if kind == 'texture' else 'Contents')
        self.whole.setVisible(False)
        self.shuffle.setVisible(False)
        self.inspector.setVisible(kind is not None)
        if hasattr(self, 'a_save'):
            self.a_save.setEnabled(kind is not None)

    def select(self, index, _old=None):
        if index.isValid():
            self.open_item(index.data(KIND), index.data(NAME), index.data(ITEM))

    def open_item(self, kind, name, item):
        self.current, self.item = (kind, name), item
        self.character = lib.of_model(name, item) if kind == 'model' else item if kind == 'character' else None
        saved = self.settings['parts'].get(self.key(), {})
        saved = saved if isinstance(saved, dict) else {}
        choice = saved.get('choice', {})
        self.choice = dict(choice) if isinstance(choice, dict) else {}
        self.extra = [n for n in saved.get('extra', []) if n in self.index['models']]
        self.reload()

    def key(self):
        return self.current[1]

    def shown_parts(self):
        """[[pak, piece], ...] of the model on the stage."""
        out = tlmt.chosen(self.character['tree'], self.choice)
        return out + [[n, p] for n in self.extra for p in self.index['models'][n]['pieces'] if [n, p] not in out]

    def files_of(self, parts):
        """[(relative path, [pieces]), ...]"""
        by = {}
        for pak, piece in parts:
            by.setdefault(pak, []).append(piece)
        return [(self.index['models'][n]['path'], p) for n, p in by.items() if n in self.index['models']]

    def parts_changed(self):
        if not self.choice and not self.extra:
            self.settings['parts'].pop(self.key(), None)
        else:
            self.settings['parts'][self.key()] = {'choice': self.choice, 'extra': self.extra}
        self.settings.save()
        self.reload(True)

    def mix(self):
        self.choice = {}
        while True:                                        # (a choice can bring further ones with it)
            new = [r for r in tlmt.look_rows(self.character['tree'], self.choice) if r['options'] > 1 and r['key'] not in self.choice]
            if not new:
                break
            for r in new:
                self.choice[r['key']] = random.randrange(r['options'])
        self.parts_changed()

    def add_part(self):
        d = PickModel(self, [('model', n, x, n) for n, x in sorted(self.index['models'].items())
                             if n not in self.extra and n not in [p[0] for p in self.shown_parts()]])
        if d.exec() and d.chosen():
            self.extra.append(d.chosen())
            self.parts_changed()

    def clear_parts(self):
        while self.parts_list.count():
            w = self.parts_list.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()

    def fill_parts(self):
        self.clear_parts()
        rows = tlmt.look_rows(self.character['tree'], self.choice)
        for i, row in enumerate(rows):
            self.parts_list.addWidget(self.part_row(i, row))
        for n in self.extra:
            f = QFrame(objectName='part')
            row = QHBoxLayout(f)
            row.setContentsMargins(11, 7, 7, 7)
            row.addWidget(self.short_label(n, 200), 1)
            x = QToolButton(objectName='icon', text='✕', toolTip='Take this part off')
            x.setFixedSize(24, 24)
            x.clicked.connect(lambda _=0, n=n: (self.extra.remove(n), self.parts_changed()))
            row.addWidget(x)
            self.parts_list.addWidget(f)
        b = QPushButton('+ Add a part', objectName='link', toolTip='Any other model, shown and saved together with this one')
        b.clicked.connect(self.add_part)
        self.parts_list.addWidget(b, 0, Qt.AlignmentFlag.AlignLeft)
        self.parts_list.addStretch()
        self.shuffle.setVisible(self.current[0] == 'character' and any(r['options'] > 1 for r in rows))

    @staticmethod
    def short_label(text, width, name='mono'):
        label = QLabel(objectName=name, toolTip=text)
        label.setText(QFontMetrics(font(MONO, 11)).elidedText(text, Qt.TextElideMode.ElideMiddle, width))
        return label

    def part_row(self, i, r):
        f = QFrame(objectName='part')
        box = QVBoxLayout(f)
        box.setContentsMargins(11, 8, 9, 8)
        box.setSpacing(3)
        k, n = r['now'], r['options']
        top = QHBoxLayout()
        top.addWidget(QLabel(r['label'] or ('Variant' if not r['pieces'] else 'Body' if i == 0 else 'Part')), 1)

        def pick(number):
            self.choice[r['key']] = number
            if number == (-1 if r['key'].endswith('hidden') else 0):
                self.choice.pop(r['key'])                  # (as the game has it)
            self.parts_changed()
        if n > 1:
            for text, step in (('‹', -1), ('›', 1)):
                b = QToolButton(objectName='icon', text=text, toolTip='Another one the game can pick')
                b.setFixedSize(24, 24)
                b.clicked.connect(lambda _=0, d=step: pick((max(k, 0) + d) % n))
                if step == 1:
                    top.addWidget(QLabel(f'{k + 1} / {n}' if k >= 0 else '–', objectName='small'))
                top.addWidget(b)
        switch = Switch(k >= 0, 'Show and save this part')
        switch.toggled.connect(lambda on: pick(0 if on else -1))
        top.addWidget(switch)
        box.addLayout(top)
        for name in [p[1] for p in r['pieces']][:6]:
            box.addWidget(self.short_label(name, 236))
        return f

    def show_whole(self):
        c = lib.characters_with(self.index, [self.current[1]])[0]
        self.searches['characters'] = ''
        self.current = ('character', c['id'])
        self.show_tab('characters' if c['human'] else 'models')

    def reload(self, keep_view=False):
        if not self.current or self.library is None:
            return
        kind, name = self.current
        item = self.item
        self.show_kind(kind)
        title = item['title'] if kind == 'character' else name
        self.name.setText(title.replace('-', '-\u200b'))
        self.ident.setText(name if title != name else '')
        self.ident.setVisible(title != name)
        self.facts.setText(' ')
        if self.task:
            self.task.cancelled = True
        library, view = self.library, self.model_view
        files = [x.file for x in self.enabled_mods()] if self.with_mods.isChecked() and kind != 'mod' else []
        parts = []
        if kind == 'mod':
            self.show_mod(item)
            parts = self.mod_preview(item)
            files, changed = [item.file], None if parts else self.texture_of(item)
            if item.error or not parts and changed is None:
                self.say(item.error and f'This mod file is damaged: {item.error}' or 'No preview for this mod')
                return
            if changed:
                kind, item = 'mod texture', changed
        elif kind != 'texture':
            self.fill_parts()
            parts = self.files_of(self.shown_parts())
            whole = lib.characters_with(self.index, [name]) if kind == 'model' else []
            self.whole.setVisible(bool(whole) and len(tlmt.chosen(whole[0]['tree'])) > 1)
            if not parts:
                self.say('Every part is switched off')
                return
        if kind == 'mod texture':
            for b in (self.textures, self.spin, self.center):
                b.hide()
        if kind == 'texture':
            self.clear_parts()
            for n in item['paks'][:40]:
                self.parts_list.addWidget(self.short_label(n, 260))
            if len(item['paks']) > 40:
                self.parts_list.addWidget(QLabel(f'and {len(item["paks"]) - 40} more', objectName='small'))
            self.parts_list.addStretch()
        if kind in ('texture', 'mod texture'):
            view = self.image_view

            def work(_t):
                return library.texture(item, lib.Patches(files) if files else None)

            def done(result):
                pixels, info, _tex = result
                self.image_view.set_image(pixels)
                if kind == 'texture':
                    self.facts.setText(f'{info["size"]} · {info["format"]} · {count(info["mips"], "mip level")}')
                self.show_view(view)
        else:
            def work(t):
                return library.model(parts, lib.Patches(files) if files else None, stop=lambda: t.cancelled)

            def done(model):
                view.set_model(model, keep_view)
                view.set_textured(self.textures.isChecked())
                if kind != 'mod':
                    i = model['info']
                    self.facts.setText(f'{count(i["triangles"], "triangle")} · {count(len(set(i["materials"])), "material")} · '
                                       f'{count(len(set(i["textures"])), "texture")}')
                if model['parts']:
                    self.show_view(view)
                else:
                    self.say('Nothing to see: this model has no visible parts')

        def failed(e):
            self.facts.setText('')
            self.say('No preview: ' + e + ('' if self.with_mods.isChecked() is False or kind == 'mod' else
                                           '\n\nIt may come from a mod: switch “Mods” below off to see the game\'s own version.'))
        self.task = Task(work, done, failed)
        self.pool.start(self.task)

    def show_view(self, view):
        self.views.setCurrentWidget(view)
        self.tools.setVisible(any(not b.isHidden() for b in (self.textures, self.with_mods, self.spin)))
        self.place_overlays()

    def mod_preview(self, mod):
        """The character this mod changes most of, or the changed model alone."""
        if mod.error:
            return []
        found = [n for n in mod.models() if n in self.index['models']]
        if not found:                                      # (a texture mod: the character that shows it)
            keys = {t['key'] for t in mod.textures}
            for e in self.index['textures'].values():
                if e['key'] in keys:
                    whole = lib.characters_with(self.index, [p for p in e['paks'] if p in self.index['models']])
                    if whole and whole[0]['human']:
                        return self.files_of(tlmt.chosen(whole[0]['tree']))
            return []
        whole = [c for c in self.index['characters'] if c['id'] == found[0]] or lib.characters_with(self.index, found[:3])
        return self.files_of(tlmt.chosen(whole[0]['tree']) if whole else [[found[0], p] for p in self.index['models'][found[0]]['pieces']])

    def texture_of(self, mod):
        """The first texture a mod changes, as an entry of the list."""
        keys = [t['key'] for t in mod.textures]
        return next((e for e in self.index['textures'].values() if e['key'] == keys[0]), None) if keys else None

    # ---- saving
    def ask_save(self, suggestion, kind):
        folder = self.settings['last_save'] or os.path.join(tlmt.DATA, 'models' if kind == 'glb' else 'my_textures')
        os.makedirs(folder, exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(self, 'Save as', os.path.join(folder, suggestion + '.' + kind), f'*.{kind}')
        if not path:
            return None
        if not path.lower().endswith('.' + kind):
            path += '.' + kind
        self.settings['last_save'] = os.path.dirname(path)
        self.settings.save()
        return path

    def save_current(self):
        {'texture': lambda: self.save_texture('png'), 'mod': self.share_mod}.get(self.current[0], self.save_glb)()

    def command_parts(self, parts):
        """--with and --piece arguments for [[pak, piece], ...]; the first pak goes in front."""
        paks = list(dict.fromkeys(p for p, _ in parts))
        paths = [self.index['models'][p]['path'] for p in paks]
        return paths[0], [x for p in paths[1:] for x in ('--with', p)] + self.piece_options(parts)

    @staticmethod
    def piece_options(parts):
        return [x for pak, piece in parts for x in ('--piece', f'{pak}:{piece}')]

    def base_command(self):
        return ['--game', self.settings['game_dir']]

    def save_glb(self):
        parts = self.shown_parts()
        if not parts:
            return
        path = self.ask_save(self.current[1], 'glb')
        if not path:
            return
        first, more = self.command_parts(parts)
        d = Job(self, f'Saving {os.path.basename(path)}', [self.base_command() + ['export-mesh', first, '-o', path] + more])
        d.exec()
        if d.ok:
            self.tell(f'Saved: {path}')

    def save_texture(self, kind):
        item, name = self.item, self.current[1]
        path = self.ask_save(item['name'], kind)
        if not path:
            return
        try:
            _, _, tex = self.library.texture(item, size=64)
            faces = tlmt.linear(tex)
            data = tlmt.dds(tex.fmt, tex.width, tex.height, faces) if kind == 'dds' else tlmt.png_bytes(tex, faces)
            with open(path, 'wb') as f:
                f.write(data)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, TITLE, f'{name} could not be saved:\n{e}')
            return
        self.tell(f'Saved: {path}')

    # ---- mods
    def refresh_mods(self):
        self.mods = lib.list_mods()
        names = [m.name for m in self.mods]
        self.settings['enabled'] = [n for n in self.settings['enabled'] if n in names]
        self.update_mod_state()

    def enabled_mods(self):
        by = {m.name: m for m in self.mods}
        return [by[n] for n in self.settings['enabled'] if n in by and by[n].usable]

    def toggle_mod(self, name, on):
        mod = next(m for m in self.mods if m.name == name)
        if on and not mod.usable:
            QMessageBox.information(self, TITLE, f'“{name}” cannot be used: {mod.error}')
            return
        now = [n for n in self.settings['enabled'] if n != name]
        if on:
            now = self.switch_on(mod)
        self.set_enabled(now)

    def switch_on(self, mod):
        """The mods to use with this one added; others that edit the same model go off."""
        others = [m for m in self.enabled_mods() if m.name != mod.name]
        off = [m.name for m in others if lib.exclusive(m, mod)]
        if off:
            self.tell('Switched off, it changes the same model: ' + ', '.join(off))
        return [m.name for m in others if m.name not in off] + [mod.name]

    def set_enabled(self, names):
        self.settings['enabled'] = names
        self.settings.save()
        self.entries.on = set(names)
        self.list.viewport().update()
        self.update_mod_state()
        if self.with_mods.isChecked() and self.current and self.current[0] != 'mod':
            self.reload(True)

    def update_mod_state(self):
        on = self.enabled_mods()
        clash = lib.conflicts(on)
        text = 'without mods' if not on else 'with ' + (f'“{on[0].name}”' if len(on) == 1 else f'{len(on)} mods')
        self.set_state(text + (', some change the same files' if clash else ''), bool(clash))
        self.mod_state.setToolTip('\n'.join(clash) + '\nThe one ticked last wins.' if clash else '\n'.join(m.name for m in on))

    def set_state(self, text, bad=False):
        self.mod_state.setText(text)
        self.mod_state.setProperty('bad', bad)
        self.mod_state.style().unpolish(self.mod_state)
        self.mod_state.style().polish(self.mod_state)

    def show_mod(self, mod):
        size = os.path.getsize(mod.file)
        self.facts.setText(f'{size / 2**20:.1f} MB' if size > 1e5 else f'{size / 1024:.0f} KB')
        self.clear_parts()
        for text in mod.summary()[:60]:
            self.parts_list.addWidget(QLabel(text.replace('-', '-\u200b'), objectName='mono', wordWrap=True))
        self.parts_list.addStretch()

    def tell(self, text):
        self.toast.setText(text)
        self.toast.show()
        self.place_overlays()
        QTimer.singleShot(7000, lambda: self.toast.text() == text and self.toast.hide())

    def make(self, name, options, title):
        """Runs make-mod for a mod and shows it."""
        target = os.path.join(lib.mods_dir(), name + '.tlmod')
        d = Job(self, title, [self.base_command() + ['make-mod', target, *options, '--add']])
        d.exec()
        self.settings.save()
        self.refresh_mods()
        if d.ok:
            before = self.settings['enabled']
            self.searches['mods'] = ''
            self.current = ('mod', name)
            self.show_tab('mods')
            self.tell(f'“{name}” is ready and switched on')
            self.set_enabled(self.switch_on(next(m for m in self.mods if m.name == name)))
            off = [n for n in before if n not in self.settings['enabled']]
            if off:
                self.tell(f'“{name}” is ready; switched off (same model): ' + ', '.join(off))
        else:
            self.fill_list()
        return d.ok

    def import_model(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Edited model', self.settings['last_open'] or os.path.join(tlmt.DATA, 'models'),
                                              'Blender export (*.glb)')
        if path:
            self.settings['last_open'] = os.path.dirname(path)
            self.settings.save()
            self.import_glb(path)

    def import_glb(self, path):
        try:
            names, doc = lib.glb_objects(path)
        except OSError as e:
            QMessageBox.warning(self, TITLE, str(tlmt.Stop(f'{path} cannot be opened: {e.strerror}', 'Check that the file is still there, '
                                                           'and that Blender has finished exporting it.')))
            return
        except (ValueError, KeyError, struct.error):
            QMessageBox.warning(self, TITLE, str(tlmt.Stop(f'{os.path.basename(path)} is not a .glb file, or was cut off while saving.',
                                                           tlmt.EXPORT)))
            return
        have, foreign = {}, []
        for n in names:
            m = re.fullmatch(r'([\w-]+)\.(.+?)\.(\d+)(\.\d{3})?', n)
            if m and m[1] in self.index['models']:
                have.setdefault(m[1], set()).add(int(m[3]))
            else:
                foreign.append(n)
        if not have or foreign:
            QMessageBox.warning(self, TITLE, str(tlmt.Stop(*tlmt.unknown_objects(foreign, [n for n in names if n not in foreign]))))
            return
        # What the file was saved from: the parts on the stage if they fit, else the character its skeleton is called after.
        parts = self.shown_parts() if self.current and self.character else []
        rigs = [re.sub(r'(_rig)?(\.\d+)?$', '', s.get('name', '')) for s in doc.get('skins', [])]
        if not have.keys() <= {p[0] for p in parts} or rigs and parts and rigs[0] != parts[0][0]:
            c = next((c for c in self.index['characters'] if c['id'] in rigs), None)
            parts = tlmt.chosen(c['tree']) if c else []
        packs = list(dict.fromkeys(list(have) + [p[0] for p in parts]))
        missing, scope = [], []
        for n in packs:
            meshes = [m for m in tlmt.read_submeshes(tlmt.Pak(self.library.game.file(self.index['models'][n]['path'])))
                      if tlmt.SHADOW not in m.material]
            inside = {p[1] for p in parts if p[0] == n} | {m.piece for m in meshes if m.index in have.get(n, ())}
            scope += [[n, p] for p in sorted(inside)]
            if n in have:
                missing += [(f'{n}.{m.index}', f'{n}: {m.short}') for m in meshes if m.piece in inside and m.index not in have[n]]
            else:
                missing.append((n, f'{n} (the whole part)'))
        known = {tlmt.texture_name(k) for n in packs for k in self.keys_of(n)}
        fitted, files = lib.images_beside(path, doc, known)
        # A character of its own: one object of the body, and all others of it are gone
        body = parts[0][0] if parts else ''
        one = len(have.get(body, ())) == 1 and sum(k.startswith(body + '.') for k, _ in missing) > 2 and \
            tlmt.character(self.library.game, body) is not None
        d = ImportDialog(self, f'{os.path.basename(path)}  →  {", ".join(packs)}', [m for m in self.mods if m.usable],
                         lib.valid_name(os.path.splitext(os.path.basename(path))[0]), missing, True, one)
        d.offer(fitted, files)
        if not files and not fitted:
            shown = lib.images_on_model(doc)
            d.listed.setText('The images in your file are used: ' + ', '.join(shown[:5]) + (' …' if len(shown) > 5 else '') +
                             '. Add others only to replace them.' if shown else 'There are no images in your file, so the game\'s textures '
                             'stay. To bring yours along, export from Blender with Data > Material > Images “Automatic”.')
        if not d.exec():
            return
        kept = d.kept()
        options = [path, *d.files, *self.piece_options(scope)]
        for n in packs:
            if n not in have and n not in kept:
                options += ['--with', self.index['models'][n]['path']]
        options += [x for k in kept if k in have or '.' in k for x in ('--keep', k)]
        if d.outfits and d.outfits.isChecked():
            options += ['--also', 'all']
        self.make(d.result_name(), options, f'Making “{d.result_name()}”')

    def keys_of(self, name):
        """The textures of a model."""
        return [t.key for t in tlmt.Pak(self.library.game.file(self.index['models'][name]['path'])).textures()]

    def replace_texture(self):
        item = self.item
        writable = item['faces'] == 1 and item['fmt'] in tlmt.ENCODERS
        path, _ = QFileDialog.getOpenFileName(self, 'Your image', self.settings['last_open'], 'Images (*.png *.jpg *.jpeg *.tga *.bmp *.dds)'
                                              if writable else 'DDS with the same format and size (*.dds)')
        if not path:
            return
        self.settings['last_open'] = os.path.dirname(path)
        d = ImportDialog(self, f'{os.path.basename(path)}  →  {item["name"]}', [m for m in self.mods if m.usable],
                         lib.valid_name(item['name'] + '-mod'))
        if d.exec():
            self.make(d.result_name(), ['--texture', f'{item["key"]}={path}'], f'Making “{d.result_name()}”')

    def install_mod(self, path=None):
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, 'Install a mod', self.settings['last_open'], 'Mods (*.tlmod)')
        if not path:
            return
        try:
            tlmt.read_mod(path)
        except (ValueError, KeyError, OSError, zipfile.BadZipFile) as e:
            newer = 'newer version' in str(e)
            QMessageBox.warning(self, TITLE, str(tlmt.Stop(
                f'{os.path.basename(path)} cannot be used: {e}', 'Update this tool, then try again.' if newer else
                'Download or copy the file again, it is damaged or not a .tlmod.')))
            return
        name = lib.valid_name(os.path.basename(path)[:-6]) or 'mod'
        target = os.path.join(lib.mods_dir(), name + '.tlmod')
        if os.path.abspath(path) != os.path.abspath(target):
            if os.path.exists(target) and QMessageBox.question(
                    self, TITLE, f'“{name}” exists already. Replace it?') != QMessageBox.StandardButton.Yes:
                return
            os.makedirs(lib.mods_dir(), exist_ok=True)
            shutil.copyfile(path, target)
        self.refresh_mods()
        self.current = ('mod', name)
        self.searches['mods'] = ''
        self.show_tab('mods')
        self.toggle_mod(name, True)

    def share_mod(self):
        mod = self.item
        path = self.ask_save(mod.name, 'tlmod')
        if path and os.path.abspath(path) != os.path.abspath(mod.file):
            shutil.copyfile(mod.file, path)
            self.tell(f'Saved: {path}')

    def open_mod_folder(self):
        self.open_path(lib.mods_dir())

    def delete_mod(self):
        mod = self.item
        if QMessageBox.question(self, TITLE, f'Move the mod “{mod.name}” to the trash?') != QMessageBox.StandardButton.Yes:
            return
        r = QFile.moveToTrash(mod.file)
        if not (r[0] if isinstance(r, tuple) else r):
            QMessageBox.warning(self, TITLE, f'Could not move to the trash:\n{mod.file}')
        self.refresh_mods()
        self.settings.save()
        self.current = None
        self.fill_list()
        self.clear_view('Select a mod on the left')

    def open_path(self, path):
        os.makedirs(path, exist_ok=True) if not os.path.exists(path) else None
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # ---- the game
    def launch_game(self, launcher=False):
        if self.game_process and self.game_process.poll() is None:
            return
        if not lib.is_port_dir(self.settings['port_dir']):
            QMessageBox.information(self, TITLE, f'Choose the folder of the PC port (with {tlmt.PORT_GAME}) first.')
            self.edit_settings()
            if not lib.is_port_dir(self.settings['port_dir']):
                return
        mods = self.enabled_mods()
        env = {k: v for k, v in os.environ.items() if k not in ('VIRTUAL_ENV', 'APPDIR', 'APPIMAGE', 'ARGV0', 'OWD',
               'TLOU_MODTOOL_BUNDLE') and not k.startswith(('QT_', 'PYTHON'))}
        cmd = [sys.executable, '-s', '-u', '-X', 'utf8', os.path.join(lib.ROOT, 'tlmt.py'), *self.base_command(), 'play', *[m.file for m in mods],
               '--port', self.settings['port_dir']] + (['--launcher'] if launcher else [])
        try:
            os.makedirs(lib.cache_dir(), exist_ok=True)
            with open(self.log_file(), 'wb') as log:
                self.game_process = subprocess.Popen(cmd, cwd=self.settings['port_dir'], env=env, stdin=subprocess.DEVNULL, stdout=log,
                                                     stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as e:
            QMessageBox.warning(self, TITLE, f'The game could not be started:\n{e}')
            return
        self.game_mods, self.game_start = mods, time.time()
        self.launch.setText('Game is running')
        self.launch.setEnabled(False)
        self.watch = QTimer(self)
        self.watch.timeout.connect(self.watch_game)
        self.watch.start(1500)

    @staticmethod
    def log_file():
        return os.path.join(lib.cache_dir(), 'last_game.log')

    def watch_game(self):
        code, bad = self.game_process.poll(), []
        if self.game_mods and os.path.isfile(tlmt.cache_file('mods.log')) and \
                os.path.getmtime(tlmt.cache_file('mods.log')) > self.game_start:
            changed, bad = lib.seen_by_game()
            if bad:
                self.set_state('Problem with a mod: ' + bad[0], True)
                self.mod_state.setToolTip('\n'.join(bad))
            elif changed:
                self.set_state(f'mods active: read from {count(len(changed), "archive")} so far')
        if code is None:
            return
        self.watch.stop()
        self.launch.setText('Launch Game')
        self.launch.setEnabled(True)
        if not bad:
            self.update_mod_state()
        if code and time.time() - self.game_start < 90:
            with open(self.log_file(), encoding='utf-8', errors='replace') as f:
                text = f.read()
            started = 'Starting the game' in text
            if started:
                message = str(tlmt.Stop(
                    f'The game started, but stopped again after {time.time() - self.game_start:.0f} seconds (code {code}).',
                    *(['Switch all mods off (Edit menu) and press Launch Game. If it runs then, switch the mods on again one by one: the '
                       'one with which it stops is the problem.'] if self.game_mods else
                      [f'Start the port on its own ({tlmt.PORT_LAUNCHER} in its folder). If it stops there too, it is not about mods.']),
                    'Show log below has the last lines the game wrote. “Copy all” there copies them, to ask somebody.'))
            else:
                message = 'The mods could not be prepared, so the game was not started.\n\n' + explain(text)[1]
            box = QMessageBox(QMessageBox.Icon.Warning, TITLE, message, parent=self)
            log = box.addButton('Show log', QMessageBox.ButtonRole.ActionRole)
            box.addButton('Close', QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is log:
                self.show_log()

    def add_to_menu(self):
        try:
            write_menu_entry()
        except OSError as e:
            QMessageBox.warning(self, TITLE, f'The menu entry could not be written:\n{e}')
            return
        self.tell(f'Added: look for “{TITLE}” in your application menu')

    def show_log(self):
        path = self.log_file()
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                text = f.read()[-60000:]
        except OSError:
            text = 'No log yet.'
        d = QDialog(self)
        d.setWindowTitle('Log of the last game run')
        d.resize(1000, 600)
        box = QVBoxLayout(d)
        view = QPlainTextEdit(text, readOnly=True)
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        box.addWidget(view)
        b = QPushButton('Copy all')
        b.clicked.connect(lambda: QGuiApplication.clipboard().setText(text))
        box.addWidget(b, 0, Qt.AlignmentFlag.AlignRight)
        view.moveCursor(view.textCursor().MoveOperation.End)
        d.exec()

    # ---- files dropped on the window
    def dragEnterEvent(self, e):
        if any(u.toLocalFile().lower().endswith(('.glb', '.tlmod')) for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls()]
        e.acceptProposedAction()
        path = next((f for f in files if f.lower().endswith(('.glb', '.tlmod'))), None)
        if path:       # (after the drop has ended, so the window dropped from is not kept waiting)
            QTimer.singleShot(0, lambda: self.install_mod(path) if path.lower().endswith('.tlmod') else self.import_glb(path))

    def closeEvent(self, e):
        self.settings.save()
        for t in (self.task, self.scan):
            if t:
                t.cancelled = True
        self.pool.waitForDone(3000)
        self.thumbs.close()
        self.model_view.release()
        e.accept()


def write_menu_entry():
    """Puts the app into the application menu (file managers rarely run a script on a click)."""
    folder = os.path.join(os.environ.get('XDG_DATA_HOME') or os.path.expanduser('~/.local/share'), 'applications')
    os.makedirs(folder, exist_ok=True)
    start, icon = lib.BUNDLE or os.path.join(lib.ROOT, 'modtool.sh'), os.path.join(HERE, 'icon.svg')
    if lib.BUNDLE:                     # (inside the AppImage the picture is only there while the app runs)
        kept = os.path.join(os.path.dirname(folder), 'tlou-modtools', 'icon.svg')
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        shutil.copyfile(icon, kept)
        icon = kept
    for c in '\\"`$':
        start = start.replace(c, '\\' + c)
    start = start.replace('\\', '\\\\').replace('%', '%%')
    with open(os.path.join(folder, f'{APP}.desktop'), 'w', encoding='utf-8') as f:
        f.write(f'[Desktop Entry]\nType=Application\nName={TITLE}\nComment=Models, textures and mods for The Last of Us Remastered\n'
                f'Exec={"" if lib.BUNDLE else "bash "}"{start}"\nIcon={icon}\nTerminal=false\nCategories=Game;Utility;\n'
                f'StartupWMClass={APP}\n')


def opengl_works():
    """Without OpenGL the window would stay empty, or not appear at all."""
    context, surface = QOpenGLContext(), QOffscreenSurface()
    surface.setFormat(QSurfaceFormat.defaultFormat())
    surface.create()
    if not context.create() or not context.makeCurrent(surface):
        return False
    version = context.format().version()
    context.doneCurrent()
    return tuple(version) >= (3, 3)


def main():
    QSurfaceFormat.setDefaultFormat(surface_format())
    if os.name == 'nt':                # (else the taskbar shows Python's icon)
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('tlou.modtools')
    app = QApplication(sys.argv)
    app.setApplicationName(TITLE)
    if not opengl_works():
        if app.platformName() == 'wayland' and os.environ.get('DISPLAY') and hasattr(sys, 'orig_argv'):
            print('No OpenGL on Wayland: starting again on X11', flush=True)
            os.environ['QT_QPA_PLATFORM'] = 'xcb'
            os.execv(sys.executable, [sys.executable] + sys.orig_argv[1:])
        QMessageBox.critical(None, TITLE, 'The graphics driver gives this app no OpenGL 3.3, which its window needs.\n\n'
                             'Installing or updating the driver of the graphics card usually helps.')
        return 1
    app.setDesktopFileName(APP)
    app.setStyle('Fusion')
    for f in ('Lora.ttf', 'SpaceMono-Regular.ttf', 'DMSans.ttf'):
        QFontDatabase.addApplicationFont(os.path.join(HERE, 'fonts', f))
    app.setWindowIcon(QIcon(os.path.join(HERE, 'icon.svg')))
    app.setStyleSheet(STYLE)
    settings = lib.Settings()
    home = lib.BUNDLE or lib.ROOT
    if os.name != 'nt' and settings.get('menu_entry') != home:
        try:                           # once, and again when the folder has moved; a deleted entry stays deleted
            write_menu_entry()
            settings['menu_entry'] = home
            settings.save()
        except OSError:
            pass
    w = Window(settings)
    w.show()
    return app.exec()
