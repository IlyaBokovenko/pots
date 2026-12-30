"""Вычислительное ядро: сегментация рисунка, профиль сосуда, объём.

Координаты - пиксели изображения (y вниз). Сосуд считается телом вращения
вокруг вертикальной оси. Модуль не зависит от Qt.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage as ndi

SIDES = ("both", "left", "right")
OPEN = 0.04  # радиус размыкания в долях меньшей стороны объекта
WALL_UNITS = ("%", "mm", "px")
SIZE_MODES = ("global", "height", "max_d", "rim_d")


# --------------------------------------------------------------- изображение
def to_gray(img: Image.Image) -> np.ndarray:
    """Серое изображение uint8; прозрачность кладётся на белый фон."""
    rgba = img.convert("RGBA")
    bg = Image.new("RGBA", rgba.size, "white")
    return np.asarray(Image.alpha_composite(bg, rgba).convert("L"))


def default_gap(shape) -> int:
    """Радиус замыкания штриховки, подходящий размеру изображения."""
    return max(2, round(max(shape) / 400))


def otsu(gray: np.ndarray) -> int:
    hist = np.bincount(gray.ravel(), minlength=256).astype(float)
    levels = np.arange(256)
    w0 = np.cumsum(hist)
    w1 = w0[-1] - w0
    s0 = np.cumsum(hist * levels)
    with np.errstate(divide="ignore", invalid="ignore"):
        between = w0 * w1 * (s0 / w0 - (s0[-1] - s0) / w1) ** 2
    between = np.nan_to_num(between)
    # У чисто чёрно-белой картинки максимум - плато: берём его середину.
    return int(np.flatnonzero(between >= between.max() * (1 - 1e-9)).mean())


def solid_mask(ink: np.ndarray, gap: float) -> np.ndarray:
    """Сплошные силуэты: замыкание штриховки радиусом gap и заливка дыр."""
    pad = int(gap) + 2
    m = np.pad(ink, pad)
    if gap > 0 and m.any():
        m = ndi.distance_transform_edt(~m) <= gap
        m = ndi.binary_fill_holes(m)
        m = ndi.distance_transform_edt(m) > gap
    m = ndi.binary_fill_holes(m)
    return m[pad:-pad, pad:-pad]


def _open(mask: np.ndarray, r: float) -> np.ndarray:
    """Размыкание: убирает прилипшие подписи и тонкие выступы."""
    pad = int(r) + 2
    m = np.pad(mask, pad)
    core = ndi.distance_transform_edt(m) > r
    if not core.any():
        return mask
    lab, n = ndi.label(core)
    if n > 1:  # обломки подписей, пережившие эрозию
        size = np.bincount(lab.ravel())
        size[0] = 0
        core = (size >= 0.02 * size.max())[lab]
    # Запас +1.5 px возвращает острые углы венчика и дна.
    m = ndi.distance_transform_edt(~core) <= r + 1.5
    return m[pad:-pad, pad:-pad] & mask


# ------------------------------------------------------------------- масштаб
def find_scale_bar(ink: np.ndarray):
    """Ищет горизонтальную линейку. Возвращает (x0, y0, x1, y1) или None.

    Признак: отдельный вытянутый (>= 8:1) объект, в котором есть почти
    непрерывная горизонтальная линия во всю длину.
    """
    h, w = ink.shape
    lab, _ = ndi.label(ink, np.ones((3, 3)))
    best = None
    for i, (sy, sx) in enumerate(ndi.find_objects(lab), 1):
        bw, bh = sx.stop - sx.start, sy.stop - sy.start
        if bw < max(30, 0.04 * w) or bw > 0.9 * w or bw < 8 * bh:
            continue
        part = lab[sy, sx] == i
        if part.mean(axis=1).max() < 0.9:
            continue
        # Отдельно стоящий: в окрестности почти нет чужой краски
        # (одиночные цифры подписи допустимы).
        m = max(4, bh)
        y0, y1 = max(0, sy.start - m), min(h, sy.stop + m)
        x0, x1 = max(0, sx.start - m), min(w, sx.stop + m)
        around = ink[y0:y1, x0:x1].sum() - part.sum()
        if around > 0.15 * (y1 - y0) * (x1 - x0):
            continue
        # Поясок орнамента зажат между стенками сосуда: краска близко с обеих
        # сторон. У линейки хотя бы одна сторона свободна.
        reach = bw // 2
        band = slice(max(0, sy.start - 2), sy.stop + 2)
        if ink[band, max(0, sx.start - reach):sx.start].any() \
                and ink[band, sx.stop:sx.stop + reach].any():
            continue
        # Засечки или шахматные деления - верный признак линейки.
        thick = part.sum(axis=0)
        ticks = bh >= 3 and ndi.label(thick > thick.min() + 1)[1] >= 2
        score = bw * (10 if ticks else 1)
        if best is None or score > best[0]:
            best = (score, (sx.start, (sy.start + sy.stop) / 2,
                         sx.stop, (sy.start + sy.stop) / 2))
    return best[1] if best else None


# --------------------------------------------------------------------- сосуд
@dataclass
class Vessel:
    name: str
    top: int                    # строка первого элемента left/right
    left: np.ndarray            # x левого края по строкам
    right: np.ndarray           # x правого края по строкам
    axis: float
    rim: float                  # y венчика (уровень наполнения)
    floor: float                # y наружной поверхности дна (без ножки)
    base: float                 # y низа сосуда вместе с ножкой
    side: str = "both"
    wall: float = 4.0
    wall_unit: str = "%"        # % от макс. диаметра, мм или пиксели
    bottom: float | None = None  # толщина дна, None = как стенка
    size_mode: str = "global"
    size_cm: float = 0.0
    warn: str = ""              # подозрение на ошибку распознавания
    r: np.ndarray = field(default=None)  # наружный радиус по строкам

    def __post_init__(self):
        if self.r is None:
            self.rebuild()

    def asymmetry(self) -> float:
        """Расхождение левой и правой половин (0 - идеальная симметрия)."""
        a, b = int(self.rim) - self.top, int(self.floor) - self.top
        lr, rr = self.axis - self.left[a:b], self.right[a:b] - self.axis
        return float(np.abs(lr - rr).mean() / max((lr + rr).mean(), 1)) if b > a else 0.0

    # --- профиль
    def rebuild(self):
        """Пересчитать радиус из краёв маски (ручные правки теряются)."""
        lr = self.axis - self.left
        rr = self.right - self.axis
        r = {"left": lr, "right": rr, "both": (lr + rr) / 2}[self.side]
        r = np.clip(np.asarray(r, float), 0, None)
        if len(r) >= 5:
            r = ndi.median_filter(r, 5, mode="nearest")
            r = ndi.gaussian_filter1d(r, 1.0, mode="nearest")
        self.r = r

    @property
    def end(self) -> int:
        return self.top + len(self.r)

    def radius(self, y):
        """Наружный радиус; значение r[i] относится к середине строки."""
        return np.interp(y, self.top + 0.5 + np.arange(len(self.r)), self.r)

    def drag_profile(self, y: float, new_r: float, soft: float):
        """Плавно подтянуть контур к радиусу new_r на уровне y."""
        ys = self.top + 0.5 + np.arange(len(self.r))
        k = np.exp(-0.5 * ((ys - y) / max(soft, 0.5)) ** 2)
        delta = max(new_r, 0) - float(self.radius(y))
        self.r = np.clip(self.r + delta * k, 0, None)

    # --- размеры, пиксели
    @property
    def height_px(self) -> float:
        return max(self.base - self.rim, 0.0)

    @property
    def max_d_px(self) -> float:
        ys = np.arange(self.rim, max(self.base, self.rim + 1), 0.5)
        return 2 * float(self.radius(ys).max())

    @property
    def rim_d_px(self) -> float:
        return 2 * float(self.radius(self.rim + 1))

    def px_per_cm(self, global_scale: float | None) -> float | None:
        if self.size_mode == "global":
            return global_scale
        px = {"height": self.height_px, "max_d": self.max_d_px,
              "rim_d": self.rim_d_px}[self.size_mode]
        return px / self.size_cm if self.size_cm > 0 and px > 0 else None

    def thickness_px(self, value: float, scale: float | None) -> float | None:
        if self.wall_unit == "%":
            return value / 100 * self.max_d_px
        if self.wall_unit == "px":
            return value
        return None if scale is None else value / 10 * scale

    # --- полость и объём
    def cavity(self, scale: float | None, grow: float = 0.0):
        """(y, радиус полости) от венчика до внутреннего дна.

        Стенка откладывается по нормали к поверхности: полость - это
        силуэт, эродированный кругом радиуса t. None, если толщина в мм,
        а масштаб неизвестен.
        """
        t = self.thickness_px(self.wall, scale)
        tb = t if self.bottom is None else self.thickness_px(self.bottom, scale)
        if t is None or tb is None:
            return None
        y0, y1 = self.rim, self.floor - tb
        if y1 <= y0:
            return np.array([y0, y0]), np.zeros(2)
        n = max(int((y1 - y0) * 4), 2)
        ys = np.linspace(y0, y1, n + 1)
        inner = np.full(n + 1, np.inf)
        for dy in np.linspace(-t, t, 41 if t > 0 else 1):
            # Выше венчика и ниже дна профиль продолжаем вертикально,
            # чтобы срез и ножка не влияли на толщину стенки.
            yy = np.clip(ys + dy, self.rim, max(self.floor, self.rim))
            inner = np.minimum(
                inner, self.radius(yy) + grow - np.sqrt(max(t * t - dy * dy, 0)))
        return ys, np.clip(inner, 0, None)

    def volume_px(self, scale: float | None, grow: float = 0.0):
        c = self.cavity(scale, grow)
        return None if c is None else float(np.pi * np.trapezoid(c[1] ** 2, c[0]))

    def outer_volume_px(self) -> float:
        """Объём по наружному контуру (без учёта стенок) до дна."""
        ys = np.linspace(self.rim, max(self.floor, self.rim), 1000)
        return float(np.pi * np.trapezoid(self.radius(ys) ** 2, ys))

    def measure(self, global_scale: float | None) -> dict:
        """Итоговые величины; размеры в см, объёмы в литрах."""
        s = self.px_per_cm(global_scale)
        v = self.volume_px(s)
        out = dict(scale=s, volume=None, error=None, outer=None, height=None,
                   max_d=None, rim_d=None, wall_mm=None, k=None)
        if v is not None and self.height_px > 0:
            out["k"] = v / self.height_px ** 3
        if s:
            lit = s ** 3 * 1000
            out.update(
                volume=v / lit, outer=self.outer_volume_px() / lit,
                error=(self.volume_px(s, 1) - self.volume_px(s, -1)) / 2 / lit,
                height=self.height_px / s, max_d=self.max_d_px / s,
                rim_d=self.rim_d_px / s,
                wall_mm=self.thickness_px(self.wall, s) / s * 10)
        return out


# ------------------------------------------------------------- распознавание
def guess_floor(r: np.ndarray, rim: int, base: int) -> int:
    """Если внизу есть ножка (сужение и снова расширение) - уровень шейки."""
    h = base - rim
    lo = rim + int(h * 0.45)
    seg = r[lo:base]
    if len(seg) < 5:
        return base
    i = int(np.argmin(seg))
    below = seg[i:].max()
    # Шейка заметно уже ножки и лежит не у самого низа.
    if len(seg) - i >= max(3, 0.05 * h) and below > seg[i] * 1.06 + 0.5:
        return lo + i
    return base


def vessel_from_mask(mask: np.ndarray, name: str, x0=0, y0=0) -> Vessel | None:
    """Построить сосуд по маске одного объекта (x0, y0 - сдвиг фрагмента)."""
    rows = np.flatnonzero(mask.any(axis=1))
    if len(rows) < 8:
        return None
    a, b = rows[0], rows[-1] + 1
    m = mask[a:b]
    idx = np.arange(a, b)
    has = m.any(axis=1)
    left = np.interp(idx, idx[has], m.argmax(axis=1)[has])
    right = np.interp(idx, idx[has],
                      (m.shape[1] - m[:, ::-1].argmax(axis=1))[has])
    width = right - left
    # Узкий хвостик под дном - остаток прилипшей подписи, срезаем.
    tail = max(16, int(0.08 * len(width)))
    n = int(np.flatnonzero(width >= 0.5 * width[-tail:].max())[-1]) + 1
    left, right, width = left[:n], right[:n], width[:n]
    b = a + n
    # Ручки и налепы над венчиком уже тулова: венчик - первая строка,
    # где ширина достигает половины максимальной.
    rim = int(np.argmax(width >= 0.5 * width.max()))
    # Край нарисован неровно или с наклоном: спускаемся на несколько строк,
    # пока ширина не выйдет на диаметр венчика.
    near = width[rim:rim + max(4, int(0.04 * len(width)))]
    rim += int(np.argmax(near >= 0.98 * near[-1]))
    mid = (left + right) / 2
    axis = float(np.median(mid[rim:]))
    v = Vessel(name, int(a + y0), left + x0, right + x0, axis + x0,
               0, 0, float(b + y0))
    v.rim = float(v.top + rim)
    v.floor = float(v.top + guess_floor(v.r, rim, len(v.r)))
    return v


def detect(ink: np.ndarray, gap: float, exclude=None, area=None) -> list[Vessel]:
    """Все крупные объекты рисунка в порядке чтения.

    exclude - отрезок линейки; area = (x0, y0, x1, y1) - искать только здесь.
    Объекты, разрезанные границей области, пропускаются.
    """
    ink = ink.copy()
    full_h, full_w = ink.shape
    if exclude:
        x0, y, x1, _ = exclude
        m = max(3, (x1 - x0) / 16 + 1)
        ink[max(0, int(y - m)):int(y + m) + 1, int(x0):int(x1) + 1] = False
    ax0, ay0, ax1, ay1 = 0, 0, full_w, full_h
    if area:
        ax0, ax1 = (int(np.clip(round(c), 0, full_w)) for c in sorted(area[::2]))
        ay0, ay1 = (int(np.clip(round(c), 0, full_h)) for c in sorted(area[1::2]))
        if ax1 - ax0 < 8 or ay1 - ay0 < 8:
            return []
        ink = ink[ay0:ay1, ax0:ax1]
    solid = solid_mask(ink, gap)
    lab, n = ndi.label(solid)
    if not n:
        return []
    areas = ndi.sum_labels(solid, lab, np.arange(1, n + 1))
    min_side = max(0.04 * max(ink.shape), 0.02 * max(full_h, full_w))
    found = []
    for i, (sy, sx) in enumerate(ndi.find_objects(lab), 1):
        bw, bh = sx.stop - sx.start, sy.stop - sy.start
        if min(bw, bh) < min_side or areas[i - 1] < 0.35 * bw * bh:
            continue
        part = lab[sy, sx] == i
        # Разрезан границей области. Лёгкое касание (подпись, выступ) не в счёт.
        cuts = ((sx.start == 0 < ax0, part[:, 0]), (sy.start == 0 < ay0, part[0]),
                (sx.stop == ax1 - ax0 and ax1 < full_w, part[:, -1]),
                (sy.stop == ay1 - ay0 and ay1 < full_h, part[-1]))
        if any(touch and line.mean() > 0.15 for touch, line in cuts):
            continue
        m = _open(part, max(2.0, OPEN * min(bw, bh)))
        v = vessel_from_mask(m, "", sx.start + ax0, sy.start + ay0)
        if v:
            found.append(v)
    boxes = [float(v.r.sum()) for v in found]
    for v, a in zip(found, boxes):
        if len(found) > 2 and a > 5 * np.median(boxes):
            v.warn = "Похоже на несколько слипшихся сосудов: удалите и обведите каждый."
        elif v.asymmetry() > 0.12:
            v.warn = "Контур несимметричен (ручка, носик?): проверьте ось и выберите сторону."
    # Порядок чтения: ряд - сосуды, чьи середины лежат внутри высоты первого.
    order, rest = [], sorted(found, key=lambda v: v.top)
    while rest:
        first = rest[0]
        row = [v for v in rest if (v.top + v.end) / 2 <= first.end]
        order += sorted(row, key=lambda v: v.axis)
        rest = [v for v in rest if not any(v is q for q in row)]
    for i, v in enumerate(order, 1):
        v.name = str(i)
    return order


def vessel_in_polygon(ink, gap, points, name) -> Vessel | None:
    """Сосуд по рамке: самый крупный объект внутри points = [(x, y), ...]."""
    got = _polygon_area(ink.shape, points)
    if got is None:
        return None
    area, x0, y0 = got
    h, w = area.shape
    solid = solid_mask(ink[y0:y0 + h, x0:x0 + w] & area, gap) & area
    lab, n = ndi.label(solid)
    if not n:
        return None
    big = lab == int(np.argmax(np.bincount(lab.ravel())[1:])) + 1
    rows, cols = big.any(axis=1).sum(), big.any(axis=0).sum()
    big = _open(big, max(1.0, OPEN * min(rows, cols)))
    return vessel_from_mask(big, name, x0, y0)


def vessel_from_outline(ink, points, name) -> Vessel | None:
    """Сосуд по ручной обводке.

    Край в каждой строке прилипает к ближайшей линии рисунка внутри обводки,
    а где её рядом нет (разрыв, перекрытие) - идёт по самой обводке. Поэтому
    контур может быть незамкнутым, а внутри могут быть другие предметы.
    """
    got = _polygon_area(ink.shape, points)
    if got is None:
        return None
    area, x0, y0 = got
    h, w = area.shape
    part = ink[y0:y0 + h, x0:x0 + w] & area
    rows = np.flatnonzero(part.any(axis=1))
    if len(rows) < 8:
        return None
    tol = max(5.0, 0.07 * w)
    mask = np.zeros_like(area)
    for y in range(rows[0], rows[-1] + 1):
        edge = np.flatnonzero(area[y])
        if not len(edge):
            continue
        a, b = edge[0], edge[-1]
        xs = np.flatnonzero(part[y])
        if len(xs):
            a = xs[0] if xs[0] - a <= tol else a
            b = xs[-1] if b - xs[-1] <= tol else b
        mask[y, a:b + 1] = True
    return vessel_from_mask(mask, name, x0, y0)


def _polygon_area(shape, points):
    """(маска многоугольника, x0, y0) в пределах изображения или None."""
    h, w = shape
    pts = np.asarray(points, float)
    if len(pts) < 3:
        return None
    x0, y0 = (int(c) for c in np.clip(np.floor(pts.min(axis=0)), 0, (w, h)))
    x1, y1 = (int(c) for c in np.clip(np.ceil(pts.max(axis=0)), 0, (w, h)))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    area = Image.new("1", (x1 - x0, y1 - y0))
    ImageDraw.Draw(area).polygon([(float(x - x0), float(y - y0)) for x, y in pts],
                                 fill=1, outline=1)
    return np.asarray(area), x0, y0
