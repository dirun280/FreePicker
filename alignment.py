"""Pure-math FreePicker alignment (canvas coordinates, with Y increasing down).

No Blender imports, which keeps the calculation predictable and testable.
Rectangles are (left, top, width, height) in *unzoomed* picker units.
"""


def _anchors(rect, axis):
    x, y, width, height = rect
    if axis == 'X':
        return (('START', x), ('CENTER', x + width * 0.5), ('END', x + width))
    return (('START', y), ('CENTER', y + height * 0.5), ('END', y + height))


def _best_snap(moving, stationary, amount, axis, radius):
    """Find closest meaningful edge/center alignment on one independent axis.

    Snap center->center, same edges, or opposite edges (butt adjacent).
    We don't snap arbitrary center->edge combinations: those tend to feel
    accidental in a crowded picker. Stable priority wins exact-distance ties.
    """
    pairs = {
        ('CENTER', 'CENTER'): 0,
        ('START', 'START'): 1,
        ('END', 'END'): 1,
        ('START', 'END'): 2,
        ('END', 'START'): 2,
    }
    best = None
    for moving_index, moving_rect in sorted(moving.items()):
        src = _anchors(moving_rect, axis)
        for static_index, static_rect in sorted(stationary.items()):
            dest = _anchors(static_rect, axis)
            for m_name, m_coord in src:
                for s_name, s_coord in dest:
                    priority = pairs.get((m_name, s_name))
                    if priority is None:
                        continue
                    correction = s_coord - (m_coord + amount)
                    distance = abs(correction)
                    if distance > radius:
                        continue
                    # Stable order for equally near snaps; prioritize centers,
                    # then matching edges, then buttons touching edge-to-edge.
                    candidate = (round(distance, 8), priority,
                                 moving_index, static_index, m_name, s_name,
                                 correction, s_coord)
                    if best is None or candidate[:6] < best[:6]:
                        best = candidate
    if best is None:
        return amount, None
    return amount + best[6], (axis, best[7], 'CENTER' if best[1] == 0 else 'EDGE')


def snap_translation(moving, stationary, dx, dy, *, mode='FREE',
                     zoom=1.0, threshold_px=10.0, grid=10.0,
                     lock_axis=None):
    """Translate a group without ever breaking its internal spacing.

    ``moving`` / ``stationary`` map stable picker index -> box.
    ``lock_axis`` X means move horizontally only, Y vertically only.
    Return (delta_x, delta_y, guides) where guides describe the logical
    X or Y guide line to draw at the captured stationary anchor.
    """
    if not moving:
        return 0.0, 0.0, ()
    if lock_axis == 'X':
        dy = 0.0
    elif lock_axis == 'Y':
        dx = 0.0
    min_x = min(rect[0] for rect in moving.values())
    min_y = min(rect[1] for rect in moving.values())
    dx, dy = float(dx), float(dy)
    guides = []
    if mode == 'SMART':
        # 10 actual screen pixels regardless of canvas zoom level.
        radius = max(0.0, float(threshold_px)) / max(0.001, float(zoom))
        if lock_axis != 'Y':
            dx, guide = _best_snap(moving, stationary, dx, 'X', radius)
            if guide is not None:
                guides.append(guide)
        if lock_axis != 'X':
            dy, guide = _best_snap(moving, stationary, dy, 'Y', radius)
            if guide is not None:
                guides.append(guide)
    elif mode == 'GRID' and grid > 0.0:
        # Use the whole group's top-left corner rather than snapping each
        # shape separately; this also works when the shapes have unequal sizes.
        if lock_axis != 'Y':
            snapped_x = round((min_x + dx) / grid) * grid
            dx = snapped_x - min_x
            guides.append(('X', snapped_x, 'GRID'))
        if lock_axis != 'X':
            snapped_y = round((min_y + dy) / grid) * grid
            dy = snapped_y - min_y
            guides.append(('Y', snapped_y, 'GRID'))
    return dx, dy, tuple(guides)
