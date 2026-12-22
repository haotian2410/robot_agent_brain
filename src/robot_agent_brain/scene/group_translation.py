"""Horizontal clearance for a *rigid* set of axis-aligned footprints.

Only chooses an origin inside a region which explicitly permits a free
origin. The normal scene checks still decide whether the patch is legal.
"""
from __future__ import annotations


def _nearest_y(intervals, low, high):
    """Find the closest ordinate outside open intervals. Touching is legal."""
    y = min(high, max(low, 0.0))
    left = right = None
    for a, b in intervals:
        if right is None or a >= right:
            if right is not None and left < y < right:
                break
            left, right = a, b
        else:
            right = max(right, b)
    if right is not None and left < y < right:
        return min((c for c in (left, right) if low <= c <= high), key=abs, default=None)
    return y


def nearest_translation(bounds, obstacles, lo, hi, *, margin, clearance):
    """Closest translation clearing external obstacles, or None if none found.

    Project each overlapping-height pair to an open exclusion rectangle
    in translation space. A nearest feasible x is the projection of zero
    onto the allowed interval, or an edge of one of those rectangles.
    No table grid, phrase recognition or sampling of arbitrary offsets.
    """
    limits = [(lo[a] + margin - min(box[0][a] for box in bounds),
               hi[a] - margin - max(box[1][a] for box in bounds)) for a in (0, 1)]
    if any(left > right for left, right in limits):
        return None
    (xmin, xmax), (ymin, ymax) = limits
    xs = {min(xmax, max(xmin, 0.0))}
    forbidden = set()
    for _, low, high in obstacles:
        for b0, b1 in bounds:
            if b0[2] >= high[2] or b1[2] <= low[2]:
                continue
            x0, x1 = low[0] - clearance - b1[0], high[0] + clearance - b0[0]
            y0, y1 = low[1] - clearance - b1[1], high[1] + clearance - b0[1]
            if x1 <= xmin or x0 >= xmax or y1 <= ymin or y0 >= ymax:
                continue
            forbidden.add((y0, y1, x0, x1))
            xs.update(x for x in (x0, x1) if xmin <= x <= xmax)
    ordered = sorted(forbidden)
    best = None
    for dx in sorted(xs, key=lambda x: (abs(x), x)):
        if best is not None and dx * dx > best[0]:
            break
        dy = _nearest_y(((a, b) for a, b, x0, x1 in ordered if x0 < dx < x1), ymin, ymax)
        if dy is not None:
            candidate = (dx * dx + dy * dy, dx, dy)
            if best is None or candidate < best:
                best = candidate
    return best[1:] if best else None
