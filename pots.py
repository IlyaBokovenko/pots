"""Объём сосудов по археологическому рисунку. Запуск: python pots.py [файл]"""
from __future__ import annotations

import base64
import copy
import csv
import html
import io
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps
from PyQt5.QtCore import (QBuffer, QLineF, QMimeData, QPointF, QRectF, QSettings, Qt,
                          QThread, QTimer, QUrl, pyqtSignal)
from PyQt5.QtGui import (QColor, QDesktopServices, QImage, QKeySequence, QPainter, QPainterPath,
                         QPen, QPixmap, QPolygonF)
from PyQt5.QtWidgets import (
    QAbstractItemView, QAction, QActionGroup, QApplication, QCheckBox,
    QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGraphicsScene,
    QGraphicsView, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMainWindow, QMenu, QMessageBox, QProgressDialog, QPushButton, QScrollArea, QSlider, QSpinBox,
    QSplitter, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget)

import pots_core as core
import pots_update as update

MAX_SIDE = 3000  # более крупные сканы уменьшаются при загрузке
IMAGES = "Изображения (*.png *.jpg *.jpeg *.tif *.tiff *.bmp *.gif *.webp)"
PROJECT = "Проект (*.pots.json)"

C_LINE, C_SEL = QColor("#e0483e"), QColor("#d6006c")
C_CAVITY = QColor(40, 130, 230, 80)
C_RIM, C_FLOOR, C_BASE = QColor("#0068d6"), QColor("#0a8f3c"), QColor("#b36b00")
C_RULER = QColor("#8a2be2")

HINTS = {
    "select": "Щелчок - выбрать сосуд. У выбранного можно тянуть контур, ось и "
              "линии венчика, дна и низа. Колесо - масштаб, правая кнопка - сдвиг.",
    "area": "Растяните рамку вокруг группы сосудов: распознавание пройдёт только внутри неё.",
    "rect": "Растяните рамку вокруг одного сосуда.",
    "lasso": "Обведите сосуд щелчками вплотную снаружи контура, без ручек; двойной щелчок или Enter - замкнуть, Esc - отмена.",
    "ruler": "Протяните отрезок вдоль масштабной линейки, затем введите её длину справа.",
    "wall": "Протяните отрезок поперёк стенки на разрезе: толщина запишется выбранному сосуду.",
}


def num(x, digits=3) -> str:
    """Число с заданным количеством значащих цифр и запятой."""
    if x is None:
        return "-"
    if x == 0:
        return "0"
    dec = max(0, digits - 1 - int(np.floor(np.log10(abs(x)))))
    return f"{x:.{dec}f}".replace(".", ",")


