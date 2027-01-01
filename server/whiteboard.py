"""Portable whiteboard validation. No UI, network or filesystem dependencies."""
import json
import math
import re

MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
MAX_STROKES = 2000
MAX_POINTS = 100000
MAX_SHAPES = 500
MAX_TEXTS = 300
MAX_IMAGES = 20
MAX_EXTRA_PAGES = 29
MAX_COORD = 10000.0
MAX_IMAGE_SRC_CHARS = 600000
MAX_PATH_CHARS = 16000
MAX_POLYGON_POINTS = 500
MAX_Z = 100000.0

ID_PATTERN = re.compile(r"[a-zA-Z0-9_-]{1,80}\Z")
HEX_COLOR_PATTERN = re.compile(r"#[0-9a-fA-F]{6}\Z")
RGBA_COLOR_PATTERN = re.compile(r"(?:#[0-9a-fA-F]{6}|rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(?:\s*,\s*(?:0(?:\.\d+)?|1(?:\.0+)?))?\s*\))\Z")
IMAGE_DATA_URL_PATTERN = re.compile(r"data:image/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+\Z")
SAFE_PATH_PATTERN = re.compile(r"[MmLlHhVvCcSsQqTtAaZz0-9.,eE+\-\s]+\Z")

VALID_THEMES = ("blackboard", "slate", "whiteboard", "warm")
VALID_PATTERNS = ("none", "grid", "axes", "lined", "english", "tianzi", "staff")
VALID_BRUSHES = ("chalk", "pen", "pencil", "marker", "highlighter")
VALID_SHAPES = (
    "line", "dashed", "arrow", "double-arrow",
    "rect", "rounded-rect", "ellipse",
    "triangle", "right-triangle", "diamond",
    "axes", "polygon", "path",
)
VALID_TEXT_ALIGNS = ("left", "center", "right")


def valid_id(value):
    return isinstance(value, str) and ID_PATTERN.fullmatch(value) is not None


def _number(item):
    try:
        return type(item) in (int, float) and math.isfinite(item)
    except OverflowError:
        return False


def _coord(item):
    return _number(item) and -MAX_COORD <= item <= MAX_COORD


def _z_value(item):
    return _number(item) and -MAX_Z <= item <= MAX_Z


def _opacity_value(item):
    return _number(item) and 0.02 <= item <= 1.0


def _normalize_strokes(raw_strokes, seen, totals):
    if not isinstance(raw_strokes, list):
        raise ValueError("invalid_whiteboard_document")
    strokes = []
    for stroke in raw_strokes:
        totals["strokes"] += 1
        if totals["strokes"] > MAX_STROKES:
            raise ValueError("whiteboard_strokes_limit")
        if (not isinstance(stroke, dict) or not valid_id(stroke.get("id")) or stroke["id"] in seen
                or stroke.get("tool") not in ("pen", "eraser")
                or not isinstance(stroke.get("color"), str)
                or HEX_COLOR_PATTERN.fullmatch(stroke["color"]) is None
                or not _number(stroke.get("width")) or not 1 <= stroke["width"] <= 150
                or not isinstance(stroke.get("points"), list) or not stroke["points"]):
            raise ValueError("invalid_whiteboard_stroke")
        seen.add(stroke["id"])
        totals["points"] += len(stroke["points"])
        if totals["points"] > MAX_POINTS:
            raise ValueError("whiteboard_points_limit")
        points = []
        for point in stroke["points"]:
            if not isinstance(point, list) or len(point) not in (2, 3):
                raise ValueError("invalid_whiteboard_point")
            if not _coord(point[0]) or not _coord(point[1]):
                raise ValueError("invalid_whiteboard_point")
            if len(point) == 3:
                if not _number(point[2]) or not 0 <= point[2] <= 1:
                    raise ValueError("invalid_whiteboard_point")
                points.append([point[0], point[1], point[2]])
            else:
                points.append([point[0], point[1]])
        item = {
            "id": stroke["id"],
            "tool": stroke["tool"],
            "color": stroke["color"],
            "width": stroke["width"],
            "points": points,
        }
        if "brush" in stroke and stroke["brush"] is not None:
            if stroke["brush"] not in VALID_BRUSHES:
                raise ValueError("invalid_whiteboard_stroke")
            item["brush"] = stroke["brush"]
        if "seed" in stroke and stroke["seed"] is not None:
            if type(stroke["seed"]) is not int or not 0 <= stroke["seed"] <= 2147483647:
                raise ValueError("invalid_whiteboard_stroke")
            item["seed"] = stroke["seed"]
        if "z" in stroke and stroke["z"] is not None:
            if not _z_value(stroke["z"]):
                raise ValueError("invalid_whiteboard_stroke")
            item["z"] = stroke["z"]
        strokes.append(item)
    return strokes


