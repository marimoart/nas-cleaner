"""Рисует icon.ico (диск NAS + искра очистки)."""
import sys
from PIL import Image, ImageDraw

def draw(n):
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    r = n * 0.18
    d.rounded_rectangle([n*0.06, n*0.06, n*0.94, n*0.94], radius=r, fill=(47, 125, 225, 255))
    for i, y in enumerate((0.26, 0.45, 0.64)):
        d.rounded_rectangle([n*0.2, n*y, n*0.8, n*(y+0.13)], radius=n*0.04, fill=(255, 255, 255, 235))
        d.ellipse([n*0.64, n*(y+0.04), n*0.7, n*(y+0.09)], fill=(95, 208, 143, 255))
    return im

out = sys.argv[1]
draw(256).save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
