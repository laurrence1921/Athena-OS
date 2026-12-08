"""Junction Zero phase 03: camera-to-road mapping with a perspective homography (pure functions, no Django).

The road frame is a flat ground plane in metres: X east-west, Z north-south, origin at the junction centre.
Image points are normalized 0-1 picture coordinates (u to the right, v downwards) of one exact source view.

Mapping assumes an approximately planar road and a fixed camera. A homography is fitted from at least four
ground-plane point pairs with the normalized direct linear transform (Hartley normalization + SVD). Points on
one line cannot determine it, so such arrangements are refused with a plain sentence, never fitted.

The anchor of a detection box is its bottom-centre. That is where the box meets the road in the picture, not
the vehicle centre: expect a bias of up to half a vehicle length along the viewing direction. The reported
uncertainty covers it only roughly (through the 5 % box-height term).

No dependency beyond the standard library: the 9x9 eigen-decomposition behind the SVD is a cyclic Jacobi
sweep, which is exact enough for the small, well-conditioned (normalized) systems used here.
"""

from __future__ import annotations

import itertools
import math

# --- limits -------------------------------------------------------------------------------------------------------

MIN_FIT_POINTS = 4
MAX_REFERENCE_POINTS = 32
# Two points closer than this (normalized image units / metres) are the same point.
DUPLICATE_IMAGE = 1e-4
DUPLICATE_ROAD = 1e-3
# A triangle of three of the four most spread points with an area below this share of the spread is "on one line".
COLLINEAR_AREA_RATIO = 2e-3
# The smallest-but-one singular value of the DLT system relative to the largest: below this the fit is undetermined.
CONDITION_LIMIT = 1e-9
# The homography determinant (Frobenius-normalized) below this is singular.
SINGULAR_LIMIT = 1e-12
# Points this close to the horizon (relative homogeneous scale) are refused.
HORIZON_EPS = 1e-9
# The valid region keeps this share of the smallest fit-point homogeneous scale away from the horizon.
HORIZON_MARGIN = 0.1
REGION_EXPANSION = 0.05
# Calibration quality limits: above these the calibration needs review before mapping.
CHECK_RMS_LIMIT_M = 1.0
CHECK_MAX_LIMIT_M = 2.0
# Uncertainty propagation.
MIN_PIXEL_SIGMA = 2.0
BOX_HEIGHT_SIGMA_SHARE = 0.05
CONFIDENCE_SCALE = 2.0  # ~95 % radius from the 1-sigma largest axis
# Footprint correction. The box bottom-centre is the near edge of the vehicle as the camera sees it. The
# vehicle centre lies further from the camera, so the anchor moves this far along the ground direction away
# from the camera (the direction "up the picture" maps to). The value is an assumption (half of a nominal
# 3 m footprint depth along the line of sight), not a measurement; the extra covariance below covers the rest.
FOOTPRINT_SHIFT_M = 1.5
FOOTPRINT_SIGMA_ALONG_M = 1.0
FOOTPRINT_SIGMA_ACROSS_M = 0.6

COLLINEAR_MESSAGE = (
    "The reference points lie on or near one line, so they cannot determine the road mapping. "
    "Choose at least four points spread over the road, with no three of them in a line."
)


class MappingRefused(ValueError):
    """An input the mapping refuses, with the plain reason as the message."""


class BehindHorizon(MappingRefused):
    """A point on or beyond the horizon: the road plane is not in front of the camera there."""


# --- small linear algebra ---------------------------------------------------------------------------------------


def _matmul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(len(b))) for j in range(len(b[0]))] for i in range(len(a))]


def _det3(m) -> float:
    return (
        m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
        - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
        + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
    )