def _normalize_shapes(raw_shapes, seen, totals):
    if not isinstance(raw_shapes, list):
        raise ValueError("invalid_whiteboard_document")
    shapes = []
    for shape in raw_shapes:
        totals["shapes"] += 1
        if totals["shapes"] > MAX_SHAPES:
            raise ValueError("whiteboard_shapes_limit")
        if (not isinstance(shape, dict) or not valid_id(shape.get("id")) or shape["id"] in seen
                or shape.get("shape") not in VALID_SHAPES
                or not isinstance(shape.get("color"), str)
                or HEX_COLOR_PATTERN.fullmatch(shape["color"]) is None
                or not _number(shape.get("width")) or not 0 <= shape["width"] <= 50
                or (shape["width"] < 1 and not shape.get("noStroke") and not shape.get("fill"))
                or not all(_coord(shape.get(k)) for k in ("x1", "y1", "x2", "y2"))):
            raise ValueError("invalid_whiteboard_shape")
        seen.add(shape["id"])
        item = {
            "id": shape["id"],
            "shape": shape["shape"],
            "color": shape["color"],
            "width": shape["width"],
            "x1": shape["x1"],
            "y1": shape["y1"],
            "x2": shape["x2"],
            "y2": shape["y2"],
        }
        fill = shape.get("fill")
        if fill:
            if not isinstance(fill, str) or RGBA_COLOR_PATTERN.fullmatch(fill) is None:
                raise ValueError("invalid_whiteboard_shape")
            item["fill"] = fill
        if shape["shape"] == "polygon":
            raw_pts = shape.get("points")
            if not isinstance(raw_pts, list) or not 2 <= len(raw_pts) <= MAX_POLYGON_POINTS:
                raise ValueError("invalid_whiteboard_shape")
            totals["points"] += len(raw_pts)
            if totals["points"] > MAX_POINTS:
                raise ValueError("whiteboard_points_limit")
            pts = []
            for pt in raw_pts:
                if not isinstance(pt, list) or len(pt) not in (2, 3) or not _coord(pt[0]) or not _coord(pt[1]):
                    raise ValueError("invalid_whiteboard_point")
                pts.append([pt[0], pt[1]])
            item["points"] = pts
            if isinstance(shape.get("closed"), bool):
                item["closed"] = shape["closed"]
        if shape["shape"] == "path":
            d = shape.get("d")
            if not isinstance(d, str) or not 2 <= len(d) <= MAX_PATH_CHARS or SAFE_PATH_PATTERN.fullmatch(d) is None:
                raise ValueError("invalid_whiteboard_shape")
            item["d"] = d
        if shape.get("fillRule") is not None:
            if shape["fillRule"] not in ("nonzero", "evenodd"):
                raise ValueError("invalid_whiteboard_shape")
            item["fillRule"] = shape["fillRule"]
        if shape.get("opacity") is not None:
            if not _opacity_value(shape["opacity"]):
                raise ValueError("invalid_whiteboard_shape")
            item["opacity"] = shape["opacity"]
        if shape.get("dash") is not None:
            dash = shape["dash"]
            if not isinstance(dash, list) or len(dash) > 6 or not all(_number(n) and 0 <= n <= 200 for n in dash):
                raise ValueError("invalid_whiteboard_shape")
            item["dash"] = list(dash)
        if shape.get("noStroke") is True:
            item["noStroke"] = True
        if shape.get("radius") is not None:
            if not _number(shape["radius"]) or not 0 <= shape["radius"] <= 500:
                raise ValueError("invalid_whiteboard_shape")
            item["radius"] = shape["radius"]
        if shape.get("rotation") is not None:
            if not _number(shape["rotation"]) or not -360 <= shape["rotation"] <= 360:
                raise ValueError("invalid_whiteboard_shape")
            item["rotation"] = shape["rotation"]
        if shape.get("z") is not None:
            if not _z_value(shape["z"]):
                raise ValueError("invalid_whiteboard_shape")
            item["z"] = shape["z"]
        shapes.append(item)
    return shapes


def _normalize_texts(raw_texts, seen, totals):
    if not isinstance(raw_texts, list):
        raise ValueError("invalid_whiteboard_document")
    texts = []
    for entry in raw_texts:
        totals["texts"] += 1
        if totals["texts"] > MAX_TEXTS:
            raise ValueError("whiteboard_texts_limit")
        if (not isinstance(entry, dict) or not valid_id(entry.get("id")) or entry["id"] in seen
                or not _coord(entry.get("x")) or not _coord(entry.get("y"))
                or not isinstance(entry.get("text"), str) or not 1 <= len(entry["text"]) <= 2000
                or not isinstance(entry.get("color"), str)
                or HEX_COLOR_PATTERN.fullmatch(entry["color"]) is None
                or not _number(entry.get("fontSize")) or not 10 <= entry["fontSize"] <= 160):
            raise ValueError("invalid_whiteboard_text")
        seen.add(entry["id"])
        item = {
            "id": entry["id"],
            "x": entry["x"],
            "y": entry["y"],
            "text": entry["text"],
            "color": entry["color"],
            "fontSize": entry["fontSize"],
        }
        if entry.get("bold") is True:
            item["bold"] = True
        if entry.get("align") is not None:
            if entry["align"] not in VALID_TEXT_ALIGNS:
                raise ValueError("invalid_whiteboard_text")
            item["align"] = entry["align"]
        if entry.get("bg"):
            if not isinstance(entry["bg"], str) or RGBA_COLOR_PATTERN.fullmatch(entry["bg"]) is None:
                raise ValueError("invalid_whiteboard_text")
            item["bg"] = entry["bg"]
        if entry.get("opacity") is not None:
            if not _opacity_value(entry["opacity"]):
                raise ValueError("invalid_whiteboard_text")
            item["opacity"] = entry["opacity"]
        if entry.get("z") is not None:
            if not _z_value(entry["z"]):
                raise ValueError("invalid_whiteboard_text")
            item["z"] = entry["z"]
        texts.append(item)
    return texts


