"""Central configuration for the Counter Kiosk.

Everything tunable lives here so the other modules stay free of magic numbers.
"""

from pathlib import Path

# --- Hardware -----------------------------------------------------------------

# BCM numbering. GPIO17 == physical pin 11. Wire the switch between this pin and
# a GND pin (physical pin 9). The internal pull-up is enabled in code, so the
# pin idles HIGH and reads LOW when the button is pressed (active-low).
BUTTON_GPIO = 17

# Software debounce. One physical press can register several electrical
# transitions; ignore edges closer together than this (seconds).
BUTTON_BOUNCE_TIME = 0.05

# --- Storage ------------------------------------------------------------------

# Absolute path to the SQLite database that holds the count. Keeping it under
# the app directory keeps the deployment self-contained; override via env if you
# later move it to a dedicated data partition.
DB_PATH = str(Path(__file__).resolve().parent / "counter.db")

# --- Display: colors ----------------------------------------------------------

BACKGROUND = (0, 0, 0)            # black, used when no BACKGROUND_IMAGE is set
                                   # and as the letterbox color around one

# Optional full-screen background image. Design everything in it EXCEPT the
# digits — branding, header/footer art, decorative elements — then the app
# overlays only the 7-segment counter on top at render time.
#
# The image is scaled to COVER the screen (cropping if the aspect ratio
# differs) so there are no letterbox bars, then cached once at startup — it
# costs nothing extra per frame. Leave as None to use the plain BACKGROUND
# color + the header/footer bands below instead.
BACKGROUND_IMAGE = str(Path(__file__).resolve().parent / "background.png")

# When a background image is in use, you generally don't want the separate
# text/image header and footer bands too (your background already contains
# that artwork) — set this True to skip them and only draw the digits, placed
# using COUNTER_HEIGHT_FRACTION / the same band math, over the background.
# Leave False to keep layering the header/footer bands on top of the
# background image as well (useful if the background is just decorative and
# you still want the header/footer text/images drawn by the app).
BACKGROUND_IMAGE_COUNTER_ONLY = True

# --- Display: stacked images layout --------------------------------------------
#
# An alternative to BACKGROUND_IMAGE for when the artwork is split into
# separate pieces that stack vertically with the counter rendered in the gap
# between them. Each piece scales to the FULL SCREEN WIDTH only (no cropping,
# no vertical scaling beyond what the width scale implies) — this avoids the
# "cover and crop" math entirely, so there is nothing that can shift an image
# off-center horizontally. When STACKED_IMAGES is a non-empty list, it takes
# over the background/header/footer drawing completely: BACKGROUND_IMAGE,
# HEADER_IMAGE, HEADER_TEXT, FOOTER_IMAGE, FOOTER_TEXT and the band fractions
# are all ignored. Set STACKED_IMAGES = [] (or None) to use the regular
# BACKGROUND_IMAGE / header+footer band system instead.
#
# Layout (each path scales to the full render width, preserving aspect ratio,
# so its height follows automatically from its native aspect ratio):
#
#     +--------------------------------+
#     |  (margin: STACKED_MARGIN_TOP)   |
#     +--------------------------------+
#     |  STACKED_IMAGES[0]              |   e.g. headline
#     +--------------------------------+
#     |  STACKED_IMAGES[1]              |   e.g. subline (immediately below)
#     +--------------------------------+
#     |                                  |
#     |     <- counter renders here ->   |   the leftover gap
#     |                                  |
#     +--------------------------------+
#     |  STACKED_IMAGES[2]              |   e.g. tagline (immediately above #4)
#     +--------------------------------+
#     |  STACKED_IMAGES[3]              |   e.g. flag bar
#     +--------------------------------+
#     | (margin: STACKED_MARGIN_BOTTOM) |
#     +--------------------------------+
#
# Images are expected to have a transparent (or black) background so they
# blend with the screen's flat BACKGROUND color behind them.
STACKED_IMAGES = [
    str(Path(__file__).resolve().parent / "images" / "1-headline_1240x90.png"),
    str(Path(__file__).resolve().parent / "images" / "2-subline_1240x50.png"),
    str(Path(__file__).resolve().parent / "images" / "3-tagline_1240x50.png"),
    str(Path(__file__).resolve().parent / "images" / "4-flagbar_1240x100.png"),
]

