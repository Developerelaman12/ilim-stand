#!/usr/bin/env python3
"""Корпус 12 × 8 × 5 см для платы стенда: макетка 120 × 80 мм, на ней NodeMCU V3, блок 4 реле и DHT11.

Крышка — ровная пластина: ложится в уступ по верху стенок заподлицо, на ней выпуклый логотип LABI TEAM (logo.py).
Обе детали печатаются без поддержек в один цвет: коробка дном на столе, крышка лицом вверх.
Собранный стол для Bambu Studio: case12_plate.3mf (коробка и рядом крышка).

Две детали: case12_base.stl (коробка) и case12_lid.stl (крышка на посадке, уже перевёрнута для печати).
Плата лежит на 4 стойках в углах и крепится саморезами 2,5–3 мм через угловые отверстия макетки.

Оси: X вдоль 120 мм (слева направо, как на фото), Y вглубь (0 — передняя стенка, к ней смотрят
USB и клеммы реле), Z вверх. Все размеры в мм.

    python case12.py   # pip install manifold3d numpy
"""
import json
import os
import struct
import sys

import numpy as np
from manifold3d import Manifold

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))
SEG = 48

# --- плата (макетка) и что на ней, координаты от левого переднего угла макетки ---
PCB = (120.0, 80.0, 1.6)
PCB_HOLE = 3.5                   # центр углового отверстия макетки от краёв
STANDOFF = 6.0                   # макетка над дном: снизу пайка и провода
USB_FROM_EDGE = 30.0             # центр разъёма USB от левого края макетки
NODEMCU = dict(x=USB_FROM_EDGE - 15.5, y=9.0, w=31.0, d=58.0, lift=8.5)    # lift: низ платы над макеткой (гнёзда)
RELAY = dict(x=43.0, y=3.0, w=75.0, d=55.0, lift=3.0)
RELAY_BLOCKS = [9.0, 26.0, 49.0, 66.0]   # центры клеммников 1..4 от левого края блока реле
DHT = dict(x=104.0, y=66.0, w=15.5, d=12.0, h=20.0)

# --- корпус ---
FIT = 0.6                        # зазор вокруг макетки с каждой стороны
WALL, FLOOR, LID = 2.4, 2.0, 2.4
TOTAL_H = 50.0                   # общая высота с крышкой (без выпуклого логотипа)
R_OUT = 4.0
IX, IY = PCB[0] + 2 * FIT, PCB[1] + 2 * FIT
OX, OY = IX + 2 * WALL, IY + 2 * WALL
BASE_H = TOTAL_H - LID
IH = BASE_H - FLOOR
SKIN, LID_GAP = 1.2, 0.2         # по верху стенок остаётся наружная часть SKIN, крышка ложится на уступ; зазор по кругу

# отверстия
USB_W, USB_H = 14.0, 20.0        # окно под штекер micro-USB (штекер с кабелем проходит целиком)
SLOT_H, SLOT_MARGIN = 8.0, 8.0    # одна прямая прорезь под провода всех 4 реле; запас за крайними винтами
SCREW_ACCESS_D = 4.0             # в крышке над винтами клемм
LOGO_W, LOGO_H = 64.0, 0.4       # ширина логотипа и насколько он выступает над крышкой (2 слоя по 0,2)

BOARD_Z = FLOOR + STANDOFF       # низ макетки в координатах корпуса
TOP = BOARD_Z + PCB[2]           # верх макетки


def bx(x, y):
    """Координаты на макетке -> координаты корпуса."""
    return WALL + FIT + x, WALL + FIT + y


def box(x, y, z, sx, sy, sz):
    return Manifold.cube([sx, sy, sz]).translate([x, y, z])


def cyl(x, y, z, h, r):
    return Manifold.cylinder(h, r, r, SEG).translate([x, y, z])


def rrect(x, y, sx, sy, r, z, h):
    r = max(min(r, sx / 2, sy / 2), 0.01)
    return Manifold.batch_hull([cyl(cx, cy, z, h, r) for cx in (x + r, x + sx - r) for cy in (y + r, y + sy - r)])


def front_hole(xc, zc, w, h, r):
    """Окно в передней стенке (y = 0..WALL): скруглённый прямоугольник w × h с центром (xc, zc)."""
    d = WALL + 2.0
    m = rrect(-w / 2, -h / 2, w, h, r, 0, d).rotate([90, 0, 0])   # (x, y, z) -> (x, -z, y)
    return m.translate([xc, WALL + 1.0, zc])


def union(parts):
    out = parts[0]
    for p in parts[1:]:
        out = out + p
    return out


