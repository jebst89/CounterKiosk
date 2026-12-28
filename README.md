# Counter Kiosk

A single illuminated push button wired to a Raspberry Pi Zero W. Each press
increments a counter that is shown as a big red six-digit seven-segment number
on an HDMI screen, with branding text above and below. The count is stored in
SQLite so it survives power loss, and a systemd service restarts the app on boot
and on crash — so after a power cut the Pi reboots straight back to the counter
at the value it left off.

```
   Together we can beat 2026

     ┌─┐┌─┐┌─┐┌─┐┌─┐┌─┐
     │ ││ ││ ││ ││ ││ │     <- red 6-digit 7-segment count (e.g. 000042)
     └─┘└─┘└─┘└─┘└─┘└─┘

        Stronger Together
```

## Project layout

| File | Purpose |
|------|---------|
| `config.py` | All tunables: GPIO pin, DB path, colors, branding text, layout. |
| `storage.py` | `CounterStore` — durable SQLite count (power-loss safe). |
| `seg_display.py` | `SevenSegmentRenderer` — draws digits as polygon segments. |
| `counter_kiosk.py` | Main app: button → count → fullscreen display. |
| `counter-kiosk.service` | systemd unit for auto-start and auto-restart. |
| `requirements.txt` | Python dependencies. |
| `admin_web.py` | Optional LAN admin web panel (set count, reboot, shutdown). |
| `set_admin_password.py` | Creates the admin password hash + session secret. |
| `generate_admin_cert.sh` | Generates the admin panel's self-signed TLS cert. |
| `counter-kiosk-admin.service` | systemd unit for the admin web app. |
| `counter-kiosk-admin.sudoers` | Narrow reboot/poweroff allow-list for the admin app. |
| `templates/`, `static/` | Admin web app HTML templates and CSS. |

Each of `storage.py` and `seg_display.py` has a built-in self-test — run them
directly (`python3 storage.py`, `python3 seg_display.py`) to verify them in
isolation.

## Hardware

- Raspberry Pi Zero W (original, single-core ARMv6)
- 5V illuminated momentary push button (separate switch contacts and LED)
- Small HDMI display
- Mini-HDMI-to-HDMI adapter or cable (the Zero W has a mini-HDMI port)
- 5V micro-USB power supply (2.5A recommended)

### A note on the Zero W's CPU

The original Zero W is a single-core ARMv6 running at 1GHz — much slower than a
Pi 4. This project is designed to sit comfortably within that budget:

- The screen is only repainted when the count changes (a "dirty" flag), so the
  app idles at near-zero CPU between presses.
- Rendering goes straight to the framebuffer via SDL — no desktop environment.
- `FPS` in `config.py` is set to 10 (just the event-poll cadence, not an
  animation rate), which keeps idle load negligible.

If the display ever feels sluggish on a very high-resolution screen, force a
lower HDMI mode in `/boot/firmware/config.txt` (e.g. 1280x720) — the
seven-segment renderer scales to whatever resolution the screen reports.

> If you later move to a **Pi Zero 2 W** (quad-core) or a **Pi 4/5**, nothing in
> the code needs to change. See the install notes for the alternative
> pip-based dependency install on those more powerful boards.

### Wiring

The button has two independent circuits: the **switch** (the contact that
closes when pressed) and the **LED** (the illumination). They are wired
separately.

**IMPORTANT:** the Pi's GPIO pins are **3.3V and are not 5V tolerant.** Never
feed 5V into a GPIO input. The switch is wired against GND (below), so no
voltage is applied to the pin from outside — the Pi's internal pull-up does the
work.

#### Switch → GPIO (the press)

```
  Button switch contact A ─────── GPIO17  (physical pin 11)
  Button switch contact B ─────── GND     (physical pin 9)
```

- Software enables the internal pull-up, so the pin idles HIGH and reads LOW
  when pressed (active-low). This is handled in `counter_kiosk.py`.
- No external resistor is needed for the switch.
- To use a different pin, change `BUTTON_GPIO` in `config.py` (BCM numbering).

#### LED → always-on 5V (the glow)

```
  5V  (physical pin 2) ──[ resistor? ]── LED +
  GND (physical pin 6) ───────────────── LED -
```

