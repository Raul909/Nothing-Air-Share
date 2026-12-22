"""Draws the Mac app icon and the DMG window background (run by mac/build.sh).

    python mac/make_assets.py <output-dir>

Writes AppIcon.icns (the dot-matrix logo on a dark macOS icon plate) and
dmg-background.tiff (1x + 2x) into <output-dir>, using only AppKit.
"""

import os
import subprocess
import sys
import tempfile

from AppKit import (
    NSBezierPath, NSBitmapImageRep, NSColor, NSCompositingOperationSourceOver,
    NSFont, NSFontAttributeName, NSForegroundColorAttributeName, NSGraphicsContext,
    NSImage, NSMakeRect, NSParagraphStyleAttributeName, NSMutableParagraphStyle,
    NSPNGFileType, NSShadow, NSString, NSKernAttributeName,
    NSTextAlignmentCenter, NSTextAlignmentLeft,
)
from CoreText import CTFontManagerRegisterFontsForURL, kCTFontManagerScopeProcess
from Foundation import NSURL

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LOGO = os.path.join(ROOT, "apk", "icon_dark.png")           # white + red dots, transparent
NDOT = os.path.join(ROOT, "android", "app", "src", "main", "res", "font", "ndot57.otf")

RED = NSColor.colorWithSRGBRed_green_blue_alpha_(0.827, 0.184, 0.184, 1.0)  # #D32F2F


def rgb(hex_value, alpha=1.0):
    r, g, b = ((hex_value >> s) & 0xFF for s in (16, 8, 0))
    return NSColor.colorWithSRGBRed_green_blue_alpha_(r / 255, g / 255, b / 255, alpha)


def render(width, height, draw):
    """Runs draw(width, height) into a fresh sRGB bitmap and returns PNG bytes."""
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, width, height, 8, 4, True, False, "NSCalibratedRGBColorSpace", 0, 0)
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(ctx)
    ctx.setImageInterpolation_(3)  # high
    draw(width, height)
    ctx.flushGraphics()
    NSGraphicsContext.restoreGraphicsState()
    return bytes(rep.representationUsingType_properties_(NSPNGFileType, {}))


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)


# ── App icon ────────────────────────────────────────────────────────────────
def draw_icon(size, _):
    s = size / 1024.0
    logo = NSImage.alloc().initWithContentsOfFile_(LOGO)
    # macOS icon grid: an 824-pt plate centred on the 1024 canvas, with a soft shadow.
    plate = NSMakeRect(100 * s, 100 * s, 824 * s, 824 * s)
    radius = 185 * s
    shadow = NSShadow.alloc().init()
    shadow.setShadowOffset_((0, -10 * s))
    shadow.setShadowBlurRadius_(24 * s)
    shadow.setShadowColor_(rgb(0x000000, 0.35))
    NSGraphicsContext.saveGraphicsState()
    shadow.set()
    rgb(0x0B0B0B).set()
    NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(plate, radius, radius).fill()
    NSGraphicsContext.restoreGraphicsState()
    # A hairline edge so the plate stays visible on a black Dock.
    edge = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        NSMakeRect(plate.origin.x + 1 * s, plate.origin.y + 1 * s, plate.size.width - 2 * s, plate.size.height - 2 * s),
        radius, radius)
    edge.setLineWidth_(max(1.0, 2 * s))
    rgb(0xFFFFFF, 0.10).set()
    edge.stroke()
    # The logo's dots fill most of the plate.
    inset = 40 * s
    logo.drawInRect_fromRect_operation_fraction_(
        NSMakeRect(plate.origin.x + inset, plate.origin.y + inset,
                   plate.size.width - 2 * inset, plate.size.height - 2 * inset),
        NSMakeRect(0, 0, 0, 0), NSCompositingOperationSourceOver, 1.0)


def make_icns(out_dir):
    iconset = tempfile.mkdtemp(suffix=".iconset")
    for points in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            px = points * scale
            name = f"icon_{points}x{points}{'@2x' if scale == 2 else ''}.png"
            write(os.path.join(iconset, name), render(px, px, draw_icon))
    target = os.path.join(out_dir, "AppIcon.icns")
    subprocess.run(["iconutil", "-c", "icns", iconset, "-o", target], check=True)
    write(os.path.join(out_dir, "AppIcon-1024.png"), render(1024, 1024, draw_icon))
    return target