# ---------- расчёт положений ----------
usb_x = bx(NODEMCU["x"] + NODEMCU["w"] / 2, 0)[0]
usb_zc = TOP + USB_H / 2 - 1.0
relay_pcb_top = TOP + RELAY["lift"] + 1.6
wire_zc = relay_pcb_top + 4.5
wire_x = [bx(RELAY["x"] + c, 0)[0] for c in RELAY_BLOCKS]
screw_y = bx(0, RELAY["y"] + 4.0)[1]
screws = [(cx + dx, screw_y) for cx in wire_x for dx in (-5.0, 0.0, 5.0)]
slot_x0, slot_x1 = wire_x[0] - SLOT_MARGIN, wire_x[-1] + SLOT_MARGIN
posts = [bx(px, py) for px in (PCB_HOLE, PCB[0] - PCB_HOLE) for py in (PCB_HOLE, PCB[1] - PCB_HOLE)]
dht_x0, dht_y0 = bx(DHT["x"], DHT["y"])
vents_lid = [(dht_x0 + 1.5 + i * 4.0, dht_y0 - 1.0, dht_y0 + DHT["d"] + 1.0) for i in range(4)]
vents_side = [(dht_y0 - 2.0 + i * 4.0) for i in range(4)]    # прорези в правой стенке у датчика


def base():
    shell = rrect(0, 0, OX, OY, R_OUT, 0, TOTAL_H) - box(WALL, WALL, FLOOR, IX, IY, TOTAL_H)
    post = [cyl(x, y, 0, BOARD_Z, 3.0) - cyl(x, y, FLOOR, BOARD_Z, 1.1) for x, y in posts]
    m = union([shell] + post)
    cuts = [front_hole(usb_x, usb_zc, USB_W, USB_H, 3.0)]
    cuts.append(front_hole((slot_x0 + slot_x1) / 2, wire_zc, slot_x1 - slot_x0, SLOT_H, 0.6))
    vz = BASE_H - 30.0
    cuts += [box(OX - WALL - 1, y, vz, WALL + 2, 2.0, 18.0) for y in vents_side]
    # подпись-ориентир: насечка на дне снаружи под окном USB
    cuts.append(box(usb_x - 4, -0.1, -0.1, 8, 6, 0.6))
    # уступ под крышку: внутренняя половина стенки ниже на толщину крышки
    cuts.append(rrect(SKIN, SKIN, OX - 2 * SKIN, OY - 2 * SKIN, R_OUT - SKIN, BASE_H, LID + 1))
    return m - union(cuts)


def logo_parts():
    """Выпуклый логотип на верхней грани крышки по центру (значок и надпись одной деталью)."""
    from logo import logo_sections
    dark, purple = logo_sections(LOGO_W)
    return Manifold.extrude(dark + purple, LOGO_H + 0.01).translate([OX / 2, OY / 2, TOTAL_H - 0.01])


def lid():
    g = SKIN + LID_GAP
    m = rrect(g, g, OX - 2 * g, OY - 2 * g, R_OUT - g, BASE_H, LID)
    cuts = [cyl(x, y, BASE_H - 1, LID + 2, SCREW_ACCESS_D / 2) for x, y in screws]
    cuts += [Manifold.batch_hull([cyl(x, y0, BASE_H - 1, LID + 2, 1.0), cyl(x, y1, BASE_H - 1, LID + 2, 1.0)])
             for x, y0, y1 in vents_lid]
    return (m - union(cuts)) + logo_parts()


def mesh_of(m):
    mesh = m.to_mesh()
    return np.asarray(mesh.vert_properties)[:, :3].astype(np.float32), np.asarray(mesh.tri_verts).astype(np.uint32)


def flipped(v):
    """Крышку печатаем лицом вниз: поворот на 180° вокруг X, верх крышки (z = TOTAL_H) ложится на стол."""
    v = v.astype(np.float64).copy()
    v[:, 2] = TOTAL_H - v[:, 2]
    v[:, 1] = OY - v[:, 1]
    return v


def write_stl(m, path, flip=False):
    v, t = mesh_of(m)
    v = v.astype(np.float64)
    if flip:
        v = flipped(v)
    v[:, 2] -= v[:, 2].min()   # деталь стоит на столе
    with open(path, "wb") as f:
        f.write(b"ilim stand case 12x8".ljust(80, b" "))
        f.write(struct.pack("<I", len(t)))
        for a, b, c in t:
            n = np.cross(v[b] - v[a], v[c] - v[a])
            n = n / (np.linalg.norm(n) or 1)
            f.write(struct.pack("<12fH", *n, *v[a], *v[b], *v[c], 0))
    return len(t)