The button spec only says "5V", which usually means the current-limiting
resistor is built in. **Safety check before final wiring:** first connect the
LED through a **220Ω resistor in series**, then judge the brightness:

- **Normal brightness → keep the 220Ω resistor.** The LED is bare and the
  resistor is the only thing limiting its current. Wiring it direct without the
  resistor would push too much current and burn it out.
- **Noticeably dim → remove the 220Ω and wire direct.** The dimness means the
  button already has an internal resistor; yours is just adding to it. Wire the
  LED straight to 5V and it will reach its intended brightness.

In short: the 220Ω is a safe test value that either *is* the needed resistor (if
the LED is bare) or is redundant (if the button has one built in). Starting with
it in place means you never risk driving a bare LED without protection.

This LED wiring uses no GPIO — it simply glows whenever the Pi has power.

#### GPIO header reference (pins used)

The Zero W has the same 40-pin header and identical BCM pin numbering as the
Pi 4, so the wiring is unchanged. On a Zero W without pre-soldered headers you
will need to solder a header or solder the wires directly to the pads.

```
        3V3  (1) (2)  5V        <- LED +  (via resistor if needed)
              ...
        GND  (9) (11) GPIO17    <- switch A
              ...
              (6) GND            <- LED -
```

## Software install (on the Pi)

Copy this folder to `/home/pi/CounterKiosk` (the path the service file expects).
If you use a different path or user, edit `counter-kiosk.service` to match.

On the ARMv6 Zero W, install **pygame** and the **lgpio** backend from `apt`
rather than pip. Building pygame from source on ARMv6 is slow and often fails;
the apt package is a prebuilt, known-good binary.

```bash
# 1. System packages: pygame (prebuilt for ARMv6) and the lgpio backend.
sudo apt update
sudo apt install -y python3-venv python3-pygame python3-lgpio

# 2. Create a virtualenv that can SEE the apt-installed pygame/lgpio.
#    --system-site-packages is required so the venv reuses them instead of
#    trying to build its own.
cd /home/pi/CounterKiosk
python3 -m venv --system-site-packages .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt   # installs gpiozero only

# 3. Sanity-check the imports resolve inside the venv.
.venv/bin/python -c "import pygame, gpiozero, lgpio; print('deps OK')"

# 4. Make sure the run user can reach the GPIO and the framebuffer.
sudo usermod -aG gpio,video pi
# log out/in (or reboot) for group changes to take effect
```

gpiozero picks the `lgpio` pin factory automatically when `lgpio` is installed.
To be explicit (and to match the systemd unit), you can set
`GPIOZERO_PIN_FACTORY=lgpio` in the environment.

> **On a Pi Zero 2 W or Pi 4/5** you can instead pip-install everything:
> uncomment `pygame` and `rpi-lgpio` in `requirements.txt`, install the SDL
> runtime libs (`sudo apt install -y libsdl2-2.0-0 libsdl2-ttf-2.0-0
> libsdl2-image-2.0-0`), and run `pip install -r requirements.txt`.

### Try it manually first

Render straight to the framebuffer (no desktop needed):

```bash
SDL_VIDEODRIVER=kmsdrm GPIOZERO_PIN_FACTORY=lgpio .venv/bin/python counter_kiosk.py
```

Press the button to increment. Press `ESC` to quit. If you are on a machine
with no button wired, set `CK_SIM_KEY=1` and press `SPACE` to simulate presses.

Development/windowed mode (e.g. inside the desktop):

```bash
CK_FULLSCREEN=0 CK_WINDOW=1024x600 .venv/bin/python counter_kiosk.py
```

## Auto-start and auto-recovery (systemd)

```bash
# Install and enable the service.
sudo cp /home/pi/CounterKiosk/counter-kiosk.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now counter-kiosk.service

# Check status / logs.
systemctl status counter-kiosk.service
journalctl -u counter-kiosk.service -f
```

What this gives you:

- **On boot:** the service starts automatically (`WantedBy=multi-user.target`).
- **On crash or exit:** `Restart=always` brings it back within ~2 seconds.
- **After power loss:** the Pi reboots, the service starts, and the app reloads
  the last committed count from SQLite and resumes from it.

