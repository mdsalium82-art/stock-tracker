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
    # corner-preserving: sharp turns (square icon corners) stay sharp
    for _ in range(passes):
        if len(points) < 3:
            break
        corners = set()
        for i in range(1, len(points) - 1):
            ax, ay = points[i][0] - points[i-1][0], points[i][1] - points[i-1][1]
            bx, by = points[i+1][0] - points[i][0], points[i+1][1] - points[i][1]
            la, lb = math.hypot(ax, ay), math.hypot(bx, by)
            if la and lb and (ax*bx + ay*by) / (la*lb) < 0.35:
                corners.add(i)
        out = [points[0]]
        for i in range(len(points) - 1):
            (x1, y1), (x2, y2) = points[i], points[i + 1]
            if i in corners:
                out.append((x1, y1))
            else:
                out.append((x1 * .75 + x2 * .25, y1 * .75 + y2 * .25))
            if (i + 1) in corners:
                out.append((x2, y2))
            else:
                out.append((x1 * .25 + x2 * .75, y1 * .25 + y2 * .75))
        out.append(points[-1])
        points = out
    return points


def _fit_ellipse(xy):
    """Perfect circle/ellipse fit for a closed loop, else None.

    Shape-aware like Illustrator shape layers: a near-circular closed
    loop becomes a true arc path instead of a wobbly polygon. Squares
    and gears are rejected by radius variance.
    """
    if len(xy) < 12:
        return None
    xs=[q[0] for q in xy]; ys=[q[1] for q in xy]
    bw=max(xs)-min(xs); bh=max(ys)-min(ys)
    if bw < 8 or bh < 8 or not (0.45 <= bw/max(bh,1) <= 2.2):
        return None
    cx=(max(xs)+min(xs))/2; cy=(max(ys)+min(ys))/2
    rx,ry=bw/2,bh/2
    errs=[]; angs=[]
    for x,y in xy:
        v=((x-cx)/rx)**2+((y-cy)/ry)**2
        errs.append(abs(math.sqrt(v)-1.0))
        angs.append(math.atan2(y-cy,x-cx))
    if sum(errs)/len(errs) > 0.045 or max(errs) > 0.14:
        return None
    angs.sort()
    gaps=[angs[i+1]-angs[i] for i in range(len(angs)-1)]+[angs[0]+2*math.pi-angs[-1]]
    if max(gaps) > 1.15:  # not a full loop (arc only)
        return None
    return cx,cy,rx,ry


def _ellipse_d(fit):
    # NOTE: SVG arc endpoints are ABSOLUTE coordinates. Writing the
    # diameter (2*rx, 0) here sent the arc to near the canvas origin,
    # painting a huge black triangle across the result (2027-01-01 bug).
    cx,cy,rx,ry=fit
    return (f"M{cx-rx:.1f} {cy:.1f}A{rx:.1f} {ry:.1f} 0 1 0 {cx+rx:.1f} {cy:.1f}"
            f"A{rx:.1f} {ry:.1f} 0 1 0 {cx-rx:.1f} {cy:.1f}Z")


def _straight(xy):
    """Endpoints if segment is straight (max deviation <=1px), else None."""
    if len(xy) < 3:
        return None
    (ax,ay),(bx,by)=xy[0],xy[-1]
    dx,dy=bx-ax,by-ay; L=math.hypot(dx,dy)
    if L < 8:
        return None
    dev=max(abs(dx*(ay-y)-dy*(ax-x))/L for x,y in xy)
    if dev > 1.05:
        return None
    if abs(dy) <= 1.5: by=ay
    if abs(dx) <= 1.5: bx=ax
    return [(ax,ay),(bx,by)]