# Physical width of the screen in millimeters, used ONLY to convert the mm
# margins below into pixels. Set this to your panel's actual physical width
# (check its spec sheet) for an accurate mm->px conversion; if left wrong, the
# margins will be off by whatever percentage the real width differs by.
SCREEN_PHYSICAL_WIDTH_MM = 240.0

# Margin from the top/bottom edge of the screen to the start of image 1 / the
# end of image 4, in millimeters (converted to pixels using
# SCREEN_PHYSICAL_WIDTH_MM and the render width). These are the "slight
# adjustment" knobs for fine-tuning against the physical bezel.
STACKED_MARGIN_TOP_MM = 11.0
STACKED_MARGIN_BOTTOM_MM = 11.0

# Per-image fine-tuning offsets, one (dx_mm, dy_mm) pair per entry in
# STACKED_IMAGES, applied AFTER the layout above is computed. Use these for
# small manual corrections — e.g. nudging an image up/down a few pixels, or
# compensating for a monitor whose physical image is slightly shifted from
# where the panel's pixels say it should be. Positive dx moves right,
# positive dy moves down; use negative values to move left/up. All zero by
# default (no offset).
STACKED_IMAGE_OFFSETS_MM = [
    (0.0, -1.9),   # image 1 (headline): shifted up ~10px at 240mm/1280px
    (0.0, -1.9),   # image 2 (subline): shifted up ~10px to match image 1
    (0.0, 0.0),    # image 3 (tagline)
    (-2.0, 0.0),   # image 4 (flagbar/logo): shifted left 2mm
]

SEGMENT_ON = (255, 0, 0)         # standard red, lit segment
# Dim "ghost" of an unlit segment, like a real display. Set to BACKGROUND to
# hide unlit segments entirely. Kept subtle so the lit number reads clearly.
SEGMENT_OFF = (18, 0, 0)
TEXT_COLOR = (255, 255, 255)     # white branding text

# --- Display: layout ----------------------------------------------------------
#
# The screen is divided into three vertical bands stacked top to bottom:
#
#     +------------------------------+
#     |            HEADER            |   HEADER_HEIGHT_FRACTION
#     +------------------------------+
#     |      7-SEGMENT COUNTER       |   COUNTER_HEIGHT_FRACTION
#     +------------------------------+
#     |            FOOTER            |   FOOTER_HEIGHT_FRACTION
#     +------------------------------+
#
# Each band's height is the given fraction of the total screen height. The
# three fractions should sum to <= 1.0; any leftover becomes even spacing
# distributed above/below the counter. If they sum to > 1.0 they are scaled
# down proportionally (with a warning) so the layout always fits.
HEADER_HEIGHT_FRACTION = 0.18
COUNTER_HEIGHT_FRACTION = 0.32
FOOTER_HEIGHT_FRACTION = 0.34

# Content inside each band is scaled to this fraction of the band's height so it
# has a little breathing room and never touches the band edges. Applies to the
# header/footer text or image and to the counter digits.
BAND_CONTENT_FRACTION = 0.95

# Pin the TOP of the digit block to an exact pixel row, overriding the default
# vertical centering within the counter band. Set to None to go back to
# centering the digits within the band (the normal behavior). The digits are
# still sized to fit within COUNTER_HEIGHT_FRACTION / BAND_CONTENT_FRACTION as
# before; this only moves WHERE that block sits vertically.
#
# This is measured against the SAFE AREA (see BEZEL_MARGIN_TOP/BOTTOM below),
# not the raw screen — so if the monitor's bezel covers part of the screen,
# y=230 here means 230px below the visible edge, not the physical edge.
#
# Left as None so the digits center within whatever counter area is active —
# including the gap computed by the STACKED_IMAGES layout below, whose size
# depends on your artwork and margins and may change over time. Set to an
# exact pixel value only if you need to override that centering.
COUNTER_TOP_Y = None