To stop or disable:

```bash
sudo systemctl stop counter-kiosk.service
sudo systemctl disable counter-kiosk.service
```

## How the count survives power loss

`storage.py` runs SQLite in WAL mode with `synchronous=FULL`. Every increment
is committed inside a transaction, and the commit is flushed to disk before the
call returns. If power is cut mid-write, SQLite's journaling guarantees the
database opens cleanly on the next boot with either the previous value or the
new one — never a corrupted half-write. On start the app calls `get_count()`
and continues from there.

For an extra layer of protection against SD-card corruption on hard power cuts,
consider one of:

- Mounting the root filesystem read-only and keeping only the DB on a small
  writable partition, or
- A UPS / supercapacitor HAT that signals a clean shutdown on power loss.

The atomic-commit approach above covers the counter data itself.

## Display layout

The screen is divided into three stacked bands — **header**, **counter**,
**footer** — whose heights you set in `config.py` as fractions of the total
screen height:

```
+------------------------------+
|            HEADER            |   HEADER_HEIGHT_FRACTION   (e.g. 0.18)
+------------------------------+
|      7-SEGMENT COUNTER       |   COUNTER_HEIGHT_FRACTION  (e.g. 0.52)
+------------------------------+
|            FOOTER            |   FOOTER_HEIGHT_FRACTION   (e.g. 0.14)
+------------------------------+
```

- The three fractions should sum to **1.0 or less**. Any leftover becomes even
  spacing distributed as four equal gaps (above the header, between each band,
  and below the footer), which keeps the layout vertically balanced.
- If they sum to **more than 1.0**, they are scaled down proportionally (and a
  warning is logged) so everything still fits — the *ratios* between bands are
  preserved.
- `BAND_CONTENT_FRACTION` (default `0.85`) controls how much of each band the
  content fills, leaving a small margin so nothing touches the band edges.

### Pinning the digit position to an exact pixel

By default the digits are centered vertically within the counter band. If you
need the digit block's **top edge** at an exact pixel row instead — for
example to line up with artwork in a `BACKGROUND_IMAGE` — set:

```python
COUNTER_TOP_Y = 230   # top of the digits lands at y=230, exactly
```

Set it back to `None` to return to centering within the band. The digit size
itself is unaffected — it's still computed from `COUNTER_HEIGHT_FRACTION` /
`BAND_CONTENT_FRACTION` as usual; `COUNTER_TOP_Y` only changes where that
already-sized block is placed. Pixel-shift (burn-in protection) still applies
its small vertical nudge on top of the pinned position. `COUNTER_TOP_Y` is
measured against the **safe area** (see below), so it stays correct whether or
not a bezel margin is configured.

### Bezel margin (safe area)

Many small HDMI monitors have a bezel that covers a few pixels around the edge
of the panel. `BEZEL_MARGIN_TOP` / `BEZEL_MARGIN_BOTTOM` (default `10` / `10`
pixels) shrink the drawable area by that much at the top and bottom:

```python
BEZEL_MARGIN_TOP = 10
BEZEL_MARGIN_BOTTOM = 10
```

Everything the app draws — the background image, the header/footer/counter
bands, `COUNTER_TOP_Y`, pixel-shift — is computed against this shrunk **safe
area**, not the raw screen:

- The background image is scaled to **cover the safe area**, not the full
  screen, so nothing in your design ends up hidden behind the bezel.
- The safe area is then centered in the real window, with the margin strips
  at the very top and bottom filled with the flat `BACKGROUND` color.
- Everything you've already tuned (e.g. `COUNTER_TOP_Y`) keeps the same
  *relative* position within the safe area — so the whole composed frame
  shifts down by `BEZEL_MARGIN_TOP` pixels on the physical screen, pulling it
  in from the bezel, without you needing to re-tune anything else.
- Set both to `0` to use the full screen height with no margin (the previous
  behavior).

This only affects top/bottom; there is currently no left/right margin, since
it wasn't requested — ask if you also need side margins for your bezel.

### Header and footer: text or image

Each of the header and footer can be either text or an image, chosen per band:

