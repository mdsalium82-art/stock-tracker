#!/usr/bin/env python3
"""Editable-stroke tracing engine (pure stdlib Python, no numpy/PIL).

Main engine is Python: ink masks in -> Zhang-Suen centerline thinning ->
skeleton graph walk -> RDP simplify -> Chaikin smoothing -> SVG paths with
stroke + stroke-width and fill="none", so line width/colour stay editable
in Illustrator. The browser only decodes the image and classifies pixels
into ink masks; all tracing happens here.
"""
import base64
import heapq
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
    """Distance to background for each ink pixel (chamfer Dijkstra).

    Plain BFS by hop count overestimates: a diagonal hop covers more
    ground, so first arrival is often via a longer chamfer path and
    line widths read ~25% too thick (12px document line read 15px,
    making the page fold look fat). Dijkstra on 1 / 1.4142 weights
    gives the true chamfer distance.
    """
    dist = {}
    heap = []
    for p in pts:
        y, x = divmod(p, w)
        for dy, dx in DIRS:
            ny, nx = y + dy, x + dx
            if nx < 0 or nx >= w or ny < 0 or ny >= h or (ny * w + nx) not in pts:
                dist[p] = 1.0
                heap.append((1.0, p))
                break
    heapq.heapify(heap)
    while heap:
        d, p = heapq.heappop(heap)
        if d > dist.get(p, 1e18):
            continue
        y, x = divmod(p, w)
        for dy, dx in DIRS:
            ny, nx = y + dy, x + dx
            if nx < 0 or nx >= w or ny < 0 or ny >= h:
                continue
            q = ny * w + nx
            if q in pts:
                nd = d + (1.4142 if dy and dx else 1.0)
                if nd < dist.get(q, 1e18):
                    dist[q] = nd
                    heapq.heappush(heap, (nd, q))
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
            if la and lb and (ax*bx + ay*by) / (la*lb) < 0.65:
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


def _corner_indices(pts, cos_max=0.7, win=8):
    """Sharp-turn points (page-fold corner, square corners): smoothing
    must not round across them or straight diagonals bow and fold
    corners melt into blobs."""
    corners = set()
    n = len(pts)
    for i in range(1, n - 1):
        a = pts[max(0, i - win)]; c = pts[i]; b = pts[min(n - 1, i + win)]
        ax, ay = c[0] - a[0], c[1] - a[1]
        bx, by = b[0] - c[0], b[1] - c[1]
        la, lb = math.hypot(ax, ay), math.hypot(bx, by)
        if la > 3 and lb > 3 and (ax*bx + ay*by) / (la*lb) < cos_max:
            corners.add(i)
    # keep only the sharpest point of each cluster
    keep = set()
    for i in sorted(corners):
        if any(abs(i - j) <= 12 for j in keep):
            continue
        keep.add(i)
    return keep


def _smooth_xy(xy, passes=2):
    """Gaussian-ish smoothing of skeleton points (kills pixel wobble),
    endpoints fixed so lines never break away from junctions.
    Sharp corners are split points: each side smooths separately and
    the corner point itself stays exact, so a page-fold diagonal
    stays straight and its corner stays sharp."""
    corners = _corner_indices(xy)
    if corners:
        bounds = [0] + sorted(corners) + [len(xy) - 1]
        out = []
        for k in range(len(bounds) - 1):
            piece = _smooth_xy(xy[bounds[k]:bounds[k + 1] + 1], passes)
            out.extend(piece if not out else piece[1:])
        return out
    pts = list(xy)
    for _ in range(passes):
        if len(pts) < 5:
            break
        out = [pts[0]]
        for i in range(1, len(pts) - 1):
            a = pts[max(0, i - 2)]; b = pts[i - 1]; c = pts[i]
            d = pts[i + 1]; e = pts[min(len(pts) - 1, i + 2)]
            out.append(((a[0] + 2*b[0] + 3*c[0] + 2*d[0] + e[0]) / 9,
                        (a[1] + 2*b[1] + 3*c[1] + 2*d[1] + e[1]) / 9))
        out.append(pts[-1])
        pts = out
    return pts


def _fit_arc(xy):
    """Partial circular arc fit (e.g. refresh ring) -> SVG arc or None.

    Algebraic (Kasa) circle fit; accepted only when radial error is
    tiny, the angular span is real (>50 deg) and radius is sane, so
    straight/curvy lines are never forced into circles.
    """
    if len(xy) < 18:
        return None
    n = len(xy)
    sx = sum(p[0] for p in xy); sy = sum(p[1] for p in xy)
    mx, my = sx / n, sy / n
    suu = svv = suv = suuu = svvv = suvv = svuu = 0.0
    for x, y in xy:
        u, v = x - mx, y - my
        suu += u*u; svv += v*v; suv += u*v
        suuu += u**3; svvv += v**3; suvv += u*v*v; svuu += v*u*u
    det = 2 * (suu * svv - suv * suv)
    if abs(det) < 1e-6:
        return None
    uc = (svv * (suuu + suvv) - suv * (svvv + svuu)) / det
    vc = (suu * (svvv + svuu) - suv * (suuu + suvv)) / det
    cx, cy = mx + uc, my + vc
    r = math.sqrt(uc*uc + vc*vc + (suu + svv) / n)
    xs = [p[0] for p in xy]; ys = [p[1] for p in xy]
    span_box = max(max(xs)-min(xs), max(ys)-min(ys))
    if r < 9 or r > 1.5 * max(span_box, 1):
        return None
    errs = [abs(math.hypot(x-cx, y-cy) - r) for x, y in xy]
    if sum(errs)/n > max(0.7, 0.018*r):
        return None
    if max(errs) > max(1.8, 0.05*r):
        # Flat-cut arc ends (target inner ring): the skeleton turns
        # inward at the cut, so a few END points sit off the circle
        # while the arc body is exact. Accept only that pattern.
        bad = [i for i, e in enumerate(errs) if e > max(1.8, 0.05*r)]
        edge = max(4, int(0.05 * n))
        if len(bad) > 0.04 * n or any(edge <= i < n - edge for i in bad):
            return None
    angs = [math.atan2(y-cy, x-cx) for x, y in xy]
    total = 0.0
    for i in range(1, n):
        d = angs[i] - angs[i-1]
        while d > math.pi: d -= 2*math.pi
        while d < -math.pi: d += 2*math.pi
        total += d
    if abs(total) < 1.6:  # < ~50 degrees: not a real arc
        return None
    # endpoints snapped onto the perfect circle
    a0, a1 = angs[0], angs[0] + total
    p0 = (cx + r*math.cos(a0), cy + r*math.sin(a0))
    p1 = (cx + r*math.cos(a1), cy + r*math.sin(a1))
    large = 1 if abs(total) > math.pi else 0
    sweep = 1 if total > 0 else 0
    return (f"M{p0[0]:.1f} {p0[1]:.1f}A{r:.1f} {r:.1f} 0 {large} {sweep} "
            f"{p1[0]:.1f} {p1[1]:.1f}")