# ── DMG background ──────────────────────────────────────────────────────────
DMG_W, DMG_H = 660, 400          # window content size in points
APP_X, APPS_X, ICON_Y = 165, 495, 190   # icon centres (from the top), matched in dmg_settings.py


def text(string, font, color, rect, align=NSTextAlignmentLeft, kern=0.0):
    style = NSMutableParagraphStyle.alloc().init()
    style.setAlignment_(align)
    attrs = {NSFontAttributeName: font, NSForegroundColorAttributeName: color,
             NSParagraphStyleAttributeName: style, NSKernAttributeName: kern}
    NSString.stringWithString_(string).drawInRect_withAttributes_(rect, attrs)


def draw_background(width, height):
    s = width / DMG_W
    flip = lambda y: height - y * s  # design coordinates run top-down

    rgb(0xF5F5F2).set()
    NSBezierPath.fillRect_(NSMakeRect(0, 0, width, height))
    # Faint dot grid, Nothing-style.
    rgb(0x000000, 0.07).set()
    step = 20 * s
    y = step / 2
    while y < height:
        x = step / 2
        while x < width:
            NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(x - 1.2 * s, y - 1.2 * s, 2.4 * s, 2.4 * s)).fill()
            x += step
        y += step

    ndot = NSFont.fontWithName_size_("Ndot57Regular", 26 * s) or NSFont.boldSystemFontOfSize_(24 * s)
    text("NOTHING AIRSHARE", ndot, rgb(0x000000), NSMakeRect(0, flip(68), width, 40 * s), align=NSTextAlignmentCenter, kern=2.0 * s)
    RED.set()
    NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(width / 2 - 4 * s, flip(80), 8 * s, 8 * s)).fill()

    # A dotted arrow from the app to Applications.
    RED.set()
    x0, x1, ay = (APP_X + 78) * s, (APPS_X - 78) * s, flip(ICON_Y)
    x = x0
    while x < x1 - 14 * s:
        NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(x - 3 * s, ay - 3 * s, 6 * s, 6 * s)).fill()
        x += 16 * s
    head = NSBezierPath.bezierPath()
    head.moveToPoint_((x1, ay))
    head.lineToPoint_((x1 - 16 * s, ay + 10 * s))
    head.lineToPoint_((x1 - 16 * s, ay - 10 * s))
    head.closePath()
    head.fill()

    body = NSFont.systemFontOfSize_weight_(14 * s, 0.23)
    small = NSFont.systemFontOfSize_(11.5 * s)
    text("Drag Nothing AirShare into Applications, then open it from there.", body, rgb(0x1A1A1A),
         NSMakeRect(20 * s, flip(318), width - 40 * s, 22 * s), align=NSTextAlignmentCenter)
    text("First time: if macOS won't open it, go to System Settings → Privacy & Security\n"
         "and click Open Anyway. Look for the dot in your menu bar.",
         small, rgb(0x555555), NSMakeRect(30 * s, flip(368), width - 60 * s, 40 * s), align=NSTextAlignmentCenter)


def make_background(out_dir):
    work = tempfile.mkdtemp()
    one, two = os.path.join(work, "bg.png"), os.path.join(work, "bg@2x.png")
    write(one, render(DMG_W, DMG_H, draw_background))
    write(two, render(DMG_W * 2, DMG_H * 2, draw_background))
    target = os.path.join(out_dir, "dmg-background.tiff")
    subprocess.run(["tiffutil", "-cathidpicheck", one, two, "-out", target], check=True, capture_output=True)
    write(os.path.join(out_dir, "dmg-background@2x.png"), open(two, "rb").read())
    return target


def main():
    out_dir = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "build", "mac"))
    os.makedirs(out_dir, exist_ok=True)
    CTFontManagerRegisterFontsForURL(NSURL.fileURLWithPath_(NDOT), kCTFontManagerScopeProcess, None)
    print(make_icns(out_dir))
    print(make_background(out_dir))


if __name__ == "__main__":
    main()
