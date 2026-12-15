"""FreePicker's rotation geometry and mouse-angle calculations.

Independent of Blender, allowing unit tests without a running GUI.
Angles are in degrees, counterclockwise in screen space.
"""
import math


def normalize_degrees(degrees):
    """Choose an equivalent angle in [-180, 180)."""
    return (float(degrees) + 180.0) % 360.0 - 180.0


def rotate_point(point, center, angle_degrees):
    """Rotate screen-space XY counterclockwise around an arbitrary center."""
    theta = math.radians(angle_degrees)
    c, s = math.cos(theta), math.sin(theta)
    x, y = point[0] - center[0], point[1] - center[1]
    return center[0] + x * c - y * s, center[1] + x * s + y * c


def inside_rotated_rect(px, py, x, y, width, height, degrees):
    """Test the rotated button surface while retaining its normal resize box."""
    center = (x + width * 0.5, y + height * 0.5)
    lx, ly = rotate_point((px, py), center, -degrees)
    return x <= lx <= x + width and y <= ly <= y + height


def rotation_from_drag(start_mouse_x, mouse_x, *, shift=False, ctrl=False):
    """R-move horizontal mouse pixels -> angular delta (Shift fine, Ctrl snap)."""
    degrees = (mouse_x - start_mouse_x) * (0.2 if shift else 1.0)
    if ctrl:
        degrees = round(degrees / 15.0) * 15.0
    return degrees


def _box_xywh(row):
    if isinstance(row, dict):
        return float(row['x']), float(row['y']), float(row['w']), float(row['h'])
    return float(row[0]), float(row[1]), float(row[2]), float(row[3])


def group_rotation_pivot(originals, mode='CENTER', active_index=None, cursor_pos=None):
    """Pivot of an arrangement of unzoomed, top-left-origin picker boxes.

    Supports Blender-style pivot modes:
      - BOUNDBOX / CENTER: center of the group's bounding box
      - MEDIAN: average center of selected buttons
      - CURSOR: 2D Cursor position (cursor_pos)
      - ACTIVE / INDIVIDUAL: active shape's center (or median fallback)
    """
    if mode == 'CURSOR' and cursor_pos is not None:
        return (float(cursor_pos[0]), float(cursor_pos[1]))
    if not originals:
        return (0.0, 0.0)
    if mode in {'ACTIVE', 'INDIVIDUAL'} and active_index in originals:
        x, y, w, h = _box_xywh(originals[active_index])
        return (x + w / 2, y + h / 2)
    boxes = [_box_xywh(row) for row in originals.values()]
    if mode == 'MEDIAN':
        n = float(len(boxes))
        return (
            sum(x + w * 0.5 for x, _, w, _ in boxes) / n,
            sum(y + h * 0.5 for _, y, _, h in boxes) / n,
        )
    left = min(x for x, _, _, _ in boxes)
    top = min(y for _, y, _, _ in boxes)
    right = max(x + w for x, _, w, _ in boxes)
    bottom = max(y + h for _, y, _, h in boxes)
    return ((left + right) / 2, (top + bottom) / 2)


def rotate_layout_group(originals, delta_degrees, *, mode='CENTER', active_index=None):
    """Rigid-group rotation. Rotate both shape orientations AND layout centers.

    Layout Y increases downward; rotate in screen space by negating Y.
    A global offset, only if needed, keeps positions >=0 (negative positions
    are a sentinel for automatic layout in FreePicker's original data model).
    """
    if not originals:
        return {}
    pivot_x, pivot_y = group_rotation_pivot(originals, mode, active_index)
    result = {}
    for idx, row in originals.items():
        cx = row['x'] + row['w'] * 0.5
        cy = row['y'] + row['h'] * 0.5
        rx, inv_ry = rotate_point((cx, -cy), (pivot_x, -pivot_y), delta_degrees)
        ry = -inv_ry
        result[idx] = {
            'x': rx - row['w'] * 0.5,
            'y': ry - row['h'] * 0.5,
            'rotation': normalize_degrees(row['rotation'] + delta_degrees),
        }

    return result


def mouse_arc_delta(pivot, previous, current):
    """Shortest signed CCW mouse arc about a screen-space pivot in degrees.

    Using consecutive samples supports multiple full turns without the
    discontinuity at +/-180 degrees. Ignore events exactly at the pivot.
    """
    ax, ay = previous[0] - pivot[0], previous[1] - pivot[1]
    bx, by = current[0] - pivot[0], current[1] - pivot[1]
    if ax * ax + ay * ay < 1e-8 or bx * bx + by * by < 1e-8:
        return 0.0
    cross = ax * by - ay * bx
    dot = ax * bx + ay * by
    return math.degrees(math.atan2(cross, dot))


def rotation_handle_points(x, y, w, h, degrees, offset=25.0, side='TOP'):
    """Position a small rotate control just outside the rotated top edge.

    All dimensions are screen pixels, and y increases upward.
    """
    center = (x + w * .5, y + h * .5)
    if side == 'BOTTOM':
        edge = rotate_point((center[0], y), center, degrees)
        knob = rotate_point((center[0], y - offset), center, degrees)
    else:
        edge = rotate_point((center[0], y + h), center, degrees)
        knob = rotate_point((center[0], y + h + offset), center, degrees)
    return edge, knob
