"""Pull the headline numbers out of Vivado report files."""

from __future__ import annotations

import re
from pathlib import Path

UTIL_ROWS = re.compile(
    r"^\|\s*(Slice LUTs\*?|CLB LUTs\*?|LUT as Logic|Slice Registers|CLB Registers|Register as Flip Flop|"
    r"Register as Latch|F7 Muxes|F8 Muxes|Block RAM Tile|DSPs|Bonded IOB|BUFGCTRL|BUFGCE|CARRY4|CARRY8|URAM)\s*\|"
    r"\s*([\d.]+)\s*\|(?:[^|]*\|){2}\s*([\d.]+)\s*\|\s*([<\d.]+)\s*\|",
    re.M,
)


ALWAYS_SHOWN = {"Slice LUTs", "CLB LUTs", "Slice Registers", "CLB Registers"}


def utilization_summary(text: str) -> str:
    rows = []
    seen = set()
    for name, used, available, percent in UTIL_ROWS.findall(text):
        key = name.rstrip("*")
        if key in seen:
            continue
        seen.add(key)
        if float(used) == 0 and key not in ALWAYS_SHOWN:
            continue
        rows.append(f"{key} {used}/{available} ({percent}%)")
    return "Utilization: " + ("; ".join(rows) if rows else "no utilization table found")


def timing_values(text: str) -> dict[str, str]:
    """WNS/TNS/WHS/THS etc. from the 'Design Timing Summary' table."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if "WNS(ns)" in line and "TNS(ns)" in line:
            headers = re.split(r"\s{2,}", line.strip())
            for candidate in lines[index + 1 : index + 4]:
                values = candidate.split()
                if values and re.fullmatch(r"-?[\d.]+|NA|inf", values[0]):
                    return dict(zip(headers, values, strict=False))
    return {}


def timing_line(text: str, stage: str) -> str:
    values = timing_values(text)
    if not values:
        if "There are no user specified timing constraints" in text or "no clocks" in text.lower():
            return f"Timing ({stage}): no clocks are constrained, so nothing was checked. Add create_clock in an XDC."
        return f"Timing ({stage}): no summary table found"
    met = "All user specified timing constraints are met." in text
    failed = "Timing constraints are not met." in text
    verdict = "met" if met else "NOT met" if failed else "unknown"
    keys = ["WNS(ns)", "TNS(ns)", "WHS(ns)", "THS(ns)", "WPWS(ns)"]
    shown = ", ".join(f"{k.replace('(ns)', '')}={values[k]} ns" for k in keys if k in values)
    return f"Timing ({stage}): constraints {verdict}. {shown}"


def power_line(text: str) -> str | None:
    total = re.search(r"\|\s*Total On-Chip Power \(W\)\s*\|\s*([\d.]+)", text)
    if not total:
        return None
    dynamic = re.search(r"\|\s*Dynamic \(W\)\s*\|\s*([\d.]+)", text)
    static = re.search(r"\|\s*Device Static \(W\)\s*\|\s*([\d.]+)", text)
    parts = [f"total {total.group(1)} W"]
    if dynamic:
        parts.append(f"dynamic {dynamic.group(1)} W")
    if static:
        parts.append(f"static {static.group(1)} W")
    return "Power (vectorless estimate): " + ", ".join(parts)


def pdf_preview(pdf: Path, width: int = 1600) -> bytes | None:
    """First page of a PDF as PNG bytes, or None if it cannot be rendered."""
    try:
        import io

        import pypdfium2 as pdfium

        document = pdfium.PdfDocument(str(pdf))
        page = document[0]
        scale = width / page.get_width()
        image = page.render(scale=scale).to_pil().convert("RGB")
        image = _trim(image)
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        document.close()
        return buffer.getvalue()
    except Exception:
        return None


def _trim(image, margin: int = 24):
    """Crop the white page margins around a drawing."""
    from PIL import Image, ImageChops

    background = Image.new(image.mode, image.size, (255, 255, 255))
    box = ImageChops.difference(image, background).convert("L").point(lambda v: 255 if v > 16 else 0).getbbox()
    if not box:
        return image
    left, top, right, bottom = box
    return image.crop(
        (
            max(0, left - margin),
            max(0, top - margin),
            min(image.width, right + margin),
            min(image.height, bottom + margin),
        )
    )
