#!/usr/bin/env python3
"""Корпус стенда: NodeMCU V3 (ESP8266) и блок из 4 реле внутри, датчик DHT11 выглядывает наружу.

Две детали для 3D-печати: case_base.stl (коробка) и case_lid.stl (крышка на 4 винта M3 по углам).
Все размеры в мм. Если ваши платы другого размера, поправьте числа ниже и запустите скрипт снова:

    python case.py            # нужен пакет manifold3d (pip install manifold3d numpy)

Раскладка (вид сверху, X вправо, Y вверх):
    стенка -Y: 4 круглых отверстия для проводов к клеммам реле
    стенка +X: окно под micro-USB платы
    стенка -X: окно под датчик DHT11: датчик смотрит наружу, реле и плата его не греют
"""
import os
import struct

import numpy as np
from manifold3d import Manifold

HERE = os.path.dirname(os.path.abspath(__file__))
SEG = 64

# --- платы (замерьте свои линейкой) ---
RELAY = (75.0, 55.0)        # блок реле, плата X × Y
NODEMCU = (58.0, 31.0)      # NodeMCU V3 (Lolin), плата X × Y
DHT_BODY = (15.5, 12.0)     # голубой корпус датчика: ширина × высота
DHT_PCB_H = 13.0            # высота платки датчика

# --- корпус ---
WALL, FLOOR, LID = 2.4, 2.0, 2.4
IX, IY, IH = 92.0, 108.0, 40.0      # внутренний размер
R_OUT = 6.0                          # скругление углов снаружи
CHAMFER = 1.0                        # фаска по нижней кромке коробки и верхней кромке крышки
FIT = 0.5                            # зазор вокруг плат
RELAY_POST = 4.0                     # реле стоит на 4 мм над дном (пайка снизу)
MCU_POST = 26.0                      # NodeMCU стоит высоко: под ней штыри и разъёмы проводов
BOSS = 2.4                           # центр винта от внутреннего угла
BOSS_R, PILOT_R, SCREW_R, HEAD_R = 4.2, 1.25, 1.7, 3.2   # M3: стойка, под саморез, в крышке, шляпка

OX, OY, OZ = IX + 2 * WALL, IY + 2 * WALL, FLOOR + IH
# платы во внутренних координатах (углы коробки заняты стойками винтов)
RX0, RY0 = 8.5, 1.0                                    # реле: клеммы к стенке -Y
MX0, MY0 = IX - 1.0 - NODEMCU[0], IY - 9.0 - NODEMCU[1]  # NodeMCU: USB к стенке +X
DHT_Y0, DHT_ZC = 82.0, 20.0                            # окно датчика в стенке -X; провода идут вниз по Y,
                                                       # в щель между стенкой и реле


def box(x, y, z, sx, sy, sz):
    return Manifold.cube([sx, sy, sz]).translate([x, y, z])


def inner(x, y, z, sx, sy, sz):
    """Брусок во внутренних координатах (от внутреннего угла и дна)."""
    return box(WALL + x, WALL + y, FLOOR + z, sx, sy, sz)


def cyl(x, y, z, h, r, r2=None):
    return Manifold.cylinder(h, r, r if r2 is None else r2, SEG).translate([x, y, z])


def rrect(x, y, sx, sy, r, z, h):
    """Прямоугольник со скруглёнными углами, выдавленный на высоту h."""
    r = max(r, 0.01)
    cs = [cyl(cx, cy, z, h, r) for cx in (x + r, x + sx - r) for cy in (y + r, y + sy - r)]
    return Manifold.batch_hull(cs)


def slot(x0, y0, x1, y1, w, z, h):
    """Прорезь со скруглёнными концами."""
    return Manifold.batch_hull([cyl(x0, y0, z, h, w / 2), cyl(x1, y1, z, h, w / 2)])


def outer(z, h, inset=0.0):
    return rrect(inset, inset, OX - 2 * inset, OY - 2 * inset, R_OUT - inset, z, h)


def screw_xy():
    a, b = WALL + BOSS, (OX - WALL - BOSS, OY - WALL - BOSS)
    return [(a, a), (b[0], a), (a, b[1]), (b[0], b[1])]


