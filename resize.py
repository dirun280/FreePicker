"""Mouse-friendly rotated picker resizing (no Blender dependencies).

Canvas positions use X right, Y down. Rotation degrees are CCW on screen.
All input positions and sizes are UNZOOMED picker canvas units.
"""
import math

CORNERS = ('TL', 'TR', 'BR', 'BL')


def rotate_xy(x, y, degrees):
    a = math.radians(float(degrees))
    co, si = math.cos(a), math.sin(a)
    return x * co - y * si, x * si + y * co


def corner_signs(corner):
    if corner not in CORNERS:
        raise ValueError(f'Invalid resize corner: {corner}')
    return (-1 if corner.endswith('L') else 1,
            1 if corner.startswith('T') else -1)


def corner_screen_point(x, y, w, h, degrees, corner):
    """Rotated handle coordinates in unzoomed local screen (Y goes UP)."""
    sx, sy = corner_signs(corner)
    off_x, off_y = rotate_xy(sx * w * .5, sy * h * .5, degrees)
    return x + w * .5 + off_x, -(y + h * .5) + off_y


def resize_rotated_box(x, y, w, h, degrees, corner,
                       mouse_dx, mouse_dy, *, zoom=1.0, minimum=20.0,
                       keep_ratio=False, from_center=False, snap=0.0):
    """Return (new_x, new_y, new_w, new_h) from screen mouse delta.

    The opposite corner stays fixed even for rotated shapes, while Alt
    holds the center. Shift constrains the original aspect ratio. Ctrl
    optionally snaps dimensions to 10 unzoomed canvas units.
    """
    w, h = max(0.001, float(w)), max(0.001, float(h))
    sx, sy = corner_signs(corner)
    z = max(.001, float(zoom))
    # Convert screen motion to the *shape's own* local axes.
    dx, dy = rotate_xy(mouse_dx / z, mouse_dy / z, -degrees)
    scale = 2 if from_center else 1
    dw, dh = sx * dx * scale, sy * dy * scale
    if keep_ratio:
        # Whichever relative dimension changed the most drives the other.
        change = dw / w if abs(dw / w) >= abs(dh / h) else dh / h
        new_w = w * (1 + change)
        new_h = h * (1 + change)
        # Minimums must maintain aspect ratio, too.
        ratio_floor = max(float(minimum)/w, float(minimum)/h)
        if 1 + change < ratio_floor:
            new_w, new_h = w * ratio_floor, h * ratio_floor
        if snap > 0:
            # Snap the driving width and derive height to preserve proportion.
            new_w = max(w * ratio_floor, round(new_w / snap) * snap)
            new_h = new_w * (h / w)
    else:
        new_w = max(float(minimum), w + dw)
        new_h = max(float(minimum), h + dh)
        if snap > 0:
            new_w = max(float(minimum), round(new_w / snap) * snap)
            new_h = max(float(minimum), round(new_h / snap) * snap)
    cx, cy_screen = x + w * .5, -(y + h * .5)
    if not from_center:
        # Opposite corner remains invariant under resizing; this fixes the
        # old behavior where rotated objects seemed to drift away from grip.
        anchor_x, anchor_y = corner_screen_point(x,y,w,h,degrees,
              {'TL':'BR','TR':'BL','BR':'TL','BL':'TR'}[corner])
        off_x, off_y = rotate_xy(sx * new_w * .5, sy * new_h * .5, degrees)
        cx, cy_screen = anchor_x + off_x, anchor_y + off_y
    return (cx - new_w * .5, -cy_screen - new_h * .5, new_w, new_h)
