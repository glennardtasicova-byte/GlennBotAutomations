"""
Rich Excel formatting, Table layout, AutoFilter, and Data Validation (Dropdown)
parsing, normalization, and OpenXML (.xlsx) serialization helpers for GlennBot
Spread Sheet Modal & Excel Access Portal.
"""
import re
import zipfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
from typing import Any, Dict, List, Optional, Set, Tuple

# Standard Excel indexed color palette (subset of most common indices 0..63)
_EXCEL_INDEXED_COLORS: Dict[int, str] = {
    0: "#000000", 1: "#ffffff", 2: "#ff0000", 3: "#00ff00", 4: "#0000ff",
    5: "#ffff00", 6: "#ff00ff", 7: "#00ffff", 8: "#000000", 9: "#ffffff",
    10: "#ff0000", 11: "#00ff00", 12: "#0000ff", 13: "#ffff00", 14: "#ff00ff",
    15: "#00ffff", 16: "#800000", 17: "#008000", 18: "#000080", 19: "#808000",
    20: "#800080", 21: "#008080", 22: "#c0c0c0", 23: "#808080", 24: "#9999ff",
    25: "#993366", 26: "#ffffcc", 27: "#ccffff", 28: "#660066", 29: "#ff8080",
    30: "#0066cc", 31: "#ccccff", 32: "#000080", 33: "#ff00ff", 34: "#ffff00",
    35: "#00ffff", 36: "#800080", 37: "#800000", 38: "#008080", 39: "#0000ff",
    40: "#00ccff", 41: "#ccffff", 42: "#ccffcc", 43: "#ffff99", 44: "#99ccff",
    45: "#ff99cc", 46: "#cc99ff", 47: "#ffcc99", 48: "#3366ff", 49: "#33cccc",
    50: "#99cc00", 51: "#ffcc00", 52: "#ff9900", 53: "#ff6600", 54: "#666699",
    55: "#969696", 56: "#003366", 57: "#339966", 58: "#003300", 59: "#333300",
    60: "#993300", 61: "#993366", 62: "#333399", 63: "#333333",
}

# Default Office 2013+ Theme Colors (theme indices 0..9)
_DEFAULT_OFFICE_THEME_COLORS: List[str] = [
    "#ffffff",  # 0: lt1 (background 1)
    "#000000",  # 1: dk1 (text 1)
    "#e7e6e6",  # 2: lt2 (background 2)
    "#44546a",  # 3: dk2 (text 2)
    "#4472c4",  # 4: accent1 (blue)
    "#ed7d31",  # 5: accent2 (orange)
    "#a5a5a5",  # 6: accent3 (gray)
    "#ffc000",  # 7: accent4 (gold)
    "#5b9bd5",  # 8: accent5 (light blue)
    "#70ad47",  # 9: accent6 (green)
]

# Built-in Excel TableStyle presets -> clean readable header/stripe/border colors
_TABLE_STYLE_PALETTES: Dict[str, Dict[str, str]] = {
    "blue": {"header_bg": "#1e40af", "header_fg": "#ffffff", "stripe_bg": "#eff6ff", "border_color": "#93c5fd"},
    "emerald": {"header_bg": "#047857", "header_fg": "#ffffff", "stripe_bg": "#ecfdf5", "border_color": "#6ee7b7"},
    "slate": {"header_bg": "#1e293b", "header_fg": "#ffffff", "stripe_bg": "#f1f5f9", "border_color": "#cbd5e1"},
    "amber": {"header_bg": "#b45309", "header_fg": "#ffffff", "stripe_bg": "#fffbeb", "border_color": "#fcd34d"},
    "rose": {"header_bg": "#be123c", "header_fg": "#ffffff", "stripe_bg": "#fff1f2", "border_color": "#fda4af"},
}

_COORD_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([1-9][0-9]*)$")
_RANGE_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([1-9][0-9]*)(?::\$?([A-Za-z]{1,3})\$?([1-9][0-9]*))?$")
_HEX6_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
_HEX8_RE = re.compile(r"^#?([0-9a-fA-F]{8})$")


def col_letter_to_idx(col_str: str) -> int:
    idx = 0
    for ch in str(col_str or "").strip().upper():
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def col_idx_to_letter(idx: int) -> str:
    n = int(idx) + 1
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out or "A"


def parse_cell_coord(raw: str) -> Optional[Tuple[str, int, int]]:
    m = _COORD_RE.match(str(raw or "").strip())
    if not m:
        return None
    col_l = m.group(1).upper()
    row_n = int(m.group(2))
    return col_l, col_letter_to_idx(col_l), row_n