def invert3(m):
    det = _det3(m)
    if not math.isfinite(det) or abs(det) < 1e-300:
        raise MappingRefused("The road mapping is singular and cannot be inverted.")
    cof = [
        [m[1][1] * m[2][2] - m[1][2] * m[2][1], -(m[0][1] * m[2][2] - m[0][2] * m[2][1]), m[0][1] * m[1][2] - m[0][2] * m[1][1]],
        [-(m[1][0] * m[2][2] - m[1][2] * m[2][0]), m[0][0] * m[2][2] - m[0][2] * m[2][0], -(m[0][0] * m[1][2] - m[0][2] * m[1][0])],
        [m[1][0] * m[2][1] - m[1][1] * m[2][0], -(m[0][0] * m[2][1] - m[0][1] * m[2][0]), m[0][0] * m[1][1] - m[0][1] * m[1][0]],
    ]
    return [[cof[i][j] / det for j in range(3)] for i in range(3)]


def _frobenius(m) -> float:
    return math.sqrt(sum(value * value for row in m for value in row))


def _jacobi_eigh(matrix):
    """Eigenvalues and eigenvectors (columns) of a symmetric matrix, by cyclic Jacobi rotations."""
    n = len(matrix)
    a = [list(map(float, row)) for row in matrix]
    v = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for _sweep in range(100):
        off = sum(a[i][j] * a[i][j] for i in range(n) for j in range(n) if i != j)
        scale = sum(a[i][i] * a[i][i] for i in range(n)) or 1.0
        if off <= 1e-30 * scale:
            break
        for p in range(n - 1):
            for q in range(p + 1, n):
                apq = a[p][q]
                if abs(apq) < 1e-300:
                    continue
                theta = (a[q][q] - a[p][p]) / (2.0 * apq)
                t = (1.0 if theta >= 0 else -1.0) / (abs(theta) + math.sqrt(theta * theta + 1.0))
                c = 1.0 / math.sqrt(t * t + 1.0)
                s = t * c
                for k in range(n):
                    akp, akq = a[k][p], a[k][q]
                    a[k][p] = c * akp - s * akq
                    a[k][q] = s * akp + c * akq
                for k in range(n):
                    apk, aqk = a[p][k], a[q][k]
                    a[p][k] = c * apk - s * aqk
                    a[q][k] = s * apk + c * aqk
                for k in range(n):
                    vkp, vkq = v[k][p], v[k][q]
                    v[k][p] = c * vkp - s * vkq
                    v[k][q] = s * vkp + c * vkq
    values = [a[i][i] for i in range(n)]
    order = sorted(range(n), key=lambda i: values[i])
    return [values[i] for i in order], [[v[k][i] for k in range(n)] for i in order]


def _sym2_max_eigen(cov) -> float:
    a, b, d = cov[0][0], cov[0][1], cov[1][1]
    mid = (a + d) / 2.0
    radius = math.sqrt(max(((a - d) / 2.0) ** 2 + b * b, 0.0))
    return mid + radius


# --- geometry helpers -------------------------------------------------------------------------------------------


def _finite_pair(value) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) for c in value)
    )


def _triangle_area(a, b, c) -> float:
    return abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / 2.0


def _normalizer(points):
    """Hartley normalization: centroid to the origin, mean distance sqrt(2). Returns (T, normalized points)."""
    n = len(points)
    cx = sum(p[0] for p in points) / n
    cy = sum(p[1] for p in points) / n
    mean = sum(math.hypot(p[0] - cx, p[1] - cy) for p in points) / n
    if mean <= 0 or not math.isfinite(mean):
        raise MappingRefused(COLLINEAR_MESSAGE)
    s = math.sqrt(2.0) / mean
    transform = [[s, 0.0, -s * cx], [0.0, s, -s * cy], [0.0, 0.0, 1.0]]
    return transform, [((p[0] - cx) * s, (p[1] - cy) * s) for p in points]