# --- Display: bezel margin -----------------------------------------------------
#
# Many small HDMI monitors have a bezel that physically covers a few pixels
# around the edge of the panel. These margins shrink the drawable "safe area"
# by that many pixels at the top and bottom; everything the app draws (the
# background image, the bands, the digits, COUNTER_TOP_Y, pixel-shift) is
# computed against that safe area, not the raw screen. The safe area is then
# centered in the real window, with the margin strips filled in BACKGROUND
# color. The background image is scaled to cover the SAFE AREA, not the full
# screen, so nothing you designed gets hidden behind the bezel.
#
# Set to 0 to use the full screen height with no margin.
BEZEL_MARGIN_TOP = 10
BEZEL_MARGIN_BOTTOM = 10

# --- Display: header & footer content -----------------------------------------
#
# Each of the header and footer can show either TEXT or an IMAGE, selected by
# the *_MODE setting:
#   "text"  -> renders the corresponding *_TEXT string in white.
#   "image" -> loads the corresponding *_IMAGE file and scales it (preserving
#              aspect ratio) so its height fills the band's content area.
# If a mode is "image" but the file is missing/unreadable, that band falls back
# to its text so the display still works.

HEADER_MODE = "image"             # "text" or "image"
HEADER_TEXT = "Together we can beat 2026"
HEADER_IMAGE = str(Path(__file__).resolve().parent / "PFT_Header_1.png")               # e.g. str(Path(__file__).resolve().parent / "header.png")

FOOTER_MODE = "image"             # "text" or "image"
FOOTER_TEXT = "Stronger Together"
FOOTER_IMAGE = str(Path(__file__).resolve().parent / "PFT_Footer_1.png")              # e.g. str(Path(__file__).resolve().parent / "footer.png")

# Minimum number of digits to show (leading zeros pad to this width), giving a
# stable odometer look. Fixed at 6 so the display always reads e.g. 000042.
# Counts beyond 6 digits still render in full; this is only the minimum width.
MIN_DIGITS = 6

# Gap between digits as a fraction of a single digit's width.
DIGIT_GAP_FRACTION = 0.25

# Target frame rate. The app only repaints when the count changes (dirty flag),
# so this is really just the event-poll cadence. Kept low for the single-core
# ARMv6 Pi Zero W to keep idle CPU usage negligible; 10 is plenty responsive
# for a button press.
FPS = 10

# How many times the finished frame is copied to the display buffers per update.
# The physical display is usually double-buffered, so a single flip() presents
# the OTHER buffer and the frame you just drew would only appear on the next
# flip — the classic "shows the previous count" lag. The frame is drawn once to
# an off-screen buffer and this only controls how many cheap copy+flip passes
# fill the buffer chain, so 2 is correct and inexpensive. Raise to 3 only if a
# one-frame-late image persists (triple buffering).
#   2 -> default; correct for a double-buffered display
#   3 -> triple buffering
#   1 -> only if you are certain the display is single-buffered
BUFFER_FLIPS = 2

# --- Display: performance -----------------------------------------------------
#
# On a slow single-core board (the Pi Zero W) software rendering to a large
# framebuffer is expensive: every fill/blit/flip copies the whole screen on one
# CPU core. If draw/flip are slow (run with CK_TIMING=1 to measure), the two
# biggest levers are:
#
#   1. Lower the HDMI resolution (see README "Troubleshooting") — this shrinks
#      the real framebuffer so flip() itself moves far fewer pixels.
#   2. RENDER_SCALE below — draw the frame to a smaller off-screen surface, then
#      scale it up once to the screen. Fewer pixels drawn = faster. 1.0 draws at
#      full screen resolution; 0.5 draws at half (quarter the pixels) and
#      upscales. Values between 0.4 and 0.7 are a good tradeoff on the Zero W.
#
# Set to 0.5 because the panel reports 1920x1080, which is far too many pixels
# for the Zero W to fill in software at a usable speed. For the biggest win,
# ALSO lower the HDMI resolution to 720p or 480p (see README Troubleshooting);
# that shrinks the real framebuffer so flip() moves fewer pixels too.
RENDER_SCALE = 1