def _smooth_loop(pts, passes=2):
    """Closed-loop Chaikin with light weights (less shrink) and sharp
    corners preserved, so fill edges curve instead of polygon wobble
    while arrow tips / square corners stay sharp."""
    for _ in range(passes):
        n = len(pts)
        if n < 6:
            break
        corners = set()
        for i in range(n):
            ax, ay = pts[i][0]-pts[i-1][0], pts[i][1]-pts[i-1][1]
            bx, by = pts[(i+1) % n][0]-pts[i][0], pts[(i+1) % n][1]-pts[i][1]
            la, lb = math.hypot(ax, ay), math.hypot(bx, by)
            if la and lb and (ax*bx+ay*by)/(la*lb) < 0.72:
                corners.add(i)
        out = []
        for i in range(n):
            x1, y1 = pts[i]; x2, y2 = pts[(i+1) % n]
            out.append((x1, y1) if i in corners else
                       (x1*.85+x2*.15, y1*.85+y2*.15))
            out.append((x2, y2) if (i+1) % n in corners else
                       (x1*.15+x2*.85, y1*.15+y2*.85))
        pts = out
    return pts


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
        # Page-fold diagonal: skeleton bows near the junction with the
        # top edge (deviation up to ~7% of length) but the intended
        # shape is one straight diagonal. Snap long, monotonic,
        # clearly-diagonal segments to the straight endpoint line.
        ang = abs(math.degrees(math.atan2(dy, dx))) % 90
        proj = [((x-ax)*dx + (y-ay)*dy) / L for x, y in xy]
        mono = sum(1 for i in range(1, len(proj))
                   if proj[i] >= proj[i-1] - 0.5)
        signed = [(dx*(ay-y) - dy*(ax-x)) / L for x, y in xy]
        pos = sum(1 for s in signed if s > 1.0)
        neg = sum(1 for s in signed if s < -1.0)
        one_side = min(pos, neg) <= 0.05 * len(signed)  # bow, not zigzag
        if not (L >= 35 and dev <= 0.09 * L and 18 <= ang <= 72
                and mono >= 0.92 * (len(proj) - 1) and one_side):
            return None
    if abs(dy) <= 1.5: by=ay
    if abs(dx) <= 1.5: bx=ax
    return [(ax,ay),(bx,by)]


def _sharpen_corners(xy):
    """L-shaped segment (page-fold inner edge: vertical then
    horizontal) whose skeleton corner is rounded: replace the
    rounded corner with the intersection of the two straight
    sides, so the fold corner is sharp like the original.
    Returns None when the segment is not two straight sides."""
    corners = sorted(_corner_indices(xy, cos_max=0.7, win=8))
    if len(corners) != 1:
        return None
    i = corners[0]
    if i < 12 or len(xy) - i < 12:
        return None
    left, right = xy[:i + 1], xy[i:]
    def side_dev(piece, from_start):
        # fit the straight part away from the rounded corner
        k = max(8, int(len(piece) * 0.65))
        fit = piece[:k] if from_start else piece[-k:]
        (ax, ay), (bx, by) = fit[0], fit[-1]
        dx, dy = bx - ax, by - ay
        L = math.hypot(dx, dy)
        if L < 18:
            return None
        dev = max(abs(dx*(ay-y) - dy*(ax-x)) / L for x, y in fit)
        return (ax, ay, dx / L, dy / L) if dev <= 2.2 else None
    a = side_dev(left, True); b = side_dev(right, False)
    if not a or not b:
        return None
    # intersect line a with line b
    den = a[2] * b[3] - a[3] * b[2]
    if abs(den) < 0.35:
        return None
    t = ((b[0] - a[0]) * b[3] - (b[1] - a[1]) * b[2]) / den
    ix, iy = a[0] + t * a[2], a[1] + t * a[3]
    if math.hypot(ix - xy[i][0], iy - xy[i][1]) > 14:
        return None
    return [xy[0], (ix, iy), xy[-1]]


def _loop_area(lp):
    return abs(sum(lp[i][0]*lp[(i+1) % len(lp)][1]
                   - lp[(i+1) % len(lp)][0]*lp[i][1]
                   for i in range(len(lp)))) / 2


def _poly_d(v):
    return "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in v) + "Z"


def _circle_fit(points):
    """Kasa algebraic circle fit -> (cx, cy, r) or None."""
    n = len(points)
    if n < 12:
        return None
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    suu = svv = suv = suuu = svvv = suvv = svuu = 0.0
    for x, y in points:
        u, v = x - mx, y - my
        suu += u*u; svv += v*v; suv += u*v
        suuu += u**3; svvv += v**3; suvv += u*v*v; svuu += v*u*u
    det = 2 * (suu * svv - suv * suv)
    if abs(det) < 1e-6:
        return None
    uc = (svv * (suuu + suvv) - suv * (svvv + svuu)) / det
    vc = (suu * (svvv + svuu) - suv * (suuu + suvv)) / det
    cx, cy = mx + uc, my + vc
    r = math.sqrt(max(uc*uc + vc*vc + (suu + svv) / n, 0.0))
    return cx, cy, r