```python
HEADER_MODE  = "text"            # or "image"
HEADER_TEXT  = "Together we can beat 2026"
HEADER_IMAGE = None              # path used when HEADER_MODE == "image"

FOOTER_MODE  = "image"
FOOTER_TEXT  = "Stronger Together"   # used as fallback if the image fails
FOOTER_IMAGE = "/home/pi/CounterKiosk/footer.png"
```

- **Text** is rendered in `TEXT_COLOR` (white) and auto-sized so its height
  fills the band's content area.
- **Image** is loaded and scaled — preserving aspect ratio — so its height
  fills the band's content area, then centered. Use a PNG with transparency or
  a black background to blend with the display.
- If a band's mode is `"image"` but the file is missing or unreadable, that band
  **falls back to its text** so the display keeps working.

Because images are scaled to the band height, size the artwork to the band's
pixel height on your panel for a crisp result (e.g. a 0.18 header band on a
1280×720 screen is ~130px tall, so a header image around 130px tall is ideal).

### Full-screen background image

Instead of (or in addition to) the header/footer bands, you can design the
entire screen — branding, decorative art, everything except the digits — as
one image and have the app overlay just the 7-segment counter on top:

```python
BACKGROUND_IMAGE = "/home/pi/CounterKiosk/background.png"
BACKGROUND_IMAGE_COUNTER_ONLY = True   # skip the header/footer bands too
```

- The image is scaled to **cover** the screen (center-cropping any excess) so
  it always fills edge to edge with no letterbox bars, even if its aspect
  ratio doesn't exactly match the panel's. For a pixel-perfect result with no
  cropping at all, make the image's aspect ratio match your screen exactly
  (e.g. 1280×800 for a 1280×800 panel).
- Scaling and cropping happen **once at startup**, not per frame — drawing it
  is then a single cheap blit, so it costs nothing in the render loop.
- `BACKGROUND_IMAGE_COUNTER_ONLY = True` (the default once you set
  `BACKGROUND_IMAGE`) skips drawing the separate header/footer bands, since
  your background image already contains that artwork — this avoids the app's
  own header/footer fighting with your design. Set it to `False` if you want
  to keep the header/footer bands layered on top of the background image as
  well.
- The 7-segment counter is positioned using the same `COUNTER_HEIGHT_FRACTION`
  band math either way, so design your background with the digit area (center
  band, by default roughly the middle third of the screen) left visually clear.
- If `BACKGROUND_IMAGE` is unset, or the file is missing/unreadable, the app
  falls back to the flat `BACKGROUND` color and the header/footer bands behave
  as before — no crash either way.
- Pixel-shift (burn-in protection) still nudges the digits over the
  background; the background image itself is static, which is fine since a
  full photographic background is far less prone to burn-in than a bright
  static UI element.

### Stacked images layout (an alternative to one background image)

If your artwork is naturally four separate pieces that stack vertically with
the counter in the gap between them — e.g. a headline, a subline, a tagline,
and a flag/logo bar — `STACKED_IMAGES` avoids any cropping or cover-scaling
entirely. Each piece scales to the **full screen width only** (height follows
from its own aspect ratio), so there is no "cover and crop" math that could
ever shift an image off-center horizontally — each piece is simply centered
at its native aspect ratio.

```python
STACKED_IMAGES = [
    "/home/pi/CounterKiosk/images/1-headline.png",
    "/home/pi/CounterKiosk/images/2-subline.png",
    "/home/pi/CounterKiosk/images/3-tagline.png",
    "/home/pi/CounterKiosk/images/4-flagbar.png",
]
SCREEN_PHYSICAL_WIDTH_MM = 270.0   # set to YOUR panel's real physical width
STACKED_MARGIN_TOP_MM = 11.0
STACKED_MARGIN_BOTTOM_MM = 11.0
```

Layout, top to bottom:

```
+--------------------------------+
|  margin: STACKED_MARGIN_TOP_MM  |
+--------------------------------+
|  STACKED_IMAGES[0]              |   e.g. headline
+--------------------------------+
|  STACKED_IMAGES[1]              |   e.g. subline (immediately below #0)
+--------------------------------+
|                                  |
|  <- counter renders here ->      |   whatever vertical space is left over
|                                  |
+--------------------------------+
|  STACKED_IMAGES[2]              |   e.g. tagline (immediately above #3)
+--------------------------------+
|  STACKED_IMAGES[3]              |   e.g. flag bar
+--------------------------------+
| margin: STACKED_MARGIN_BOTTOM_MM|
+--------------------------------+
```