def _check_arrangement(points, what: str) -> None:
    """Refuse near-collinear sets: the spread must be two-dimensional and some four points must be in general position."""
    _, normalized = _normalizer(points)
    n = len(normalized)
    sxx = sum(p[0] * p[0] for p in normalized) / n
    syy = sum(p[1] * p[1] for p in normalized) / n
    sxy = sum(p[0] * p[1] for p in normalized) / n
    largest = _sym2_max_eigen([[sxx, sxy], [sxy, syy]])
    smallest = sxx + syy - largest
    if largest <= 0 or smallest / largest < 1e-6:
        raise MappingRefused(
            f"The {what} reference points lie on one line, so they cannot determine the road mapping. "
            "Choose at least four points spread over the road, with no three of them in a line."
        )
    best = 0.0
    for quad in itertools.combinations(normalized, 4):
        worst = min(_triangle_area(*tri) for tri in itertools.combinations(quad, 3))
        if worst > best:
            best = worst
            if best >= COLLINEAR_AREA_RATIO * 50:
                break
    # Normalized points have mean distance sqrt(2) from their centroid, so a well-spread triangle has area ~1.
    if best < COLLINEAR_AREA_RATIO:
        raise MappingRefused(
            f"No four of the {what} reference points are free of three in a line, so they cannot determine "
            "the road mapping. Move or add points so that four of them form a clear four-sided shape."
        )


def _validate_pairs(pairs):
    if not isinstance(pairs, (list, tuple)):
        raise MappingRefused("Provide the reference point pairs as a list.")
    cleaned = []
    for pair in pairs:
        image, road = pair
        if not _finite_pair(image) or not _finite_pair(road):
            raise MappingRefused("Every reference point needs finite image and road coordinates.")
        cleaned.append(((float(image[0]), float(image[1])), (float(road[0]), float(road[1]))))
    if len(cleaned) < MIN_FIT_POINTS:
        raise MappingRefused(
            f"At least {MIN_FIT_POINTS} reference points are needed to fit the road mapping; {len(cleaned)} were given."
        )
    for (i1, r1), (i2, r2) in itertools.combinations(cleaned, 2):
        if math.hypot(i1[0] - i2[0], i1[1] - i2[1]) < DUPLICATE_IMAGE or math.hypot(r1[0] - r2[0], r1[1] - r2[1]) < DUPLICATE_ROAD:
            raise MappingRefused(
                "Two reference points are at the same place, so they count as one. "
                f"At least {MIN_FIT_POINTS} distinct points are needed."
            )
    return cleaned


# --- the homography -----------------------------------------------------------------------------------------------


def _w(h, u, v) -> float:
    return h[2][0] * u + h[2][1] * v + h[2][2]


def _w_scale(h) -> float:
    return abs(h[2][0]) + abs(h[2][1]) + abs(h[2][2]) or 1.0