def _sector_d(lp, bw, bh, area):
    """Pie/sector: perfect circle arc + two straight radial cuts.

    Covers the 270-degree pie body (concave centre corner) and the
    separated quarter slice (convex centre corner) alike: candidate
    centres are simplified-loop vertices and the bbox centre; arc
    points must sit on one circle, non-arc points on the two radial
    edge lines, and sector area must match the contour area. Radial
    cuts near horizontal/vertical snap to exactly horizontal/vertical
    (pie-chart quarter cuts), so the white L gap stays clean.
    """
    if not (0.72 <= bw / max(bh, 1) <= 1.4) or area <= 0:
        return None
    diag = math.hypot(bw, bh)
    xs = [p[0] for p in lp]; ys = [p[1] for p in lp]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    simp = _simplify_loop(lp, eps=max(1.6, 0.03 * diag))
    cands = list(simp) + [((x0 + x1) / 2, (y0 + y1) / 2)]
    best = None
    for ccx, ccy in cands:
        if not (x0 - 0.15*bw <= ccx <= x1 + 0.15*bw
                and y0 - 0.15*bh <= ccy <= y1 + 0.15*bh):
            continue
        dists = [math.hypot(p[0]-ccx, p[1]-ccy) for p in lp]
        rmax = max(dists)
        if rmax < 14:
            continue
        arc = [p for p, d in zip(lp, dists) if d > 0.90 * rmax]
        if len(arc) < 0.22 * len(lp) or len(arc) < 16:
            continue
        fit = _circle_fit(arc)
        if not fit:
            continue
        cx, cy, r = fit
        if abs(cx-ccx) > 0.12*rmax or abs(cy-ccy) > 0.12*rmax:
            continue
        if not (0.88 * rmax <= r <= 1.05 * rmax):
            continue
        errs = sorted(abs(math.hypot(p[0]-cx, p[1]-cy) - r) for p in arc)
        # p95, not max: radial-edge points near the arc ends are in the
        # arc set and sit a few px inside the circle
        if (sum(errs)/len(errs) > max(1.0, 0.025*r)
                or errs[int(0.95*(len(errs)-1))] > max(2.0, 0.05*r)):
            continue
        angs = sorted(math.atan2(p[1]-cy, p[0]-cx) for p in arc)
        gaps = [(angs[i+1]-angs[i], i) for i in range(len(angs)-1)]
        gaps.append((angs[0]+2*math.pi-angs[-1], len(angs)-1))
        gap, gi = max(gaps)
        span = 2*math.pi - gap
        if not (0.9 <= span <= 5.6):  # ~52..320 degrees, not a full disc
            continue
        if abs(0.5*r*r*span - area) > 0.10 * area:
            continue
        a0 = angs[(gi+1) % len(angs)]
        a1 = a0 + span
        # non-arc points must lie near the two radial cut lines
        def line_dev(p, a):
            return abs((p[0]-cx)*math.sin(a) - (p[1]-cy)*math.cos(a))
        bad = 0; nonarc = 0
        for p, d in zip(lp, dists):
            if math.hypot(p[0]-cx, p[1]-cy) > 0.90 * r:
                continue
            nonarc += 1
            if min(line_dev(p, a0), line_dev(p, a1)) > max(2.2, 0.045*r):
                bad += 1
        if nonarc and bad > 0.18 * nonarc:
            continue
        score = sum(errs)/len(errs) + (bad / max(nonarc, 1)) * r
        if best is None or score < best[0]:
            best = (score, cx, cy, r, a0, a1)
    if not best:
        return None
    _, cx, cy, r, a0, a1 = best
    # snap radial cuts to horizontal/vertical when close (quarter pie)
    def snap(a):
        k = round(a / (math.pi/2)) * (math.pi/2)
        return k if abs(a-k) < 0.10 else a
    a0s, a1s = snap(a0), snap(a1)
    if a1s > a0s + 0.5:
        a0, a1 = a0s, a1s
    span = a1 - a0
    p0 = (cx + r*math.cos(a0), cy + r*math.sin(a0))
    p1 = (cx + r*math.cos(a1), cy + r*math.sin(a1))
    large = 1 if span > math.pi else 0
    return (f"M{cx:.1f} {cy:.1f}L{p0[0]:.1f} {p0[1]:.1f}"
            f"A{r:.1f} {r:.1f} 0 {large} 1 {p1[0]:.1f} {p1[1]:.1f}Z")


