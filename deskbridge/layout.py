"""Screen geometry. A machine has one or more monitors; machines sit on a grid."""

DIRECTIONS = {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}
OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}


def contains(rect, x, y):
    left, top, width, height = rect
    return left <= x < left + width and top <= y < top + height


def monitor_at(monitors, x, y):
    """The monitor holding the point, or the nearest one."""
    def distance(rect):
        cx, cy = clamp(rect, x, y)
        return (cx - x) ** 2 + (cy - y) ** 2
    return min(monitors, key=distance)


def clamp(rect, x, y):
    left, top, width, height = rect
    return (min(max(x, left), left + width - 1), min(max(y, top), top + height - 1))


def bounds(monitors):
    left = min(m[0] for m in monitors)
    top = min(m[1] for m in monitors)
    right = max(m[0] + m[2] for m in monitors)
    bottom = max(m[1] + m[3] for m in monitors)
    return (left, top, right - left, bottom - top)


def move(monitors, x, y, dx, dy):
    """Move a cursor. Returns (x, y, edge); edge is set if it pushed past the outside."""
    nx, ny = x + dx, y + dy
    if any(contains(m, nx, ny) for m in monitors):
        return nx, ny, None
    current = monitor_at(monitors, x, y)
    cx, cy = clamp(current, nx, ny)
    edge = None
    if nx < cx:
        edge = "left"
    elif nx > cx:
        edge = "right"
    elif ny < cy:
        edge = "top"
    elif ny > cy:
        edge = "bottom"
    return cx, cy, edge


def pushed_edges(monitors, x, y, dx, dy):
    """For the real local cursor: which outer edges is it being pushed against?

    Near a corner two edges can apply. The stronger direction comes first.
    """
    left, top, width, height = monitor_at(monitors, x, y)
    right, bottom = left + width - 1, top + height - 1
    checks = (
        ("left", -dx, x <= left + 1, (left - 1, y)),
        ("right", dx, x >= right - 1, (right + 1, y)),
        ("top", -dy, y <= top + 1, (x, top - 1)),
        ("bottom", dy, y >= bottom - 1, (x, bottom + 1)),
    )
    found = [(push, edge) for edge, push, near, beyond in checks
             if push > 0 and near and not any(contains(m, *beyond) for m in monitors)]
    return [edge for push, edge in sorted(found, key=lambda item: -item[0])]


def pushed_edge(monitors, x, y, dx, dy):
    edges = pushed_edges(monitors, x, y, dx, dy)
    return edges[0] if edges else None


def entry_point(from_monitors, x, y, edge, to_monitors):
    """Where the cursor appears after leaving `from_monitors` through `edge`."""
    fl, ft, fw, fh = bounds(from_monitors)
    tl, tt, tw, th = bounds(to_monitors)
    if edge in ("left", "right"):
        ratio = (y - ft) / max(fh - 1, 1)
        py = tt + ratio * (th - 1)
        px = tl + tw - 3 if edge == "left" else tl + 2
    else:
        ratio = (x - fl) / max(fw - 1, 1)
        px = tl + ratio * (tw - 1)
        py = tt + th - 3 if edge == "top" else tt + 2
    px, py = int(round(px)), int(round(py))
    return clamp(monitor_at(to_monitors, px, py), px, py)


def neighbor(positions, node_id, edge):
    """The machine in the grid cell next to node_id in that direction."""
    if node_id not in positions:
        return None
    col, row = positions[node_id]
    dc, dr = DIRECTIONS[edge]
    for other, (c, r) in positions.items():
        if other != node_id and c == col + dc and r == row + dr:
            return other
    return None


def free_cell(positions):
    taken = {tuple(p) for p in positions.values()}
    col = 0
    while (col, 0) in taken:
        col += 1
    return [col, 0]