def parse_a1_range(raw: str) -> Optional[Dict[str, Any]]:
    s = str(raw or "").strip()
    if "!" in s:
        s = s.split("!", 1)[-1].strip()
    m = _RANGE_RE.match(s)
    if not m:
        return None
    c1_l = m.group(1).upper()
    r1 = int(m.group(2))
    c2_l = (m.group(3) or c1_l).upper()
    r2 = int(m.group(4) or r1)
    c1 = col_letter_to_idx(c1_l)
    c2 = col_letter_to_idx(c2_l)
    if c1 > c2:
        c1, c2 = c2, c1
        c1_l, c2_l = c2_l, c1_l
    if r1 > r2:
        r1, r2 = r2, r1
    return {
        "ref": f"{c1_l}{r1}:{c2_l}{r2}",
        "start_col": c1,
        "end_col": c2,
        "start_row": r1,
        "end_row": r2,
    }


def vba_bgr_to_hex(bgr_val: Any) -> str:
    """Convert Excel VBA Long BGR color (e.g. 255 -> #ff0000, 16711680 -> #0000ff) to #rrggbb."""
    try:
        num = int(float(bgr_val))
        if num < 0:
            return ""
        r = num & 0xFF
        g = (num >> 8) & 0xFF
        b = (num >> 16) & 0xFF
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:
        return ""


def normalize_hex_color(raw: Any) -> str:
    """Normalize #RRGGBB, RRGGBB, AARRGGBB (OpenXML), or integer VBA BGR into lowercase #rrggbb."""
    if raw is None or isinstance(raw, bool):
        return ""
    if isinstance(raw, (int, float)):
        return vba_bgr_to_hex(raw)
    s = str(raw).strip()
    if not s:
        return ""
    if s.isdigit():
        return vba_bgr_to_hex(int(s))
    m6 = _HEX6_RE.match(s)
    if m6:
        return f"#{m6.group(1).lower()}"
    m8 = _HEX8_RE.match(s)
    if m8:
        # OpenXML uses AARRGGBB — drop alpha if AA != 00
        hex8 = m8.group(1).lower()
        if hex8[:2] == "00":
            return ""
        return f"#{hex8[2:]}"
    return ""


def _apply_excel_tint(hex_color: str, tint: float) -> str:
    """Blend an RGB color toward white (tint > 0) or black (tint < 0) per OpenXML spec."""
    norm = normalize_hex_color(hex_color)
    if not norm:
        return ""
    try:
        t = float(tint)
    except Exception:
        return norm
    if abs(t) < 1e-6:
        return norm
    r = int(norm[1:3], 16)
    g = int(norm[3:5], 16)
    b = int(norm[5:7], 16)
    if t > 0:
        r = int(round(r + (255 - r) * t))
        g = int(round(g + (255 - g) * t))
        b = int(round(b + (255 - b) * t))
    else:
        factor = 1.0 + t
        r = int(round(r * factor))
        g = int(round(g * factor))
        b = int(round(b * factor))
    r = max(0, min(255, r))
    g = max(0, min(255, g))
    b = max(0, min(255, b))
    return f"#{r:02x}{g:02x}{b:02x}"


def _resolve_xml_color_el(el: Optional[ET.Element], theme_colors: List[str]) -> str:
    if el is None:
        return ""
    rgb = el.attrib.get("rgb")
    if rgb:
        return normalize_hex_color(rgb)
    theme_attr = el.attrib.get("theme")
    if theme_attr is not None:
        try:
            t_idx = int(theme_attr)
            if 0 <= t_idx < len(theme_colors):
                base_hex = theme_colors[t_idx]
                tint_attr = el.attrib.get("tint")
                if tint_attr is not None:
                    return _apply_excel_tint(base_hex, float(tint_attr))
                return base_hex
        except Exception:
            pass
    indexed_attr = el.attrib.get("indexed")
    if indexed_attr is not None:
        try:
            i_idx = int(indexed_attr)
            if i_idx in _EXCEL_INDEXED_COLORS:
                return _EXCEL_INDEXED_COLORS[i_idx]
        except Exception:
            pass
    return ""


def _parse_theme_colors_from_zip(zf: zipfile.ZipFile, names: Set[str]) -> List[str]:
    colors = list(_DEFAULT_OFFICE_THEME_COLORS)
    theme_path = next((n for n in names if n.startswith("xl/theme/theme") and n.endswith(".xml")), "")
    if not theme_path:
        return colors
    try:
        root = ET.fromstring(zf.read(theme_path))
        slot_order = ["lt1", "dk1", "lt2", "dk2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6"]
        for clr_scheme in root.iter():
            if clr_scheme.tag.endswith("}clrScheme") or clr_scheme.tag == "clrScheme":
                for slot_idx, slot_name in enumerate(slot_order):
                    for child in clr_scheme:
                        if child.tag.endswith(f"}}{slot_name}") or child.tag == slot_name:
                            for c_node in child:
                                val = c_node.attrib.get("lastClr") or c_node.attrib.get("val") or ""
                                norm = normalize_hex_color(val)
                                if norm:
                                    colors[slot_idx] = norm
                            break
                break
    except Exception:
        pass
    return colors