def fit_homography(pairs) -> list[list[float]]:
    """Fit H (normalized image [u, v] -> road [x, z] metres) from point pairs ``[(image, road), ...]``.

    Refuses (``MappingRefused``) fewer than four distinct points, image or road points on one line, an
    undetermined or singular system, and fit points on both sides of the horizon. The returned H is scaled to
    unit Frobenius norm with a positive homogeneous scale for the fit points (in front of the camera).
    """
    cleaned = _validate_pairs(pairs)
    images = [image for image, _ in cleaned]
    roads = [road for _, road in cleaned]
    _check_arrangement(images, "image")
    _check_arrangement(roads, "road")
    t_image, n_image = _normalizer(images)
    t_road, n_road = _normalizer(roads)
    rows = []
    for (u, v), (x, z) in zip(n_image, n_road):
        rows.append([u, v, 1.0, 0.0, 0.0, 0.0, -x * u, -x * v, -x])
        rows.append([0.0, 0.0, 0.0, u, v, 1.0, -z * u, -z * v, -z])
    ata = [[sum(row[i] * row[j] for row in rows) for j in range(9)] for i in range(9)]
    values, vectors = _jacobi_eigh(ata)
    singular = [math.sqrt(max(value, 0.0)) for value in values]
    if singular[-1] <= 0 or singular[1] / singular[-1] < CONDITION_LIMIT:
        raise MappingRefused(COLLINEAR_MESSAGE)
    h_vec = vectors[0]
    h_norm = [h_vec[0:3], h_vec[3:6], h_vec[6:9]]
    h = _matmul(_matmul(invert3(t_road), h_norm), t_image)
    scale = _frobenius(h)
    if scale <= 0 or not math.isfinite(scale):
        raise MappingRefused("The road mapping is singular and cannot be used.")
    h = [[value / scale for value in row] for row in h]
    if abs(_det3(h)) < SINGULAR_LIMIT:
        raise MappingRefused("The road mapping is singular and cannot be used. Check that the points match each other.")
    ws = [_w(h, u, v) for u, v in images]
    if all(w < 0 for w in ws):
        h = [[-value for value in row] for row in h]
        ws = [-w for w in ws]
    limit = HORIZON_EPS * _w_scale(h)
    if any(w <= limit for w in ws):
        raise MappingRefused(
            "A reference point lies on or beyond the horizon of the fitted mapping, so the points do not describe "
            "one flat road in front of the camera. Check that each picture point matches its road point."
        )
    return h


def image_to_road(h, u: float, v: float) -> tuple[float, float]:
    """Map one normalized image point to road metres. Raises ``BehindHorizon`` on or beyond the horizon."""
    w = _w(h, u, v)
    if not math.isfinite(w) or w <= HORIZON_EPS * _w_scale(h):
        raise BehindHorizon("The point is on or beyond the horizon, so it is not on the road in front of the camera.")
    x = (h[0][0] * u + h[0][1] * v + h[0][2]) / w
    z = (h[1][0] * u + h[1][1] * v + h[1][2]) / w
    if not (math.isfinite(x) and math.isfinite(z)):
        raise BehindHorizon("The point is on or beyond the horizon, so it is not on the road in front of the camera.")
    return x, z


def road_to_image(h_inverse, x: float, z: float) -> tuple[float, float]:
    """Map one road point (metres) to normalized image coordinates. Refuses points behind the camera."""
    w = h_inverse[2][0] * x + h_inverse[2][1] * z + h_inverse[2][2]
    if not math.isfinite(w) or w <= HORIZON_EPS * _w_scale(h_inverse):
        raise BehindHorizon("The road point is behind the camera, so it has no place in the picture.")
    u = (h_inverse[0][0] * x + h_inverse[0][1] * z + h_inverse[0][2]) / w
    v = (h_inverse[1][0] * x + h_inverse[1][1] * z + h_inverse[1][2]) / w
    return u, v


def inverse_homography(h):
    return invert3(h)


def jacobian(h, u: float, v: float):
    """d(x, z) / d(u, v) at one image point."""
    w = _w(h, u, v)
    x, z = image_to_road(h, u, v)
    return [
        [(h[0][0] - x * h[2][0]) / w, (h[0][1] - x * h[2][1]) / w],
        [(h[1][0] - z * h[2][0]) / w, (h[1][1] - z * h[2][1]) / w],
    ]


# --- horizon and valid region --------------------------------------------------------------------------------------


def horizon(h) -> dict:
    """The image line where the road plane meets infinity: ``a*u + b*v + c = 0``; the road is where it is > 0."""
    a, b, c = h[2]
    segment = _clip_line_to_frame(a, b, c)
    return {
        "coefficients": [a, b, c],
        "visible_side": "a*u + b*v + c > 0",
        "in_frame": segment is not None,
        "segment": segment,
    }


