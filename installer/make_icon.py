"""Рисует installer/pots.ico: горшок с уровнем наполнения."""
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024
im = Image.new("RGBA", (S, S))
d = ImageDraw.Draw(im)
half = [(250, 130), (225, 200), (330, 330), (385, 480), (350, 640),
        (240, 790), (170, 850), (200, 920)]
pot = [(S / 2 - x, y) for x, y in half] + [(S / 2 + x, y) for x, y in half[::-1]]
d.polygon(pot, fill="#b5532f")
inner = [(290, 400), (325, 480), (295, 620), (195, 760)]
d.polygon([(S / 2 - x, y) for x, y in inner]
          + [(S / 2 + x, y) for x, y in inner[::-1]], fill="#7fc0f5")
d.rounded_rectangle((235, 95, S - 235, 165), 35, fill="#8c3c1f")
im.save(Path(__file__).with_name("pots.ico"),
        sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