def _basic_shape_d(lp):
    """Basic-shape library (user's 25-shape sheet): if a fill contour
    closely matches a known geometric shape, emit the PERFECT version
    (regular polygon, rectangle, star, plus, arrow, semicircle, pie,
    heart...). Strict fit checks; anything not close returns None and
    the normal smoothed contour is kept. Circle/ellipse/ring are
    handled by _fit_ellipse before this is called.
    """
    if len(lp) < 24:
        return None
    xs = [p[0] for p in lp]; ys = [p[1] for p in lp]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    bw, bh = x1 - x0, y1 - y0
    if bw < 16 or bh < 10:
        return None
    diag = math.hypot(bw, bh)
    area = abs(sum(lp[i][0]*lp[(i+1) % len(lp)][1]
                   - lp[(i+1) % len(lp)][0]*lp[i][1]
                   for i in range(len(lp)))) / 2
    # --- semicircle: flat diameter + half circle
    if 1.65 <= bw / max(bh, 1) <= 2.35:
        for flat_y, sweep in ((y1, 1), (y0, 0)):
            near = sum(1 for p in lp if abs(p[1]-flat_y) <= 1.5)
            cx, r = (x0+x1)/2, bw/2
            errs = [abs(math.hypot(p[0]-cx, p[1]-flat_y)-r)
                    for p in lp if abs(p[1]-flat_y) > 2]
            if near > 0.25*bw and errs and sum(errs)/len(errs) < 0.03*r:
                return (f"M{x0:.1f} {flat_y:.1f}A{r:.1f} {r:.1f} 0 0 {sweep} "
                        f"{x1:.1f} {flat_y:.1f}Z")
    # --- pie/sector: perfect circle + straight radial cuts
    sector = _sector_d(lp, bw, bh, area)
    if sector:
        return sector
    # --- polygon family: triangle..decagon, quad types, star, plus, arrow
    v = []
    for _f in (0.022, 0.035, 0.05, 0.07, 0.09):
        cand = _simplify_loop(lp, eps=max(1.4, _f * diag))
        while len(cand) > 3:  # prune near-duplicate vertices
            edges = [math.hypot(cand[(i+1) % len(cand)][0]-cand[i][0],
                                cand[(i+1) % len(cand)][1]-cand[i][1])
                     for i in range(len(cand))]
            i = edges.index(min(edges))
            if min(edges) > 0.07 * diag:
                break
            cand.pop((i+1) % len(cand))
        v = cand
        if not (3 <= len(cand) <= 12):
            continue
        if len(cand) >= 5 and any(
                (lambda ax, ay, bx, by: math.hypot(ax, ay) and math.hypot(bx, by)
                 and (ax*bx+ay*by)/(math.hypot(ax, ay)*math.hypot(bx, by)) > 0.94)(
                    cand[i][0]-cand[i-1][0], cand[i][1]-cand[i-1][1],
                    cand[(i+1) % len(cand)][0]-cand[i][0],
                    cand[(i+1) % len(cand)][1]-cand[i][1])
                for i in range(len(cand))):
            continue  # shallow vertices = arc, try coarser / other shapes
        break
    if 3 <= len(v) <= 12:
        va = abs(sum(v[i][0]*v[(i+1) % len(v)][1]
                     - v[(i+1) % len(v)][0]*v[i][1]
                     for i in range(len(v)))) / 2
        sharp = True
        if len(v) >= 5:
            for i in range(len(v)):
                ax, ay = v[i][0]-v[i-1][0], v[i][1]-v[i-1][1]
                bx, by = v[(i+1) % len(v)][0]-v[i][0], v[(i+1) % len(v)][1]-v[i][1]
                la, lb = math.hypot(ax, ay), math.hypot(bx, by)
                if la and lb and (ax*bx+ay*by)/(la*lb) > 0.94:
                    sharp = False
        devs = []
        for px, py in lp[::2]:
            best = 1e9
            for i in range(len(v)):
                ax, ay = v[i]; bx, by = v[(i+1) % len(v)]
                dx, dy = bx-ax, by-ay
                t = 0 if dx*dx+dy*dy == 0 else max(0, min(1, ((px-ax)*dx+(py-ay)*dy)/(dx*dx+dy*dy)))
                best = min(best, math.hypot(px-(ax+t*dx), py-(ay+t*dy)))
            devs.append(best)
        # Many-vertex polygons get a tight fit bar: a rounded clip /
        # checklist box simplifies to an 8-12-gon with several px of
        # deviation, and accepting it turns round domes pointed and
        # rounded boxes chamfered. Real basic shapes (incl. octagon,
        # star, plus) fit within ~2px. Few-vertex shapes keep the
        # looser bar (raster triangle/arrow edges deviate more).
        tight = len(v) >= 8
        if (area and 0.95 < va / area < 1.05 and sharp and devs
                and max(devs) < (max(2.6, 0.030*diag) if tight
                                 else max(3.0, 0.05*diag))
                and sum(devs)/len(devs) < (max(1.0, 0.012*diag) if tight
                                           else max(1.2, 0.016*diag))):
            n = len(v)
            cx = sum(p[0] for p in v) / n; cy = sum(p[1] for p in v) / n
            radii = [math.hypot(p[0]-cx, p[1]-cy) for p in v]
            angs = [math.atan2(p[1]-cy, p[0]-cx) for p in v]
            if n == 10:  # star: alternating outer/inner radii
                even = radii[0::2]; odd = radii[1::2]
                hi, lo = max(sum(even)/5, sum(odd)/5), min(sum(even)/5, sum(odd)/5)
                if (hi > 1.35 * lo and max(even)-min(even) < 0.14*hi
                        and max(odd)-min(odd) < 0.16*lo):
                    rot = angs[radii.index(max(radii))]
                    pts = []
                    for i in range(10):
                        r = hi if i % 2 == 0 else lo
                        a = rot + i * math.pi / 5
                        pts.append((cx + r*math.cos(a), cy + r*math.sin(a)))
                    return _poly_d(pts)
            if 5 <= n <= 10:  # regular polygon pentagon..decagon
                mr = sum(radii) / n
                srt = sorted(angs)
                gaps = [srt[i+1]-srt[i] for i in range(n-1)] + [srt[0]+2*math.pi-srt[-1]]
                if (max(radii)-min(radii) < 0.09*mr
                        and max(gaps)-min(gaps) < 0.35*(2*math.pi/n)):
                    rot = angs[0]
                    return _poly_d([(cx+mr*math.cos(rot+i*2*math.pi/n),
                                     cy+mr*math.sin(rot+i*2*math.pi/n))
                                    for i in range(n)])
            if n == 4:  # square/rectangle: right angles -> perfect rect
                angs90 = True
                for i in range(4):
                    ax, ay = v[i][0]-v[i-1][0], v[i][1]-v[i-1][1]
                    bx, by = v[(i+1) % 4][0]-v[i][0], v[(i+1) % 4][1]-v[i][1]
                    la, lb = math.hypot(ax, ay), math.hypot(bx, by)
                    if not la or not lb or abs(ax*bx+ay*by)/(la*lb) > 0.08:
                        angs90 = False
                if angs90:
                    if abs(v[0][1]-v[1][1]) < 0.04*bh and abs(v[0][0]-v[3][0]) < 0.04*bw:
                        return _poly_d([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
                    return _poly_d(v)
            if n in (7, 12):  # arrow / plus: snap coords to shared grid
                def snap(vals):
                    groups = []
                    for val in sorted(vals):
                        if groups and val - groups[-1][-1] <= 2.5:
                            groups[-1].append(val)
                        else:
                            groups.append([val])
                    m = {}
                    for g in groups:
                        for val in g:
                            m[val] = sum(g)/len(g)
                    return m
                mx = snap([p[0] for p in v]); my = snap([p[1] for p in v])
                return _poly_d([(mx[p[0]], my[p[1]]) for p in v])
            # triangle, right triangle, parallelogram, trapezium,
            # rhombus, kite: straight-edge polygon is already perfect
            return _poly_d(v)
    # --- heart: symmetric, top notch, bottom point -> bezier template
    if 0.82 <= bw/max(bh, 1) <= 1.18:
        cx = (x0+x1)/2
        bottom = [p for p in lp if p[1] >= y1-1.5]
        notch = [p for p in lp if abs(p[0]-cx) < 0.06*bw and y0+0.08*bh < p[1] < y0+0.42*bh]
        top_l = any(p[0] < cx-0.25*bw and p[1] < y0+0.18*bh for p in lp)
        top_r = any(p[0] > cx+0.25*bw and p[1] < y0+0.18*bh for p in lp)
        if (bottom and abs(sum(p[0] for p in bottom)/len(bottom)-cx) < 0.08*bw
                and notch and top_l and top_r):
            # symmetry check: mirrored loop points land near the loop
            grid = {(round(p[0]/3), round(p[1]/3)) for p in lp}
            hit = tot = 0
            for p in lp[::3]:
                tot += 1
                mx = 2*cx-p[0]
                if any((round(mx/3)+dx, round(p[1]/3)+dy) in grid
                       for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                    hit += 1
            if tot and hit/tot > 0.82:
                w_, h_ = bw, bh
                return (f"M{cx:.1f} {y0+0.32*h_:.1f}"
                        f"C{cx-0.08*w_:.1f} {y0+0.10*h_:.1f} {x0+0.06*w_:.1f} {y0:.1f} {x0:.1f} {y0+0.22*h_:.1f}"
                        f"C{x0:.1f} {y0+0.55*h_:.1f} {cx-0.22*w_:.1f} {y0+0.78*h_:.1f} {cx:.1f} {y1:.1f}"
                        f"C{cx+0.22*w_:.1f} {y0+0.78*h_:.1f} {x1:.1f} {y0+0.55*h_:.1f} {x1:.1f} {y0+0.22*h_:.1f}"
                        f"C{x1-0.06*w_:.1f} {y0:.1f} {cx+0.08*w_:.1f} {y0+0.10*h_:.1f} {cx:.1f} {y0+0.32*h_:.1f}Z")
    # --- crescent: two top tips, outer arc + inner arc (two circles)
    if 0.9 <= bw/max(bh, 1) <= 1.7 and area < 0.58*bw*bh:
        cx = (x0+x1)/2
        left_tip = min((p for p in lp if p[0] < cx), key=lambda p: p[1], default=None)
        right_tip = min((p for p in lp if p[0] > cx), key=lambda p: p[1], default=None)
        inner = [p[1] for p in lp if abs(p[0]-cx) < 0.05*bw and p[1] < y1-0.2*bh]
        if left_tip and right_tip and inner:
            inner_y = max(inner)
            if (left_tip[1] < y0+0.15*bh and right_tip[1] < y0+0.15*bh
                    and left_tip[0] < x0+0.12*bw and right_tip[0] > x1-0.12*bw
                    and abs(left_tip[1]-right_tip[1]) < 0.12*bh
                    and y0+0.25*bh < inner_y < y0+0.85*bh):
                def circle_r(ty, by):
                    # circle through both tips and (cx, by)
                    d = by-ty
                    return abs((bw/2)**2+d*d)/(2*abs(d)) if d else None
                r_out = circle_r(left_tip[1], y1)
                r_in = circle_r(left_tip[1], inner_y)
                if r_out and r_in:
                    return (f"M{left_tip[0]:.1f} {left_tip[1]:.1f}"
                            f"A{r_out:.1f} {r_out:.1f} 0 1 0 {right_tip[0]:.1f} {right_tip[1]:.1f}"
                            f"A{r_in:.1f} {r_in:.1f} 0 0 1 {left_tip[0]:.1f} {left_tip[1]:.1f}Z")
    return None


def _trim_polyline(xy, trim_start, trim_end):
    """Shorten a polyline at either end by arc length. Used at
    junctions: a round linecap centred on the junction point pokes
    half a line-width past the crossing line (the document-fold
    horizontal bar overshooting the diagonal, making a '4'). Trimming
    by ~0.45 width lets the cap just touch the junction instead."""
    pts = list(xy)
    for trim, from_start in ((trim_start, True), (trim_end, False)):
        while trim > 0 and len(pts) >= 2:
            a, b = (pts[0], pts[1]) if from_start else (pts[-1], pts[-2])
            seg = math.hypot(b[0]-a[0], b[1]-a[1])
            if seg <= trim:
                trim -= seg
                pts.pop(0 if from_start else -1)
            else:
                t = trim / seg
                p = (a[0] + (b[0]-a[0])*t, a[1] + (b[1]-a[1])*t)
                if from_start:
                    pts[0] = p
                else:
                    pts[-1] = p
                trim = 0
    return pts


def _capsule_d(s, shared_start, shared_end, baseline):
    """Magnifier-handle shape: a thick, straight, diagonal segment
    attached at one end (junction with the ring) and free at the
    other. As blob fill its contour is blobby and spikes into the
    ring; as a stroke its round cap pokes inside the ring. Emit a
    clean capsule instead: flat chord tucked under the ring, straight
    sides, semicircular free end — like the original handle.
    Returns path d or None."""
    if shared_start == shared_end:
        return None
    if not (s["w"] > 1.45 * baseline and 1.1 * s["w"] < s["len"] < 4.5 * s["w"]):
        return None
    xy = s["xy"]
    j, f = (xy[0], xy[-1]) if shared_start else (xy[-1], xy[0])
    dx, dy = f[0]-j[0], f[1]-j[1]
    length = math.hypot(dx, dy)
    if length < 20:
        return None
    ang = abs(math.degrees(math.atan2(dy, dx))) % 90
    if not (18 <= ang <= 72):  # diagonal handle, not a bar/candlestick
        return None
    dev = max(abs(dx*(j[1]-y) - dy*(j[0]-x)) / length for x, y in xy)
    if dev > 0.09 * length:
        return None
    ux, uy = dx/length, dy/length
    vx, vy = -uy, ux
    hw = s["w"] / 2
    # flat chord tucked under the ring stroke (drawn after the fill),
    # so the handle sides emerge from the ring with no gap or spike
    sx, sy = j[0] - ux*0.12*s["w"], j[1] - uy*0.12*s["w"]
    a = (sx + vx*hw, sy + vy*hw)
    b = (f[0] + vx*hw, f[1] + vy*hw)
    c = (f[0] - vx*hw, f[1] - vy*hw)
    d = (sx - vx*hw, sy - vy*hw)
    sweep = 0 if ux*vy - uy*vx > 0 else 1
    return (f"M{a[0]:.1f} {a[1]:.1f}L{b[0]:.1f} {b[1]:.1f}"
            f"A{hw:.1f} {hw:.1f} 0 0 {sweep} {c[0]:.1f} {c[1]:.1f}"
            f"L{d[0]:.1f} {d[1]:.1f}Z")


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
            # thickness ~= 2*dist (edge pixel dist=1); 2*dist-1 read
            # every line ~1px thin once distance became exact
            widths = sorted(max(1.0, 2 * dist.get(p, 1.0)) for p in path)
            # 35th percentile, not median: junction/corner pixels inflate
            # the median (magnifier ring read 18 for a ~15px ring)
            med_w = widths[int(0.35 * (len(widths) - 1))]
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
            stack, area, pixels = [p0], 0, []
            comp[p0] = cid
            minx = maxx = p0 % w; miny = maxy = p0 // w
            while stack:
                q = stack.pop(); area += 1; pixels.append(q)
                qy, qx = divmod(q, w)
                minx = min(minx, qx); maxx = max(maxx, qx)
                miny = min(miny, qy); maxy = max(maxy, qy)
                for dy, dx in DIRS:
                    ny, nx = qy + dy, qx + dx
                    if 0 <= nx < w and 0 <= ny < h:
                        r = ny * w + nx
                        if r in pts and r not in comp:
                            comp[r] = cid; stack.append(r)
            comps.append({"area": area, "skellen": 0.0, "pixels": pixels,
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
        # component-level shape library: a whole component matching a
        # basic shape becomes the perfect geometric version
        shape_comps = {}
        for cid, c in enumerate(comps):
            if c["area"] < 700 or c["bw"] < 18 or c["bh"] < 12:
                continue
            if c["area"] < 0.30 * c["bw"] * c["bh"]:
                continue
            loops = _contour_loops(set(c["pixels"]), w, h)
            if not loops:
                continue
            loops.sort(key=lambda lp: -abs(sum(
                lp[i][0]*lp[(i+1) % len(lp)][1]
                - lp[(i+1) % len(lp)][0]*lp[i][1] for i in range(len(lp)))))
            d = _basic_shape_d(loops[0])
            if not d:
                fit = _fit_ellipse([(float(x), float(y)) for x, y in loops[0]])
                d = _ellipse_d(fit) if fit and _loop_area(loops[0]) > 0.82*math.pi*fit[2]*fit[3] else None
            if not d:
                continue
            for lp in loops[1:]:  # holes (ring centre etc.) stay cut
                fit = _fit_ellipse([(float(x), float(y)) for x, y in lp])
                hd = _ellipse_d(fit) if fit else _basic_shape_d(lp)
                if not hd:
                    slp = _smooth_loop(_simplify_loop(lp, eps=0.9), passes=2)
                    if len(slp) >= 3:
                        hd = _poly_d(slp)
                if hd:
                    d += hd
            shape_comps[cid] = d
        # endpoint sharing: which segment ends meet at a junction
        end_map = {}
        for i, s in enumerate(segs):
            for end in (0, -1):
                key = (round(s["xy"][end][0]), round(s["xy"][end][1]))
                end_map.setdefault(key, []).append(i)
        for i, s in enumerate(segs):
            s["shared"] = []
            for end in (0, -1):
                key = (round(s["xy"][end][0]), round(s["xy"][end][1]))
                others = [segs[j]["w"] for j in end_map.get(key, []) if j != i]
                s["shared"].append(max(others) if others else 0.0)
        for s in segs:
            s["shape"] = _fit_ellipse(s["xy"]) if (
                len(s["xy"]) > 12 and math.hypot(
                    s["xy"][0][0]-s["xy"][-1][0],
                    s["xy"][0][1]-s["xy"][-1][1]) <= 2.5) else None
            blob = (s["w"] > 1.18 * baseline and s["w"] > baseline + 2.0
                    and s["len"] < 10.0 * s["w"])
            closed = (len(s["xy"]) > 3
                      and math.hypot(s["xy"][0][0] - s["xy"][-1][0],
                                     s["xy"][0][1] - s["xy"][-1][1]) <= 2.0
                      and max(s["bw"], s["bh"]) < 8 * s["w"])
            s["fill"] = (s["w"] > thick or blob or closed
                         or len(s["path"]) == 1
                         or (s["cid"] >= 0 and comps[s["cid"]]["fill_all"]))
            if s["shape"] and s["w"] <= thick:
                s["fill"] = False  # perfect circle ring = editable stroke
            # thick arc band (target inner ring): skeleton is a clean
            # circular arc but width makes it a "blob" fill, whose
            # contour comes out lumpy. A strict arc fit -> perfect
            # arc stroke at the band width instead.
            s["arc"] = None
            if (s["fill"] and not s["shape"] and s["len"] >= 60
                    and s["len"] > 3.0 * s["w"]
                    and s["w"] <= 2.4 * baseline
                    and s["cid"] not in shape_comps
                    and not (s["cid"] >= 0 and comps[s["cid"]]["fill_all"]
                             and s["len"] < 0.55 * comps[s["cid"]]["skellen"])):
                s["arc"] = _fit_arc(s["xy"])
                if s["arc"]:
                    s["fill"] = False
            s["capsule"] = None
            # never inside a mostly-filled component: triangle/star/arrow
            # skeleton branches look like diagonal capsules but are the
            # interior of a filled shape, not a handle on a ring
            if (s["cid"] not in shape_comps and not s["shape"] and not s.get("arc")
                    and not (s["cid"] >= 0 and comps[s["cid"]]["fill_all"])):

                s["capsule"] = _capsule_d(
                    s, s["shared"][0] > 0, s["shared"][1] > 0, baseline)
                if s["capsule"]:
                    s["fill"] = False  # drawn as clean capsule, below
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
        # capsule (handle) pixels: the capsule path replaces their contour
        capsule_segs = {i for i, s in enumerate(segs) if s.get("capsule")}
        if capsule_segs:
            fill_region -= {p for p, i in label.items() if i in capsule_segs}
        done_px = set()
        for cid in shape_comps:
            done_px.update(comps[cid]["pixels"])
        fill_region -= done_px
        out = []
        if shape_comps:
            out.append(f'<path fill="{color}" fill-rule="evenodd" '
                       f'stroke="none" d="{"".join(shape_comps.values())}"/>')
        if fill_region:
            d = ""
            for lp in _contour_loops(fill_region, w, h):
                shape_d = _basic_shape_d(lp)
                if shape_d:
                    d += shape_d
                    continue
                fit = _fit_ellipse([(float(x), float(y)) for x, y in lp])
                if fit and _loop_area(lp) > 0.82*math.pi*fit[2]*fit[3]:
                    d += _ellipse_d(fit)  # perfect circle/ellipse cut
                    continue
                area2 = sum(lp[i][0]*lp[(i+1) % len(lp)][1]
                            - lp[(i+1) % len(lp)][0]*lp[i][1]
                            for i in range(len(lp)))
                hole = area2 < 0  # interior-on-right: holes run CCW
                lp = _simplify_loop(lp, eps=0.9 if hole else 1.1)
                if len(lp) >= 3:
                    lp = _smooth_loop(lp, passes=2 if hole else 3)
                    d += ("M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in lp)
                          + "Z")
            if d:
                out.append(f'<path fill="{color}" fill-rule="evenodd" '
                           f'stroke="none" d="{d}"/>')
        if capsule_segs:
            out.append(f'<path fill="{color}" stroke="none" d="'
                       + "".join(segs[i]["capsule"] for i in sorted(capsule_segs))
                       + '"/>')
        stroke_out = []
        junction_ends = {}  # skeleton endpoint -> widths of drawn segs
        for s in segs:
            if s["fill"] or s["drop"] or s.get("capsule") \
                    or s["cid"] in shape_comps:
                continue
            if s.get("shape"):
                d = _ellipse_d(s["shape"])[:-1]  # open arc pair, stroke
                stroke_out.append(
                    f'<path stroke-width="{max(1.2, s["w"]):.1f}" d="{d}"/>')
                continue
            arc = s.get("arc") or (_fit_arc(s["xy"]) if s["len"] >= 30 else None)
            if arc:
                stroke_out.append(
                    f'<path stroke-width="{max(1.2, s["w"]):.1f}" d="{arc}"/>')
                continue
            xy = _straight(s["xy"]) or _sharpen_corners(s["xy"]) or _chaikin(
                _rdp(_smooth_xy(s["xy"], 2), 1.3), 2)
            # junction ends: trim so the round cap touches the crossing
            # line instead of poking past it (document-fold '4' bar)
            closed_xy = len(xy) > 2 and math.hypot(
                xy[0][0]-xy[-1][0], xy[0][1]-xy[-1][1]) <= 2.0
            if not closed_xy and s["len"] > 3 * s["w"]:
                # Trim only if the round cap would poke into white.
                # At a corner junction (document top + fold) the ink
                # continues past the endpoint, and trimming every end
                # fragments the outline with a white notch; there the
                # untrimmed caps overlap inside the ink blob instead.
                trims = []
                for k in (0, 1):
                    trim = 0.0
                    if s["shared"][k] >= 0.6 * s["w"] and len(xy) >= 2:
                        end_pt = xy[0] if k == 0 else xy[-1]
                        near_pt = xy[1] if k == 0 else xy[-2]
                        dx, dy = end_pt[0] - near_pt[0], end_pt[1] - near_pt[1]
                        norm = math.hypot(dx, dy)
                        if norm > 0:
                            ux, uy = dx / norm, dy / norm
                            ink_hits = 0
                            for along in (0.30, 0.50):
                                for side in (-0.30, 0.0, 0.30):
                                    sx = round(end_pt[0] + ux * along * s["w"]
                                               - uy * side * s["w"])
                                    sy = round(end_pt[1] + uy * along * s["w"]
                                               + ux * side * s["w"])
                                    if 0 <= sx < w and 0 <= sy < h \
                                            and sy * w + sx in pts:
                                        ink_hits += 1
                            if ink_hits < 5:  # cap mostly over white
                                trim = 0.45 * s["w"]
                    trims.append(trim)
                if any(trims):
                    xy = _trim_polyline(xy, trims[0], trims[1])
            d = "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in xy)
            if len(xy) == 1:
                d += "h0.1"
            stroke_out.append(
                f'<path stroke-width="{max(1.2, s["w"]):.1f}" d="{d}"/>')
            if not closed_xy:
                for end in (0, -1):
                    key = (round(s["xy"][end][0]), round(s["xy"][end][1]))
                    junction_ends.setdefault(key, []).append(s["w"])
        # Junction discs: trimming every segment end at a corner
        # junction (document top edge + fold diagonal + fold side all
        # ending at one point) pulls all the round caps back and
        # leaves a white notch — the outline looks broken/fragmented.
        # A filled disc centred on the junction, radius capped by the
        # distance transform so it stays inside the original ink,
        # rejoins the trimmed ends into one continuous line.
        disc_d = ""
        for (jx, jy), widths in junction_ends.items():
            if len(widths) < 2 or not (0 <= jx < w and 0 <= jy < h):
                continue
            r = min(max(widths) * 0.62, dist.get(jy * w + jx, 0.0))
            if r < 2.0:
                continue
            disc_d += (f"M{jx - r:.1f} {jy:.1f}"
                       f"A{r:.1f} {r:.1f} 0 1 0 {jx + r:.1f} {jy:.1f}"
                       f"A{r:.1f} {r:.1f} 0 1 0 {jx - r:.1f} {jy:.1f}Z")
        if disc_d:
            out.append(f'<path fill="{color}" stroke="none" d="{disc_d}"/>')
        if stroke_out:
            out.append(f'<g fill="none" stroke="{color}" '
                       f'stroke-linecap="round" stroke-linejoin="round">'
                       + "".join(stroke_out) + "</g>")
        total += len(stroke_out) + (1 if fill_region else 0) + len(shape_comps)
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


def _clean_ink(w, h, pts):
    """Drop tiny noise and long hairline border artefacts."""
    seen = set()
    keep = set()
    for p0 in pts:
        if p0 in seen:
            continue
        stack, pixels = [p0], []
        seen.add(p0)
        minx = maxx = p0 % w; miny = maxy = p0 // w
        while stack:
            q = stack.pop(); pixels.append(q)
            qy, qx = divmod(q, w)
            minx = min(minx, qx); maxx = max(maxx, qx)
            miny = min(miny, qy); maxy = max(maxy, qy)
            for dy, dx in DIRS:
                ny, nx = qy + dy, qx + dx
                if 0 <= nx < w and 0 <= ny < h:
                    r = ny * w + nx
                    if r in pts and r not in seen:
                        seen.add(r); stack.append(r)
        bw, bh = maxx - minx + 1, maxy - miny + 1
        if len(pixels) < 8:
            continue
        if (bh <= 2 and bw > 0.5 * w) or (bw <= 2 and bh > 0.5 * h):
            continue  # screenshot border / separator line
        keep.update(pixels)
    return keep


def _xy_boxes(w, pts, min_band):
    """Recursive whitespace (XY) cut: separate designs on an artboard.

    A cut is a fully empty row/column band at least min_band wide that
    spans the current region, so parts inside one design (chart bars,
    pie slice) stay together while grid neighbours split apart.
    Returns [(x0, y0, x1, y1, ink_count)] tight boxes.
    """
    out = []

    def rec(sub, depth):
        if not sub:
            return
        xs = [p % w for p in sub]; ys = [p // w for p in sub]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        if depth > 14 or len(sub) < 50:
            out.append((x0, y0, x1, y1, len(sub)))
            return
        rows = {}
        cols = {}
        for x, y in zip(xs, ys):
            rows[y] = rows.get(y, 0) + 1
            cols[x] = cols.get(x, 0) + 1

        def widest(counts, lo, hi):
            best = None
            s = None
            for i in range(lo, hi + 2):
                if i <= hi and counts.get(i, 0) == 0:
                    if s is None:
                        s = i
                else:
                    if s is not None and i - s >= min_band and s > lo and i - 1 < hi:
                        if best is None or i - s > best[1] - best[0] + 1:
                            best = (s, i - 1)
                    s = None
            return best

        rb = widest(rows, y0, y1)
        cb = widest(cols, x0, x1)
        if rb is None and cb is None:
            out.append((x0, y0, x1, y1, len(sub)))
            return
        # cut at the widest empty band (rows win ties: grid rows first)
        if cb is None or (rb is not None
                          and rb[1] - rb[0] >= cb[1] - cb[0]):
            a = [p for p in sub if p // w < rb[0]]
            b = [p for p in sub if p // w > rb[1]]
        else:
            a = [p for p in sub if p % w < cb[0]]
            b = [p for p in sub if p % w > cb[1]]
        if not a or not b:
            out.append((x0, y0, x1, y1, len(sub)))
            return
        rec(a, depth + 1)
        rec(b, depth + 1)

    rec(sorted(pts), 0)
    return out


def split_designs(w, h, layers, max_designs=40):
    """Split an artboard into separate designs, recreate each cleanly.

    Each separated design is cropped and run through trace_layers on
    its own, so the basic-shape library / hybrid stroke-fill logic
    rebuilds it as clean geometry (perfect circles, straight edges,
    sharp corners) instead of a pixel-for-pixel wobbly trace of the
    whole sheet. Returns (designs, dropped) where designs is a list
    of dicts {x, y, w, h, svg, paths} in reading order and dropped
    counts text-label/noise boxes and any over-cap designs.
    """
    union = set()
    for pts, _color in layers:
        union |= pts
    union = _clean_ink(w, h, union)
    if len(union) < 20:
        return [], 0
    min_band = max(4, round(0.004 * max(w, h)))
    boxes = [b for b in _xy_boxes(w, union, min_band) if b[4] >= 50]
    if not boxes:
        boxes = [(0, 0, w - 1, h - 1, len(union))]
    dropped = 0
    # Drop text labels: much shorter than the real designs around them
    # (e.g. SQUARE/CIRCLE captions under a shape sheet). A lone small
    # design is never dropped: only when many boxes and it is tiny
    # next to the taller half.
    if len(boxes) >= 8:
        heights = sorted(b[3] - b[1] + 1 for b in boxes)
        tall = heights[len(heights) // 2:]
        med_tall = tall[len(tall) // 2]
        kept = []
        for b in boxes:
            bh = b[3] - b[1] + 1
            if bh < 0.16 * med_tall and bh < 0.03 * h:
                dropped += 1
            else:
                kept.append(b)
        if kept:
            boxes = kept
    # Merge small detached parts into their main design: sparkle marks
    # above a card and a laptop base line below the screen are parts
    # of one design, not designs of their own (a 4-icon row split
    # into 8). A small box merges only when it sits close to a main
    # box (gap small vs main height) and aligns with it horizontally,
    # so a genuinely small grid design (shape-sheet MINUS, far from
    # its neighbours) stays separate.
    if len(boxes) >= 3:
        max_bh = max(b[3] - b[1] + 1 for b in boxes)
        max_ink = max(b[4] for b in boxes)
        mains = [list(b) for b in boxes
                 if b[3] - b[1] + 1 >= 0.45 * max_bh and b[4] >= 0.12 * max_ink]
        # only truly small parts merge; medium boxes are designs
        smalls = [b for b in boxes if list(b) not in mains
                  and (b[3] - b[1] + 1 < 0.25 * max_bh
                       or (b[3] - b[1] + 1 < 0.35 * max_bh
                           and b[4] < 0.05 * max_ink))]
        mediums = [b for b in boxes if list(b) not in mains and b not in smalls]
        if mains and smalls:
            kept_small = []
            for b in smalls:
                best, best_gap = None, None
                for m in mains:
                    dx = max(m[0] - b[2], b[0] - m[2], 0)
                    dy = max(m[1] - b[3], b[1] - m[3], 0)
                    gap = math.hypot(dx, dy)
                    cx_b = (b[0] + b[2]) / 2
                    aligned = (min(b[2], m[2]) - max(b[0], m[0]) > 0
                               or m[0] - 0.2 * (m[2] - m[0]) <= cx_b
                               <= m[2] + 0.2 * (m[2] - m[0]))
                    if aligned and (best_gap is None or gap < best_gap):
                        best, best_gap = m, gap
                main_bh = best[3] - best[1] + 1 if best else 0
                if best is not None and best_gap <= max(14, 0.22 * main_bh):
                    best[0] = min(best[0], b[0]); best[1] = min(best[1], b[1])
                    best[2] = max(best[2], b[2]); best[3] = max(best[3], b[3])
                    best[4] += b[4]
                else:
                    kept_small.append(b)
            boxes = [tuple(m) for m in mains] + mediums + kept_small
    if len(boxes) > max_designs:
        dropped += len(boxes) - max_designs
        boxes = sorted(boxes, key=lambda b: -b[4])[:max_designs]
    # reading order: group into rows by vertical overlap, left to right
    boxes.sort(key=lambda b: (b[1], b[0]))
    rows = []
    for b in boxes:
        for row in rows:
            ry0 = min(x[1] for x in row); ry1 = max(x[3] for x in row)
            if b[1] <= ry1 and b[3] >= ry0:
                row.append(b)
                break
        else:
            rows.append([b])
    ordered = []
    for row in rows:
        ordered.extend(sorted(row, key=lambda b: b[0]))
    pad = 12
    designs = []
    for x0, y0, x1, y1, _ink in ordered:
        cx0 = max(0, x0 - pad); cy0 = max(0, y0 - pad)
        cx1 = min(w - 1, x1 + pad); cy1 = min(h - 1, y1 + pad)
        cw, ch = cx1 - cx0 + 1, cy1 - cy0 + 1
        crop = []
        for pts, color in layers:
            sub = set()
            for p in pts:
                py, px = divmod(p, w)
                if cx0 <= px <= cx1 and cy0 <= py <= cy1:
                    sub.add((py - cy0) * cw + (px - cx0))
            crop.append((_clean_ink(cw, ch, sub), color))
        svg, n = trace_layers(cw, ch, crop)
        if n:
            designs.append({"x": x0, "y": y0, "w": x1 - x0 + 1,
                            "h": y1 - y0 + 1, "svg": svg, "paths": n})
    return designs, dropped