def normalize_cell_style_entry(raw: Any) -> Dict[str, Any]:
    """Sanitize a single cell style dict to compact canonical keys, preserving exact per-side borders."""
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {}
    if raw.get("b") or raw.get("bold"):
        out["b"] = True
    if raw.get("i") or raw.get("italic"):
        out["i"] = True
    if raw.get("u") or raw.get("underline"):
        out["u"] = True
    if raw.get("wrap") or raw.get("wrapText"):
        out["wrap"] = True

    # Support explicit per-side borders (`bt`, `br`, `bb`, `bl`, or nested `borders: {t,r,b,l}`)
    # while staying 100% backward-compatible with legacy boolean `border: true` (all 4 sides).
    nested_b = raw.get("borders") if isinstance(raw.get("borders"), dict) else None
    has_explicit_side_keys = any(
        k in raw
        for k in ("bt", "br", "bb", "bl", "border_top", "border_right", "border_bottom", "border_left", "borderTop", "borderRight", "borderBottom", "borderLeft")
    ) or (nested_b is not None)

    if has_explicit_side_keys:
        bt = bool(raw.get("bt") or raw.get("border_top") or raw.get("borderTop") or (nested_b and (nested_b.get("t") or nested_b.get("top"))))
        br = bool(raw.get("br") or raw.get("border_right") or raw.get("borderRight") or (nested_b and (nested_b.get("r") or nested_b.get("right"))))
        bb = bool(raw.get("bb") or raw.get("border_bottom") or raw.get("borderBottom") or (nested_b and (nested_b.get("b") or nested_b.get("bottom"))))
        bl = bool(raw.get("bl") or raw.get("border_left") or raw.get("borderLeft") or (nested_b and (nested_b.get("l") or nested_b.get("left"))))
        if bt:
            out["bt"] = True
        if br:
            out["br"] = True
        if bb:
            out["bb"] = True
        if bl:
            out["bl"] = True
        if bt and br and bb and bl:
            out["border"] = True
    elif raw.get("border") is True or (isinstance(raw.get("borders"), bool) and raw.get("borders") is True):
        out["border"] = True
        out["bt"] = True
        out["br"] = True
        out["bb"] = True
        out["bl"] = True

    fg = normalize_hex_color(raw.get("fg") or raw.get("color") or raw.get("font_color"))
    if fg:
        out["fg"] = fg
    bg = normalize_hex_color(raw.get("bg") or raw.get("fill") or raw.get("bg_color") or raw.get("background"))
    if bg:
        out["bg"] = bg
    align = str(raw.get("align") or raw.get("horizontal") or "").strip().lower()
    if align in ("left", "center", "right"):
        out["align"] = align
    has_any_border = bool(out.get("border") or out.get("bt") or out.get("br") or out.get("bb") or out.get("bl"))
    bc = normalize_hex_color(raw.get("border_color") or raw.get("bc"))
    if bc and has_any_border:
        out["bc"] = bc
    return out


def normalize_cell_styles_map(raw_styles: Any) -> Dict[str, Dict[str, Any]]:
    if not isinstance(raw_styles, dict):
        return {}
    clean: Dict[str, Dict[str, Any]] = {}
    for k, v in raw_styles.items():
        parsed = parse_cell_coord(str(k))
        if not parsed:
            continue
        coord = f"{parsed[0]}{parsed[2]}"
        entry = normalize_cell_style_entry(v)
        if entry:
            clean[coord] = entry
    return clean


def normalize_auto_filter(raw_af: Any) -> Optional[Dict[str, Any]]:
    if not raw_af:
        return None
    if isinstance(raw_af, str):
        parsed = parse_a1_range(raw_af)
        if not parsed:
            return None
        return {
            "ref": parsed["ref"],
            "header_row": parsed["start_row"],
            "start_col": parsed["start_col"],
            "end_col": parsed["end_col"],
            "end_row": parsed["end_row"],
        }
    if isinstance(raw_af, dict):
        ref_str = str(raw_af.get("ref") or "").strip()
        if ref_str:
            parsed = parse_a1_range(ref_str)
            if parsed:
                return {
                    "ref": parsed["ref"],
                    "header_row": int(raw_af.get("header_row") or parsed["start_row"]),
                    "start_col": int(raw_af.get("start_col") if raw_af.get("start_col") is not None else parsed["start_col"]),
                    "end_col": int(raw_af.get("end_col") if raw_af.get("end_col") is not None else parsed["end_col"]),
                    "end_row": int(raw_af.get("end_row") or parsed["end_row"]),
                }
        try:
            hr = int(raw_af.get("header_row") or 0)
            sc = int(raw_af.get("start_col") if raw_af.get("start_col") is not None else -1)
            ec = int(raw_af.get("end_col") if raw_af.get("end_col") is not None else -1)
            er = int(raw_af.get("end_row") or hr)
            if hr >= 1 and sc >= 0 and ec >= sc:
                return {
                    "ref": f"{col_idx_to_letter(sc)}{hr}:{col_idx_to_letter(ec)}{max(hr, er)}",
                    "header_row": hr,
                    "start_col": sc,
                    "end_col": ec,
                    "end_row": max(hr, er),
                }
        except Exception:
            return None
    return None