- Images 0/1 stack downward starting at the top margin; images 2/3 stack
  upward from the bottom margin (image 3 is the bottom-most, directly above
  the bottom margin). Whatever vertical space is left between the two stacks
  becomes the counter's drawing area, and the digits center within it
  (`COUNTER_TOP_Y`, if set, still overrides that centering).
- Use **transparent PNGs** (or a black background) for each piece so they
  blend seamlessly with the screen's flat `BACKGROUND` color.
- **When `STACKED_IMAGES` has 4 valid entries, it takes over completely** —
  `BACKGROUND_IMAGE`, `HEADER_IMAGE`/`HEADER_TEXT`, `FOOTER_IMAGE`/`FOOTER_TEXT`,
  and the `HEADER_HEIGHT_FRACTION`/`FOOTER_HEIGHT_FRACTION` bands are all
  ignored. Set `STACKED_IMAGES = []` to go back to the regular
  `BACKGROUND_IMAGE` / header-footer system.
- `SCREEN_PHYSICAL_WIDTH_MM` must be your panel's **real physical width** in
  millimeters (check its spec sheet) for the mm margins to convert to pixels
  accurately — if it's wrong, the margins will be off by whatever percentage
  the real width differs by. `STACKED_MARGIN_TOP_MM` / `_BOTTOM_MM` are the
  "slight adjustment" knobs for fine-tuning against the physical bezel.
- If any image is missing/unreadable, or the four images would overlap (not
  enough vertical room for all of them plus the margins), stacked-images mode
  is disabled with a logged reason and the app falls back to the regular
  `BACKGROUND_IMAGE` / header-footer system — no crash either way.

#### Per-image fine-tuning offsets

If one image needs a small manual nudge — for example to compensate for a
monitor whose physical picture is shifted slightly from where the panel's
pixels say it should be — set `STACKED_IMAGE_OFFSETS_MM`, one `(dx_mm, dy_mm)`
pair per image in `STACKED_IMAGES` order:

```python
STACKED_IMAGE_OFFSETS_MM = [
    (0.0, -1.9),   # image 1: shifted up ~10px (at 240mm panel / 1280px wide)
    (0.0, -1.9),   # image 2: shifted up to match image 1
    (0.0, 0.0),    # image 3: no offset
    (-2.0, 0.0),   # image 4: shifted left 2mm
]
```

Positive `dx` moves right, positive `dy` moves down (negative moves
left/up). These are applied **after** the margin/stacking layout is computed,
so they are pure visual nudges that do not affect the counter gap's size or
position. Converted from mm to pixels using the same `SCREEN_PHYSICAL_WIDTH_MM`
as the margins, so get that value right first.

## Configuration reference (`config.py`)