# --------------------------------------------------------------------- холст
class Canvas(QGraphicsView):
    begin_edit = pyqtSignal()
    edited = pyqtSignal()
    picked = pyqtSignal(int)
    area = pyqtSignal(tuple)
    region = pyqtSignal(list, bool)  # точки, это обводка (а не рамка)
    segment = pyqtSignal(str, tuple)
    dropped = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.pix = self.scene().addPixmap(QPixmap())
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setViewportUpdateMode(QGraphicsView.FullViewportUpdate)
        self.setBackgroundBrush(QColor("#8b9096"))
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.vessels: list[core.Vessel] = []
        self.current = -1
        self.scale_px = None
        self.ruler = None
        self.tool = "select"
        self.soft = 8.0
        self.drag = None      # что тянем: rim/floor/base/axis/contour/new/pan
        self.points = []      # точки строящейся рамки, отрезка или обводки
        self.cursor = None

    # --- служебное
    def set_image(self, qimg: QImage):
        self.pix.setPixmap(QPixmap.fromImage(qimg))
        self.scene().setSceneRect(QRectF(self.pix.pixmap().rect()))
        self.fit()

    def fit(self):
        self.fitInView(self.sceneRect().adjusted(-10, -10, 10, 10), Qt.KeepAspectRatio)

    def set_tool(self, tool):
        self.tool, self.points, self.drag = tool, [], None
        self.setCursor(Qt.ArrowCursor if tool == "select" else Qt.CrossCursor)
        self.viewport().update()

    def selected(self):
        return self.vessels[self.current] if 0 <= self.current < len(self.vessels) else None

    def hit(self, p: QPointF):
        """Какой элемент выбранного сосуда под курсором."""
        v = self.selected()
        if v is None:
            return None
        tol = 7 / self.transform().m11()
        dx = p.x() - v.axis
        half = v.max_d_px / 2 + 14 / self.transform().m11()
        if abs(dx) <= half:
            # Дно и низ могут совпадать: слева берётся дно, справа - низ.
            order = ("rim", "floor", "base") if dx < 0 else ("rim", "base", "floor")
            for name in order:
                if abs(p.y() - getattr(v, name)) <= tol:
                    return name
        if v.rim < p.y() < v.base:
            if abs(abs(dx) - float(v.radius(p.y()))) <= tol:
                return "contour"
            if abs(dx) <= tol:
                return "axis"
        return None

    # --- мышь и клавиатура
    def wheelEvent(self, e):
        k = 1.2 ** (e.angleDelta().y() / 120)
        if 0.05 < self.transform().m11() * k < 60:
            self.scale(k, k)

    def mousePressEvent(self, e):
        p = self.mapToScene(e.pos())
        if e.button() in (Qt.RightButton, Qt.MiddleButton):
            self.drag, self.pan_from = "pan", e.pos()
            return
        if e.button() != Qt.LeftButton or self.pix.pixmap().isNull():
            return
        if self.tool == "lasso":
            self.points.append(p)
        elif self.tool != "select":
            self.drag, self.points = "new", [p, p]
        else:
            what = self.hit(p)
            if what:
                self.begin_edit.emit()
                self.drag = what
            else:
                self.picked.emit(self.vessel_at(p))
        self.viewport().update()

    def vessel_at(self, p):
        inside = [i for i, v in enumerate(self.vessels)
                  if v.rim <= p.y() <= v.base
                  and abs(p.x() - v.axis) <= float(v.radius(p.y()))]
        # При наложении выбираем меньший.
        return min(inside, key=lambda i: self.vessels[i].max_d_px, default=-1)

    def mouseMoveEvent(self, e):
        p = self.cursor = self.mapToScene(e.pos())
        v = self.selected()
        if self.drag == "pan":
            d = e.pos() - self.pan_from
            self.pan_from = e.pos()
            for bar, k in ((self.horizontalScrollBar(), d.x()),
                           (self.verticalScrollBar(), d.y())):
                bar.setValue(bar.value() - k)
        elif self.drag == "new":
            self.points[1] = p
            if self.tool == "ruler":  # почти горизонтальный отрезок выпрямляем
                a = self.points[0]
                if abs(p.y() - a.y()) < 0.05 * abs(p.x() - a.x()):
                    self.points[1] = QPointF(p.x(), a.y())
        elif self.drag and v:
            y = p.y()
            if self.drag == "rim":
                v.rim = min(max(y, v.top), v.floor - 2)
            elif self.drag == "floor":
                v.floor = min(max(y, v.rim + 2), v.base)
            elif self.drag == "base":
                glued = v.floor == v.base
                v.base = max(y, v.rim + 2)
                v.floor = v.base if glued else min(v.floor, v.base)
            elif self.drag == "axis":
                v.axis = p.x()
            elif self.drag == "contour":
                v.drag_profile(min(max(y, v.rim), v.base), abs(p.x() - v.axis), self.soft)
            self.edited.emit()
        elif self.tool == "select":
            shape = {"rim": Qt.SizeVerCursor, "floor": Qt.SizeVerCursor,
                     "base": Qt.SizeVerCursor, "axis": Qt.SizeHorCursor,
                     "contour": Qt.OpenHandCursor}.get(self.hit(p), Qt.ArrowCursor)
            self.setCursor(shape)
        self.viewport().update()

    def mouseReleaseEvent(self, e):
        drag, self.drag = self.drag, None
        if drag == "new":
            (a, b), self.points = self.points, []
            if QLineF(a, b).length() < 2:
                pass
            elif self.tool == "area":
                self.area.emit((a.x(), a.y(), b.x(), b.y()))
            elif self.tool == "rect":
                self.region.emit([(a.x(), a.y()), (b.x(), a.y()),
                                  (b.x(), b.y()), (a.x(), b.y())], False)
            else:
                self.segment.emit(self.tool, (a.x(), a.y(), b.x(), b.y()))
        self.viewport().update()

    def mouseDoubleClickEvent(self, e):
        if self.tool == "lasso" and e.button() == Qt.LeftButton:
            self.close_lasso()
        else:
            self.mousePressEvent(e)

    def close_lasso(self):
        pts, self.points = self.points, []
        if len(pts) >= 3:
            self.region.emit([(p.x(), p.y()) for p in pts], True)
        self.viewport().update()

    def keyPressEvent(self, e):
        if self.tool == "lasso" and e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.close_lasso()
        elif e.key() == Qt.Key_Escape:
            self.points, self.drag = [], None
            self.viewport().update()
        else:
            super().keyPressEvent(e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        path = e.mimeData().urls()[0].toLocalFile()
        if path:
            self.dropped.emit(path)

    # --- рисование
    def drawForeground(self, painter, rect):
        self.paint_overlay(painter, 1 / self.transform().m11())
        if self.points:
            painter.setPen(QPen(C_RULER, 2 / self.transform().m11()))
            if self.tool in ("rect", "area"):
                painter.drawRect(QRectF(*self.points).normalized())
            else:
                tail = [self.cursor] if self.tool == "lasso" and self.cursor else []
                painter.drawPolyline(QPolygonF(self.points + tail))

    def paint_overlay(self, painter, px, handles=True):
        """px - размер экранного пикселя в координатах рисунка."""
        for i, v in enumerate(self.vessels):
            self.paint_vessel(painter, v, handles and i == self.current, px)
        if self.ruler:
            x0, y0, x1, y1 = self.ruler
            painter.setPen(QPen(C_RULER, 3 * px))
            painter.drawLine(QLineF(x0, y0, x1, y1))
            for x, y in ((x0, y0), (x1, y1)):
                painter.drawLine(QLineF(x, y - 7 * px, x, y + 7 * px))

    def paint_vessel(self, painter, v, sel, px):
        def outline(ys, r):
            path = QPainterPath()
            path.addPolygon(QPolygonF(
                [QPointF(v.axis - a, y) for y, a in zip(ys, r)]
                + [QPointF(v.axis + a, y) for y, a in zip(ys[::-1], r[::-1])]))
            path.closeSubpath()
            return path

        cav = v.cavity(v.px_per_cm(self.scale_px))
        if cav is not None:
            painter.fillPath(outline(*cav), C_CAVITY)
        ys = np.linspace(v.rim, v.base, max(int(v.height_px), 2))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(C_SEL if sel else C_LINE, (2.5 if sel else 1.5) * px))
        painter.drawPath(outline(ys, v.radius(ys)))

        font = painter.font()
        font.setPointSizeF(10)
        font.setBold(True)

        def text(x, y, s, color, size=1.0):
            painter.save()
            painter.translate(x, y)
            painter.scale(px * size, px * size)
            painter.setFont(font)
            w = painter.fontMetrics().horizontalAdvance(s)
            painter.fillRect(QRectF(-3, -14, w + 6, 18), QColor(255, 255, 255, 215))
            painter.setPen(color)
            painter.drawText(QPointF(0, 0), s)
            painter.restore()

        text(v.axis + 5 * px, (v.rim + v.floor) / 2,
             v.name + (" ⚠" if v.warn else ""), C_SEL if sel else C_LINE, 1.2)
        if not sel:
            return
        half = v.max_d_px / 2 + 14 * px
        painter.setPen(QPen(C_SEL, px, Qt.DashDotLine))
        painter.drawLine(QLineF(v.axis, v.rim, v.axis, v.base))
        for y, color, label, side in ((v.rim, C_RIM, "венчик", 1),
                                      (v.base, C_BASE, "низ", 1),
                                      (v.floor, C_FLOOR, "дно", -1)):
            painter.setPen(QPen(color, 2 * px))
            painter.drawLine(QLineF(v.axis - half, y, v.axis + half, y))
            text(v.axis + half + 5 * px if side > 0 else v.axis - half - 34 * px,
                 y + 4 * px, label, color)