def _resolve_formula_options(formula_str: str, current_sheet_name: str, sheets_by_name: Dict[str, Dict[str, Any]]) -> List[str]:
    """Resolve Excel Data Validation list formula1 into concrete dropdown string options."""
    raw = str(formula_str or "").strip()
    if not raw:
        return []
    # Case 1: Literal quoted list e.g. "Yes,No,Pending" or ="Yes,No,Pending"
    unwrapped = raw
    if unwrapped.startswith("="):
        unwrapped = unwrapped[1:].strip()
    if (unwrapped.startswith('"') and unwrapped.endswith('"')) or (unwrapped.startswith("'") and unwrapped.endswith("'") and "!" not in unwrapped):
        inner = unwrapped[1:-1]
        return [item.strip() for item in inner.split(",") if item.strip()]
    # Case 2: Cell range reference e.g. =Lists!$A$1:$A$10 or =$H$2:$H$6 or 'Drop Down'!$A$2:$A$5
    target_sheet = current_sheet_name
    range_part = unwrapped
    if "!" in unwrapped:
        sh_part, range_part = unwrapped.split("!", 1)
        sh_clean = sh_part.strip()
        if sh_clean.startswith("'") and sh_clean.endswith("'"):
            sh_clean = sh_clean[1:-1].replace("''", "'")
        if sh_clean:
            target_sheet = sh_clean
    parsed = parse_a1_range(range_part)
    if parsed:
        sh_obj = sheets_by_name.get(target_sheet.lower())
        if sh_obj and isinstance(sh_obj.get("cells"), dict):
            cells_map = sh_obj["cells"]
            vals: List[str] = []
            seen: Set[str] = set()
            max_r = min(parsed["end_row"], parsed["start_row"] + 250)
            max_c = min(parsed["end_col"], parsed["start_col"] + 20)
            for r in range(parsed["start_row"], max_r + 1):
                for c in range(parsed["start_col"], max_c + 1):
                    coord = f"{col_idx_to_letter(c)}{r}"
                    v = str(cells_map.get(coord) or "").strip()
                    if v and v not in seen:
                        seen.add(v)
                        vals.append(v)
            if vals:
                return vals
    # Case 3: Plain comma-separated string without quotes
    if "," in unwrapped and ":" not in unwrapped:
        return [item.strip() for item in unwrapped.split(",") if item.strip()]
    return []