| Setting | Meaning |
|---------|---------|
| `BUTTON_GPIO` | BCM pin for the switch (default 17 = physical pin 11). |
| `BUTTON_BOUNCE_TIME` | Debounce window in seconds. |
| `DB_PATH` | SQLite file location. |
| `SEGMENT_ON` / `SEGMENT_OFF` | Lit / dim segment colors (red / faint red). |
| `TEXT_COLOR` | Branding text color (white). |
| `BACKGROUND` | Flat screen background color, used when no `BACKGROUND_IMAGE` is set (black). |
| `BACKGROUND_IMAGE` | Optional full-screen background image; scaled to cover the screen, drawn once at startup. |
| `BACKGROUND_IMAGE_COUNTER_ONLY` | When a background image is set, skip the header/footer bands too (default `True`). |
| `HEADER_HEIGHT_FRACTION` / `COUNTER_HEIGHT_FRACTION` / `FOOTER_HEIGHT_FRACTION` | Each band's height as a fraction of screen height (see Display layout). |
| `STACKED_IMAGES` | List of 4 image paths for the stacked-images layout; takes over from `BACKGROUND_IMAGE`/bands when set. |
| `SCREEN_PHYSICAL_WIDTH_MM` | Panel's real physical width in mm, used to convert the stacked-images mm margins to pixels. |
| `STACKED_MARGIN_TOP_MM` / `STACKED_MARGIN_BOTTOM_MM` | Margin from the screen edge to the stacked images, in mm. |
| `STACKED_IMAGE_OFFSETS_MM` | Per-image `(dx_mm, dy_mm)` fine-tuning nudges, applied after the layout is computed. |
| `BAND_CONTENT_FRACTION` | How much of each band the content fills (default 0.85, leaving a margin). |
| `COUNTER_TOP_Y` | Pin the digit block's top edge to an exact pixel row within the safe area (overrides band centering); `None` to center in the band. |
| `BEZEL_MARGIN_TOP` / `BEZEL_MARGIN_BOTTOM` | Pixels of safe-area margin to leave at the top/bottom of the screen for the monitor's bezel (default 10/10; 0 disables). |
| `HEADER_MODE` / `FOOTER_MODE` | `"text"` or `"image"` for that band. |
| `HEADER_TEXT` / `FOOTER_TEXT` | Text shown when the band mode is `"text"` (also the fallback if an image fails). |
| `HEADER_IMAGE` / `FOOTER_IMAGE` | Image path shown when the band mode is `"image"`. |
| `MIN_DIGITS` | Leading-zero padding width (set to 6 for a fixed 6-digit display, e.g. 000042). |
| `FPS` | Event-poll cadence (10 on the Zero W; app only repaints on change). |
| `BUFFER_FLIPS` | Times each frame is drawn into the buffer chain (1 = fastest; raise only if a frame-late image appears). |
| `RENDER_SCALE` | Draw to an off-screen surface this fraction of screen size, then upscale (lower = faster on slow boards). |
| `VSYNC` | Whether `flip()` waits for vsync (`False` presents immediately; set `True` only if you see tearing). |
| `SCREENSAVER_IMAGE` | Path to a screensaver image, or `None` to disable (pixel-shift only). |
| `SCREENSAVER_IDLE_SECONDS` | Inactivity before the image appears (default 600 = 10 min). |
| `SCREENSAVER_DURATION_SECONDS` | How long the image shows before returning to the counter (default 20). |
| `PIXEL_SHIFT_MAX` | Max pixels the layout is nudged for burn-in protection (0 disables). |
| `PIXEL_SHIFT_INTERVAL_SECONDS` | How often the pixel-shift offset advances (default 60). |

## Screen protection (burn-in)

The counter can sit on the same value for a long time, so two layers protect the
LCD from image persistence / burn-in. Both are configured in `config.py`.

**1. Pixel-shift (always on).** The whole layout — counter, header, footer — is
nudged by a few pixels on a slow cycle so no pixel stays lit in the exact same
spot indefinitely. It is imperceptible to viewers and costs almost nothing.
Tune with `PIXEL_SHIFT_MAX` (pixels) and `PIXEL_SHIFT_INTERVAL_SECONDS`, or set
`PIXEL_SHIFT_MAX = 0` to turn it off.

**2. Screensaver image (optional, inactivity-triggered).** After
`SCREENSAVER_IDLE_SECONDS` with no button press, a configured image is shown for
`SCREENSAVER_DURATION_SECONDS`, then the counter returns. While the kiosk stays
idle this repeats, so the image cycles on and off periodically. The counter is
the priority, so this only happens when the kiosk is idle — an actively used
kiosk keeps showing the count.

- Set `SCREENSAVER_IMAGE` to an absolute path (PNG/JPG/BMP). The image is scaled
  to fit the screen with its aspect ratio preserved and centered on black.
- If `SCREENSAVER_IMAGE` is `None` or the file is missing/unreadable, the image
  is simply disabled and only pixel-shift runs — no error, the counter keeps
  working.
- **A button press always counts and immediately wakes the screen**, dropping
  straight back to the (now incremented) counter.

Defaults: image off, 10-minute idle trigger, 20-second display. For a kiosk
that may sit untouched overnight, the 10-minute trigger keeps the panel resting
most of the time while staying instantly responsive to a press.

## Troubleshooting

### Diagnosing display lag

Run manually with timing enabled and press the button a few times:

