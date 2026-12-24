"""File-type icons: one badge icon per language / file family.

Each icon is a small "file card" (page silhouette with a folded corner) filled
with the brand colour of the language or file family and stamped with a short
code (``PY``, ``JS``, ``PDF`` ...).  The large, high-contrast code keeps the
icons readable at the 16 px size used by the project tree, where a thin
monochrome outline would disappear.

Brand colours are literal hex values on purpose: they must not follow the
day/night theme, exactly like the file icons of VS Code / JetBrains.  Neutral
icons (generic file, text file) still use the ``{color}`` / ``{accent}`` theme
tokens so they blend with the active palette.
"""
from __future__ import annotations


def _badge(code: str, brand: str, light_text: bool = False) -> str:
    """Return the SVG body of a file badge icon."""
    fg = "#20222f" if light_text else "#ffffff"
    # Two-letter codes can be big; longer codes need a smaller face to fit the
    # 18 px wide card.
    size = {1: 10.6, 2: 9.2, 3: 7.8}.get(len(code), 6.7)
    baseline = 17.7 if len(code) <= 2 else 17.3
    return (
        '<path d="M6.3 2.6h8.4l4.7 4.8V19a2.3 2.3 0 0 1-2.3 2.3H6.3A2.3 2.3 0 0 1 4 19V4.9'
        f'a2.3 2.3 0 0 1 2.3-2.3z" fill="{brand}" stroke="{brand}" stroke-width="1.2"/>'
        '<path d="M14.6 2.7l4.6 4.7h-3.5a1.1 1.1 0 0 1-1.1-1.1z" '
        f'fill="{fg}" fill-opacity=".30" stroke="none"/>'
        f'<text x="11.9" y="{baseline}" font-size="{size}" font-weight="700" fill="{fg}" '
        'font-family="Segoe UI, Arial, Helvetica, sans-serif" text-anchor="middle" '
        f'stroke="none">{code}</text>'
    )


