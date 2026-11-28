"""Genera el icono de Rodi Vision (1024x1024): neumático amarillo dentro de un visor de cámara.

Uso: python3 assets/make_icon.py   (crea assets/icon.png y lo copia a iOS y Android)
"""
import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

S = 4096                     # se dibuja a 4x y se reduce: bordes suaves
CHAR = (38, 40, 45)          # gris antracita Rodi
CHAR2 = (52, 55, 61)
YEL = (255, 200, 0)          # amarillo Rodi
WHITE = (255, 255, 255)
HERE = Path(__file__).parent


def draw_icon(size=S, background=True):
    img = Image.new("RGBA", (size, size), CHAR + (255,) if background else (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c = size / 2
    k = size / 4096

    if background:  # leve degradado radial para dar profundidad
        glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        g = ImageDraw.Draw(glow)
        r = 1900 * k
        g.ellipse((c - r, c - r, c + r, c + r), fill=CHAR2 + (255,))
        img = Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(500 * k)))
        d = ImageDraw.Draw(img)

    # Neumático: contorno liso con surcos de dibujo (no tacos salientes: parecería un engranaje)
    R_out, R_in = 1300 * k, 760 * k
    d.ellipse((c - R_out, c - R_out, c + R_out, c + R_out), fill=YEL)
    grooves = 28
    for i in range(grooves):
        a = (i / grooves) * 2 * math.pi
        # surcos en forma de flecha (dibujo direccional) en la banda exterior
        for off in (-0.045, 0.045):
            x0, y0 = c + (R_out - 30 * k) * math.cos(a + off), c + (R_out - 30 * k) * math.sin(a + off)
            x1, y1 = c + (R_out - 230 * k) * math.cos(a), c + (R_out - 230 * k) * math.sin(a)
            d.line((x0, y0, x1, y1), fill=CHAR, width=int(70 * k))
    # Línea del flanco
    r_side = R_out - 330 * k
    d.ellipse((c - r_side, c - r_side, c + r_side, c + r_side), outline=CHAR, width=int(36 * k))
    # Surco del neumático y llanta
    d.ellipse((c - R_in, c - R_in, c + R_in, c + R_in), fill=CHAR)
    r_rim = 600 * k
    d.ellipse((c - r_rim, c - r_rim, c + r_rim, c + r_rim), outline=YEL, width=int(70 * k))
    # Radios de la llanta
    for i in range(5):
        a = -math.pi / 2 + i * 2 * math.pi / 5
        x0, y0 = c + 170 * k * math.cos(a), c + 170 * k * math.sin(a)
        x1, y1 = c + 560 * k * math.cos(a), c + 560 * k * math.sin(a)
        d.line((x0, y0, x1, y1), fill=YEL, width=int(110 * k))
    hub = 200 * k
    d.ellipse((c - hub, c - hub, c + hub, c + hub), fill=YEL)
    d.ellipse((c - 80 * k, c - 80 * k, c + 80 * k, c + 80 * k), fill=CHAR)

    # Línea de escaneo blanca cruzando el neumático
    y = c + 120 * k
    scan = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sd = ImageDraw.Draw(scan)
    sd.rectangle((c - 1500 * k, y - 26 * k, c + 1500 * k, y + 26 * k), fill=WHITE + (255,))
    halo = scan.filter(ImageFilter.GaussianBlur(70 * k))
    img = Image.alpha_composite(img, halo)
    img = Image.alpha_composite(img, scan)
    d = ImageDraw.Draw(img)

    # Esquinas de visor de cámara
    m, L, w = 560 * k, 520 * k, int(150 * k)
    for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        x = m if sx > 0 else size - m
        yy = m if sy > 0 else size - m
        d.line((x, yy, x + sx * L, yy), fill=WHITE, width=w)
        d.line((x, yy, x, yy + sy * L), fill=WHITE, width=w)
        d.ellipse((x - w / 2, yy - w / 2, x + w / 2, yy + w / 2), fill=WHITE)
    return img


def main():
    icon = draw_icon().resize((1024, 1024), Image.LANCZOS).convert("RGB")
    icon.save(HERE / "icon.png")

    app = HERE.parent
    # iOS: un único icono de 1024 px
    ios = app / "ios/App/App/Assets.xcassets/AppIcon.appiconset/AppIcon-512@2x.png"
    if ios.parent.exists():
        icon.save(ios)
    # Android: iconos clásicos, redondos y capa frontal del icono adaptativo
    res = app / "android/app/src/main/res"
    if res.exists():
        fg = draw_icon(background=False)
        for folder, px in (("mdpi", 48), ("hdpi", 72), ("xhdpi", 96), ("xxhdpi", 144), ("xxxhdpi", 192)):
            out = res / f"mipmap-{folder}"
            sq = icon.resize((px, px), Image.LANCZOS)
            sq.save(out / "ic_launcher.png")
            mask = Image.new("L", (px * 4, px * 4), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, px * 4, px * 4), fill=255)
            rnd = Image.new("RGBA", (px, px))
            rnd.paste(sq, (0, 0), mask.resize((px, px), Image.LANCZOS))
            rnd.save(out / "ic_launcher_round.png")
            # Capa frontal: 108 dp con el dibujo en la zona segura central (72 dp)
            f = int(px * 108 / 48)
            canvas = Image.new("RGBA", (f, f), (0, 0, 0, 0))
            inner = fg.resize((int(f * 0.72), int(f * 0.72)), Image.LANCZOS)
            canvas.paste(inner, ((f - inner.width) // 2, (f - inner.height) // 2), inner)
            canvas.save(out / "ic_launcher_foreground.png")
        bg = res / "values/ic_launcher_background.xml"
        if bg.exists():
            bg.write_text('<?xml version="1.0" encoding="utf-8"?>\n<resources>\n    <color name="ic_launcher_background">#26282D</color>\n</resources>\n')
    print("icono generado:", HERE / "icon.png")


if __name__ == "__main__":
    main()
