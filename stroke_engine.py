#!/usr/bin/env python3
"""Editable-stroke tracing engine (pure stdlib Python, no numpy/PIL).

Main engine is Python: ink masks in -> Zhang-Suen centerline thinning ->
skeleton graph walk -> RDP simplify -> Chaikin smoothing -> SVG paths with
stroke + stroke-width and fill="none", so line width/colour stay editable
in Illustrator. The browser only decodes the image and classifies pixels
into ink masks; all tracing happens here.
"""
import base64
import math
from collections import deque

DIRS = [(-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1)]


def mask_from_b64(data_b64, w, h):
    raw = base64.b64decode(data_b64)
    pts = set()
    for i in range(w * h):
        if i >> 3 < len(raw) and (raw[i >> 3] >> (i & 7)) & 1:
            pts.add(i)
    return pts


def _neighbours(p, w, pts):
    y, x = divmod(p, w)
    out = []
    for dy, dx in DIRS:
        ny, nx = y + dy, x + dx
        if nx < 0 or nx >= w or ny < 0:
            continue
        q = ny * w + nx
        if q in pts:
            out.append(q)
    return out


def zhang_suen(pts, w, h):
    """Thin a set of ink pixel indices to a 1px centerline skeleton."""
    pts = set(pts)
    changed = True
    while changed:
        changed = False
        for step in (0, 1):
            remove = []
            for p in pts:
                y, x = divmod(p, w)
                if x == 0 or x == w - 1 or y == 0 or y == h - 1:
                    continue
                # P2..P9 clockwise from north
                nb = [ (y-1)*w+x, (y-1)*w+x+1, y*w+x+1, (y+1)*w+x+1,
                       (y+1)*w+x, (y+1)*w+x-1, y*w+x-1, (y-1)*w+x-1 ]
                vals = [1 if q in pts else 0 for q in nb]
                n = sum(vals)
                if n < 2 or n > 6:
                    continue
                trans = sum(1 for i in range(8)
                            if vals[i] == 0 and vals[(i + 1) % 8] == 1)
                if trans != 1:
                    continue
                p2, p3, p4, p5, p6, p7, p8, p9 = vals
                if step == 0:
                    if p2 * p4 * p6 or p4 * p6 * p8:
                        continue
                else:
                    if p2 * p4 * p8 or p2 * p6 * p8:
                        continue
                remove.append(p)
            if remove:
                pts.difference_update(remove)
                changed = True
    return pts


def distance_map(pts, w, h):
    """Approx distance to background for each ink pixel (BFS from edge)."""
    dist = {}
    dq = deque()
    for p in pts:
        y, x = divmod(p, w)
        edge = False
        for dy, dx in DIRS:
            ny, nx = y + dy, x + dx
            if nx < 0 or nx >= w or ny < 0 or ny >= h or (ny * w + nx) not in pts:
                edge = True
                break
        if edge:
            dist[p] = 1.0
            dq.append(p)
    while dq:
        p = dq.popleft()
        y, x = divmod(p, w)
        for dy, dx in DIRS:
            ny, nx = y + dy, x + dx
            if nx < 0 or nx >= w or ny < 0 or ny >= h:
                continue
            q = ny * w + nx
            if q in pts and q not in dist:
                dist[q] = dist[p] + (1.4142 if dy and dx else 1.0)
                dq.append(q)
    return dist