def _clip_line_to_frame(a, b, c):
    points = []
    if abs(b) > 1e-15:
        for u in (0.0, 1.0):
            v = -(a * u + c) / b
            if 0.0 <= v <= 1.0:
                points.append([u, v])
    if abs(a) > 1e-15:
        for v in (0.0, 1.0):
            u = -(b * v + c) / a
            if 0.0 <= u <= 1.0:
                points.append([u, v])
    unique = []
    for point in points:
        if all(math.hypot(point[0] - q[0], point[1] - q[1]) > 1e-12 for q in unique):
            unique.append(point)
    return unique[:2] if len(unique) >= 2 else None


def convex_hull(points):
    pts = sorted({(float(p[0]), float(p[1])) for p in points})
    if len(pts) <= 2:
        return [list(p) for p in pts]

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return [list(p) for p in lower[:-1] + upper[:-1]]  # counter-clockwise (in u-right, v-up terms)


def _clip_half_plane(polygon, a, b, c):
    """Keep the part of ``polygon`` where a*u + b*v + c >= 0 (Sutherland-Hodgman)."""
    result = []
    n = len(polygon)
    for i in range(n):
        p, q = polygon[i], polygon[(i + 1) % n]
        fp, fq = a * p[0] + b * p[1] + c, a * q[0] + b * q[1] + c
        if fp >= 0:
            result.append(list(p))
        if (fp >= 0) != (fq >= 0):
            t = fp / (fp - fq)
            result.append([p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])])
    return result


def point_in_polygon(point, polygon) -> bool:
    """Ray-casting test; points on the boundary count as inside."""
    x, y = point
    inside = False
    n = len(polygon)
    if n < 3:
        return False
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        # on the edge
        cross = (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)
        if abs(cross) <= 1e-12 and min(x1, x2) - 1e-12 <= x <= max(x1, x2) + 1e-12 and min(y1, y2) - 1e-12 <= y <= max(y1, y2) + 1e-12:
            return True
        if (y1 > y) != (y2 > y):
            xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xi:
                inside = not inside
    return inside


def valid_region(h, image_points) -> tuple[list, list]:
    """(image polygon, road polygon): the hull of all reference picture points grown by 5 %, kept in the frame
    and on the road side of the horizon with a margin. Positions outside it are not trusted."""
    hull = convex_hull(image_points)
    if len(hull) < 3:
        raise MappingRefused(COLLINEAR_MESSAGE)
    cx = sum(p[0] for p in hull) / len(hull)
    cy = sum(p[1] for p in hull) / len(hull)
    grown = [[cx + (p[0] - cx) * (1 + REGION_EXPANSION), cy + (p[1] - cy) * (1 + REGION_EXPANSION)] for p in hull]
    region = grown
    for a, b, c in ((1.0, 0.0, 0.0), (-1.0, 0.0, 1.0), (0.0, 1.0, 0.0), (0.0, -1.0, 1.0)):
        region = _clip_half_plane(region, a, b, c)
    min_w = min(_w(h, u, v) for u, v in image_points)
    a, b, c = h[2]
    region = _clip_half_plane(region, a, b, c - HORIZON_MARGIN * min_w)
    if len(region) < 3:
        raise MappingRefused("The calibrated area is empty once the horizon is excluded. Check the reference points.")
    road = [list(image_to_road(h, u, v)) for u, v in region]
    return [[_r(u), _r(v)] for u, v in region], [[_r(x), _r(z)] for x, z in road]


def _r(value: float, digits: int = 6) -> float:
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


# --- evaluation --------------------------------------------------------------------------------------------------


def _rms(values):
    return math.sqrt(sum(v * v for v in values) / len(values)) if values else None


def point_error(h, image, road) -> float | None:
    try:
        x, z = image_to_road(h, image[0], image[1])
    except BehindHorizon:
        return None
    return math.hypot(x - road[0], z - road[1])