def normalize_data_validations(raw_dvs: Any, current_sheet_name: str = "Sheet1", sheets_by_name: Optional[Dict[str, Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    if not isinstance(raw_dvs, list):
        return []
    out: List[Dict[str, Any]] = []
    seen_keys: Set[Tuple[str, Tuple[str, ...]]] = set()
    sh_lookup = sheets_by_name or {}
    for item in raw_dvs:
        if not isinstance(item, dict):
            continue
        sqref = " ".join(str(item.get("sqref") or item.get("ref") or "").upper().split())
        if not sqref:
            continue
        raw_opts = item.get("options")
        opts: List[str] = []
        if isinstance(raw_opts, list):
            for o in raw_opts:
                s = str(o or "").strip()
                if s and s not in opts:
                    opts.append(s)
        elif isinstance(raw_opts, str) and raw_opts.strip():
            for o in raw_opts.split(","):
                s = o.strip()
                if s and s not in opts:
                    opts.append(s)
        formula = str(item.get("formula") or item.get("formula1") or "").strip()
        if not opts and formula:
            opts = _resolve_formula_options(formula, current_sheet_name, sh_lookup)
        if not opts and not formula:
            continue
        dedup_key = (sqref, tuple(opts[:100]))
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        entry: Dict[str, Any] = {
            "sqref": sqref,
            "options": opts[:200],
        }
        if formula:
            entry["formula"] = formula
        out.append(entry)
    return out


def _palette_for_excel_table_style(style_name: str) -> Dict[str, str]:
    low = str(style_name or "").lower()
    if any(k in low for k in ("green", "stylemedium4", "stylemedium7", "stylelight4", "stylelight7", "stylemedium14", "emerald")):
        return dict(_TABLE_STYLE_PALETTES["emerald"])
    if any(k in low for k in ("orange", "gold", "yellow", "stylemedium3", "stylemedium5", "stylelight3", "amber")):
        return dict(_TABLE_STYLE_PALETTES["amber"])
    if any(k in low for k in ("red", "rose", "stylemedium10", "stylelight10")):
        return dict(_TABLE_STYLE_PALETTES["rose"])
    if any(k in low for k in ("dark", "gray", "grey", "black", "stylelight1", "stylemedium1", "slate")):
        return dict(_TABLE_STYLE_PALETTES["slate"])
    return dict(_TABLE_STYLE_PALETTES["blue"])


def normalize_tables(raw_tables: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_tables, list):
        return []
    out: List[Dict[str, Any]] = []
    for idx, t in enumerate(raw_tables, start=1):
        if not isinstance(t, dict):
            continue
        parsed = parse_a1_range(str(t.get("ref") or ""))
        if not parsed:
            continue
        style_name = str(t.get("style_name") or t.get("style") or "TableStyleMedium2").strip()
        pal = _palette_for_excel_table_style(style_name)
        out.append({
            "name": str(t.get("name") or f"Table{idx}").strip(),
            "ref": parsed["ref"],
            "header_row": bool(t.get("header_row", True)),
            "banded_rows": bool(t.get("banded_rows", True)),
            "style_name": style_name,
            "header_bg": normalize_hex_color(t.get("header_bg")) or pal["header_bg"],
            "header_fg": normalize_hex_color(t.get("header_fg")) or pal["header_fg"],
            "stripe_bg": normalize_hex_color(t.get("stripe_bg")) or pal["stripe_bg"],
            "border_color": normalize_hex_color(t.get("border_color")) or pal["border_color"],
        })
    return out


def parse_xlsx_formatting_from_zip(
    zf: zipfile.ZipFile,
    names: Set[str],
    sheet_entries: List[Dict[str, str]],
    parsed_sheets: List[Dict[str, Any]],
) -> None:
    """
    Enrich `parsed_sheets` in-place with:
      - cell_styles (bold, italic, underline, fg, bg, align, border, wrap)
      - wrap_cells (merged with cell_styles wrap)
      - auto_filter
      - data_validations (dropdown lists + range references resolved across sheets)
      - tables (xl/tables/table*.xml)
    """
    theme_colors = _parse_theme_colors_from_zip(zf, names)

    # 1. Parse xl/styles.xml -> fonts, fills, borders, cellXfs
    fonts: List[Dict[str, Any]] = []
    fills: List[str] = []
    borders: List[Tuple[bool, bool, bool, bool, str]] = []
    xf_styles: List[Dict[str, Any]] = []

    if "xl/styles.xml" in names:
        try:
            st_root = ET.fromstring(zf.read("xl/styles.xml"))
            for child in st_root:
                tag = child.tag.split("}")[-1]
                if tag == "fonts":
                    for f_el in child:
                        if f_el.tag.split("}")[-1] != "font":
                            continue
                        f_info: Dict[str, Any] = {}
                        for sub in f_el:
                            st = sub.tag.split("}")[-1]
                            if st == "b":
                                if str(sub.attrib.get("val", "1")).lower() not in ("0", "false"):
                                    f_info["b"] = True
                            elif st == "i":
                                if str(sub.attrib.get("val", "1")).lower() not in ("0", "false"):
                                    f_info["i"] = True
                            elif st == "u":
                                if str(sub.attrib.get("val", "single")).lower() not in ("none", "0", "false"):
                                    f_info["u"] = True
                            elif st == "color":
                                col_hex = _resolve_xml_color_el(sub, theme_colors)
                                if col_hex:
                                    f_info["fg"] = col_hex
                        fonts.append(f_info)
                elif tag == "fills":
                    for fill_el in child:
                        if fill_el.tag.split("}")[-1] != "fill":
                            continue
                        bg_hex = ""
                        for sub in fill_el:
                            if sub.tag.split("}")[-1] == "patternFill":
                                ptype = str(sub.attrib.get("patternType") or "").lower()
                                if ptype and ptype not in ("none", "gray125"):
                                    fg_node = None
                                    bg_node = None
                                    for c_sub in sub:
                                        ct = c_sub.tag.split("}")[-1]
                                        if ct == "fgColor":
                                            fg_node = c_sub
                                        elif ct == "bgColor":
                                            bg_node = c_sub
                                    bg_hex = _resolve_xml_color_el(fg_node, theme_colors) or _resolve_xml_color_el(bg_node, theme_colors)
                        fills.append(bg_hex)
                elif tag == "borders":
                    for brd_el in child:
                        if brd_el.tag.split("}")[-1] != "border":
                            continue
                        bt = False
                        br = False
                        bb = False
                        bl = False
                        b_col = ""
                        for side in brd_el:
                            st = side.tag.split("}")[-1]
                            if st in ("left", "right", "top", "bottom"):
                                b_style = str(side.attrib.get("style") or "").strip().lower()
                                if b_style and b_style != "none":
                                    if st == "top":
                                        bt = True
                                    elif st == "right":
                                        br = True
                                    elif st == "bottom":
                                        bb = True
                                    elif st == "left":
                                        bl = True
                                    if not b_col:
                                        for c_sub in side:
                                            if c_sub.tag.split("}")[-1] == "color":
                                                b_col = _resolve_xml_color_el(c_sub, theme_colors)
                        borders.append((bt, br, bb, bl, b_col))
                elif tag == "cellXfs":
                    for xf in child:
                        if xf.tag.split("}")[-1] != "xf":
                            continue
                        style_dict: Dict[str, Any] = {}
                        try:
                            f_id = int(xf.attrib.get("fontId") or 0)
                            if 0 <= f_id < len(fonts):
                                style_dict.update(fonts[f_id])
                        except Exception:
                            pass
                        try:
                            fill_id = int(xf.attrib.get("fillId") or 0)
                            if 0 <= fill_id < len(fills) and fills[fill_id]:
                                # Skip plain white fill on default cells unless explicitly useful
                                if fills[fill_id] != "#ffffff":
                                    style_dict["bg"] = fills[fill_id]
                        except Exception:
                            pass
                        try:
                            brd_id = int(xf.attrib.get("borderId") or 0)
                            if 0 <= brd_id < len(borders):
                                bt, br, bb, bl, b_col = borders[brd_id]
                                if bt or br or bb or bl:
                                    if bt:
                                        style_dict["bt"] = True
                                    if br:
                                        style_dict["br"] = True
                                    if bb:
                                        style_dict["bb"] = True
                                    if bl:
                                        style_dict["bl"] = True
                                    if bt and br and bb and bl:
                                        style_dict["border"] = True
                                    if b_col:
                                        style_dict["bc"] = b_col
                        except Exception:
                            pass
                        for sub in xf:
                            if sub.tag.split("}")[-1] == "alignment":
                                wt = str(sub.attrib.get("wrapText") or "").lower()
                                if wt in ("1", "true"):
                                    style_dict["wrap"] = True
                                ha = str(sub.attrib.get("horizontal") or "").lower()
                                if ha in ("left", "center", "right"):
                                    style_dict["align"] = ha
                        xf_styles.append(style_dict)
        except Exception:
            pass

    # Build lookup map for cross-sheet Data Validation range resolution
    sheets_by_name: Dict[str, Dict[str, Any]] = {
        str(sh.get("name") or "").strip().lower(): sh for sh in parsed_sheets
    }

    # 2. Per-worksheet styles, autoFilter, dataValidations, and tables
    for idx_s, sh_obj in enumerate(parsed_sheets):
        if idx_s >= len(sheet_entries):
            break
        w_path = sheet_entries[idx_s]["path"]
        if w_path not in names:
            alt = f"xl/worksheets/sheet{idx_s + 1}.xml"
            w_path = alt if alt in names else ""
        if not w_path or w_path not in names:
            continue

        cell_styles: Dict[str, Dict[str, Any]] = {}
        wrap_map: Dict[str, bool] = sh_obj.setdefault("wrap_cells", {})
        auto_filter_obj: Optional[Dict[str, Any]] = None
        raw_dvs: List[Dict[str, Any]] = []
        tables_list: List[Dict[str, Any]] = []

        try:
            ws_root = ET.fromstring(zf.read(w_path))

            # Walk cells for style indices (s="...")
            for row_el in ws_root.iter():
                tag_r = row_el.tag.split("}")[-1]
                if tag_r == "c":
                    s_attr = row_el.attrib.get("s")
                    ref = row_el.attrib.get("r") or ""
                    if s_attr is not None and ref and xf_styles:
                        try:
                            s_idx = int(s_attr)
                            if 0 <= s_idx < len(xf_styles):
                                st = dict(xf_styles[s_idx])
                                # Ignore pure default black font if no other style
                                if st.get("fg") == "#000000" and len(st) == 1:
                                    st = {}
                                if st:
                                    parsed_c = parse_cell_coord(ref)
                                    norm_ref = f"{parsed_c[0]}{parsed_c[2]}" if parsed_c else ref.upper()
                                    if st.get("wrap"):
                                        wrap_map[norm_ref] = True
                                    cell_styles[norm_ref] = st
                        except Exception:
                            pass
                elif tag_r == "autoFilter":
                    af_ref = row_el.attrib.get("ref") or ""
                    if af_ref and not auto_filter_obj:
                        auto_filter_obj = normalize_auto_filter(af_ref)
                elif tag_r == "dataValidation":
                    dv_type = str(row_el.attrib.get("type") or "").lower()
                    sqref = str(row_el.attrib.get("sqref") or "").strip()
                    if dv_type == "list" and sqref:
                        f1_text = ""
                        for sub in row_el:
                            if sub.tag.split("}")[-1] == "formula1" and sub.text:
                                f1_text = sub.text.strip()
                                break
                        if f1_text:
                            raw_dvs.append({"sqref": sqref, "formula": f1_text})

            # Check worksheet relationships for Excel Table parts (xl/tables/table*.xml)
            ws_dir = w_path.rsplit("/", 1)[0]
            ws_base = w_path.rsplit("/", 1)[-1]
            ws_rels_path = f"{ws_dir}/_rels/{ws_base}.rels"
            if ws_rels_path in names:
                try:
                    wrels = ET.fromstring(zf.read(ws_rels_path))
                    for rel in wrels.iter():
                        if rel.tag.split("}")[-1] != "Relationship":
                            continue
                        r_type = str(rel.attrib.get("Type") or "").lower()
                        target = str(rel.attrib.get("Target") or "").strip()
                        if "table" in r_type and target:
                            # Normalize relative path ../tables/table1.xml -> xl/tables/table1.xml
                            t_clean = target.lstrip("/")
                            if t_clean.startswith("../"):
                                t_clean = "xl/" + t_clean.replace("../", "")
                            elif not t_clean.startswith("xl/"):
                                t_clean = f"{ws_dir}/{t_clean}"
                            if t_clean in names:
                                t_root = ET.fromstring(zf.read(t_clean))
                                t_ref = t_root.attrib.get("ref") or ""
                                t_name = t_root.attrib.get("displayName") or t_root.attrib.get("name") or f"Table{len(tables_list) + 1}"
                                hdr_cnt = int(t_root.attrib.get("headerRowCount", "1") or 1)
                                style_name = "TableStyleMedium2"
                                banded = True
                                for sub in t_root:
                                    st = sub.tag.split("}")[-1]
                                    if st == "tableStyleInfo":
                                        style_name = str(sub.attrib.get("name") or style_name)
                                        banded = str(sub.attrib.get("showRowStripes", "1")).lower() not in ("0", "false")
                                    elif st == "autoFilter" and not auto_filter_obj:
                                        af_r = sub.attrib.get("ref") or t_ref
                                        auto_filter_obj = normalize_auto_filter(af_r)
                                if t_ref:
                                    tables_list.append({
                                        "name": t_name,
                                        "ref": t_ref,
                                        "header_row": hdr_cnt > 0,
                                        "banded_rows": banded,
                                        "style_name": style_name,
                                    })
                except Exception:
                    pass
        except Exception:
            pass

        sh_obj["cell_styles"] = normalize_cell_styles_map(cell_styles)
        sh_obj["auto_filter"] = auto_filter_obj
        sh_obj["data_validations"] = normalize_data_validations(
            raw_dvs,
            current_sheet_name=str(sh_obj.get("name") or "Sheet1"),
            sheets_by_name=sheets_by_name,
        )
        sh_obj["tables"] = normalize_tables(tables_list)


def build_styles_xml_and_cell_xf_lookup(
    normalized_sheets: List[Dict[str, Any]],
) -> Tuple[str, Dict[Tuple[int, str], int]]:
    """
    Build a rich OpenXML `xl/styles.xml` covering all cell styles across sheets
    (bold, italic, underline, font color, solid fill bg color, thin borders,
    alignment, wrapText) and return `(styles_xml, {(sheet_index_1based, coord): xf_idx})`.
    """
    fonts_list: List[Tuple[bool, bool, bool, str]] = [(False, False, False, "")]
    fonts_idx: Dict[Tuple[bool, bool, bool, str], int] = {fonts_list[0]: 0}

    # OpenXML requires fills[0]=none, fills[1]=gray125
    fills_list: List[str] = ["__none__", "__gray125__"]
    fills_idx: Dict[str, int] = {"__none__": 0, "__gray125__": 1}

    borders_list: List[Tuple[bool, bool, bool, bool, str]] = [(False, False, False, False, "")]
    borders_idx: Dict[Tuple[bool, bool, bool, bool, str], int] = {borders_list[0]: 0}

    # xf tuple: (font_id, fill_id, border_id, wrap_bool, align_str)
    xfs_list: List[Tuple[int, int, int, bool, str]] = [
        (0, 0, 0, False, ""),
        (0, 0, 0, True, ""),
    ]
    xfs_idx: Dict[Tuple[int, int, int, bool, str], int] = {
        xfs_list[0]: 0,
        xfs_list[1]: 1,
    }

    cell_xf_map: Dict[Tuple[int, str], int] = {}

    for s_idx, sh in enumerate(normalized_sheets, start=1):
        wrap_dict = {str(k).upper(): bool(v) for k, v in (sh.get("wrap_cells") or {}).items() if v}
        styles_dict = normalize_cell_styles_map(sh.get("cell_styles") or {})
        all_coords = set(wrap_dict.keys()) | set(styles_dict.keys())
        for coord in sorted(all_coords):
            st = dict(styles_dict.get(coord) or {})
            if wrap_dict.get(coord):
                st["wrap"] = True
            if not st:
                continue
            f_key = (bool(st.get("b")), bool(st.get("i")), bool(st.get("u")), str(st.get("fg") or ""))
            if f_key not in fonts_idx:
                fonts_idx[f_key] = len(fonts_list)
                fonts_list.append(f_key)
            f_id = fonts_idx[f_key]

            bg_hex = str(st.get("bg") or "")
            if bg_hex:
                if bg_hex not in fills_idx:
                    fills_idx[bg_hex] = len(fills_list)
                    fills_list.append(bg_hex)
                fill_id = fills_idx[bg_hex]
            else:
                fill_id = 0

            has_side_keys = any(k in st for k in ("bt", "br", "bb", "bl"))
            legacy_all = bool(st.get("border")) and not has_side_keys
            bt = bool(st.get("bt")) or legacy_all
            br = bool(st.get("br")) or legacy_all
            bb = bool(st.get("bb")) or legacy_all
            bl = bool(st.get("bl")) or legacy_all
            bc_val = str(st.get("bc") or "") if (bt or br or bb or bl) else ""
            b_key = (bt, br, bb, bl, bc_val)
            if b_key not in borders_idx:
                borders_idx[b_key] = len(borders_list)
                borders_list.append(b_key)
            brd_id = borders_idx[b_key]

            xf_key = (f_id, fill_id, brd_id, bool(st.get("wrap")), str(st.get("align") or ""))
            if xf_key not in xfs_idx:
                xfs_idx[xf_key] = len(xfs_list)
                xfs_list.append(xf_key)
            cell_xf_map[(s_idx, coord)] = xfs_idx[xf_key]

    # Serialize XML
    font_tags: List[str] = []
    for is_b, is_i, is_u, fg in fonts_list:
        parts = []
        if is_b:
            parts.append("<b/>")
        if is_i:
            parts.append("<i/>")
        if is_u:
            parts.append("<u/>")
        parts.append('<sz val="11"/>')
        if fg:
            argb = f"FF{fg.lstrip('#').upper()}"
            parts.append(f'<color rgb="{argb}"/>')
        parts.append('<name val="Calibri"/>')
        font_tags.append(f'<font>{"".join(parts)}</font>')

    fill_tags: List[str] = []
    for fl in fills_list:
        if fl == "__none__":
            fill_tags.append('<fill><patternFill patternType="none"/></fill>')
        elif fl == "__gray125__":
            fill_tags.append('<fill><patternFill patternType="gray125"/></fill>')
        else:
            argb = f"FF{fl.lstrip('#').upper()}"
            fill_tags.append(f'<fill><patternFill patternType="solid"><fgColor rgb="{argb}"/><bgColor indexed="64"/></patternFill></fill>')

    border_tags: List[str] = []
    for bt, br, bb, bl, bc in borders_list:
        if not (bt or br or bb or bl):
            border_tags.append("<border><left/><right/><top/><bottom/><diagonal/></border>")
        else:
            argb = f"FF{(bc or '#cbd5e1').lstrip('#').upper()}"
            def _side_xml(side_name: str, is_on: bool) -> str:
                if not is_on:
                    return f"<{side_name}/>"
                return f'<{side_name} style="thin"><color rgb="{argb}"/></{side_name}>'
            border_tags.append(
                f"<border>{_side_xml('left', bl)}{_side_xml('right', br)}{_side_xml('top', bt)}{_side_xml('bottom', bb)}<diagonal/></border>"
            )

    xf_tags: List[str] = []
    for f_id, fill_id, brd_id, is_wrap, align_str in xfs_list:
        attrs = [f'numFmtId="0"', f'fontId="{f_id}"', f'fillId="{fill_id}"', f'borderId="{brd_id}"', 'xfId="0"']
        if f_id > 0:
            attrs.append('applyFont="1"')
        if fill_id > 0:
            attrs.append('applyFill="1"')
        if brd_id > 0:
            attrs.append('applyBorder="1"')
        align_attrs = []
        if is_wrap:
            align_attrs.append('wrapText="1"')
            align_attrs.append('vertical="top"')
        if align_str in ("left", "center", "right"):
            align_attrs.append(f'horizontal="{align_str}"')
        if align_attrs:
            attrs.append('applyAlignment="1"')
            xf_tags.append(f'<xf {" ".join(attrs)}><alignment {" ".join(align_attrs)}/></xf>')
        else:
            xf_tags.append(f'<xf {" ".join(attrs)}/>')

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<fonts count="{len(font_tags)}">{"".join(font_tags)}</fonts>'
        f'<fills count="{len(fill_tags)}">{"".join(fill_tags)}</fills>'
        f'<borders count="{len(border_tags)}">{"".join(border_tags)}</borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        f'<cellXfs count="{len(xf_tags)}">{"".join(xf_tags)}</cellXfs>'
        '</styleSheet>'
    )
    return styles_xml, cell_xf_map


def build_worksheet_extras_xml(sheet: Dict[str, Any]) -> str:
    """Build `<autoFilter .../>` and `<dataValidations>...</dataValidations>` XML fragments for a worksheet."""
    chunks: List[str] = []
    af = normalize_auto_filter(sheet.get("auto_filter"))
    if af and af.get("ref"):
        chunks.append(f'<autoFilter ref="{xml_escape(af["ref"])}"/>')

    dvs = normalize_data_validations(sheet.get("data_validations") or [])
    dv_xml_items: List[str] = []
    for dv in dvs:
        sqref = str(dv.get("sqref") or "").strip()
        opts = dv.get("options") or []
        formula = str(dv.get("formula") or "").strip()
        if not sqref:
            continue
        if not formula and opts:
            # Excel formula1 literal list max ~255 chars
            joined = ",".join(str(o).replace('"', "'") for o in opts)
            formula = f'"{joined[:250]}"'
        if formula:
            dv_xml_items.append(
                f'<dataValidation type="list" allowBlank="1" showInputMessage="1" showErrorMessage="1" sqref="{xml_escape(sqref)}">'
                f'<formula1>{xml_escape(formula)}</formula1>'
                f'</dataValidation>'
            )
    if dv_xml_items:
        chunks.append(f'<dataValidations count="{len(dv_xml_items)}">{"".join(dv_xml_items)}</dataValidations>')
    return "".join(chunks)