# Whether flip() waits for vsync. On some drivers vsync makes flip() block for a
# full refresh (or longer if misreported), adding latency, so this defaults to
# False to present immediately. Set True only if you see tearing and prefer a
# vsync-locked image.
VSYNC = False

# --- Burn-in protection -------------------------------------------------------
#
# Two layers protect the LCD from image persistence / burn-in when the counter
# sits on the same value for a long time:
#
#   1. Pixel-shift (always on): the whole layout is nudged by a few pixels on a
#      slow cycle so no pixel stays lit in the exact same spot indefinitely.
#      Invisible to viewers and effectively free.
#   2. Screensaver image (optional): after a period of no button presses, an
#      image is shown for a short window, then the counter returns. A button
#      press wakes the screen immediately (and still counts).
#
# The counter is the priority, so the screensaver is inactivity-triggered: an
# actively-used kiosk keeps showing the count and only rests when idle.

# Absolute path to an image to show as the screensaver (PNG/JPG/BMP). Leave as
# None (or point it at a missing file) to disable the image entirely — in that
# case only the pixel-shift layer runs.
SCREENSAVER_IMAGE = None
# Example:
# SCREENSAVER_IMAGE = str(Path(__file__).resolve().parent / "screensaver.png")

# Seconds of inactivity (no press) before the screensaver image appears.
# 600 = 10 minutes. Tune freely; this is the main knob you asked for.
SCREENSAVER_IDLE_SECONDS = 600

# How long the screensaver image stays up before returning to the counter.
SCREENSAVER_DURATION_SECONDS = 20

# Pixel-shift: maximum offset (in pixels) applied to the whole layout, and how
# often the offset advances. Small values are plenty; the point is only that a
# given pixel is not permanently lit. Set MAX to 0 to disable pixel-shift.
PIXEL_SHIFT_MAX = 8
PIXEL_SHIFT_INTERVAL_SECONDS = 60

# --- Admin web app ------------------------------------------------------------
#
# A small Flask admin panel (admin_web.py) runs as its own service and shares
# this DB_PATH via storage.py. It is intended for a TRUSTED LAN ONLY — do not
# expose it to the internet or port-forward to it.

# Interface to bind to. "0.0.0.0" listens on all interfaces so other machines on
# the LAN can reach it; set to "127.0.0.1" to restrict to the Pi itself.
ADMIN_BIND_HOST = "0.0.0.0"
ADMIN_BIND_PORT = 8443

# Where the admin credentials live. This file is created by
# set_admin_password.py and holds a JSON blob with the password HASH (never the
# plaintext) and a random session secret key. It must be readable only by the
# service user (the helper sets 0600 permissions).
ADMIN_CREDENTIALS_FILE = str(Path(__file__).resolve().parent / "admin_credentials.json")

# Self-signed TLS certificate + key (created per the README). Serving over HTTPS
# keeps the password and session cookie from crossing the LAN in cleartext.
ADMIN_TLS_CERT = str(Path(__file__).resolve().parent / "admin_cert.pem")
ADMIN_TLS_KEY = str(Path(__file__).resolve().parent / "admin_key.pem")

# Login brute-force protection: after this many consecutive failed attempts
# (tracked per client IP) logins are refused for the lockout window.
ADMIN_MAX_FAILED_ATTEMPTS = 5
ADMIN_LOCKOUT_SECONDS = 300          # 5 minutes

# Session lifetime. The signed session cookie expires after this idle period,
# forcing re-login.
ADMIN_SESSION_LIFETIME_SECONDS = 900  # 15 minutes
