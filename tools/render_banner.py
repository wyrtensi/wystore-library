#!/usr/bin/env python3
"""Render Wy Store Library brand banners from a single bespoke geometric wordmark source.

    python tools/render_banner.py

Writes:
  - assets/library-banner.html  (editable HTML source for the README banner)
  - assets/library-banner.png   (1280x440 RGBA rounded card for README)
  - assets/library-og.png       (1280x640 RGB opaque GitHub Social Preview)

The "Wy Store" paths and adaptive-icon mark are shared byte-for-byte with
wyrtensi/wystore (tools/brand_images.py) in the 108-unit coordinate system,
extended with matching geometric paths for "Library".
"""
import argparse
import os
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    from PIL import Image
except ModuleNotFoundError:
    Image = None

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
FONT_REL = "fonts/manrope-500.woff"
FONT_FILE = ASSETS / "fonts" / "manrope-500.woff"

BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]

# Adaptive launcher icon monogram and tiles in the 108-unit layer (byte-for-byte from wystore/tools/brand_images.py).
MARK = (
    "M27.05,36.74L35.17,63.42L39.85,63.31L43.98,50.19L48.39,63.53L52.97,63.25L55.25,55.2"
    "L59.06,62.6C58.1,64.9 56.5,66.5 53.95,66.96C52.6,67.3 51.9,70.8 52.91,71.31"
    "C56.4,71.6 60.4,70.3 61.6,67.9L72.67,44.64L67.23,44.85L61.57,57.7L56.83,49.92L59.06,40.77"
    "L54.0,40.77L50.24,53.56L46.32,40.94L41.92,40.72L37.67,53.56L32.88,36.85z"
)

# Bespoke geometric wordmark ("Wy Store") byte-for-byte from wystore/tools/brand_images.py.
WORDMARK_PATHS = [
    MARK,
    (
        "M100.2,43.0C99.3,38.45 95.85,36.3 91.3,36.3C86.05,36.3 82.55,39.3 82.55,43.9"
        "C82.55,48.35 85.45,50.5 91.15,51.7C95.35,52.6 96.45,53.75 96.45,55.9"
        "C96.45,58.3 94.55,59.75 91.55,59.75C88.5,59.75 86.7,58.35 86.25,55.7"
        "L81.5,56.55C82.25,61.55 85.85,64.05 91.6,64.05C97.45,64.05 101.4,60.75 101.4,55.65"
        "C101.4,51.1 98.45,48.75 92.55,47.5C88.55,46.65 87.45,45.55 87.45,43.65"
        "C87.45,41.65 89.1,40.55 91.45,40.55C93.85,40.55 95.2,41.65 95.6,43.9Z"
    ),
    (
        "M106.7,39.1L111.8,39.1L111.8,44.64L115.75,44.64L115.75,48.7L111.8,48.7"
        "L111.8,56.75C111.8,58.95 112.85,59.85 115.0,59.55L116.25,59.35L116.75,63.35"
        "C115.35,63.85 113.9,64.05 112.55,64.05C108.3,64.05 106.7,61.9 106.7,57.45"
        "L106.7,48.7L103.55,48.7L103.55,44.64L106.7,44.64Z"
    ),
    (
        "M128.05,44.1C133.45,44.1 137.6,48.44 137.6,54.08C137.6,59.71 133.45,64.05 128.05,64.05"
        "C122.65,64.05 118.5,59.71 118.5,54.08C118.5,48.44 122.65,44.1 128.05,44.1Z"
        "M128.05,48.5C125.56,48.5 123.6,50.95 123.6,54.08C123.6,57.2 125.56,59.65 128.05,59.65"
        "C130.54,59.65 132.5,57.2 132.5,54.08C132.5,50.95 130.54,48.5 128.05,48.5Z"
    ),
    (
        "M141.0,44.64L146.1,44.64L146.1,47.8C147.1,45.45 148.9,44.15 151.35,44.15"
        "C152.0,44.15 152.55,44.23 153.1,44.4L152.0,49.0C151.45,48.85 150.9,48.78 150.3,48.78"
        "C147.5,48.78 146.1,50.55 146.1,53.95L146.1,63.53L141.0,63.53Z"
    ),
    (
        "M159.45,55.95L173.35,55.95C173.45,55.25 173.45,54.65 173.45,54.08"
        "C173.45,48.44 169.32,44.1 163.95,44.1C158.58,44.1 154.45,48.44 154.45,54.08"
        "C154.45,59.71 158.58,64.05 164.2,64.05C168.4,64.05 171.4,62.35 172.7,59.5"
        "L168.3,57.75C167.45,59.15 166.05,59.85 164.25,59.85C161.2,59.85 159.65,58.4 159.45,55.95Z"
        "M159.45,52.35C159.65,49.8 161.3,48.35 163.95,48.35C166.6,48.35 168.25,49.8 168.45,52.35Z"
    ),
]

