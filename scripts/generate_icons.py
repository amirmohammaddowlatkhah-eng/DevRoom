"""
Generate the DevRoom SVG icon set + brand logo.

Run from the project root:
    python scripts/generate_icons.py

Outputs:
    assets/icons/<name>.svg    (200+ duotone line icons, 24x24)
    assets/icons/logo.svg      (brand mark with gradient)
    assets/icons/logo.png      (512px raster)
    assets/icons/logo.ico      (multi-size Windows icon)
    assets/icons/catalog.json  (icon catalogue metadata)

Icon SVGs use theme tokens ({color}, {accent}, {width}) which
ui/common/icons.py substitutes at runtime for the active day/night theme.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.icon_defs_core import CORE_ICONS
from scripts.icon_defs_app import APP_ICONS
from scripts.icon_defs_extra import EXTRA_ICONS
from scripts.icon_defs_files import FILE_ICONS

ICONS_DIR = ROOT / "assets" / "icons"

# Merge definitions (later groups only fill in new names).
ALL_ICONS: dict[str, str] = {}
for group in (CORE_ICONS, APP_ICONS, EXTRA_ICONS, FILE_ICONS):
    for name, body in group.items():
        ALL_ICONS.setdefault(name, body)

SVG_TEMPLATE = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" '
    'viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="{width}" '
    'stroke-linecap="round" stroke-linejoin="round">\n'
    "  {body}\n"
    "</svg>\n"
)

LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 256 256">
  <defs>
    <linearGradient id="tile" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#8aadf4"/>
      <stop offset="0.52" stop-color="#a6a9ff"/>
      <stop offset="1" stop-color="#c6a0f6"/>
    </linearGradient>
    <linearGradient id="gloss" x1="0" y1="0" x2="0.75" y2="1">
      <stop offset="0" stop-color="#ffffff" stop-opacity="0.42"/>
      <stop offset="0.55" stop-color="#ffffff" stop-opacity="0.04"/>
      <stop offset="1" stop-color="#ffffff" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="edge" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#ffffff" stop-opacity="0.55"/>
      <stop offset="1" stop-color="#ffffff" stop-opacity="0.06"/>
    </linearGradient>
    <radialGradient id="glow" cx="0.5" cy="0.5" r="0.5">
      <stop offset="0" stop-color="#ffffff" stop-opacity="0.32"/>
      <stop offset="1" stop-color="#ffffff" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <rect x="10" y="10" width="236" height="236" rx="60" fill="url(#tile)"/>
  <rect x="10" y="10" width="236" height="236" rx="60" fill="url(#gloss)"/>
  <rect x="11.5" y="11.5" width="233" height="233" rx="58.5" fill="none" stroke="url(#edge)" stroke-width="3"/>
  <circle cx="86" cy="70" r="74" fill="url(#glow)"/>
  <path d="M104 88 L60 128 L104 168" fill="none" stroke="#11131f" stroke-width="19" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M152 88 L196 128 L152 168" fill="none" stroke="#11131f" stroke-width="19" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M142 78 L114 178" fill="none" stroke="#11131f" stroke-width="17" stroke-linecap="round"/>
  <circle cx="176" cy="76" r="9" fill="#f5f7ff" fill-opacity="0.92"/>
  <circle cx="196" cy="58" r="4" fill="#f5f7ff" fill-opacity="0.7"/>
</svg>
"""


def write_icons() -> int:
    ICONS_DIR.mkdir(parents=True, exist_ok=True)
    for old in ICONS_DIR.glob("*.svg"):
        old.unlink()
    for name, body in sorted(ALL_ICONS.items()):
        svg = SVG_TEMPLATE.format(color="{color}", width="{width}", body=body)
        (ICONS_DIR / f"{name}.svg").write_text(svg, encoding="utf-8")
    (ICONS_DIR / "logo.svg").write_text(LOGO_SVG, encoding="utf-8")
    catalog = {
        "count": len(ALL_ICONS),
        "logo": "logo.svg",
        "icons": sorted(ALL_ICONS),
    }
    (ICONS_DIR / "catalog.json").write_text(
        json.dumps(catalog, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return len(ALL_ICONS)


def render_brand() -> None:
    """Rasterise logo.svg to logo.png (512px) and a multi-size logo.ico."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QByteArray, QRectF, Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841
    renderer = QSvgRenderer(QByteArray(LOGO_SVG.encode("utf-8")))
    size = 512
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    png_path = ICONS_DIR / "logo.png"
    image.save(str(png_path), "PNG")

    try:
        from PIL import Image

        im = Image.open(png_path).convert("RGBA")
        im.save(
            ICONS_DIR / "logo.ico",
            format="ICO",
            sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[icons] WARNING: could not write logo.ico: {exc}")


def main() -> int:
    count = write_icons()
    render_brand()
    print(f"[icons] Wrote {count} SVG icons + logo.svg/logo.png/logo.ico to {ICONS_DIR}")
    if count < 200:
        print(f"[icons] ERROR: expected at least 200 icons, got {count}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