def _normalize_images(raw_images, seen, totals):
    if not isinstance(raw_images, list):
        raise ValueError("invalid_whiteboard_document")
    images = []
    for entry in raw_images:
        totals["images"] += 1
        if totals["images"] > MAX_IMAGES:
            raise ValueError("whiteboard_images_limit")
        if (not isinstance(entry, dict) or not valid_id(entry.get("id")) or entry["id"] in seen
                or not _coord(entry.get("x")) or not _coord(entry.get("y"))
                or not _number(entry.get("w")) or not 10 <= entry["w"] <= MAX_COORD
                or not _number(entry.get("h")) or not 10 <= entry["h"] <= MAX_COORD
                or not isinstance(entry.get("src"), str) or len(entry["src"]) > MAX_IMAGE_SRC_CHARS
                or IMAGE_DATA_URL_PATTERN.fullmatch(entry["src"]) is None):
            raise ValueError("invalid_whiteboard_image")
        seen.add(entry["id"])
        item = {
            "id": entry["id"],
            "x": entry["x"],
            "y": entry["y"],
            "w": entry["w"],
            "h": entry["h"],
            "src": entry["src"],
        }
        if entry.get("opacity") is not None:
            if not _opacity_value(entry["opacity"]):
                raise ValueError("invalid_whiteboard_image")
            item["opacity"] = entry["opacity"]
        if entry.get("z") is not None:
            if not _z_value(entry["z"]):
                raise ValueError("invalid_whiteboard_image")
            item["z"] = entry["z"]
        images.append(item)
    return images


def _normalize_page_extras(source, target, seen, totals):
    if "theme" in source and source["theme"] is not None:
        if source["theme"] not in VALID_THEMES:
            raise ValueError("invalid_whiteboard_document")
        target["theme"] = source["theme"]
    if "pattern" in source and source["pattern"] is not None:
        if source["pattern"] not in VALID_PATTERNS:
            raise ValueError("invalid_whiteboard_document")
        target["pattern"] = source["pattern"]
    if "shapes" in source and source["shapes"] is not None:
        shapes = _normalize_shapes(source["shapes"], seen, totals)
        if shapes:
            target["shapes"] = shapes
    if "texts" in source and source["texts"] is not None:
        texts = _normalize_texts(source["texts"], seen, totals)
        if texts:
            target["texts"] = texts
    if "images" in source and source["images"] is not None:
        images = _normalize_images(source["images"], seen, totals)
        if images:
            target["images"] = images


def normalize_document(value):
    if (not isinstance(value, dict) or type(value.get("schemaVersion")) is not int
            or value["schemaVersion"] != 1 or not valid_id(value.get("id"))
            or type(value.get("width")) is not int or value["width"] != 1000
            or type(value.get("height")) is not int or value["height"] != 600
            or not isinstance(value.get("title"), str) or len(value["title"]) > 100
            or not isinstance(value.get("strokes"), list)):
        raise ValueError("invalid_whiteboard_document")

    seen = set()
    totals = {"strokes": 0, "points": 0, "shapes": 0, "texts": 0, "images": 0}
    strokes = _normalize_strokes(value["strokes"], seen, totals)

    document = {
        "schemaVersion": 1,
        "id": value["id"],
        "title": value["title"].strip() or "自由白板",
        "width": 1000,
        "height": 600,
        "strokes": strokes,
    }
    _normalize_page_extras(value, document, seen, totals)

    if "pages" in value and value["pages"] is not None:
        if not isinstance(value["pages"], list) or len(value["pages"]) > MAX_EXTRA_PAGES:
            raise ValueError("invalid_whiteboard_document")
        page_ids = set()
        pages = []
        for raw_page in value["pages"]:
            if (not isinstance(raw_page, dict) or not valid_id(raw_page.get("id"))
                    or raw_page["id"] in page_ids or not isinstance(raw_page.get("strokes"), list)):
                raise ValueError("invalid_whiteboard_document")
            page_ids.add(raw_page["id"])
            page_obj = {
                "id": raw_page["id"],
                "strokes": _normalize_strokes(raw_page["strokes"], seen, totals),
            }
            _normalize_page_extras(raw_page, page_obj, seen, totals)
            pages.append(page_obj)
        if pages:
            document["pages"] = pages

    encoded = json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(encoded.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise ValueError("whiteboard_document_too_large")
    return document, encoded
