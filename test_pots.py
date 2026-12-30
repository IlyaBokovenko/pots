"""Проверка на синтетических рисунках с известным объёмом: python -m pytest"""
import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pots_core as core
import pots_update as update

EXAMPLE = Path(__file__).parent / "examples" / "vessels.png"


def draw(polys, size=(600, 500), outline=False, bar=None):
    im = Image.new("L", size, 255)
    d = ImageDraw.Draw(im)
    for p in polys:
        d.polygon(p, fill=None if outline else 0, outline=0, width=2)
    if bar:
        x0, y, x1 = bar
        d.line([(x0, y), (x1, y)], fill=0, width=2)
        for x in np.linspace(x0, x1, 6):
            d.line([(x, y - 4), (x, y + 4)], fill=0)
    return core.to_gray(im) < 128


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def one(ink):
    found = core.detect(ink, 2)
    assert len(found) == 1
    return found[0]


@pytest.mark.parametrize("outline", [False, True])
def test_cylinder_with_wall(outline):
    v = one(draw([rect(200, 100, 400, 400)], outline=outline))
    v.wall, v.wall_unit = 10, "mm"             # 1 см = 20 px -> R=5, H=15 см
    m = v.measure(20.0)
    assert m["volume"] == pytest.approx(np.pi * 4 ** 2 * 14 / 1000, rel=0.03)
    assert m["outer"] == pytest.approx(np.pi * 5 ** 2 * 15 / 1000, rel=0.03)


def test_cone_wall_is_normal_to_surface():
    # Усечённый конус R 200 -> 100 px, H 200 px, стенка 20 px.
    v = one(draw([[(100, 100), (500, 100), (400, 300), (200, 300)]]))
    v.wall, v.wall_unit = 20, "px"
    shift = 20 * np.hypot(1, 0.5)               # толщина по горизонтали
    r1, h = 200 - shift, 180
    r2 = 200 - 0.5 * h - shift
    exact = np.pi * h / 3 * (r1 * r1 + r1 * r2 + r2 * r2)
    assert v.volume_px(None) == pytest.approx(exact, rel=0.03)


def test_hemisphere():
    a = np.linspace(0, np.pi, 100)
    v = one(draw([list(zip(300 + 200 * np.cos(a), 100 + 200 * np.sin(a)))]))
    v.wall, v.wall_unit = 20, "px"
    assert v.volume_px(None) == pytest.approx(2 / 3 * np.pi * 180 ** 3, rel=0.03)


def test_foot_is_not_counted():
    v = one(draw([[(200, 100), (400, 100), (400, 250), (330, 300), (370, 380),
                   (230, 380), (270, 300), (200, 250)]]))
    assert v.floor == pytest.approx(300, abs=4)
    assert v.base == pytest.approx(381, abs=3)


def test_scale_bar_found_and_not_a_vessel():
    ink = draw([rect(200, 100, 400, 300)], bar=(200, 400, 400))
    x0, _, x1, _ = bar = core.find_scale_bar(ink)
    assert x1 - x0 == pytest.approx(200, abs=2)
    assert len(core.detect(ink, 2, bar)) == 1


def test_known_height_gives_scale():
    v = one(draw([rect(200, 100, 400, 400)]))
    v.size_mode, v.size_cm = "height", 15
    assert v.px_per_cm(None) == pytest.approx(20, rel=0.01)
    v.size_mode, v.size_cm = "global", 0
    assert v.measure(None)["volume"] is None


def test_polygon_separates_touching():
    ink = draw([rect(100, 100, 250, 300), rect(250, 100, 400, 300)])
    v = core.vessel_in_polygon(ink, 2, [(90, 90), (250, 90), (250, 310), (90, 310)], "a")
    assert v.max_d_px == pytest.approx(150, abs=3)


def test_outline_of_nested_open_drawing():
    # Незамкнутый контур: разрыв слева, внутри другой сосуд.
    ink = draw([rect(100, 100, 400, 300), rect(180, 150, 320, 299)], outline=True)
    ink[180:230, 95:110] = False
    v = core.vessel_from_outline(ink, [(94, 94), (406, 94), (406, 306), (94, 306)], "a")
    assert v.max_d_px == pytest.approx(300, abs=8)
    assert v.height_px == pytest.approx(200, abs=5)
    assert v.outer_volume_px() == pytest.approx(np.pi * 150 ** 2 * 200, rel=0.04)


def test_ornament_line_is_not_scale_bar():
    ink = draw([rect(100, 100, 400, 300)], outline=True)
    ink[200:202, 120:380] = True
    assert core.find_scale_bar(ink) is None


def test_example_picture():
    gray = core.to_gray(Image.open(EXAMPLE))
    ink = gray <= core.otsu(gray)
    assert core.find_scale_bar(ink) is None
    found = core.detect(ink, 2)
    assert len(found) == 15                      # 14 отдельных + группа котлов
    v = found[10]                                # верх почти вертикальный
    assert v.rim_d_px > 0.95 * v.max_d_px
    assert [bool(v.warn) for v in found] == [False] * 14 + [True]