def leave_one_out(fit_pairs) -> dict:
    """Refit without each fit point in turn and measure that point's error (metres)."""
    if len(fit_pairs) < MIN_FIT_POINTS + 1:
        return {
            "rms_m": None,
            "max_m": None,
            "points": [],
            "note": f"Leave-one-out needs at least {MIN_FIT_POINTS + 1} fit points.",
        }
    errors = []
    points = []
    for index, (image, road) in enumerate(fit_pairs):
        rest = [pair for other, pair in enumerate(fit_pairs) if other != index]
        try:
            error = point_error(fit_homography(rest), image, road)
        except MappingRefused:
            error = None
        points.append({"index": index, "error_m": None if error is None else _r(error, 4)})
        if error is not None:
            errors.append(error)
    return {
        "rms_m": None if not errors else _r(_rms(errors), 4),
        "max_m": None if not errors else _r(max(errors), 4),
        "points": points,
        "note": "Each fit point was left out of the fit in turn and measured." if errors else "No leave-one-out fit was possible.",
    }


def calibrate(reference_points: list[dict], landmarks: dict[str, tuple[float, float]]) -> dict:
    """Fit, evaluate and describe one calibration.

    ``reference_points``: ``[{landmark_id, image: [u, v], use: "fit"|"check"}]``; ``landmarks``: id -> (x, z).
    Returns homography, inverse, fit, check, leave_one_out, valid regions, horizon, status and review_reason.
    """
    fit_pairs, check_rows = [], []
    for point in reference_points:
        pair = (tuple(point["image"]), tuple(landmarks[point["landmark_id"]]))
        if point["use"] == "fit":
            fit_pairs.append(pair)
        else:
            check_rows.append((point["landmark_id"], pair))
    h = fit_homography(fit_pairs)
    h_inverse = invert3(h)
    fit_errors = [point_error(h, image, road) for image, road in fit_pairs]
    check_points = []
    check_errors = []
    behind = []
    for landmark_id, (image, road) in check_rows:
        error = point_error(h, image, road)
        check_points.append({"landmark_id": landmark_id, "error_m": None if error is None else _r(error, 4)})
        if error is None:
            behind.append(landmark_id)
        else:
            check_errors.append(error)
    region_points = [image for image, _ in fit_pairs] + [
        image for landmark_id, (image, _) in check_rows if landmark_id not in behind
    ]
    region_image, region_road = valid_region(h, region_points)
    rms_check = _rms(check_errors)
    max_check = max(check_errors) if check_errors else None
    reasons = []
    if not check_rows:
        reasons.append("No check points were given, so the fit has not been measured at independent points.")
    if behind:
        reasons.append(f"Check point {', '.join(behind)} maps beyond the horizon.")
    if rms_check is not None and rms_check > CHECK_RMS_LIMIT_M:
        reasons.append(f"The check points are off by {rms_check:.2f} m on average (RMS), more than {CHECK_RMS_LIMIT_M:g} m.")
    if max_check is not None and max_check > CHECK_MAX_LIMIT_M:
        reasons.append(f"One check point is off by {max_check:.2f} m, more than {CHECK_MAX_LIMIT_M:g} m.")
    return {
        "homography": [[float(v) for v in row] for row in h],
        "inverse": [[float(v) for v in row] for row in h_inverse],
        "fit": {
            "method": "normalized DLT",
            "points_fit": len(fit_pairs),
            "rms_fit_m": _r(_rms([e for e in fit_errors if e is not None]) or 0.0, 4),
        },
        "check": {
            "points": check_points,
            "points_checked": len(check_rows),
            "rms_check_m": None if rms_check is None else _r(rms_check, 4),
            "max_check_m": None if max_check is None else _r(max_check, 4),
        },
        "leave_one_out": leave_one_out(fit_pairs),
        "valid_region_image": region_image,
        "valid_region_road": region_road,
        "horizon": horizon(h),
        "status": "needs_review" if reasons else "valid",
        "review_reason": " ".join(reasons),
    }


# --- detections -> road --------------------------------------------------------------------------------------------