FILE_ICONS: dict[str, str] = {
    # ── Programming languages ──────────────────────────────────────────
    "file-py": _badge("PY", "#4B8BBE"),
    "file-ipynb": _badge("IPY", "#F37626"),
    "file-js": _badge("JS", "#F7DF1E", light_text=True),
    "file-jsx": _badge("JX", "#61DAFB", light_text=True),
    "file-ts": _badge("TS", "#3178C6"),
    "file-tsx": _badge("TX", "#61DAFB", light_text=True),
    "file-vue": _badge("VUE", "#41B883"),
    "file-svelte": _badge("SV", "#FF3E00"),
    "file-html": _badge("HTM", "#E34F26"),
    "file-css": _badge("CSS", "#2965F1"),
    "file-scss": _badge("SCSS", "#CD6799"),
    "file-sass": _badge("SASS", "#CD6799"),
    "file-less": _badge("LESS", "#1D365D"),
    "file-json": _badge("{}", "#CBCB41", light_text=True),
    "file-yaml": _badge("YML", "#CB171E"),
    "file-toml": _badge("TML", "#9C4221"),
    "file-ini": _badge("INI", "#7A88A8"),
    "file-xml": _badge("XML", "#E37933"),
    "file-md": _badge("MD", "#519ABA"),
    "file-rst": _badge("RST", "#7A88A8"),
    "file-txt": _badge("TXT", "#8B93B0"),
    "file-csv": _badge("CSV", "#217346"),
    "file-sql": _badge("SQL", "#E38C00"),
    "file-sh": _badge("SH", "#4EAA25"),
    "file-ps1": _badge("PS1", "#2C6FC4"),
    "file-bat": _badge("BAT", "#5B6B7C"),
    "file-c": _badge("C", "#5C6BC0"),
    "file-cpp": _badge("C++", "#00599C"),
    "file-cs": _badge("C#", "#68217A"),
    "file-java": _badge("JAVA", "#E76F00"),
    "file-kt": _badge("KT", "#7F52FF"),
    "file-go": _badge("GO", "#00ADD8"),
    "file-rs": _badge("RS", "#DEA584", light_text=True),
    "file-rb": _badge("RB", "#CC342D"),
    "file-php": _badge("PHP", "#777BB4"),
    "file-swift": _badge("SW", "#F05138"),
    "file-objc": _badge("M", "#438EFF"),
    "file-scala": _badge("SC", "#DC322F"),
    "file-lua": _badge("LUA", "#4B5BAA"),
    "file-r": _badge("R", "#276DC3"),
    "file-dart": _badge("DART", "#0175C2"),
    "file-perl": _badge("PL", "#39457E"),
    "file-elixir": _badge("EX", "#6E4A7E"),
    "file-erlang": _badge("ERL", "#A90533"),
    "file-haskell": _badge("HS", "#5D4F85"),
    "file-clojure": _badge("CLJ", "#5881D8"),
    "file-julia": _badge("JL", "#9558B2"),
    "file-nim": _badge("NIM", "#D9A300", light_text=True),
    "file-zig": _badge("ZIG", "#F7A41D", light_text=True),
    "file-verilog": _badge("SV", "#1F6FEB"),
    "file-asm": _badge("ASM", "#654FF0"),
    "file-fortran": _badge("F90", "#734F96"),
    "file-groovy": _badge("GRV", "#4298B8"),
    "file-matlab": _badge("MAT", "#E16737"),
    "file-solidity": _badge("SOL", "#AA6746"),
    "file-graphql": _badge("GQL", "#E10098"),
    "file-proto": _badge("PB", "#4285F4"),
    "file-tf": _badge("TF", "#7B42BC"),

    # ── Tooling, config & project files ────────────────────────────────
    "file-docker": _badge("DKR", "#2496ED"),
    "file-git": _badge("GIT", "#F05032"),
    "file-npm": _badge("NPM", "#CB3837"),
    "file-pip": _badge("PIP", "#4B8BBE"),
    "file-make": _badge("MK", "#6D8086"),
    "file-cmake": _badge("CM", "#064F8C"),
    "file-config": _badge("CFG", "#7A88A8"),
    "file-env": _badge("ENV", "#D4B106", light_text=True),
    "file-lock": _badge("LCK", "#8B93B0"),
    "file-license": _badge("LIC", "#B8860B"),

    # ── Documents, media & binaries ────────────────────────────────────
    "file-pdf": _badge("PDF", "#E53935"),
    "file-doc": _badge("DOC", "#2B579A"),
    "file-xls": _badge("XLS", "#217346"),
    "file-ppt": _badge("PPT", "#D24726"),
    "file-img": _badge("IMG", "#4CAF50"),
    "file-audio": _badge("AUD", "#9C27B0"),
    "file-video": _badge("VID", "#E91E63"),
    "file-zip": _badge("ZIP", "#D99A2B"),
    "file-font": _badge("Aa", "#009688"),
    "file-binary": _badge("01", "#607D8B"),
    "file-key": _badge("KEY", "#C9A227", light_text=True),
    "file-db": _badge("DB", "#336791"),
    "file-3d": _badge("3D", "#00A2E8"),

    # ── Neutral (theme-aware) ──────────────────────────────────────────
    "file-generic": (
        '<path d="M6.5 2.6h7.2l4.6 4.7V19a2.2 2.2 0 0 1-2.2 2.2H6.5A2.2 2.2 0 0 1 4.3 19'
        'V4.8a2.2 2.2 0 0 1 2.2-2.2z" fill="{accent}" fill-opacity=".10"/>'
        '<path d="M13.4 2.8v4.7h4.7"/>'
    ),

    # ── Folders ────────────────────────────────────────────────────────
    "folder-closed": (
        '<path d="M3.4 7.4A2.4 2.4 0 0 1 5.8 5h3c.62 0 1.2.24 1.64.68L11.6 7h6.6a2.4 2.4 0 0 1 2.4 2.4'
        'v7.2a2.4 2.4 0 0 1-2.4 2.4H5.8a2.4 2.4 0 0 1-2.4-2.4z" '
        'fill="#e0af68" fill-opacity=".26" stroke="#d9a441" stroke-width="1.7"/>'
        '<path d="M3.8 10.3h16.4" stroke="#d9a441" stroke-opacity=".55" stroke-width="1.4"/>'
        '<path d="M6.1 12.8h5.2" stroke="#d9a441" stroke-opacity=".5" stroke-width="1.4"/>'
    ),
    "folder-expanded": (
        '<path d="M3.4 8.6V6.9A2.3 2.3 0 0 1 5.7 4.6h3.1l1.8 2h6a2.3 2.3 0 0 1 2.3 2.3v1.1" '
        'stroke="#d9a441" stroke-width="1.7"/>'
        '<path d="M3.1 10.4h18l-2 7.3a2 2 0 0 1-1.93 1.5H5.2a2 2 0 0 1-1.98-1.65z" '
        'fill="#e0af68" fill-opacity=".30" stroke="#d9a441" stroke-width="1.7"/>'
    ),
}