def test_detect_area():
    ink = draw([rect(50, 100, 150, 250), rect(200, 100, 300, 250),
                rect(400, 100, 500, 250)])
    found = core.detect(ink, 2, area=(180, 80, 450, 300))   # третий разрезан
    assert [round(v.axis) for v in found] == [250]
    assert found[0].rim == pytest.approx(100, abs=3)


def test_area_border_through_label():
    # Рамка режет подпись под сосудом 13, а не сам сосуд.
    gray = core.to_gray(Image.open(EXAMPLE))
    found = core.detect(gray <= core.otsu(gray), 2, area=(403, 480, 556, 555))
    assert len(found) == 1
    assert found[0].base == pytest.approx(543, abs=4)


def test_window_area(tmp_path):
    from PyQt5.QtWidgets import QApplication
    import pots
    app = QApplication.instance() or QApplication([])
    w = pots.Window()
    w.open_path(str(EXAMPLE))
    w.detect_area((0, 0, 345, 190))              # сосуды 1 и 2 вместо всех
    assert [v.name for v in w.vessels] == ["1", "2"]
    w.change("wall", 6.0)
    w.detect_area((0, 195, 270, 360))            # 6 и 7 добавляются
    assert [v.name for v in w.vessels] == ["1", "2", "3", "4"]
    assert w.vessels[0].wall == 6.0
    w.detect_area((0, 195, 270, 360))            # повтор не создаёт дублей
    assert len(w.vessels) == 4
    w.undo(), w.undo()
    assert len(w.vessels) == 2


def test_window(tmp_path):
    from PyQt5.QtWidgets import QApplication
    import pots
    app = QApplication.instance() or QApplication([])
    w = pots.Window()
    w.open_path(str(EXAMPLE))
    v = w.canvas.selected()
    w.size_mode.setCurrentIndex(1)
    w.size.setValue(20)
    w.scale_to_all()
    assert w.global_scale() == pytest.approx(v.height_px / 20)
    before = v.measure(w.global_scale())["volume"]
    w.wall_unit.setCurrentIndex(1)               # % -> мм, объём тот же
    assert v.measure(w.global_scale())["volume"] == pytest.approx(before, rel=0.01)
    w.wall.setValue(v.wall * 2)
    assert v.measure(w.global_scale())["volume"] < before
    w.undo()
    v = w.canvas.selected()
    assert v.measure(w.global_scale())["volume"] == pytest.approx(before, rel=0.01)

    import json
    p = tmp_path / "a.pots.json"
    p.write_text(json.dumps(w.project_data()), encoding="utf-8")
    w.dirty = False
    w2 = pots.Window()
    w2.open_path(str(p))
    assert len(w2.vessels) == 15
    assert w2.vessels[0].measure(w2.global_scale())["volume"] == pytest.approx(before, rel=0.01)
    w2.write_csv(tmp_path / "a.csv")
    assert (tmp_path / "a.csv").read_text("utf-8-sig").count("\n") == 16

    openpyxl = pytest.importorskip("openpyxl")
    w2.vessels[1].name = "=1+1"
    w2.write_xlsx(tmp_path / "a.xlsx")
    sheet = openpyxl.load_workbook(tmp_path / "a.xlsx").active
    assert sheet.max_row == 16
    assert sheet["B2"].value == pytest.approx(before, rel=0.01)
    assert (sheet["A3"].value, sheet["A3"].data_type) == ("=1+1", "s")
    assert not w2.render_png().isNull()


def release(tag, name=None, digest="sha256:" + "0" * 64, base=update.DOWNLOADS):
    name = name or f"Pots-Setup-{tag[1:]}.exe"
    return dict(tag_name=tag, body="", assets=[dict(
        name=name, size=3, digest=digest, browser_download_url=f"{base}{tag}/{name}")])


def test_update_choice(monkeypatch):
    monkeypatch.setattr(update, "VERSION", "1.9.0")
    assert update.parse_release(release("v1.10.0")).version == "1.10.0"
    assert update.parse_release(release("v1.9.0")) is None
    assert update.parse_release(release("v1.8.9")) is None
    for bad in (release("v2.0.0", name="other.exe"), release("v2.0.0", digest=None),
                release("v2.0.0", base="https://example.com/")):
        with pytest.raises(update.UpdateError):
            update.parse_release(bad)


def test_update_download_checks_sum(monkeypatch):
    import hashlib
    import io
    monkeypatch.setattr(update, "_open", lambda *a: io.BytesIO(b"abc"))
    good = update.Release("2.0.0", "", "", 3, hashlib.sha256(b"abc").hexdigest())
    path = update.download(good)
    assert path.read_bytes() == b"abc"
    path.unlink(), path.parent.rmdir()
    assert update.download(good, cancelled=lambda: True) is None
    good.sha256 = "0" * 64
    with pytest.raises(update.UpdateError):
        update.download(good)