def corner_guides(x0, y0, sx, sy, z_pad, pad, guard_h):
    """Опоры под углы платы и уголки вокруг них: плата ложится сверху и не сползает."""
    parts = []
    for cx, dx in ((x0, 1), (x0 + sx, -1)):
        for cy, dy in ((y0, 1), (y0 + sy, -1)):
            px = cx if dx > 0 else cx - pad
            py = cy if dy > 0 else cy - pad
            parts.append(inner(px, py, 0, pad, pad, z_pad))
            gx = cx - FIT - 1.6 if dx > 0 else cx + FIT
            gy = cy - FIT - 1.6 if dy > 0 else cy + FIT
            lx = cx - FIT - 1.6 if dx > 0 else cx - pad
            ly = cy - FIT - 1.6 if dy > 0 else cy - pad
            parts.append(inner(gx, ly, 0, 1.6, pad + FIT + 1.6, guard_h))
            parts.append(inner(lx, gy, 0, pad + FIT + 1.6, 1.6, guard_h))
    return parts


def base():
    # оболочка со скруглёнными углами и фаской по низу
    shell = Manifold.batch_hull([outer(0, 0.01, CHAMFER), outer(CHAMFER, OZ - CHAMFER)])
    shell -= rrect(WALL, WALL, IX, IY, R_OUT - WALL, FLOOR, IH + 1)

    parts = [shell]
    # стойки под винты крышки в углах, заподлицо с верхом стенок
    for x, y in screw_xy():
        parts.append(cyl(x, y, 0, OZ, BOSS_R) ^ outer(0, OZ, 0.5))
    # реле: 4 опоры 7×7 и уголки
    parts += corner_guides(RX0, RY0, *RELAY, RELAY_POST, 7.0, RELAY_POST + 1.6 + 3.0)
    # NodeMCU: два высоких бруска под короткими краями платы (штыри по длинным краям свободны)
    for x in (MX0, MX0 + NODEMCU[0] - 6.0):
        parts.append(inner(x, MY0, 0, 6.0, NODEMCU[1], MCU_POST))
    for gy in (MY0 - FIT - 1.6, MY0 + NODEMCU[1] + FIT):
        for gx in (MX0, MX0 + NODEMCU[0] - 6.0):
            parts.append(inner(gx, gy, 0, 6.0, 1.6, MCU_POST + 1.6 + 2.0))
    parts.append(inner(MX0 - FIT - 1.6, MY0, MCU_POST - 4.0, 1.6, NODEMCU[1], 4.0 + 1.6 + 2.0))
    # полочка под платку DHT11 у стенки -X
    parts.append(inner(0, DHT_Y0 - 16.0, DHT_ZC - DHT_PCB_H / 2 - 0.3 - 2.0, 4.0, 34.0, 2.0))

    body = _union(parts)

    for x, y in screw_xy():
        body -= cyl(x, y, OZ - 14.0, 15.0, PILOT_R)
    # micro-USB в стенке +X: скруглённое окно
    usb_y = WALL + MY0 + NODEMCU[1] / 2
    usb_z = FLOOR + MCU_POST + 1.6 + 1.5
    body -= side_hole_x(OX - WALL - 1, usb_y, usb_z, 12.0, 8.0, 2.0)
    # окно датчика в стенке -X
    body -= side_hole_x(-1, WALL + DHT_Y0 + (DHT_BODY[0] + 0.8) / 2, FLOOR + DHT_ZC,
                        DHT_BODY[0] + 0.8, DHT_BODY[1] + 0.8, 1.2)
    # 4 круглых отверстия в стенке -Y напротив клемм реле: провода к нагрузке
    for cx in relay_slots():
        body -= _wire_hole(cx)
    # ряд прорезей в стенке +Y у дна: холодный воздух входит снизу, тёплый уходит через крышку
    for i in range(6):
        y0 = OY - WALL - 1
        x = WALL + 12.0 + i * 8.0
        body -= Manifold.batch_hull([cyl(0, 0, 0, WALL + 2, 1.5).rotate([-90, 0, 0]).translate([x, y0, FLOOR + 4.0]),
                                     cyl(0, 0, 0, WALL + 2, 1.5).rotate([-90, 0, 0]).translate([x, y0, FLOOR + 12.0])])
    return body