```bash
sudo systemctl stop counter-kiosk.service   # free the screen first
cd /home/pi/CounterKiosk
SDL_VIDEODRIVER=kmsdrm GPIOZERO_PIN_FACTORY=lgpio CK_TIMING=1 .venv/bin/python counter_kiosk.py
```

Each press prints something like:

```
[timing] render: draw=12.3ms present=20.1ms count=5 press->onscreen=35.0ms
```

Read it like this:

- **`present` is large (hundreds of ms or seconds):** `flip()` is the bottleneck
  — the display push is slow, usually a vsync/driver issue or simply too many
  pixels. Fixes: set `VSYNC = False` (already the default), lower the HDMI
  resolution, and/or lower `RENDER_SCALE`.
- **`draw` is large:** rendering the frame is slow, which on the single-core
  Zero W means the framebuffer is just too big for software drawing. Fixes:
  lower the HDMI resolution and/or `RENDER_SCALE`.
- **`press->onscreen` is large but `draw` and `present` are both small:** the
  delay is before rendering (input/loop); send the numbers along.

### Fixing display lag on the Pi Zero W

The Zero W is a single-core ARMv6 doing all rendering in software, so cost
scales with the number of pixels. A 1920×1080 panel (~2M pixels) is too much to
fill/flip in software and produces multi-second lag; the fix is to cut the pixel
count.

**Known-good configuration:** lowering the HDMI output to 720p (or 480p) *and*
setting `RENDER_SCALE = 0.5` brings a 1080p panel from multi-second lag down to
a prompt, responsive display. Apply both levers:

1. **Lower the HDMI resolution.** Fewer pixels makes every fill/blit/flip
   faster. Edit the firmware config and reboot. The file is
   `/boot/firmware/config.txt` on Bookworm, or `/boot/config.txt` on older
   releases — check with
   `ls -l /boot/firmware/config.txt /boot/config.txt 2>/dev/null`. Add, for
   720p:

   ```
   hdmi_group=1
   hdmi_mode=4      # 1280x720 @ 60Hz
   ```

   For an even bigger speedup, 640×480 (`hdmi_group=1`, `hdmi_mode=1`) or 848×480
   (`hdmi_group=2`, `hdmi_mode=87`, `hdmi_cvt=848 480 60`) cut the pixel count
   further. The layout auto-scales to whatever the screen reports, so no code
   change is needed. Confirm after reboot with `fbset -s`.

2. **Lower `RENDER_SCALE`** in `config.py`. The app draws to a smaller
   off-screen surface and upscales once per frame, so e.g. `RENDER_SCALE = 0.5`
   draws a quarter of the pixels. Values of 0.4–0.7 look fine for the big
   digits. Note this also softens header/footer **images** slightly, since they
   are drawn at the reduced scale and upscaled; if sharp banner art matters more
   than speed, raise `RENDER_SCALE` toward 1.0 and lean on the lower HDMI
   resolution instead.

3. Keep `VSYNC = False` and `BUFFER_FLIPS = 1` (the defaults) so `flip()` does
   not block and each frame is pushed exactly once.

Re-run the timing command after each change to confirm `draw` and `present`
have dropped to tens of milliseconds.

### Crackling / popping noise from the monitor speakers

HDMI carries audio as well as video, and the noise is almost always the audio
side, not a fault. The app plays no sound, so it initialises SDL **without**
audio (`SDL_AUDIODRIVER=dummy`, no pygame mixer) to avoid opening the HDMI audio
device and emitting pops. That is handled in code and needs no action.

If a crackle still comes from the monitor's speakers, disable HDMI audio on the
Pi. Edit the firmware config (`/boot/firmware/config.txt` on Bookworm, or
`/boot/config.txt` on older releases) and set:

```
hdmi_drive=1
```

`hdmi_drive=1` selects DVI mode (video only, no HDMI audio). Reboot afterwards.
Alternatively, if the monitor has a volume control or a mute, muting its
speakers also stops the noise since nothing in this project needs sound.

## Admin web app (optional)

A small Flask panel (`admin_web.py`) lets an administrator, from a browser on
the **local network**, do three things:

