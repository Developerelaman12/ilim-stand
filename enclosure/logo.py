"""Логотип LABI TEAM для крышки: значок из 4 скруглённых квадратов и надпись под ним.

Пропорции сняты с картинки логотипа (в пикселях исходника, ширина логотипа 487 px).
logo_sections(width) возвращает два плоских контура manifold3d.CrossSection в мм, вид сверху,
начало координат в центре логотипа: (тёмная часть, фиолетовая часть).
Шрифт: Montserrat Bold (OFL), файл fonts/Montserrat-Bold.ttf рядом.
"""
import os

from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTFont
from manifold3d import CrossSection

HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "fonts", "Montserrat-Bold.ttf")

# исходник, px: рамка логотипа x 103..590, y 100..455 (y вниз)
SRC_X0, SRC_X1, SRC_Y0, SRC_Y1 = 103.0, 590.0, 100.0, 455.0
SQ, SQ_R = 110.0, 24.0                                  # квадрат и скругление
SQUARES = [((228, 100), "dark"), ((355, 100), "purple"), ((228, 222), "dark"), ((355, 222), "dark")]
TEXT_TOP, TEXT_BOTTOM = 395.0, 455.0                    # высота заглавных
WORDS = [("LABI", "dark"), ("TEAM", "purple")]


class _Flat(BasePen):
    """Обводка глифа в ломаные (кривые бьются на отрезки)."""

    def __init__(self, glyphset, steps=10):
        super().__init__(glyphset)
        self.polys, self.cur, self.steps = [], [], steps

    def _moveTo(self, p):
        self.cur = [p]

    def _lineTo(self, p):
        self.cur.append(p)

    def _qCurveToOne(self, p1, p2):
        p0 = self.cur[-1]
        for i in range(1, self.steps + 1):
            t = i / self.steps
            a, b, c = (1 - t) ** 2, 2 * (1 - t) * t, t * t
            self.cur.append((a * p0[0] + b * p1[0] + c * p2[0], a * p0[1] + b * p1[1] + c * p2[1]))

    def _curveToOne(self, p1, p2, p3):
        p0 = self.cur[-1]
        for i in range(1, self.steps + 1):
            t = i / self.steps
            a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t * t, t ** 3
            self.cur.append(tuple(a * p0[k] + b * p1[k] + c * p2[k] + d * p3[k] for k in (0, 1)))

    def _closePath(self):
        if len(self.cur) > 2:
            self.polys.append(self.cur)
        self.cur = []

    _endPath = _closePath


def _text(font, s, x0, cap_mm, tracking=0.0):
    """Строка s: контуры в мм, базовая линия y = 0, начало x0. Возвращает (полигоны, x конца)."""
    gs, cmap, hmtx = font.getGlyphSet(), font.getBestCmap(), font["hmtx"]
    cap = font["OS/2"].sCapHeight or 700
    k = cap_mm / cap
    polys, x = [], x0
    for ch in s:
        g = cmap[ord(ch)]
        pen = _Flat(gs)
        gs[g].draw(pen)
        polys += [[(x + px * k, py * k) for px, py in poly] for poly in pen.polys]
        x += hmtx[g][0] * k + tracking
    return polys, x


def _bounds(polys):
    xs = [p[0] for poly in polys for p in poly]
    return min(xs), max(xs)


def logo_sections(width=64.0):
    s = width / (SRC_X1 - SRC_X0)
    cx, cy = (SRC_X0 + SRC_X1) / 2, (SRC_Y0 + SRC_Y1) / 2
    X = lambda px: (px - cx) * s
    Y = lambda py: (cy - py) * s
    parts = {"dark": [], "purple": []}

    sq = SQ * s
    for (x, y), col in SQUARES:
        r = CrossSection.square([sq - 2 * SQ_R * s, sq - 2 * SQ_R * s]).offset(SQ_R * s, quality=32)
        parts[col].append(r.translate([X(x) + SQ_R * s, Y(y + SQ) + SQ_R * s]))

    font = TTFont(FONT)
    cap = (TEXT_BOTTOM - TEXT_TOP) * s
    target = (SRC_X1 - SRC_X0) * s
    space = font["hmtx"][font.getBestCmap()[32]][0] * cap / (font["OS/2"].sCapHeight or 700)
    # подбираем межбуквенный интервал так, чтобы надпись заняла ту же ширину, что на картинке
    track = 0.0
    for _ in range(30):
        polys = []
        x = 0.0
        words = []
        for w, col in WORDS:
            p, x = _text(font, w, x, cap, track)
            words.append((p, col))
            x += space
        lo, hi = _bounds([pt for p, _ in words for pt in p])
        err = target - (hi - lo)
        if abs(err) < 0.01:
            break
        track += err / (sum(len(w) for w, _ in WORDS) - 1)
    shift = -(lo + hi) / 2
    for p, col in words:
        moved = [[(px + shift, py + Y(TEXT_BOTTOM)) for px, py in poly] for poly in p]
        parts[col].append(CrossSection.non_zero(moved))

    def union(cs):
        out = cs[0]
        for c in cs[1:]:
            out = out + c
        return out

    return union(parts["dark"]), union(parts["purple"])