# Matching bespoke geometric paths for "Library" in the exact 108-unit coordinate system:
#   - flat cap/ascender top: 36.74, round cap top: 36.30
#   - flat x-height top: 44.64, round x-height top: 44.10
#   - flat baseline: 63.53, round baseline: 64.05
#   - descender bottom: 71.45 (harmonizing with Wy's curved y tail)
#   - vertical stems: 5.10, round bowl sides: 5.10, top/bottom: 4.40
LIBRARY_PATHS = [
    # L (x: 183.80 .. 199.10)
    (
        "M183.8,36.74L188.9,36.74L188.9,59.08L199.1,59.08L199.1,63.53L183.8,63.53Z"
    ),
    # i (x: 202.40 .. 207.50, circular tittle cx=204.95 cy=39.25 r=2.75)
    (
        "M202.4,44.64L207.5,44.64L207.5,63.53L202.4,63.53Z"
        "M204.95,36.5C206.47,36.5 207.7,37.73 207.7,39.25C207.7,40.77 206.47,42.0 204.95,42.0"
        "C203.43,42.0 202.2,40.77 202.2,39.25C202.2,37.73 203.43,36.5 204.95,36.5Z"
    ),
    # b (x: 211.70 .. 230.90, 5.10 stem + o-matched geometric bowl, opposite-winding counter)
    (
        "M211.7,36.74L216.8,36.74L216.8,47.05C218.0,45.15 219.95,44.1 222.25,44.1"
        "C227.25,44.1 230.9,48.44 230.9,54.08C230.9,59.71 227.25,64.05 222.25,64.05"
        "C219.95,64.05 218.0,63.0 216.8,61.1L216.8,63.53L211.7,63.53Z"
        "M221.3,48.5C218.8,48.5 216.8,50.95 216.8,54.08C216.8,57.2 218.8,59.65 221.3,59.65"
        "C223.8,59.65 225.8,57.2 225.8,54.08C225.8,50.95 223.8,48.5 221.3,48.5Z"
    ),
    # r (exact translation of Store's r by +93.30, x: 234.30 .. 246.40)
    (
        "M234.3,44.64L239.4,44.64L239.4,47.8C240.4,45.45 242.2,44.15 244.65,44.15"
        "C245.3,44.15 245.85,44.23 246.4,44.4L245.3,49.0C244.75,48.85 244.2,48.78 243.6,48.78"
        "C240.8,48.78 239.4,50.55 239.4,53.95L239.4,63.53L234.3,63.53Z"
    ),
    # a (x: 247.75 .. 266.95, geometric mirror of b's o-matched bowl + 5.10 right stem)
    (
        "M261.85,44.64L266.95,44.64L266.95,63.53L261.85,63.53L261.85,61.1"
        "C260.65,63.0 258.7,64.05 256.4,64.05C251.4,64.05 247.75,59.71 247.75,54.08"
        "C247.75,48.44 251.4,44.1 256.4,44.1C258.7,44.1 260.65,45.15 261.85,47.05Z"
        "M257.35,48.5C254.85,48.5 252.85,50.95 252.85,54.08C252.85,57.2 254.85,59.65 257.35,59.65"
        "C259.85,59.65 261.85,57.2 261.85,54.08C261.85,50.95 259.85,48.5 257.35,48.5Z"
    ),
    # r (exact translation of Store's r by +130.00, x: 271.00 .. 283.10)
    (
        "M271.0,44.64L276.1,44.64L276.1,47.8C277.1,45.45 278.9,44.15 281.35,44.15"
        "C282.0,44.15 282.55,44.23 283.1,44.4L282.0,49.0C281.45,48.85 280.9,48.78 280.3,48.78"
        "C277.5,48.78 276.1,50.55 276.1,53.95L276.1,63.53L271.0,63.53Z"
    ),
    # y (x: 284.40 .. 305.20, diagonal legs + smooth curved descender tail harmonizing with Wy's y)
    (
        "M284.4,44.64L290.0,44.64L294.8,57.3L299.6,44.64L305.2,44.64"
        "L296.2,67.7C294.8,70.55 291.7,71.45 287.9,71.45L286.4,71.45L287.1,67.15L288.0,67.15"
        "C290.1,67.15 291.2,65.7 291.8,63.1Z"
    ),
]