def trace_layers(w, h, layers):
    """layers: [(ink_pixel_set, '#rrggbb')]. Returns (svg, path_count).

    Auto hybrid: the tool itself decides per segment — thin elongated
    parts become editable centerline strokes; thick/blob parts become
    exact filled outline paths (preserving small detail and white
    negative spaces). No user choice needed.
    """
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
             f'width="{w}" height="{h}">']
    total = 0
    for pts, color in layers:
        if len(pts) < 20:
            continue
        dist = distance_map(pts, w, h)
        skel = zhang_suen(pts, w, h)
        segs = []
        for path in skeleton_paths(skel, w, h):
            widths = sorted(max(1.0, 2 * dist.get(p, 1.0) - 1.0) for p in path)
            med_w = widths[len(widths) // 2]
            xy = []
            for p in path:
                y, x = divmod(p, w)
                xy.append((float(x), float(y)))
            length = sum(math.hypot(xy[i + 1][0] - xy[i][0],
                                    xy[i + 1][1] - xy[i][1])
                         for i in range(len(xy) - 1))
            xs = [q[0] for q in xy]; ys = [q[1] for q in xy]
            segs.append({"path": path, "xy": xy, "w": med_w,
                         "len": length, "maxw": widths[-1],
                         "bw": max(xs) - min(xs), "bh": max(ys) - min(ys)})
        if not segs:
            continue
        # typical line width: length-weighted 40th percentile of seg widths
        order = sorted(segs, key=lambda s: s["w"])
        tot_len = sum(max(s["len"], 1.0) for s in order)
        acc, baseline = 0.0, order[-1]["w"]
        for s in order:
            acc += max(s["len"], 1.0)
            if acc >= 0.40 * tot_len:
                baseline = s["w"]
                break
        thick = max(1.9 * baseline, baseline + 8.0)
        # connected components: a mostly-filled component (avg width well
        # above line width) is traced as exact fill as a whole, so small
        # filled icons/details never melt into thick strokes
        comp = {}
        comps = []
        for p0 in pts:
            if p0 in comp:
                continue
            cid = len(comps)
            stack, area = [p0], 0
            comp[p0] = cid
            minx = maxx = p0 % w; miny = maxy = p0 // w
            while stack:
                q = stack.pop(); area += 1
                qy, qx = divmod(q, w)
                minx = min(minx, qx); maxx = max(maxx, qx)
                miny = min(miny, qy); maxy = max(maxy, qy)
                for dy, dx in DIRS:
                    ny, nx = qy + dy, qx + dx
                    if 0 <= nx < w and 0 <= ny < h:
                        r = ny * w + nx
                        if r in pts and r not in comp:
                            comp[r] = cid; stack.append(r)
            comps.append({"area": area, "skellen": 0.0,
                          "bw": maxx - minx, "bh": maxy - miny})
        for s in segs:
            s["cid"] = comp.get(s["path"][0], -1)
            if s["cid"] >= 0:
                comps[s["cid"]]["skellen"] += max(s["len"], 1.0)
        for c in comps:
            avg_w = c["area"] / max(c["skellen"], 1.0)
            c["fill_all"] = (
                avg_w > 1.55 * baseline
                or (avg_w > 1.18 * baseline
                    and max(c["bw"], c["bh"]) < 12 * baseline))
        for s in segs:
            s["shape"] = _fit_ellipse(s["xy"]) if (
                len(s["xy"]) > 12 and math.hypot(
                    s["xy"][0][0]-s["xy"][-1][0],
                    s["xy"][0][1]-s["xy"][-1][1]) <= 2.5) else None
            blob = (s["w"] > 1.12 * baseline and s["w"] > baseline + 2.0
                    and s["len"] < 3.2 * s["w"])
            closed = (len(s["xy"]) > 3
                      and math.hypot(s["xy"][0][0] - s["xy"][-1][0],
                                     s["xy"][0][1] - s["xy"][-1][1]) <= 2.0
                      and max(s["bw"], s["bh"]) < 8 * s["w"])
            s["fill"] = (s["w"] > thick or blob or closed
                         or len(s["path"]) == 1
                         or (s["cid"] >= 0 and comps[s["cid"]]["fill_all"]))
            if s["shape"] and s["w"] <= thick:
                s["fill"] = False  # perfect circle ring = editable stroke
            # tiny skeleton hair on a thick body: drop, fill covers it
            s["drop"] = (not s["fill"] and s["len"] < s["w"] * 0.45
                         and len(s["path"]) < 6)
        seg_of = {}
        for i, s in enumerate(segs):
            for p in s["path"]:
                seg_of.setdefault(p, i)
        label = _assign_regions(pts, skel, seg_of, w, h)
        fill_region = {p for p, i in label.items() if segs[i]["fill"]}
        # ink not reached by any skeleton segment: keep as fill, never lose
        fill_region |= {p for p in pts if p not in label}
        out = []
        if fill_region:
            d = ""
            for lp in _contour_loops(fill_region, w, h):
                fit = _fit_ellipse([(float(x), float(y)) for x, y in lp])
                if fit:
                    d += _ellipse_d(fit)  # perfect circle/ellipse cut
                    continue
                lp = _simplify_loop(lp, eps=0.8)
                if len(lp) >= 3:
                    d += ("M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in lp)
                          + "Z")
            if d:
                out.append(f'<path fill="{color}" fill-rule="evenodd" '
                           f'stroke="none" d="{d}"/>')
        stroke_out = []
        for s in segs:
            if s["fill"] or s["drop"]:
                continue
            if s.get("shape"):
                d = _ellipse_d(s["shape"])[:-1]  # open arc pair, stroke
                stroke_out.append(
                    f'<path stroke-width="{max(1.2, s["w"]):.1f}" d="{d}"/>')
                continue
            xy = _straight(s["xy"]) or _chaikin(_rdp(s["xy"], 1.1), 2)
            d = "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in xy)
            if len(xy) == 1:
                d += "h0.1"
            stroke_out.append(
                f'<path stroke-width="{max(1.2, s["w"]):.1f}" d="{d}"/>')
        if stroke_out:
            out.append(f'<g fill="none" stroke="{color}" '
                       f'stroke-linecap="round" stroke-linejoin="round">'
                       + "".join(stroke_out) + "</g>")
        total += len(stroke_out) + (1 if fill_region else 0)
        parts.extend(out)
    parts.append("</svg>")
    return "\n".join(parts), total


def _contour_loops(region, w, h):
    """Boundary loops (crack following) of a pixel set. Interior on right."""
    edges = {}
    def add(a, b):
        edges.setdefault(a, []).append(b)
    for p in region:
        y, x = divmod(p, w)
        if y == 0 or (p - w) not in region:
            add((x, y), (x + 1, y))            # top, eastward
        if y == h - 1 or (p + w) not in region:
            add((x + 1, y + 1), (x, y + 1))    # bottom, westward
        if x == 0 or (p - 1) not in region:
            add((x, y + 1), (x, y))            # left, northward
        if x == w - 1 or (p + 1) not in region:
            add((x + 1, y), (x + 1, y + 1))    # right, southward
    loops = []
    # direction index: 0=E 1=S 2=W 3=N (y down)
    def dir_of(a, b):
        if b[0] > a[0]: return 0
        if b[1] > a[1]: return 1
        if b[0] < a[0]: return 2
        return 3
    while edges:
        start = next(iter(edges))
        loop = [start]
        cur = start
        prev_dir = None
        while True:
            outs = edges.get(cur)
            if not outs:
                break
            if prev_dir is None or len(outs) == 1:
                nxt = outs.pop()
            else:
                # prefer right turn, then straight, then left, then back
                pref = [(prev_dir + 1) % 4, prev_dir,
                        (prev_dir + 3) % 4, (prev_dir + 2) % 4]
                nxt = None
                for pd in pref:
                    for cand in outs:
                        if dir_of(cur, cand) == pd:
                            nxt = cand
                            break
                    if nxt is not None:
                        break
                outs.remove(nxt)
            if not outs:
                edges.pop(cur, None)
            prev_dir = dir_of(cur, nxt)
            cur = nxt
            if cur == start:
                break
            loop.append(cur)
            if len(loop) > 4 * len(region) + 10:
                break
        if len(loop) >= 4:
            loops.append(loop)
    return loops


def _simplify_loop(loop, eps=1.0):
    # drop collinear points
    pts = []
    n = len(loop)
    for i in range(n):
        ax, ay = loop[i - 1]; bx, by = loop[i]; cx, cy = loop[(i + 1) % n]
        if (bx - ax) * (cy - by) != (by - ay) * (cx - bx):
            pts.append((float(bx), float(by)))
    if len(pts) < 4:
        return pts
    # RDP on closed loop: split at farthest pair approx via two halves
    half = len(pts) // 2
    a = _rdp(pts[:half + 1], eps)
    b = _rdp(pts[half:] + [pts[0]], eps)
    out = a[:-1] + b[:-1]
    return out if len(out) >= 3 else pts


def _assign_regions(pts, skel, seg_of, w, h):
    """Each ink pixel -> nearest skeleton segment (multi-source BFS)."""
    label = {}
    dq = deque()
    for p in skel:
        if p in seg_of:
            label[p] = seg_of[p]
            dq.append(p)
    while dq:
        p = dq.popleft()
        y, x = divmod(p, w)
        for dy, dx in DIRS:
            ny, nx = y + dy, x + dx
            if nx < 0 or nx >= w or ny < 0 or ny >= h:
                continue
            q = ny * w + nx
            if q in pts and q not in label:
                label[q] = label[p]
                dq.append(q)
    return label
