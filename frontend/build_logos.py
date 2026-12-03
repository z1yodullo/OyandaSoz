"""
Сборка производных логотипов и иконок из исходников в design/logo/.

Исходники (тяжёлые PNG, в т.ч. 4096×4096) лежат ВНЕ static/: они не раздаются сайтом и не попадают
в Docker-образ. Сайт использует только уменьшенные копии: static/img/logo/web/, static/img/logo/email/,
static/img/icons/. Полноразмерные тёмные версии (мастер-копии) тоже пишутся в design/logo/.

Запуск (нужен Pillow):  python frontend/build_logos.py
Повторный запуск безопасен — файлы пересоздаются из исходников.

Исходники (не меняются):
  oyandasoz-logo-horizontal.png   — горизонтальный, прозрачный фон, для светлой темы
  oyandasoz-logo-main.png         — основной (здания + надпись), прозрачный фон, для светлой темы
  oyandasoz-logo-dark.png         — основной на тёмной плашке #0F172A
  oyandasoz-logo-4096.png         — основной на белом фоне, 4096×4096 (письма, превью ссылок)
  oyandasoz-icon.png              — иконка (фавиконка, телефон, PWA)

SVG-исходников нет, поэтому две тёмные версии делаются из PNG той же заменой цветов, что
описана для SVG:
  oyandasoz-logo-horizontal-dark.png      — #111111→#FFFFFF, #1F5FD6→#4F8BFF, #22A447→#34C759
  oyandasoz-logo-main-dark-transparent.png — из logo-dark: убран фон-плашка #0F172A

Дальше — уменьшенные копии для страниц (static/img/logo/web/, высота ×2 для чётких экранов),
иконки (static/img/icons/), логотип для писем и превью для соцсетей (og-image.png 1200×630).
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
LOGO = ROOT / "design" / "logo"  # исходники и мастер-копии (не публичные)
PUBLIC = ROOT / "static" / "img" / "logo"  # то, что отдаёт сайт
WEB = PUBLIC / "web"
ICONS = ROOT / "static" / "img" / "icons"

Image.MAX_IMAGE_PIXELS = None


def hex_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))


def recolor(src: Image.Image, mapping: dict[str, str]) -> Image.Image:
    """
    Замена цветов с сохранением прозрачности: каждый видимый пиксель получает цвет-замену
    ближайшего исходного цвета (сглаженные края у логотипа — тот же цвет с меньшей альфой).
    """
    pairs = [(hex_rgb(a), hex_rgb(b)) for a, b in mapping.items()]
    im = src.convert("RGBA")
    px = im.load()
    cache: dict[tuple[int, int, int], tuple[int, int, int]] = {}
    for y in range(im.height):
        for x in range(im.width):
            r, g, b, a = px[x, y]
            if a == 0:
                continue
            key = (r, g, b)
            if key not in cache:
                nearest = min(pairs, key=lambda p: sum((c1 - c2) ** 2 for c1, c2 in zip(key, p[0])))
                dist = sum((c1 - c2) ** 2 for c1, c2 in zip(key, nearest[0]))
                # цвета, далёкие от всех исходных (их почти нет), оставляем как есть
                cache[key] = nearest[1] if dist < 60**2 else key
            px[x, y] = (*cache[key], a)
    return im


def remove_background(src: Image.Image, color: str) -> Image.Image:
    """Убирает фон-плашку: заливка прозрачным от краёв (окна зданий того же цвета не трогаются)."""
    im = src.convert("RGBA")
    target = (*hex_rgb(color), 255)
    w, h = im.size
    # точки старта — середины сторон (углы у плашки скруглены и уже прозрачные)
    for xy in ((w // 2, 2), (w // 2, h - 3), (2, h // 2), (w - 3, h // 2)):
        if im.getpixel(xy) == target:
            ImageDraw.floodfill(im, xy, (0, 0, 0, 0), thresh=40)
    # полупрозрачная кромка скруглённой плашки — тоже фон
    px = im.load()
    bg = hex_rgb(color)
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            if 0 < a < 255 and sum(abs(c1 - c2) for c1, c2 in zip((r, g, b), bg)) < 30:
                px[x, y] = (0, 0, 0, 0)
    # сглаженный край скруглённых углов плашки: всё за пределами самого рисунка — прозрачное
    mask = Image.new("L", im.size, 0)
    mpx = mask.load()
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            if a > 200 and sum(abs(c1 - c2) for c1, c2 in zip((r, g, b), bg)) > 90:
                mpx[x, y] = 255
    left, top, right, bottom = mask.getbbox()
    pad = 8
    keep = (max(left - pad, 0), max(top - pad, 0), min(right + pad, w), min(bottom + pad, h))
    clean = Image.new("RGBA", im.size, (0, 0, 0, 0))
    clean.paste(im.crop(keep), keep[:2])
    return clean


def trim(im: Image.Image) -> Image.Image:
    """Обрезка пустых прозрачных полей, чтобы высота в вёрстке была высотой самого логотипа."""
    box = im.getchannel("A").getbbox()
    return im.crop(box) if box else im


def resize_h(im: Image.Image, height: int) -> Image.Image:
    width = round(im.width * height / im.height)
    return im.resize((width, height), Image.LANCZOS)


def clean_white(im: Image.Image, threshold: int = 235, pad: int = 120) -> Image.Image:
    """Белый фон без шума: почти белые пиксели → чисто белые, поля обрезаются по содержимому."""
    rgb = im.convert("RGB")
    near_white = rgb.convert("L").point(lambda v: 255 if v >= threshold else 0)
    rgb.paste((255, 255, 255), mask=near_white)
    content = rgb.convert("L").point(lambda v: 255 if v < 200 else 0)  # заметно тёмные пиксели
    # мелкие пятна (шум, водяной знак) не должны расширять обрезку — убираем их «эрозией»
    content = content.filter(ImageFilter.MinFilter(15))
    left, top, right, bottom = content.getbbox() or (0, 0, rgb.width, rgb.height)
    return rgb.crop((max(left - pad, 0), max(top - pad, 0),
                     min(right + pad, rgb.width), min(bottom + pad, rgb.height)))


def save_png(im: Image.Image, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, optimize=True)
    print(f"  {path.relative_to(ROOT)}  {im.width}x{im.height}")


def main():
    horizontal = Image.open(LOGO / "oyandasoz-logo-horizontal.png").convert("RGBA")
    main_light = Image.open(LOGO / "oyandasoz-logo-main.png").convert("RGBA")
    main_dark_plate = Image.open(LOGO / "oyandasoz-logo-dark.png").convert("RGBA")
    main_white = clean_white(Image.open(LOGO / "oyandasoz-logo-4096.png"))
    icon = Image.open(LOGO / "oyandasoz-icon.png").convert("RGBA")

    print("Тёмные версии:")
    horizontal_dark = recolor(
        horizontal, {"#111111": "#FFFFFF", "#1F5FD6": "#4F8BFF", "#22A447": "#34C759"}
    )
    save_png(horizontal_dark, LOGO / "oyandasoz-logo-horizontal-dark.png")
    main_dark = remove_background(main_dark_plate, "#0F172A")
    save_png(main_dark, LOGO / "oyandasoz-logo-main-dark-transparent.png")

    print("Для страниц (высота x2):")
    save_png(resize_h(trim(horizontal), 80), WEB / "oyandasoz-logo-horizontal.png")
    save_png(resize_h(trim(horizontal_dark), 80), WEB / "oyandasoz-logo-horizontal-dark.png")
    save_png(resize_h(trim(main_light), 240), WEB / "oyandasoz-logo-main.png")
    save_png(resize_h(trim(main_dark), 240), WEB / "oyandasoz-logo-main-dark-transparent.png")
    save_png(icon.resize((80, 80), Image.LANCZOS), WEB / "oyandasoz-icon.png")

    print("Иконки:")
    for size, name in (
        (16, "favicon-16.png"),
        (32, "favicon-32.png"),
        (180, "apple-touch-icon.png"),
        (192, "icon-192.png"),
        (512, "icon-512.png"),
    ):
        save_png(icon.resize((size, size), Image.LANCZOS), ICONS / name)
    icon.save(ICONS / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    print(f"  {(ICONS / 'favicon.ico').relative_to(ROOT)}")

    print("Письма и соцсети:")
    email_logo = main_white.copy()
    email_logo.thumbnail((400, 400), Image.LANCZOS)
    save_png(email_logo, PUBLIC / "email" / "oyandasoz-logo-main-white.png")

    og = Image.new("RGB", (1200, 630), (255, 255, 255))
    art = main_white.copy()
    art.thumbnail((1000, 560), Image.LANCZOS)
    og.paste(art, ((1200 - art.width) // 2, (630 - art.height) // 2))
    save_png(og, ICONS / "og-image.png")


if __name__ == "__main__":
    main()