LIBRARY_WORDMARK_VIEWBOX = "27.05 36.25 278.25 35.25"
LIBRARY_WORDMARK_ASPECT = 278.25 / 35.25
LIBRARY_WORDMARK_PATHS = WORDMARK_PATHS + LIBRARY_PATHS

TILES = [(69.9, 58.6), (76.05, 58.6), (69.9, 64.8), (76.05, 64.8)]
TILE_DIM = "rgba(255,255,255,0.28)"
TILE_LIT = "#F66C3F"

INK = "#15161A"
PAPER = "#F3F3F1"
ACCENT = "#CF4A1A"
ACCENT_TEXT = "#E07650"
MARK_SCALE = 1.18

PLAY_ICON = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" '
    'stroke-linejoin="round"><path d="m5 3 15 9-15 9zM5 3l10 12M5 21l10-12"/></svg>'
)
GITHUB_ICON = (
    '<svg viewBox="0 0 16 16"><path fill="currentColor" '
    'd="M8 0c4.42 0 8 3.58 8 8a8.013 8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38 '
    "0-.27.01-1.13.01-2.2 0-.75-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 "
    "0-.88-.31-1.59-.82-2.15.08-.2.36-1.02-.08-2.12 0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27"
    "-.68 0-1.36.09-2 .27-1.53-1.03-2.2-.82-2.2-.82-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 "
    "1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46.21-1.61.55-2.33-.66"
    "-.15-.24-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.82 1.13.16.45.68 1.31 2.69.94 "
    '0 .67.01 1.3.01 1.49 0 .21-.15.45-.55.38A7.995 7.995 0 0 1 0 8c0-4.42 3.58-8 8-8Z"/></svg>'
)
LIBRARY_ICON = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">'
    '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/>'
    '<rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></svg>'
)
ARROW_ICON = (
    '<svg class="arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">'
    '<path d="M2 12h18m-6-6 6 6-6 6"/></svg>'
)


def _subprocess_kwargs():
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def wordmark_svg(color, height_px):
    """Inline bespoke vector wordmark for 'Wy Store Library'."""
    width_px = height_px * LIBRARY_WORDMARK_ASPECT
    paths = "".join(f'<path d="{d}"/>' for d in LIBRARY_WORDMARK_PATHS)
    return (
        f'<svg class="wordmark" xmlns="http://www.w3.org/2000/svg" viewBox="{LIBRARY_WORDMARK_VIEWBOX}" '
        f'width="{width_px:.2f}" height="{height_px:.2f}" role="img" aria-label="Wy Store Library">'
        f'<g fill="{color}">{paths}</g></svg>'
    )