def skeleton_paths(skel, w, h):
    nbrs = {}
    for p in skel:
        y, x = divmod(p, w)
        ns = []
        for dy, dx in DIRS:
            ny, nx = y + dy, x + dx
            if nx < 0 or nx >= w or ny < 0 or ny >= h:
                continue
            q = ny * w + nx
            if q not in skel:
                continue
            # diagonal is redundant if a bridging orthogonal pixel exists
            if dy and dx and ((y + dy) * w + x in skel or y * w + x + dx in skel):
                continue
            ns.append(q)
        nbrs[p] = ns
    nodes = {p for p, ns in nbrs.items() if len(ns) != 2}
    used = set()
    paths = []

    def walk(start, nxt):
        path = [start, nxt]
        used.add((start, nxt)); used.add((nxt, start))
        prev, cur = start, nxt
        while cur not in nodes:
            cand = [q for q in nbrs[cur] if q != prev]
            if not cand:
                break
            q = cand[0]
            if (cur, q) in used:
                break
            used.add((cur, q)); used.add((q, cur))
            path.append(q); prev, cur = cur, q
        return path

    for n in nodes:
        for q in nbrs[n]:
            if (n, q) not in used:
                paths.append(walk(n, q))
    for p in skel:
        for q in nbrs[p]:
            if (p, q) not in used:
                path = walk(p, q)
                paths.append(path + [path[0]])
    covered = set()
    for path in paths:
        covered.update(path)
    for p in skel - covered:
        paths.append([p])
    return paths


def _rdp(points, eps):
    if len(points) <= 2:
        return points
    ax, ay = points[0]; bx, by = points[-1]
    dx, dy = bx - ax, by - ay
    length = math.hypot(dx, dy)
    dmax, idx = 0.0, 0
    for i in range(1, len(points) - 1):
        px, py = points[i]
        if length:
            d = abs(dx * (ay - py) - dy * (ax - px)) / length
        else:
            d = math.hypot(px - ax, py - ay)
        if d > dmax:
            dmax, idx = d, i
    if dmax > eps:
        return _rdp(points[:idx + 1], eps)[:-1] + _rdp(points[idx:], eps)
    return [points[0], points[-1]]


def _chaikin(points, passes=2):
    for _ in range(passes):
        if len(points) < 3:
            break
        out = [points[0]]
        for i in range(len(points) - 1):
            (x1, y1), (x2, y2) = points[i], points[i + 1]
            out.append((x1 * .75 + x2 * .25, y1 * .75 + y2 * .25))
            out.append((x1 * .25 + x2 * .75, y1 * .25 + y2 * .75))
        out.append(points[-1])
        points = out
    return points


def trace_layers(w, h, layers):
    """layers: [(ink_pixel_set, '#rrggbb')]. Returns (svg, path_count)."""
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
             f'width="{w}" height="{h}">']
    total = 0
    for pts, color in layers:
        if len(pts) < 20:
            continue
        dist = distance_map(pts, w, h)
        skel = zhang_suen(pts, w, h)
        out = []
        for path in skeleton_paths(skel, w, h):
            if len(path) == 1:
                p = path[0]
                y, x = divmod(p, w)
                wdt = max(2.0, 2 * dist.get(p, 1.0))
                out.append(f'<path stroke-width="{wdt:.1f}" '
                           f'd="M{x:.1f} {y:.1f}h0.1"/>')
                continue
            widths = sorted(2 * dist.get(p, 1.0) for p in path)
            med_w = widths[len(widths) // 2]
            length = 0.0
            xy = []
            for p in path:
                y, x = divmod(p, w)
                xy.append((float(x), float(y)))
            for i in range(len(xy) - 1):
                length += math.hypot(xy[i + 1][0] - xy[i][0],
                                     xy[i + 1][1] - xy[i][1])
            # prune tiny skeleton hairs only
            if length < med_w * 0.45 and len(path) < 6:
                continue
            xy = _chaikin(_rdp(xy, 1.1), 2)
            d = 'M' + 'L'.join(f'{x:.1f} {y:.1f}' for x, y in xy)
            out.append(f'<path stroke-width="{max(1.2, med_w):.1f}" d="{d}"/>')
        if out:
            total += len(out)
            parts.append(f'<g fill="none" stroke="{color}" '
                         f'stroke-linecap="round" stroke-linejoin="round">'
                         + ''.join(out) + '</g>')
    parts.append('</svg>')
    return '\n'.join(parts), total