def parts():
    """Платы и детали внутри — для предпросмотра."""
    out = []
    x, y = bx(0, 0)
    out.append(dict(n="Макетка 120 × 80", c="#1f8a4c", p=[x, y, BOARD_Z], s=[PCB[0], PCB[1], PCB[2]]))
    n = NODEMCU
    x, y = bx(n["x"], n["y"])
    out.append(dict(n="NodeMCU V3", c="#1c1d21", p=[x, y, TOP + n["lift"]], s=[n["w"], n["d"], 1.6]))
    out.append(dict(n="ESP8266", c="#b9bec5", p=[x + 7.5, y + n["d"] - 24, TOP + n["lift"] + 1.6], s=[16, 24, 3.2]))
    out.append(dict(n="гнёзда", c="#2a2b30", p=[x + 0.5, y + 4, TOP], s=[2.6, n["d"] - 8, n["lift"]]))
    out.append(dict(n="гнёзда", c="#2a2b30", p=[x + n["w"] - 3.1, y + 4, TOP], s=[2.6, n["d"] - 8, n["lift"]]))
    out.append(dict(n="micro-USB", c="#c9ccd1", p=[x + n["w"] / 2 - 4, y - 1, TOP + n["lift"] + 1.6], s=[8, 5.5, 3]))
    out.append(dict(n="штекер USB", c="#f2f2f2", p=[x + n["w"] / 2 - 5.5, y - 20, TOP + n["lift"] + 1.6 - 1.5], s=[11, 19.5, 7]))
    r = RELAY
    x, y = bx(r["x"], r["y"])
    zr = TOP + r["lift"]
    out.append(dict(n="Блок реле", c="#1f4fb8", p=[x, y, zr], s=[r["w"], r["d"], 1.6]))
    for c in RELAY_BLOCKS:
        out.append(dict(n="реле", c="#2f6fe0", p=[x + c - 7.6, y + 14, zr + 1.6], s=[15.2, 19, 15.5]))
        out.append(dict(n="клеммник", c="#2a63c9", p=[x + c - 7.6, y, zr + 1.6], s=[15.2, 8, 10]))
    d = DHT
    x, y = bx(d["x"], d["y"])
    out.append(dict(n="DHT11", c="#3d8fe0", p=[x, y, TOP], s=[d["w"], d["d"], d["h"]]))
    return out


def write_3mf(path, base_m, lid_m, gap=10.0, bed=256.0):
    """Стол: коробка дном вниз, рядом крышка лицом вверх."""
    import zipfile

    def obj(i, name, v, t):
        vs = "".join(f'<vertex x="{a:.4f}" y="{b:.4f}" z="{z:.4f}"/>' for a, b, z in v)
        ts = "".join(f'<triangle v1="{a}" v2="{b}" v3="{z}"/>' for a, b, z in t)
        return f'<object id="{i}" name="{name}" type="model"><mesh><vertices>{vs}</vertices><triangles>{ts}</triangles></mesh></object>'

    meshes = []
    for m in (base_m, lid_m):
        v, t = mesh_of(m)
        v = v.astype(np.float64)
        meshes.append((v - v.min(axis=0), t))
    (bv, bt), (lv, lt) = meshes
    by, ly = bv[:, 1].max(), lv[:, 1].max()
    x0, y0 = (bed - bv[:, 0].max()) / 2, (bed - by - gap - ly) / 2
    xl = (bed - lv[:, 0].max()) / 2
    model = ('<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xml:lang="en-US" '
             'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources>'
             + obj(1, "Коробка", bv, bt) + obj(2, "Крышка с логотипом", lv, lt) + '</resources><build>'
             f'<item objectid="1" transform="1 0 0 0 1 0 0 0 1 {x0:.3f} {y0:.3f} 0"/>'
             f'<item objectid="2" transform="1 0 0 0 1 0 0 0 1 {xl:.3f} {y0 + by + gap:.3f} 0"/></build></model>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
        z.writestr("3D/3dmodel.model", model)


def main():
    os.makedirs(OUT, exist_ok=True)
    b, l = base(), lid()
    nb = write_stl(b, os.path.join(OUT, "case12_base.stl"))
    nl = write_stl(l, os.path.join(OUT, "case12_lid.stl"))
    write_3mf(os.path.join(OUT, "case12_plate.3mf"), b, l)
    import base64
    model = {"dims": dict(OX=OX, OY=OY, H=TOTAL_H, BASE_H=BASE_H, IX=IX, IY=IY, WALL=WALL, FLOOR=FLOOR, LID=LID,
                          usb=[usb_x, usb_zc, USB_W, USB_H], slot=[slot_x0, slot_x1, wire_zc, SLOT_H], wire_x=wire_x,
                          top=TOP, board_z=BOARD_Z), "parts": parts()}
    for name, m in (("base", b), ("lid", l)):
        v, t = mesh_of(m)
        model[name] = dict(v=base64.b64encode(np.round(v, 3).astype("<f4").tobytes()).decode(),
                           t=base64.b64encode(t.astype("<u4").tobytes()).decode())
    with open(os.path.join(OUT, "model.json"), "w") as f:
        json.dump(model, f)
    print(f"outer {OX:.1f} x {OY:.1f} x {TOTAL_H:.0f}, inner {IX:.1f} x {IY:.1f} x {IH:.1f}; "
          f"base {nb} tris, lid {nl} tris; usb x={usb_x:.1f} zc={usb_zc:.1f}; slot x={slot_x0:.1f}..{slot_x1:.1f} zc={wire_zc:.1f}")


if __name__ == "__main__":
    main()