class Job(QThread):
    """Фоновая работа с сетью."""
    progress = pyqtSignal(int)

    def __init__(self, work, parent):
        super().__init__(parent)
        self.work, self.result, self.error = work, None, None

    def run(self):
        try:
            self.result = self.work(self)
        except Exception as e:  # нет сети, лимит GitHub, повреждённый файл
            self.error = str(e) or type(e).__name__


# --------------------------------------------------------------------- окно
class Window(QMainWindow):
    COLUMNS = ["Сосуд", "Объём, л", "± л", "Высота, см", "Макс. Ø, см",
               "Ø венчика, см", "Стенка, мм", "По наруж. контуру, л"]

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Объём сосудов по рисунку")
        self.resize(1380, 860)
        self.settings = QSettings("Pots", "Pots")
        self.job = None         # фоновая проверка или загрузка обновления
        self.image = None       # PIL.Image
        self.gray = None
        self.ruler_cm = 0.0     # длина отрезка линейки
        self.manual_scale = None  # общий масштаб, взятый от сосуда
        self.auto_key = None    # отпечаток контуров сразу после автопоиска
        self.history, self.history_key = [], None
        self.dirty = False
        self.loading = False

        self.canvas = Canvas()
        self.canvas.begin_edit.connect(self.snapshot)
        self.canvas.edited.connect(self.refresh)
        self.canvas.picked.connect(self.select)
        self.canvas.region.connect(self.add_region)
        self.canvas.area.connect(self.detect_area)
        self.canvas.segment.connect(self.on_segment)
        self.canvas.dropped.connect(self.open_path)

        self.build_actions()
        split = QSplitter()
        split.addWidget(self.canvas)
        split.addWidget(self.build_panel())
        split.setStretchFactor(0, 1)
        split.setSizes([900, 480])
        self.setCentralWidget(split)
        self.set_tool("select")
        self.refresh()

    # --- построение интерфейса
    def build_actions(self):
        bar = self.addToolBar("Главная")
        bar.setMovable(False)
        bar.setToolButtonStyle(Qt.ToolButtonTextOnly)

        def act(text, slot, key=None, tip=""):
            a = QAction(text, self)
            a.triggered.connect(lambda *_: slot())
            if key:
                a.setShortcut(QKeySequence(key))
            a.setToolTip(" ".join(filter(None, [tip or text, f"({key})" if key else ""])))
            bar.addAction(a)
            return a

        act("Открыть", self.open_dialog, "Ctrl+O", "Открыть рисунок или проект")
        act("Вставить", self.paste, "Ctrl+V", "Вставить рисунок из буфера обмена")
        act("Сохранить", self.save_project, "Ctrl+S", "Сохранить проект")
        bar.addSeparator()
        group = QActionGroup(self)
        self.tools = {}
        for tool, text, key in (
                ("select", "Правка", "1"), ("area", "Область", "6"),
                ("rect", "+ Рамкой", "2"), ("lasso", "+ Обводкой", "3"),
                ("ruler", "Линейка", "4"), ("wall", "Замер стенки", "5")):
            a = act(text, lambda t=tool: self.set_tool(t), key, HINTS[tool])
            a.setCheckable(True)
            group.addAction(a)
            self.tools[tool] = a
        bar.addSeparator()
        act("Отменить", self.undo, "Ctrl+Z")
        act("Удалить", self.delete_vessel, "Delete", "Удалить выбранный сосуд")
        act("Весь рисунок", self.canvas.fit, "Ctrl+0")
        bar.addSeparator()
        act("Копировать таблицу", self.copy_table, "Ctrl+Shift+C",
            "Скопировать результаты для вставки в Excel или Word")
        act("Скачать таблицу", self.export_table, tip="Сохранить результаты в Excel или CSV")
        act("Рисунок PNG", self.export_png, tip="Сохранить рисунок с контурами")
        bar.addSeparator()
        menu = QMenu(self)
        menu.addAction("Проверить сейчас").triggered.connect(lambda *_: self.check_update(True))
        auto = menu.addAction("Проверять при запуске")
        auto.setCheckable(True)
        auto.setChecked(self.settings.value("auto_update", True, bool))
        auto.toggled.connect(lambda on: self.settings.setValue("auto_update", on))
        menu.addSeparator()
        menu.addAction(f"Версия {update.VERSION}").setEnabled(False)
        more = QToolButton()
        more.setText("Обновления")
        more.setPopupMode(QToolButton.InstantPopup)
        more.setMenu(menu)
        bar.addWidget(more)

    def spin(self, lo, hi, dec, step, slot, suffix="", special=""):
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(dec)
        s.setSingleStep(step)
        s.setSuffix(suffix)
        s.setSpecialValueText(special)
        s.setKeyboardTracking(False)
        s.valueChanged.connect(slot)
        return s

    def combo(self, items, slot):
        c = QComboBox()
        for text, data in items:
            c.addItem(text, data)
        c.currentIndexChanged.connect(slot)
        return c

    def build_panel(self):
        def button(text, slot):
            b = QPushButton(text)
            b.clicked.connect(lambda *_: slot())
            return b

        def row(*widgets):
            box = QHBoxLayout()
            for w in widgets:
                box.addWidget(w)
            return box

        panel = QWidget()
        lay = QVBoxLayout(panel)

        g = QGroupBox("Масштаб рисунка")
        f = QFormLayout(g)
        self.scale_label = QLabel()
        self.scale_label.setWordWrap(True)
        f.addRow(self.scale_label)
        self.ruler_len = self.spin(0, 10000, 2, 1, self.on_ruler_len, " см", "укажите длину")
        self.ruler_len.setToolTip("Реальная длина отмеченного отрезка")
        f.addRow("Длина линейки", self.ruler_len)
        f.addRow(row(button("Найти линейку", self.find_ruler),
                     button("Убрать масштаб", self.clear_scale)))
        lay.addWidget(g)

        g = QGroupBox("Распознавание")
        f = QFormLayout(g)
        self.threshold = QSlider(Qt.Horizontal)
        self.threshold.setRange(1, 254)
        self.threshold.setToolTip("Всё темнее порога считается рисунком")
        f.addRow("Порог яркости", self.threshold)
        self.gap = QSpinBox()
        self.gap.setRange(0, 60)
        self.gap.setSuffix(" px")
        self.gap.setToolTip("Разрывы контура и просветы штриховки до двух таких\n"
                            "радиусов закрываются. Больше - если контур рвётся.")
        f.addRow("Закрывать просветы", self.gap)
        f.addRow(row(button("Распознать все заново", self.detect_all),
                     button("Убрать все контуры", self.clear_vessels)))
        lay.addWidget(g)

        self.vessel_box = g = QGroupBox("Выбранный сосуд")
        f = QFormLayout(g)
        self.name = QLineEdit()
        self.name.textEdited.connect(lambda t: self.change("name", t))
        f.addRow("Название", self.name)
        self.side = self.combo([("обе половины (среднее)", "both"), ("левая", "left"),
                                ("правая", "right")], self.on_side)
        self.side.setToolTip("Если с одной стороны ручка, носик или другой сосуд,\n"
                             "возьмите противоположную. Ручные правки контура сбросятся.")
        f.addRow("Контур по стороне", self.side)
        self.wall = self.spin(0, 10000, 2, 0.5, self.on_wall)
        self.wall_unit = self.combo([("% от макс. Ø", "%"), ("мм", "mm"), ("px", "px")],
                                    self.on_wall_unit)
        f.addRow("Толщина стенки", row(self.wall, self.wall_unit))
        self.own_bottom = QCheckBox("своя")
        self.own_bottom.toggled.connect(self.on_bottom)
        self.bottom = self.spin(0, 10000, 2, 0.5, self.on_bottom)
        f.addRow("Толщина дна", row(self.own_bottom, self.bottom))
        self.size_mode = self.combo(
            [("общий", "global"), ("по высоте", "height"),
             ("по макс. диаметру", "max_d"), ("по диаметру венчика", "rim_d")],
            self.on_size)
        self.size = self.spin(0, 10000, 2, 1, self.on_size, " см", "укажите размер")
        self.size.setToolTip("Известный наружный размер (высота - вместе с ножкой)")
        f.addRow("Масштаб сосуда", row(self.size_mode, self.size))
        f.addRow(row(button("Стенку и дно - всем", self.wall_to_all),
                     button("Масштаб - всем", self.scale_to_all)))
        f.addRow(row(button("Сбросить контур", self.reset_contour),
                     button("Удалить сосуд", self.delete_vessel)))
        self.soft = self.spin(1, 300, 0, 2, self.on_soft, " px")
        self.soft.setValue(8)
        self.soft.setToolTip("Какой участок контура тянется за мышью")
        f.addRow("Мягкость правки", self.soft)
        lay.addWidget(g)

        self.result = QLabel()
        self.result.setWordWrap(True)
        self.result.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.result)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(23)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.setMinimumHeight(220)
        self.table.itemSelectionChanged.connect(self.on_table)
        lay.addWidget(self.table, 1)
        lay.addLayout(row(button("Копировать таблицу", self.copy_table),
                          button("Скачать таблицу (Excel, CSV)", self.export_table)))

        area = QScrollArea()
        area.setWidget(panel)
        area.setWidgetResizable(True)
        area.setMinimumWidth(430)
        return area

    # --- состояние
    @property
    def vessels(self):
        return self.canvas.vessels

    def global_scale(self):
        if self.manual_scale:
            return self.manual_scale
        if self.canvas.ruler and self.ruler_cm > 0:
            x0, y0, x1, y1 = self.canvas.ruler
            return float(np.hypot(x1 - x0, y1 - y0)) / self.ruler_cm
        return None

    def state(self):
        return copy.deepcopy((self.vessels, self.canvas.current, self.canvas.ruler,
                              self.ruler_cm, self.manual_scale))

    def snapshot(self, key=None):
        """Запомнить состояние для отмены; повтор с тем же key сливается."""
        self.dirty = True
        if key is not None and key == self.history_key:
            return
        self.history_key = key
        self.history.append(self.state())
        del self.history[:-100]

    def undo(self):
        if self.history:
            (self.canvas.vessels, self.canvas.current, self.canvas.ruler,
             self.ruler_cm, self.manual_scale) = self.history.pop()
            self.history_key = None
            self.refresh()

    def set_tool(self, tool):
        self.canvas.set_tool(tool)
        self.tools[tool].setChecked(True)
        self.statusBar().showMessage(HINTS[tool])

    def select(self, i):
        self.canvas.current = i
        self.history_key = None
        self.refresh()

    def refresh(self):
        """Привести панель, таблицу и холст в соответствие с данными."""
        self.loading = True
        scale = self.canvas.scale_px = self.global_scale()
        if scale:
            src = "взят от сосуда" if self.manual_scale else "по линейке"
            self.scale_label.setText(f"<b>1 см = {num(scale, 4)} px</b> ({src})")
        elif self.canvas.ruler:
            self.scale_label.setText("<b>Линейка отмечена - введите её длину.</b>")
        else:
            self.scale_label.setText(
                "<b>Масштаб не задан.</b> Отметьте линейку инструментом "
                "«Линейка» или укажите ниже известный размер сосуда.")
        self.ruler_len.setEnabled(bool(self.canvas.ruler))
        self.ruler_len.setValue(self.ruler_cm)

        v = self.canvas.selected()
        self.vessel_box.setEnabled(v is not None)
        if v:
            if self.name.text() != v.name:
                self.name.setText(v.name)
            for box, val in ((self.side, v.side), (self.wall_unit, v.wall_unit),
                             (self.size_mode, v.size_mode)):
                box.setCurrentIndex(box.findData(val))
            self.wall.setValue(v.wall)
            self.own_bottom.setChecked(v.bottom is not None)
            self.bottom.setEnabled(v.bottom is not None)
            self.bottom.setValue(v.wall if v.bottom is None else v.bottom)
            self.size.setEnabled(v.size_mode != "global")
            self.size.setValue(v.size_cm)

        rows = [x.measure(scale) for x in self.vessels]
        self.table.setRowCount(len(rows))
        for i, (x, m) in enumerate(zip(self.vessels, rows)):
            cells = [x.name + (" ⚠" if x.warn else ""), num(m["volume"]),
                     num(m["error"], 1), num(m["height"]), num(m["max_d"]),
                     num(m["rim_d"]), num(m["wall_mm"], 2), num(m["outer"])]
            for j, c in enumerate(cells):
                item = QTableWidgetItem(c)
                item.setToolTip(x.warn)
                self.table.setItem(i, j, item)
        if v:
            self.table.selectRow(self.canvas.current)
            self.result.setText(self.describe(v, rows[self.canvas.current]))
        else:
            self.table.clearSelection()
            self.result.setText("Откройте рисунок (Ctrl+O), вставьте его (Ctrl+V) или "
                                "перетащите в окно." if self.image is None else
                                "Выберите сосуд на рисунке или в таблице.")
        self.loading = False
        self.canvas.viewport().update()

    @staticmethod
    def describe(v, m):
        if m["volume"] is not None:
            s = (f"<span style='font-size:20pt'><b>{num(m['volume'])} л</b></span> "
                 f"± {num(m['error'], 1)} л<br>"
                 "Полость от дна до венчика. ± - влияние ошибки контура в 1 px.")
        elif m["k"] is not None:
            s = (f"<span style='font-size:14pt'><b>V = {num(m['k'])} · H³</b></span><br>"
                 "Литры появятся, когда будет задан масштаб. "
                 "H - полная высота сосуда.")
        else:
            s = "Толщина задана в мм: чтобы посчитать объём, нужен масштаб."
        return s + (f"<br><font color='#b00020'>⚠ {v.warn}</font>" if v.warn else "")

    # --- правка параметров
    def change(self, attr, value):
        v = self.canvas.selected()
        if self.loading or v is None or getattr(v, attr) == value:
            return
        self.snapshot((id(v), attr))
        setattr(v, attr, value)
        self.refresh()

    def on_side(self, *_):
        v = self.canvas.selected()
        if self.loading or v is None:
            return
        self.snapshot()
        v.side = self.side.currentData()
        v.rebuild()
        self.refresh()

    def on_wall(self, x):
        self.change("wall", x)

    def on_wall_unit(self, *_):
        """Смена единиц пересчитывает значение, сохраняя толщину."""
        v = self.canvas.selected()
        if self.loading or v is None:
            return
        unit, scale = self.wall_unit.currentData(), v.px_per_cm(self.global_scale())
        self.snapshot()

        def conv(value):
            px = v.thickness_px(value, scale)
            if px is None or (unit == "mm" and scale is None):
                return value
            return round({"px": px, "%": px / max(v.max_d_px, 1e-9) * 100,
                          "mm": px / scale * 10 if scale else 0}[unit], 2)

        wall, bottom = conv(v.wall), None if v.bottom is None else conv(v.bottom)
        v.wall, v.bottom, v.wall_unit = wall, bottom, unit
        self.refresh()

    def on_bottom(self, *_):
        self.change("bottom", self.bottom.value() if self.own_bottom.isChecked() else None)

    def on_size(self, *_):
        v = self.canvas.selected()
        if self.loading or v is None:
            return
        self.snapshot((id(v), "size"))
        v.size_mode, v.size_cm = self.size_mode.currentData(), self.size.value()
        self.refresh()

    def on_soft(self, x):
        self.canvas.soft = x

    def wall_to_all(self):
        v = self.canvas.selected()
        self.snapshot()
        for x in self.vessels:
            x.wall, x.wall_unit, x.bottom = v.wall, v.wall_unit, v.bottom
        self.refresh()

    def scale_to_all(self):
        """Масштаб, вычисленный по размеру сосуда, сделать общим."""
        scale = self.canvas.selected().px_per_cm(self.global_scale())
        if not scale:
            self.warn("Сначала укажите известный размер этого сосуда.")
            return
        self.snapshot()
        self.manual_scale = scale
        for x in self.vessels:
            x.size_mode = "global"
        self.refresh()

    def reset_contour(self):
        self.snapshot()
        self.canvas.selected().rebuild()
        self.refresh()

    def clear_vessels(self):
        """Оставить чистый рисунок, чтобы отметить только нужные сосуды."""
        if self.vessels:
            self.snapshot()
            self.canvas.vessels, self.canvas.current = [], -1
            self.refresh()
            self.statusBar().showMessage(
                "Контуры убраны (Ctrl+Z - вернуть). Отметьте нужные сосуды: "
                "«Область», «+ Рамкой» или «+ Обводкой».")

    def delete_vessel(self):
        if self.canvas.selected() is None:
            return
        self.snapshot()
        del self.vessels[self.canvas.current]
        self.canvas.current = -1
        self.refresh()

    def on_table(self):
        if not self.loading and self.table.currentRow() >= 0:
            self.select(self.table.currentRow())

    # --- масштаб
    def on_ruler_len(self, x):
        if not self.loading:
            self.snapshot("ruler_len")
            self.ruler_cm, self.manual_scale = x, None
            self.refresh()

    def find_ruler(self):
        if self.gray is None:
            return
        bar = core.find_scale_bar(self.ink())
        if bar is None:
            self.warn("Линейка на рисунке не найдена. Отметьте её вручную "
                      "инструментом «Линейка» или задайте известный размер сосуда.")
            return
        self.set_ruler(bar)

    def set_ruler(self, seg):
        self.snapshot()
        self.canvas.ruler, self.ruler_cm, self.manual_scale = seg, 0.0, None
        self.refresh()
        self.ruler_len.setFocus()
        self.ruler_len.selectAll()

    def clear_scale(self):
        self.snapshot()
        self.canvas.ruler, self.ruler_cm, self.manual_scale = None, 0.0, None
        self.refresh()

    def on_segment(self, tool, seg):
        if tool == "ruler":
            self.set_ruler(seg)
        else:
            v = self.canvas.selected()
            if v is None:
                self.warn("Сначала выберите сосуд, которому принадлежит стенка.")
                return
            px = float(np.hypot(seg[2] - seg[0], seg[3] - seg[1]))
            scale = v.px_per_cm(self.global_scale())
            self.snapshot()
            if v.bottom is not None:  # дно хранится в тех же единицах
                b = v.thickness_px(v.bottom, scale)
                v.bottom = None if b is None else b / scale * 10 if scale \
                    else b / v.max_d_px * 100
            v.wall_unit = "mm" if scale else "%"
            v.wall = round(px / scale * 10 if scale else px / v.max_d_px * 100, 2)
            self.refresh()
        self.set_tool("select")

    # --- распознавание
    def ink(self):
        return self.gray <= self.threshold.value()

    def vessels_key(self):
        return repr([[x.tolist() if isinstance(x, np.ndarray) else x
                      for x in vars(v).values()] for v in self.vessels])

    def detect_area(self, area):
        """Распознать сосуды внутри рамки.

        Нетронутый результат автопоиска по всему рисунку заменяется целиком;
        иначе обновляются только контуры внутри рамки, остальные остаются.
        """
        found = core.detect(self.ink(), self.gap.value(), self.canvas.ruler, area)
        if not found:
            self.warn("В этой области сосуды не найдены. Объекты, разрезанные "
                      "границей рамки, пропускаются: захватите их целиком. "
                      "Сосуд с разорванным контуром отметьте «+ Обводкой».")
            return
        x0, x1 = sorted(area[::2])
        y0, y1 = sorted(area[1::2])
        keep = [] if self.vessels_key() == self.auto_key else [
            v for v in self.vessels
            if not (x0 <= v.axis <= x1 and y0 <= (v.rim + v.base) / 2 <= y1)]
        self.snapshot()
        used = {v.name for v in keep}
        free = (str(i) for i in range(1, 10000) if str(i) not in used)
        for v in found:
            v.name = next(free)
        self.canvas.vessels = keep + found
        self.canvas.current = len(keep)
        self.set_tool("select")
        self.refresh()
        self.statusBar().showMessage(f"Найдено в области: {len(found)}")

    def detect_all(self):
        if self.gray is None:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            found = core.detect(self.ink(), self.gap.value(), self.canvas.ruler)
        finally:
            QApplication.restoreOverrideCursor()
        self.snapshot()
        self.canvas.vessels = found
        self.canvas.current = 0 if found else -1
        self.auto_key = self.vessels_key()
        self.refresh()
        bad = sum(bool(v.warn) for v in found)
        self.statusBar().showMessage(
            f"Найдено объектов: {len(found)}" + (f", требуют проверки (⚠): {bad}" if bad else ""))

    def add_region(self, pts, outline):
        used = {v.name for v in self.vessels}
        name = next(str(i) for i in range(1, 10000) if str(i) not in used)
        v = core.vessel_from_outline(self.ink(), pts, name) if outline else \
            core.vessel_in_polygon(self.ink(), self.gap.value(), pts, name)
        if v is None:
            self.warn("В этой области сосуд не найден. Проверьте порог яркости.")
            return
        self.snapshot()
        self.vessels.append(v)
        self.canvas.current = len(self.vessels) - 1
        self.set_tool("select")
        self.refresh()

    # --- файлы
    def warn(self, text):
        QMessageBox.information(self, self.windowTitle(), text)

    def confirm_loss(self):
        return not self.dirty or QMessageBox.question(
            self, self.windowTitle(),
            "Есть несохранённые изменения. Продолжить без сохранения?") == QMessageBox.Yes

    def closeEvent(self, e):
        if not self.confirm_loss():
            e.ignore()
            return
        if self.job:
            self.job.requestInterruption()
            self.job.wait(15000)
        e.accept()

    # --- обновления
    def start_job(self, work, done):
        """work(job) выполняется в фоне, done(result, error) - в окне."""
        self.job = Job(work, self)

        def finish():
            job, self.job = self.job, None
            job.deleteLater()
            if self.isVisible():
                done(job.result, job.error)
        self.job.finished.connect(finish)
        self.job.start()

    def check_update(self, manual=False):
        if self.job:
            return

        def done(rel, error):
            if error:
                if manual:
                    self.warn(f"Не удалось проверить обновления:\n{error}")
            elif rel is None:
                if manual:
                    self.warn(f"У вас последняя версия: {update.VERSION}.")
            elif manual or rel.version != self.settings.value("skip_version", ""):
                self.offer_update(rel)
        self.start_job(lambda job: update.check(), done)

    def offer_update(self, rel):
        box = QMessageBox(self)
        box.setWindowTitle("Обновление")
        box.setTextFormat(Qt.PlainText)
        box.setText(f"Доступна версия {rel.version} (у вас {update.VERSION}).")
        box.setInformativeText(rel.notes[:1500])
        frozen = getattr(sys, "frozen", False)
        go = box.addButton("Обновить" if frozen else "Открыть страницу", QMessageBox.AcceptRole)
        skip = box.addButton("Пропустить версию", QMessageBox.DestructiveRole)
        box.addButton("Позже", QMessageBox.RejectRole)
        box.exec_()
        if box.clickedButton() is skip:
            self.settings.setValue("skip_version", rel.version)
        elif box.clickedButton() is go:
            if frozen:
                self.download_update(rel)
            else:
                QDesktopServices.openUrl(QUrl(update.PAGE))

    def download_update(self, rel):
        dlg = QProgressDialog(f"Загрузка версии {rel.version}...", "Отмена", 0, 100, self)
        dlg.setWindowTitle("Обновление")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setAutoReset(False)
        dlg.setMinimumDuration(0)

        def done(path, error):
            dlg.canceled.disconnect()
            dlg.close()
            if error:
                self.warn(f"Не удалось скачать обновление:\n{error}")
            elif path and self.confirm_loss():
                try:
                    update.run_installer(path)
                except OSError as e:
                    self.warn(f"Не удалось запустить установку:\n{e}")
                    return
                self.dirty = False
                self.close()
        self.start_job(lambda job: update.download(
            rel, lambda a, b: job.progress.emit(int(100 * a / max(b, 1))),
            job.isInterruptionRequested), done)
        self.job.progress.connect(dlg.setValue)
        dlg.canceled.connect(self.job.requestInterruption)

    def open_dialog(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Открыть", "", f"Рисунки и проекты (*.png *.jpg *.jpeg *.tif *.tiff "
            f"*.bmp *.gif *.webp *.pots.json);;{IMAGES};;{PROJECT}")
        if path:
            self.open_path(path)

    def open_path(self, path):
        if not self.confirm_loss():
            return
        try:
            if path.lower().endswith(".json"):
                self.load_project(path)
            else:
                with Image.open(path) as im:
                    self.load_image(ImageOps.exif_transpose(im))
            self.setWindowTitle(f"{Path(path).name} - Объём сосудов по рисунку")
        except Exception as e:  # повреждённый или неподдерживаемый файл
            self.warn(f"Не удалось открыть файл:\n{e}")

    def paste(self):
        qimg = QApplication.clipboard().image()
        if qimg.isNull():
            self.warn("В буфере обмена нет изображения.")
        elif self.confirm_loss():
            buf = QBuffer()
            buf.open(QBuffer.ReadWrite)
            qimg.save(buf, "PNG")
            self.load_image(Image.open(io.BytesIO(bytes(buf.data()))))
            self.setWindowTitle("Объём сосудов по рисунку")

    def show_image(self, im):
        im = im.convert("RGBA")
        im.thumbnail((MAX_SIDE, MAX_SIDE))
        self.image, self.gray = im, core.to_gray(im)
        h, w = self.gray.shape
        shown = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im)
        self.canvas.set_image(
            QImage(shown.tobytes(), w, h, 4 * w, QImage.Format_RGBA8888).copy())

    def load_image(self, im):
        self.show_image(im)
        self.threshold.setValue(core.otsu(self.gray))
        self.gap.setValue(core.default_gap(self.gray.shape))
        self.canvas.vessels, self.canvas.current = [], -1
        self.ruler_cm, self.manual_scale = 0.0, None
        self.canvas.ruler = core.find_scale_bar(self.ink())
        self.detect_all()
        self.history.clear()
        self.dirty = False
        if self.canvas.ruler:
            self.statusBar().showMessage("Найдена масштабная линейка: введите её длину справа.")
            self.ruler_len.setFocus()
            self.ruler_len.selectAll()

    def project_data(self):
        buf = io.BytesIO()
        self.image.save(buf, "PNG")
        vessels = []
        for v in self.vessels:
            d = dict(vars(v))
            for k in ("left", "right", "r"):
                d[k] = [round(float(x), 2) for x in d[k]]
            vessels.append(d)
        return dict(version=1, image=base64.b64encode(buf.getvalue()).decode(),
                    threshold=self.threshold.value(), gap=self.gap.value(),
                    ruler=self.canvas.ruler, ruler_cm=self.ruler_cm,
                    manual_scale=self.manual_scale, vessels=vessels)

    def load_project(self, path):
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        vessels = [core.Vessel(**{k: np.array(x, float) if k in ("left", "right", "r") else x
                                  for k, x in v.items()}) for v in d["vessels"]]
        self.show_image(Image.open(io.BytesIO(base64.b64decode(d["image"]))))
        self.threshold.setValue(d["threshold"])
        self.gap.setValue(d["gap"])
        self.canvas.vessels, self.canvas.current = vessels, 0 if vessels else -1
        self.canvas.ruler = tuple(d["ruler"]) if d["ruler"] else None
        self.ruler_cm, self.manual_scale = d["ruler_cm"], d["manual_scale"]
        self.history.clear()
        self.dirty = False
        self.refresh()

    def ask_save(self, title, name, flt):
        if self.image is None:
            self.warn("Сначала откройте рисунок.")
            return None
        return QFileDialog.getSaveFileName(self, title, name, flt)[0] or None

    def write(self, action):
        try:
            action()
        except OSError as e:
            self.warn(f"Не удалось записать файл:\n{e}")
            return False
        return True

    def save_project(self):
        path = self.ask_save("Сохранить проект", "сосуды.pots.json", PROJECT)
        if path and self.write(lambda: Path(path).write_text(
                json.dumps(self.project_data(), ensure_ascii=False), encoding="utf-8")):
            self.dirty = False

    RESULT_KEYS = ("volume", "error", "height", "max_d", "rim_d", "wall_mm", "outer", "k")

    def results(self):
        """Таблица результатов: заголовок и строки (числа или None)."""
        scale = self.global_scale()
        head = self.COLUMNS + ["V/H³", "Замечание"]
        rows = []
        for v in self.vessels:
            m = v.measure(scale)
            rows.append([v.name] + [m[k] for k in self.RESULT_KEYS] + [v.warn])
        return head, rows

    def results_text(self):
        """То же текстом: числа с запятой, пустые ячейки вместо None."""
        head, rows = self.results()
        return [head] + [["" if c is None else c if isinstance(c, str) else num(c, 4)
                          for c in r] for r in rows]

    def copy_table(self):
        if not self.vessels:
            self.warn("Таблица пуста: сначала отметьте сосуды.")
            return
        rows = self.results_text()
        data = QMimeData()  # Excel и блокнот берут текст, Word - таблицу HTML
        data.setText("\n".join("\t".join(" ".join(c.split()) for c in r) for r in rows))
        data.setHtml("<table border=1 cellspacing=0>" + "".join(
            "<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>"
            for r in rows) + "</table>")
        QApplication.clipboard().setMimeData(data)
        self.statusBar().showMessage(
            f"Таблица скопирована (сосудов: {len(rows) - 1}). Вставьте её в Excel или Word: Ctrl+V.")

    def export_table(self):
        if not self.vessels:
            self.warn("Таблица пуста: сначала отметьте сосуды.")
            return
        path = self.ask_save("Скачать таблицу", "объёмы.xlsx",
                             "Книга Excel (*.xlsx);;CSV (*.csv)")
        if path:
            save = self.write_csv if path.lower().endswith(".csv") else self.write_xlsx
            if self.write(lambda: save(path)):
                self.statusBar().showMessage(f"Таблица сохранена: {path}")

    def write_csv(self, path):
        # Точка с запятой и BOM - чтобы русский Excel открыл файл сразу.
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f, delimiter=";").writerows(self.results_text())

    def write_xlsx(self, path):
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font
        head, rows = self.results()
        book = Workbook()
        sheet = book.active
        sheet.title = "Сосуды"
        sheet.append(head)
        for r in rows:
            sheet.append([None] * len(r))
            for cell, value in zip(sheet[sheet.max_row], r):
                cell.value = value
                if isinstance(value, str):
                    cell.data_type = "s"  # название "=..." не формула
                elif value is not None:
                    cell.number_format = "0.000"
        for cell in sheet[1]:
            cell.font = Font(bold=True)
            cell.alignment = Alignment(wrap_text=True, vertical="center")
            sheet.column_dimensions[cell.column_letter].width = 14
        sheet.column_dimensions[sheet.cell(1, len(head)).column_letter].width = 60
        sheet.freeze_panes = "B2"
        book.save(path)

    def export_png(self):
        path = self.ask_save("Сохранить рисунок", "контуры.png", "PNG (*.png)")
        if path and not self.render_png().save(path):
            self.warn("Не удалось записать файл.")

    def render_png(self) -> QImage:
        pix = self.canvas.pix.pixmap()
        k = 2 if max(pix.width(), pix.height()) < 2000 else 1
        out = QImage(pix.width() * k, pix.height() * k, QImage.Format_RGB32)
        out.fill(Qt.white)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(k, k)
        p.drawPixmap(0, 0, pix)
        self.canvas.paint_overlay(p, 1 / k, handles=False)
        p.end()
        return out


def main():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = Window()
    win.show()
    if len(sys.argv) > 1:
        win.open_path(sys.argv[1])
    if win.settings.value("auto_update", True, bool):
        QTimer.singleShot(1500, win.check_update)
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