def _union(parts):
    body = Manifold()
    for p in parts:
        body += p
    return body


def relay_slots():
    pitch = RELAY[0] / 4
    return [WALL + RX0 + pitch * (i + 0.5) for i in range(4)]


def _wire_hole(cx, r=4.0, zc=12.0):
    """Круглое отверстие в стенке -Y напротив клеммы реле, с фаской снаружи."""
    hole = cyl(0, 0, 0, WALL + 2, r).rotate([-90, 0, 0]).translate([cx, -1, FLOOR + zc])
    cham = cyl(0, 0, 0, 1.0, r + 0.8, r).rotate([-90, 0, 0]).translate([cx, -0.01, FLOOR + zc])
    return hole + cham


def side_hole_x(x, yc, zc, sy, sz, r):
    """Скруглённое окно в стенке, перпендикулярной X."""
    r = min(r, sy / 2, sz / 2)
    rods = [cyl(0, 0, 0, WALL + 2, r).rotate([0, 90, 0]).translate([x, yc + dy, zc + dz])
            for dy in (-sy / 2 + r, sy / 2 - r) for dz in (-sz / 2 + r, sz / 2 - r)]
    return Manifold.batch_hull(rods)


def lid():
    plate = Manifold.batch_hull([outer(0, LID - CHAMFER), outer(LID - 0.01, 0.01, CHAMFER)])
    # бортик внутрь коробки: крышка садится на место и не ездит
    c = 0.3
    rim = rrect(WALL + c, WALL + c, IX - 2 * c, IY - 2 * c, R_OUT - WALL - c, -4.0, 4.0)
    rim -= rrect(WALL + c + 1.6, WALL + c + 1.6, IX - 2 * c - 3.2, IY - 2 * c - 3.2,
                 max(R_OUT - WALL - c - 1.6, 0.5), -5.0, 6.0)
    for x, y in screw_xy():
        rim -= cyl(x, y, -5.0, 6.0, BOSS_R + 0.4)
    body = plate + rim
    # винты M3 впотай
    for x, y in screw_xy():
        body -= cyl(x, y, -1, LID + 2, SCREW_R)
        body -= cyl(x, y, LID - 1.6, 1.61, SCREW_R, HEAD_R)
    # вентиляция: один ровный блок скруглённых прорезей по центру крышки
    n, step, length = 11, 7.0, 64.0
    x_first = OX / 2 - step * (n - 1) / 2
    for i in range(n):
        x = x_first + step * i
        body -= slot(x, OY / 2 - length / 2, x, OY / 2 + length / 2, 3.0, -1, LID + 2)
    # печатать крышку лицом на столе: переворачиваем бортиком вверх
    return body.mirror([0, 0, 1]).translate([0, 0, LID])


def write_stl(m, path):
    mesh = m.to_mesh()
    v = np.asarray(mesh.vert_properties)[:, :3].astype(np.float32)
    t = np.asarray(mesh.tri_verts)
    with open(path, "wb") as f:
        f.write(b"ilim stand case".ljust(80, b" "))
        f.write(struct.pack("<I", len(t)))
        for a, b, c in t:
            n = np.cross(v[b] - v[a], v[c] - v[a])
            n = n / (np.linalg.norm(n) or 1)
            f.write(struct.pack("<12fH", *n, *v[a], *v[b], *v[c], 0))
    return len(t)


if __name__ == "__main__":
    for name, part in (("case_base", base()), ("case_lid", lid())):
        assert part.status().name == "NoError", part.status()
        bb = part.bounding_box()
        n = write_stl(part, os.path.join(HERE, name + ".stl"))
        print("%-10s %5.1f × %5.1f × %4.1f мм  %5.1f см³  %d треугольников" % (
            name, bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2], part.volume() / 1000, n))