- set the counter to a specific value (persisted to the same SQLite DB; the
  kiosk picks it up within a couple of seconds, no restart needed),
- reboot the Pi,
- shut down the Pi.

It runs as its own systemd service, separate from the kiosk display.

### Security model

This panel can reboot/shut down the device, so it is built defensively:

- **LAN only.** Do not expose it to the internet or port-forward to it. If you
  need remote access, use a VPN or SSH tunnel.
- **HTTPS.** Served with a self-signed certificate so the password and session
  cookie never cross the network in cleartext. Browsers show a one-time
  "not trusted" warning for self-signed certs — expected; accept it once.
- **Hashed password.** The password is stored only as a PBKDF2-SHA256 hash
  (plus a random session-signing key) in `admin_credentials.json`, written
  `0600`. The plaintext is never stored.
- **Session cookie** is signed, `HttpOnly`, `SameSite=Strict`, `Secure`, and
  expires after 15 minutes idle.
- **Brute-force lockout:** 5 failed logins from an IP locks that IP out for 5
  minutes.
- **CSRF protection** on every state-changing action.
- **Confirmation words:** reboot/shutdown require typing `REBOOT` / `SHUTDOWN`.
- **Least privilege:** the app runs as the non-root `pi` user. Reboot and
  shutdown are the only privileged actions, performed by calling exactly
  `/sbin/reboot` and `/sbin/poweroff` through a narrow `sudoers` allow-list — as
  fixed argument lists with no shell and no user input, so the grant cannot be
  abused to run anything else.
- The systemd unit adds filesystem/kernel hardening (`ProtectSystem=strict`,
  read-only home except the app dir, etc.).

### Setup

From the project directory on the Pi (inside the venv you already created):

```bash
cd /home/pi/CounterKiosk

# 1. Install Flask into the venv.
.venv/bin/pip install -r requirements.txt

# 2. Set the admin password (prompts twice; min 12 chars). Writes
#    admin_credentials.json (0600).
.venv/bin/python set_admin_password.py

# 3. Generate the self-signed TLS certificate. Pass the Pi's LAN IP so the cert
#    is valid for it (find it with `hostname -I`).
./generate_admin_cert.sh 192.168.1.50

# 4. Install the sudoers allow-list for reboot/poweroff (validate before use).
sudo cp counter-kiosk-admin.sudoers /etc/sudoers.d/counter-kiosk-admin
sudo chmod 0440 /etc/sudoers.d/counter-kiosk-admin
sudo visudo -cf /etc/sudoers.d/counter-kiosk-admin   # must say "parsed OK"

# 5. Install and start the service.
sudo cp counter-kiosk-admin.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now counter-kiosk-admin.service
```

If your Pi user is not `pi`, edit the `User`/`Group`/paths in
`counter-kiosk-admin.service` and the username in `counter-kiosk-admin.sudoers`
to match (and re-validate the sudoers file with `visudo -cf`).

### Using it

Browse to `https://<pi-ip>:8443/` (or `https://<hostname>.local:8443/`). Accept
the self-signed certificate warning once, log in with the admin password, and
you get the dashboard: current count, a set-count field, and reboot/shutdown
buttons (each needing its confirmation word).

### Changing the password later

```bash
.venv/bin/python set_admin_password.py          # overwrites the hash
sudo systemctl restart counter-kiosk-admin.service
```

### Notes and limits

- The set-count value is validated as a non-negative integer within SQLite's
  range and written through the same durable path as a button press.
- The login lockout is in-memory, so restarting the service clears it. That is
  fine for brute-force mitigation on a single-process LAN app.
- Port `8443` is the default (`ADMIN_BIND_PORT` in `config.py`). Set
  `ADMIN_BIND_HOST = "127.0.0.1"` if you want the panel reachable only from the
  Pi itself (via an SSH tunnel).

## Future: AWS IoT

All persistence is behind `CounterStore` in `storage.py`. To publish counts to
AWS IoT later, add a publish call inside `increment()` (or wrap the store), and
the rest of the app is unchanged.

## Counter range

The count is a SQLite `INTEGER` (signed 64-bit), so it tops out at
9,223,372,036,854,775,807 — effectively unbounded for button presses. There is
no reset; the counter only increments.