def box_anchor(box) -> tuple[float, float]:
    """Bottom-centre of a normalized box ``{x, y, width, height}``: where it meets the road in the picture."""
    return box["x"] + box["width"] / 2.0, box["y"] + box["height"]


def away_from_camera(h, u: float, v: float, step: float = 0.01):
    """Unit road direction away from the camera at image point (u, v), or None near the horizon."""
    try:
        x0, z0 = image_to_road(h, u, v)
        x1, z1 = image_to_road(h, u, max(0.0, v - step))
    except ValueError:
        return None
    length = math.hypot(x1 - x0, z1 - z0)
    if not math.isfinite(length) or length < 1e-9:
        return None
    return (x1 - x0) / length, (z1 - z0) / length


def footprint_correction(h, u: float, v: float, road, cov):
    """Move a bottom-centre road point toward the vehicle centre and widen its covariance along the sight line.

    Returns ``(road, cov, radius)``. Without a usable direction the point is kept and only the covariance
    is widened (isotropically, by the larger sigma)."""
    direction = away_from_camera(h, u, v)
    if direction is None:
        extra = FOOTPRINT_SIGMA_ALONG_M**2
        cov = [[cov[0][0] + extra, cov[0][1]], [cov[1][0], cov[1][1] + extra]]
        return road, cov, CONFIDENCE_SCALE * math.sqrt(max(_sym2_max_eigen(cov), 0.0))
    dx, dz = direction
    moved = (road[0] + dx * FOOTPRINT_SHIFT_M, road[1] + dz * FOOTPRINT_SHIFT_M)
    a2, c2 = FOOTPRINT_SIGMA_ALONG_M**2, FOOTPRINT_SIGMA_ACROSS_M**2
    # R diag(a2, c2) R^T with R = [[dx, -dz], [dz, dx]]
    exx = dx * dx * a2 + dz * dz * c2
    exz = dx * dz * (a2 - c2)
    ezz = dz * dz * a2 + dx * dx * c2
    cov = [[cov[0][0] + exx, cov[0][1] + exz], [cov[1][0] + exz, cov[1][1] + ezz]]
    return moved, cov, CONFIDENCE_SCALE * math.sqrt(max(_sym2_max_eigen(cov), 0.0))


def position_covariance(h, u, v, *, box_height, frame_width, frame_height, calibration_rms_m):
    """2x2 road covariance (m^2) of one anchor, and its ~95 % radius in metres."""
    sigma_u = MIN_PIXEL_SIGMA / frame_width
    sigma_v = max(MIN_PIXEL_SIGMA, BOX_HEIGHT_SIGMA_SHARE * box_height * frame_height) / frame_height
    j = jacobian(h, u, v)
    su2, sv2 = sigma_u * sigma_u, sigma_v * sigma_v
    cxx = j[0][0] * j[0][0] * su2 + j[0][1] * j[0][1] * sv2
    cxz = j[0][0] * j[1][0] * su2 + j[0][1] * j[1][1] * sv2
    czz = j[1][0] * j[1][0] * su2 + j[1][1] * j[1][1] * sv2
    extra = (calibration_rms_m or 0.0) ** 2
    cov = [[cxx + extra, cxz], [cxz, czz + extra]]
    radius = CONFIDENCE_SCALE * math.sqrt(max(_sym2_max_eigen(cov), 0.0))
    return cov, radius


def classify_anchor(h, box, *, region_image, frame_height, edge_pixels: float = 1.5):
    """``(None, (x, z))`` for a usable anchor, else ``(reason, None)``. Never returns a made-up position."""
    u, v = box_anchor(box)
    try:
        x, z = image_to_road(h, u, v)
    except BehindHorizon:
        return "behind the horizon", None
    if v >= 1.0 - edge_pixels / frame_height:
        return "box touches frame edge", None
    if not point_in_polygon((u, v), region_image):
        return "outside calibrated area", None
    return None, (x, z)