def icon_svg(uid, rounded=True):
    radius = 17 if rounded else 0
    tiles = "".join(
        f'<rect x="{x}" y="{y}" width="4.9" height="4.9" rx="1.1" fill="{TILE_LIT if i == 3 else TILE_DIM}"/>'
        for i, (x, y) in enumerate(TILES)
    )
    hairline = (
        f'<rect x="18.35" y="18.35" width="71.3" height="71.3" rx="{radius - 0.35}" fill="none" '
        'stroke="#fff" stroke-opacity="0.14" stroke-width="0.7"/>'
        if rounded else ""
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="18 18 72 72" width="100%" height="100%">
  <defs>
    <linearGradient id="g{uid}" x1="0" y1="18" x2="0" y2="90" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#2B2C32"/><stop offset="1" stop-color="#17181C"/>
    </linearGradient>
    <radialGradient id="w{uid}" cx="18" cy="90" r="80" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="{ACCENT}" stop-opacity="0.75"/>
      <stop offset="0.55" stop-color="{ACCENT}" stop-opacity="0.18"/>
      <stop offset="1" stop-color="{ACCENT}" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <rect x="18" y="18" width="72" height="72" rx="{radius}" fill="url(#g{uid})"/>
  <rect x="18" y="18" width="72" height="72" rx="{radius}" fill="url(#w{uid})"/>
  {hairline}
  <g transform="translate(54 54) scale({MARK_SCALE}) translate(-54 -54)">
    <path d="{MARK}" fill="{PAPER}"/>{tiles}
  </g>
</svg>"""


def streaks(w, h, seed=7):
    rnd = random.Random(seed)
    lines = []
    for _ in range(int(min(420, max(90, w * h / 2600)))):
        z = rnd.random() * 0.85 + 0.15
        x, y = rnd.random() * w, rnd.random() * h
        alpha = 0.08 + z * 0.45
        lines.append(
            f'<line x1="{x:.1f}" y1="{y:.1f}" x2="{x:.1f}" y2="{y + 2 + z * z * 16:.1f}" '
            f'stroke="rgba(242,239,233,{alpha:.2f})" stroke-width="{0.7 + z * 1.1:.2f}" stroke-linecap="round"/>'
        )
    return f'<svg class="field" viewBox="0 0 {w} {h}">{"".join(lines)}</svg>'


def banner_html(w, h, rounded=True, font_url=FONT_REL):
    """Build banner HTML for either README card (1280x440 rounded) or Social Preview (1280x640 opaque)."""
    is_og = not rounded and h >= 600
    if is_og:
        icon = 224
        left = 88
        right = 80
        gap = 38
        eyebrow_size = 27.0
        eyebrow_mb = 18.0
        wordmark_h = 104.0
        badges_mt = 34.0
        badge_h = 46.0
        badge_fs = 19.5
        badge_icon = 23.0
        badge_gap = 8.0
        badge_pad = "0 15px 0 12px"
        arrow_sz = 22.0
        status_mt = 20.0
        status_fs = 17.0
    else:
        icon = round(h * 0.46)  # 202px
        left = 104
        right = 64
        gap = 34
        eyebrow_size = 25.0
        eyebrow_mb = 14.0
        wordmark_h = 92.0
        badges_mt = 24.0
        badge_h = 40.0
        badge_fs = 18.0
        badge_icon = 21.0
        badge_gap = 7.0
        badge_pad = "0 13px 0 11px"
        arrow_sz = 20.0
        status_mt = 14.0
        status_fs = 14.5

    radius = round(icon * 17 / 72) if rounded else 0
    ghost_h = h * 1.5
    ghost_scale = ghost_h / 35.0
    frame = (
        f'<svg class="frame" viewBox="0 0 {w} {h}">'
        f'<rect x="1.25" y="1.25" width="{w - 2.5}" height="{h - 2.5}" rx="{radius - 1.25}" '
        f'fill="none" stroke="rgba(255,255,255,0.14)" stroke-width="2.5"/></svg>'
        if rounded else ""
    )
    badges = (
        f'<div class="badges">'
        f'<span class="badge">{PLAY_ICON}Google Play</span>'
        f'{ARROW_ICON}'
        f'<span class="badge">{GITHUB_ICON}GitHub Actions</span>'
        f'{ARROW_ICON}'
        f'<span class="badge open">{LIBRARY_ICON}Library</span>'
        f'{ARROW_ICON}'
        f'<span class="badge">Wy Store</span>'
        f'</div>'
    )
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
@font-face {{ font-family: Manrope; font-weight: 500; src: url("{font_url}") format("woff"); }}
html, body {{ margin: 0; width: {w}px; height: {h}px; overflow: hidden; background: {"transparent" if rounded else INK}; }}
.card {{ position: relative; width: 100%; height: 100%; overflow: hidden; background: {INK};
  border-radius: {radius}px; }}
.field, .ghost, .glow, .frame {{ position: absolute; inset: 0; width: 100%; height: 100%; }}
.glow {{ background:
  radial-gradient({h * 1.1:.1f}px {h * 0.9:.1f}px at {left + icon / 2:.1f}px 50%, rgba(207,74,26,0.42), transparent 70%),
  radial-gradient({w * 0.7:.1f}px {h * 0.8:.1f}px at 0 100%, rgba(207,74,26,0.189), transparent 70%); }}
.row {{ position: absolute; left: {left}px; right: {right}px; top: 0; bottom: 0; display: flex; align-items: center;
  gap: {gap}px; }}
.icon {{ flex: none; width: {icon}px; height: {icon}px; border-radius: {icon * 17 / 72:.2f}px;
  box-shadow: 0 {h * 0.06:.1f}px {h * 0.14:.1f}px rgba(0,0,0,0.55); }}
.text {{ min-width: 0; font-family: Manrope, "Segoe UI", sans-serif; font-weight: 500; color: {PAPER}; }}
.eyebrow {{ font-size: {eyebrow_size:.1f}px; color: {ACCENT_TEXT}; letter-spacing: 0.005em; margin-bottom: {eyebrow_mb:.1f}px; white-space: nowrap; }}
.name {{ line-height: 0; }}
.wordmark {{ display: block; max-width: 100%; height: auto; }}
.badges {{ display: flex; align-items: center; gap: {badge_gap:.1f}px; margin-top: {badges_mt:.1f}px; }}
.badge {{ display: flex; align-items: center; gap: 7px; height: {badge_h:.1f}px;
  padding: {badge_pad}; border-radius: 999px; font-size: {badge_fs:.1f}px;
  white-space: nowrap; color: #D9DADD;
  background: rgba(37,38,43,0.9);
  border: 1px solid rgba(255,255,255,0.13); }}
.badge svg {{ width: {badge_icon:.1f}px; height: {badge_icon:.1f}px; flex: none; }}
.badge.open svg {{ color: {ACCENT_TEXT}; }}
.arrow {{ width: {arrow_sz:.1f}px; height: {arrow_sz:.1f}px; flex: none; color: {ACCENT_TEXT}; }}
.status {{ margin-top: {status_mt:.1f}px; font-size: {status_fs:.1f}px; color: #A6A6AD; letter-spacing: 0.005em; white-space: nowrap; }}
</style></head><body><div class="card">
<div class="glow"></div>
{streaks(w, h)}
<svg class="ghost" viewBox="0 0 {w} {h}"><g transform="translate({w - ghost_h * 1.05:.1f} {h * 0.5 - ghost_h * 0.5:.1f}) scale({ghost_scale:.3f}) translate(-27 -36.7)">
  <path d="{MARK}" fill="none" stroke="rgba(255,255,255,0.045)" stroke-width="{1.4 / ghost_scale:.3f}"/></g></svg>
<div class="row"><div class="icon">{icon_svg("b")}</div>
  <div class="text"><div class="eyebrow">Application library for Wy Store</div><div class="name">{wordmark_svg(PAPER, wordmark_h)}</div>{badges}<div class="status">Verified original APK sets · Daily checks · Device variants</div></div></div>
{frame}
</div></body></html>
"""


def find_browser():
    for path in BROWSERS:
        if os.path.exists(path):
            return path
    found = shutil.which("msedge") or shutil.which("chrome") or shutil.which("chromium")
    if not found:
        sys.exit("No Edge or Chrome found to render banners.")
    return found


def find_ffmpeg():
    env_path = os.environ.get("FFMPEG")
    if env_path and Path(env_path).is_file():
        return env_path
    found = shutil.which("ffmpeg")
    if found:
        return found
    if os.name == "nt":
        winget_root = Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages"
        if winget_root.is_dir():
            for candidate in sorted(winget_root.glob("Gyan.FFmpeg*/ffmpeg-*/bin/ffmpeg.exe"), reverse=True):
                if candidate.is_file():
                    return str(candidate)
    raise RuntimeError("Neither Pillow nor ffmpeg is available to process rendered PNGs.")


def render_page(page_path, w, h, out_path, tmp, opaque=False):
    shot = tmp / f"{out_path.stem}-{w}x{h}.png"
    subprocess.run(
        [
            find_browser(),
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-first-run",
            f"--user-data-dir={tmp / 'profile'}",
            "--force-device-scale-factor=1",
            "--default-background-color=00000000",
            "--allow-file-access-from-files",
            f"--window-size={w},{h}",
            f"--screenshot={shot}",
            page_path.as_uri(),
        ],
        check=True,
        capture_output=True,
        timeout=120,
        **_subprocess_kwargs(),
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if Image is None:
        pix_fmt = "rgb24" if opaque else "rgba"
        subprocess.run(
            [
                find_ffmpeg(),
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(shot),
                "-vf",
                f"crop={w}:{h}:0:0",
                "-pix_fmt",
                pix_fmt,
                "-c:v",
                "png",
                "-frames:v",
                "1",
                "-update",
                "1",
                str(out_path),
            ],
            check=True,
            capture_output=True,
            timeout=60,
            **_subprocess_kwargs(),
        )
    else:
        im = Image.open(shot)
        if im.size != (w, h):
            im = im.crop((0, 0, w, h))
        im = im.convert("RGB") if opaque else im.convert("RGBA")
        im.save(out_path, optimize=True)
    print(f"{out_path.relative_to(ROOT)}  {w}x{h}  ({'RGB' if opaque else 'RGBA'})")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", choices=["banner", "og"], help="render only one image")
    args = parser.parse_args()

    banner_html_path = ASSETS / "library-banner.html"
    banner_html_path.write_text(banner_html(1280, 440, rounded=True, font_url=FONT_REL), encoding="utf-8")
    print(banner_html_path.relative_to(ROOT))

    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        if args.only in (None, "banner"):
            render_page(banner_html_path, 1280, 440, ASSETS / "library-banner.png", tmp, opaque=False)
        if args.only in (None, "og"):
            og_html_path = tmp / "library-og.html"
            og_html_path.write_text(
                banner_html(1280, 640, rounded=False, font_url=FONT_FILE.as_uri()),
                encoding="utf-8",
            )
            render_page(og_html_path, 1280, 640, ASSETS / "library-og.png", tmp, opaque=True)


if __name__ == "__main__":
    main()
