#!/usr/bin/env python3
"""Counter Kiosk main application.

Ties together three pieces:

* a physical push button on a GPIO pin (via ``gpiozero``),
* a durable SQLite-backed count (``storage.CounterStore``),
* a fullscreen seven-segment display on the HDMI output (``seg_display`` + Pygame).

On start it loads the last saved count and resumes from it, so a power cut
followed by an automatic reboot (see ``counter-kiosk.service``) picks up exactly
where it left off. Each button press increments the count, commits it to disk,
and updates the display.

Run directly for local development::

    python3 counter_kiosk.py

Environment knobs (handy for a headless dev machine without a real screen):

    CK_FULLSCREEN=0        run in a window instead of fullscreen
    CK_WINDOW=1024x600     window size when not fullscreen
    SDL_VIDEODRIVER=dummy  render offscreen (no display at all)
    CK_SIM_KEY=1           press the SPACE/RETURN key to simulate the button
                           (auto-enabled when gpiozero has no real pins)
"""

from __future__ import annotations

import os
import sys
import threading
import time

import pygame

import config
from seg_display import SevenSegmentRenderer
from storage import CounterStore


class ButtonSource:
    """Abstracts where presses come from.

    Prefers a real GPIO button via gpiozero. If gpiozero can't initialise a pin
    factory (e.g. running on a laptop), it degrades to keyboard simulation so the
    app is still runnable and testable off-Pi. Presses are delivered by calling
    the ``on_press`` callback; the callback may run on a background thread
    (gpiozero) so it must be thread-safe.
    """

    def __init__(self, on_press) -> None:
        self._on_press = on_press
        self._button = None
        self.mode = "none"
        self._try_gpio()

    def _try_gpio(self) -> None:
        # Allow forcing keyboard simulation for development.
        if os.environ.get("CK_SIM_KEY") == "1":
            self.mode = "keyboard"
            return
        try:
            from gpiozero import Button

            # pull_up=True -> pin idles HIGH, pressed reads LOW (active-low).
            # bounce_time debounces in software.
            self._button = Button(
                config.BUTTON_GPIO,
                pull_up=True,
                bounce_time=config.BUTTON_BOUNCE_TIME,
            )
            self._button.when_pressed = self._on_press
            self.mode = "gpio"
        except Exception as exc:  # no real pins, bad backend, etc.
            print(
                f"[button] GPIO unavailable ({exc!r}); "
                f"falling back to keyboard simulation (SPACE/RETURN).",
                file=sys.stderr,
            )
            self.mode = "keyboard"

    def handle_key(self, event: pygame.event.Event) -> None:
        """Feed Pygame key events in when running in keyboard mode."""
        if self.mode != "keyboard":
            return
        if event.type == pygame.KEYDOWN and event.key in (
            pygame.K_SPACE,
            pygame.K_RETURN,
        ):
            self._on_press()

    def close(self) -> None:
        if self._button is not None:
            self._button.close()


class KioskApp:
    """Owns the display loop and the shared count state."""

    def __init__(self) -> None:
        self._store = CounterStore(config.DB_PATH)
        # Resume from the last persisted value.
        self._count = self._store.get_count()
        # Guards _count, the dirty flag, and the activity timestamp across the
        # GPIO callback thread and the main render thread.
        self._lock = threading.Lock()
        self._dirty = True  # force an initial draw
        # Signalled by the button callback (which runs on a gpiozero background
        # thread) to wake the render loop immediately. The loop waits on this
        # with a short timeout, so a press is reflected on screen within a few
        # milliseconds instead of waiting for the next poll tick. This decouples
        # redraw latency from pygame's event pump, which can stall on a headless
        # framebuffer and was the cause of the multi-second display lag.
        self._wake = threading.Event()

        self._renderer = SevenSegmentRenderer(
            on_color=config.SEGMENT_ON,
            off_color=config.SEGMENT_OFF,
            gap=config.DIGIT_GAP_FRACTION,
        )

        self._buttons = ButtonSource(on_press=self._on_press)
        self._window = None   # the real display surface
        self._screen = None   # where we draw (render surface; may be smaller)
        self._needs_upscale = False
        self._bezel_margin_top = 0
        self._bezel_margin_bottom = 0
        self._clock = None
        self._fonts_ok = False

        # --- layout bands (computed at display init) ---
        # Each is a dict: {"top": px, "height": px}. Content is drawn centered
        # within its band and scaled to BAND_CONTENT_FRACTION of the band height.
        self._bands = {"header": None, "counter": None, "footer": None}
        # Pre-rendered header/footer content. Each is either a pygame Surface
        # (text pre-rendered, or a scaled image) or None if there is nothing to
        # show for that band.
        self._header_surf = None
        self._footer_surf = None
        # Pre-scaled full-screen background image (BACKGROUND_IMAGE), or None
        # if not configured/loadable — falls back to the flat BACKGROUND color.
        self._background_surf = None

        # Stacked-images layout (see config.STACKED_IMAGES): list of
        # (surface, y_top) for the pieces above the counter gap and the pieces
        # below it, plus the computed gap rect the counter renders in. Empty
        # list / None gap means this mode is inactive.
        self._stacked_top_items = []     # [(surface, y_top, x_offset_px), ...] (1,2)
        self._stacked_bottom_items = []  # [(surface, y_top, x_offset_px), ...] (3,4)
        self._stacked_gap = None         # {"top": px, "height": px} or None

        # --- burn-in protection state ---
        # Timestamp (monotonic) of the last button press; drives the inactivity
        # trigger for the screensaver.
        self._last_activity = time.monotonic()
        # Loaded screensaver image surface, or None if disabled/unavailable.
        self._screensaver_img = None
        # Whether the screensaver is currently displayed.
        self._saver_active = False
        # The pixel-shift offset last applied, so we know when to repaint.
        self._shift = (0, 0)
        # The count currently being presented, so additional buffer fills in
        # _present()/_redraw_current() repaint the same frame.
        self._present_count = self._count

        # Timing instrumentation (set CK_TIMING=1 to enable). Prints how long
        # the draw and flip take and the press->render gap, so performance
        # problems can be measured on the real hardware instead of guessed at.
        self._timing = os.environ.get("CK_TIMING") == "1"
        self._t_render_start = 0.0
        self._t_press = 0.0

        # The admin web app can change the count in the shared DB while the
        # kiosk is running. Poll the DB occasionally so such external changes
        # appear on screen without needing a button press.
        self._last_db_poll = 0.0
        self._db_poll_interval = 2.0  # seconds

    # --- state ---------------------------------------------------------------

    def _poll_external_count(self) -> None:
        """Adopt the DB value if another process (the admin app) changed it.

        Called from the render loop. Cheap: a single indexed SELECT every
        _db_poll_interval seconds. If the stored value differs from our
        in-memory count, we take it and request a redraw.
        """
        now = time.monotonic()
        if now - self._last_db_poll < self._db_poll_interval:
            return
        self._last_db_poll = now
        try:
            db_value = self._store.get_count()
        except Exception:
            return
        with self._lock:
            if db_value != self._count:
                self._count = db_value
                self._dirty = True
                self._wake.set()

    def _on_press(self) -> None:
        """Button press handler. May be called from a gpiozero thread.

        A press always counts, even while the screensaver is showing — the
        screensaver is dismissed by the activity timestamp being refreshed here.
        """
        t0 = time.monotonic()
        new_value = self._store.increment()
        with self._lock:
            self._count = new_value
            self._dirty = True
            self._last_activity = t0
            if self._timing:
                self._t_press = t0
        # Wake the render loop right away so the new count appears immediately.
        self._wake.set()
        if self._timing:
            print(
                f"[timing] press handled: increment+store={1000*(time.monotonic()-t0):.1f}ms "
                f"count={new_value}",
                file=sys.stderr,
            )
        print(f"[press] count = {new_value}")

    def _snapshot(self):
        with self._lock:
            dirty = self._dirty
            self._dirty = False
            return self._count, dirty, self._last_activity

    # --- display setup -------------------------------------------------------

    def _init_display(self) -> None:
        # This app plays no sound. pygame.init() would also start the audio
        # mixer, which opens the HDMI/ALSA audio device and can produce a
        # periodic pop/crackle through the monitor's speakers. Tell SDL not to
        # init audio, initialise only the subsystems we actually use, and quit
        # the mixer defensively in case something opened it.
        os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
        pygame.display.init()
        try:
            pygame.font.init()
        except Exception:
            pass
        try:
            if pygame.mixer.get_init():
                pygame.mixer.quit()
        except Exception:
            pass
        pygame.mouse.set_visible(False)

        fullscreen = os.environ.get("CK_FULLSCREEN", "1") != "0"
        vsync = 1 if getattr(config, "VSYNC", False) else 0
        if fullscreen:
            flags = pygame.FULLSCREEN
            try:
                # (0, 0) tells SDL to use the current desktop / native
                # resolution. vsync=0 asks SDL not to block on refresh, which
                # removes the per-flip wait that dominates latency on the Zero W.
                self._window = pygame.display.set_mode((0, 0), flags, vsync=vsync)
            except (TypeError, pygame.error):
                # Older pygame/SDL without the vsync kwarg.
                self._window = pygame.display.set_mode((0, 0), flags)
        else:
            w, h = self._parse_window_size(os.environ.get("CK_WINDOW", "1024x600"))
            try:
                self._window = pygame.display.set_mode((w, h), vsync=vsync)
            except (TypeError, pygame.error):
                self._window = pygame.display.set_mode((w, h))

        # Bezel margin: shrink the drawable "safe area" by these many pixels at
        # the top/bottom of the WINDOW (physical screen), so nothing the app
        # draws is hidden behind the monitor's bezel. Everything downstream
        # (bands, background cover-scale, COUNTER_TOP_Y, pixel-shift) operates
        # in safe-area coordinates; _present() places the safe area into the
        # window at the right vertical offset.
        ww, wh = self._window.get_size()
        margin_top = max(0, int(getattr(config, "BEZEL_MARGIN_TOP", 0)))
        margin_bottom = max(0, int(getattr(config, "BEZEL_MARGIN_BOTTOM", 0)))
        if margin_top + margin_bottom >= wh:
            print(
                f"[display] bezel margins ({margin_top}+{margin_bottom}) >= "
                f"window height ({wh}); ignoring margins.",
                file=sys.stderr,
            )
            margin_top = margin_bottom = 0
        self._bezel_margin_top = margin_top
        self._bezel_margin_bottom = margin_bottom
        safe_h = wh - margin_top - margin_bottom

        # Rendering surface. We ALWAYS draw to an off-screen buffer sized to
        # the SAFE AREA, then copy it into the window (inset by the bezel
        # margin) in _present(). This has three benefits:
        #   * RENDER_SCALE < 1.0 draws fewer pixels (cheap) and upscales once.
        #   * Filling both display buffers (for double buffering) is a cheap
        #     blit of this ready-made surface, not a second full redraw — so
        #     BUFFER_FLIPS costs almost nothing beyond the extra flip.
        #   * The bezel margin is "free": everything we draw already targets
        #     the safe area's own coordinate system.
        scale = float(getattr(config, "RENDER_SCALE", 1.0))
        scale = min(1.0, max(0.1, scale))
        self._render_size = (max(1, int(ww * scale)), max(1, int(safe_h * scale)))
        self._screen = pygame.Surface(self._render_size)
        # Whether the off-screen buffer differs in size from the safe area (and
        # so must be scaled rather than blitted 1:1 on present).
        self._needs_upscale = self._render_size != (ww, safe_h)

        pygame.display.set_caption("Counter Kiosk")
        self._clock = pygame.time.Clock()
        self._compute_bands()
        self._init_fonts()
        self._load_stacked_images()
        if self._stacked_gap is None:
            # Stacked-images mode didn't activate (not configured, or a
            # problem was logged above) — fall back to the regular
            # single-background-image / header-footer band system.
            self._load_background()
            self._build_band_content()
        self._load_screensaver()

    def _load_background(self) -> None:
        """Load and pre-scale the full-screen background image, if configured.

        Scaled to COVER the render surface (crop, not letterbox) so it fills
        edge to edge regardless of the screen's exact aspect ratio, then cached
        once — drawing it per frame is then just one cheap blit. On any problem
        (unset path, missing file, bad format) falls back to the flat
        BACKGROUND color, same as having no background image configured.
        """
        path = getattr(config, "BACKGROUND_IMAGE", None)
        if not path:
            return
        if not os.path.isfile(path):
            print(
                f"[display] background image not found at {path!r}; "
                f"using the flat BACKGROUND color instead.",
                file=sys.stderr,
            )
            return
        try:
            img = pygame.image.load(path).convert()
            sw, sh = self._screen.get_size()
            iw, ih = img.get_size()
            # Cover (not fit): scale by the LARGER ratio so both dimensions are
            # >= the screen, then center-crop the overflow. No letterbox bars.
            scale = max(sw / iw, sh / ih) if iw and ih else 1.0
            new_size = (max(1, round(iw * scale)), max(1, round(ih * scale)))
            scaled = pygame.transform.smoothscale(img, new_size)
            crop_x = max(0, (new_size[0] - sw) // 2)
            crop_y = max(0, (new_size[1] - sh) // 2)
            surf = pygame.Surface((sw, sh))
            surf.blit(scaled, (0, 0), area=pygame.Rect(crop_x, crop_y, sw, sh))
            self._background_surf = surf
            print(
                f"[display] background {path!r} loaded {iw}x{ih} -> "
                f"scaled {new_size}, cropped to {sw}x{sh}.",
                file=sys.stderr,
            )
        except Exception as exc:
            print(
                f"[display] failed to load background {path!r} ({exc!r}); "
                f"using the flat BACKGROUND color instead.",
                file=sys.stderr,
            )
            self._background_surf = None

    def _mm_to_px(self, mm: float) -> float:
        """Convert a physical-screen measurement in mm to render-surface px,
        using config.SCREEN_PHYSICAL_WIDTH_MM and the render width."""
        width_mm = float(getattr(config, "SCREEN_PHYSICAL_WIDTH_MM", 0) or 0)
        if width_mm <= 0:
            return 0.0
        px_per_mm = self._screen.get_width() / width_mm
        return mm * px_per_mm

    def _load_stacked_images(self) -> None:
        """Load the STACKED_IMAGES layout, if configured.

        Each image scales to the full render width only (aspect preserved, so
        height follows from the scale) — never cropped, never scaled on a
        different axis, so there is no way for this step to shift an image off
        its horizontal center. Images 0/1 stack from STACKED_MARGIN_TOP_MM
        downward; images 2/3 stack from STACKED_MARGIN_BOTTOM_MM upward (image
        3 sits directly above image 4, i.e. the bottom-most). Whatever vertical
        space is left between the two stacks becomes self._stacked_gap, where
        the counter is drawn.

        On any problem (missing config, missing/unreadable file, too little
        room to fit everything) this logs a clear reason and leaves the
        stacked-images mode inactive, falling back to the regular
        BACKGROUND_IMAGE / header-footer band system.
        """
        paths = list(getattr(config, "STACKED_IMAGES", None) or [])
        if not paths:
            return
        if len(paths) != 4:
            print(
                f"[display] STACKED_IMAGES has {len(paths)} entries, expected "
                f"4; stacked-images mode disabled.",
                file=sys.stderr,
            )
            return

        sw, sh = self._screen.get_size()
        surfaces = []
        for i, path in enumerate(paths, start=1):
            if not path or not os.path.isfile(path):
                print(
                    f"[display] STACKED_IMAGES[{i-1}] not found at {path!r}; "
                    f"stacked-images mode disabled.",
                    file=sys.stderr,
                )
                return
            try:
                img = pygame.image.load(path).convert_alpha()
            except Exception as exc:
                print(
                    f"[display] failed to load STACKED_IMAGES[{i-1}] "
                    f"{path!r} ({exc!r}); stacked-images mode disabled.",
                    file=sys.stderr,
                )
                return
            iw, ih = img.get_size()
            scale = sw / iw if iw else 1.0
            new_size = (sw, max(1, round(ih * scale)))
            scaled = (
                img if new_size == (iw, ih)
                else pygame.transform.smoothscale(img, new_size)
            )
            surfaces.append(scaled)
            print(
                f"[display] stacked image {i} {path!r} scaled {iw}x{ih} -> "
                f"{new_size}.",
                file=sys.stderr,
            )

        margin_top = self._mm_to_px(getattr(config, "STACKED_MARGIN_TOP_MM", 0))
        margin_bottom = self._mm_to_px(getattr(config, "STACKED_MARGIN_BOTTOM_MM", 0))

        img1, img2, img3, img4 = surfaces
        top1 = margin_top
        top2 = top1 + img1.get_height()
        top_stack_bottom = top2 + img2.get_height()

        bottom4 = sh - margin_bottom - img4.get_height()
        bottom3 = bottom4 - img3.get_height()

        gap_top = top_stack_bottom
        gap_height = bottom3 - top_stack_bottom

        if gap_height < 0:
            print(
                f"[display] stacked images overlap (gap height would be "
                f"{gap_height:.0f}px); stacked-images mode disabled. Reduce "
                f"image sizes or margins.",
                file=sys.stderr,
            )
            return

        # Per-image fine-tuning offsets (STACKED_IMAGE_OFFSETS_MM), applied on
        # top of the computed layout. These shift an individual image a few
        # pixels without affecting the gap/margin math above, so they are pure
        # visual nudges. x-offsets are added to the centering position in
        # _draw_stacked_images; y-offsets are added to the top here.
        raw_offsets = list(getattr(config, "STACKED_IMAGE_OFFSETS_MM", None) or [])
        offsets_px = []
        for i in range(4):
            dx_mm, dy_mm = raw_offsets[i] if i < len(raw_offsets) else (0.0, 0.0)
            offsets_px.append((self._mm_to_px(dx_mm), self._mm_to_px(dy_mm)))

        items = [
            (img1, top1, offsets_px[0]),
            (img2, top2, offsets_px[1]),
            (img3, bottom3, offsets_px[2]),
            (img4, bottom4, offsets_px[3]),
        ]
        self._stacked_top_items = [
            (surf, top + dy, dx) for surf, top, (dx, dy) in items[0:2]
        ]
        self._stacked_bottom_items = [
            (surf, top + dy, dx) for surf, top, (dx, dy) in items[2:4]
        ]
        self._stacked_gap = {"top": gap_top, "height": gap_height}
        print(
            f"[display] stacked-images layout active: margins "
            f"{margin_top:.1f}px/{margin_bottom:.1f}px, counter gap "
            f"y={gap_top:.1f}..{gap_top + gap_height:.1f} "
            f"(height={gap_height:.1f}px).",
            file=sys.stderr,
        )

    def _load_screensaver(self) -> None:
        """Load and pre-scale the screensaver image, if one is configured.

        On any problem (unset path, missing file, unsupported format) the image
        stays None and only the pixel-shift layer will run — exactly the
        behavior requested for the "no image" case.
        """
        path = getattr(config, "SCREENSAVER_IMAGE", None)
        if not path:
            return
        if not os.path.isfile(path):
            print(
                f"[screensaver] image not found at {path!r}; "
                f"image disabled (pixel-shift still active).",
                file=sys.stderr,
            )
            return
        try:
            img = pygame.image.load(path).convert()
            # Scale to fit the screen while preserving aspect ratio, centered on
            # black. This avoids stretching whatever the user provides.
            sw, sh = self._screen.get_size()
            iw, ih = img.get_size()
            scale = min(sw / iw, sh / ih)
            new_size = (max(1, int(iw * scale)), max(1, int(ih * scale)))
            self._screensaver_img = pygame.transform.smoothscale(img, new_size)
            print(f"[screensaver] loaded {path!r} ({iw}x{ih} -> {new_size}).")
        except Exception as exc:
            print(
                f"[screensaver] failed to load {path!r} ({exc!r}); "
                f"image disabled (pixel-shift still active).",
                file=sys.stderr,
            )
            self._screensaver_img = None

    @staticmethod
    def _parse_window_size(spec: str):
        try:
            w, h = spec.lower().split("x")
            return int(w), int(h)
        except Exception:
            return 1024, 600

    def _compute_bands(self) -> None:
        """Divide the screen into header / counter / footer bands.

        Each band's height is its configured fraction of the screen height. If
        the three fractions sum to more than 1.0 they are scaled down
        proportionally (with a warning) so everything fits. Any leftover height
        (when they sum to less than 1.0) becomes even spacing: half above the
        header-counter stack is distributed as equal gaps between/around bands.
        """
        sh = self._screen.get_height()

        hf = max(0.0, float(getattr(config, "HEADER_HEIGHT_FRACTION", 0.0)))
        cf = max(0.0, float(getattr(config, "COUNTER_HEIGHT_FRACTION", 0.5)))
        ff = max(0.0, float(getattr(config, "FOOTER_HEIGHT_FRACTION", 0.0)))

        total = hf + cf + ff
        if total > 1.0:
            print(
                f"[layout] band fractions sum to {total:.2f} (> 1.0); "
                f"scaling them down proportionally to fit.",
                file=sys.stderr,
            )
            hf, cf, ff = hf / total, cf / total, ff / total
            total = 1.0

        # Leftover becomes four equal gaps: above header, header↔counter,
        # counter↔footer, below footer.
        leftover = max(0.0, 1.0 - total)
        gap = (leftover / 4.0) * sh

        header_h = hf * sh
        counter_h = cf * sh
        footer_h = ff * sh

        top = gap
        self._bands["header"] = {"top": top, "height": header_h}
        top += header_h + gap
        self._bands["counter"] = {"top": top, "height": counter_h}
        top += counter_h + gap
        self._bands["footer"] = {"top": top, "height": footer_h}

    def _init_fonts(self) -> None:
        """Initialise the font subsystem. Fonts themselves are sized later, per
        band, in _build_band_content. If fonts are unavailable the app keeps
        running and simply omits any text bands."""
        try:
            if not pygame.font.get_init():
                pygame.font.init()
            self._fonts_ok = True
        except Exception as exc:  # pragma: no cover - environment dependent
            print(
                f"[display] fonts unavailable ({exc!r}); "
                f"text bands will be omitted.",
                file=sys.stderr,
            )
            self._fonts_ok = False

    def _render_band_text(self, text: str, band_height: float):
        """Render ``text`` white, sized so its height ~= the band content area.

        Returns a Surface, or None if fonts are unavailable or text is empty.
        """
        if not getattr(self, "_fonts_ok", False) or not text:
            return None
        target_h = max(1, int(band_height * config.BAND_CONTENT_FRACTION))
        # SysFont's point size roughly tracks pixel height; size to the target
        # then verify and nudge so we fill the band without overflowing it.
        size = max(8, target_h)
        try:
            font = pygame.font.SysFont(None, size, bold=True)
            surf = font.render(text, True, config.TEXT_COLOR)
            # If the rendered height overshoots the band, scale the surface down
            # to fit exactly (cheap, done once at init).
            if surf.get_height() > band_height and surf.get_height() > 0:
                scale = band_height / surf.get_height()
                surf = pygame.transform.smoothscale(
                    surf,
                    (max(1, int(surf.get_width() * scale)),
                     max(1, int(surf.get_height() * scale))),
                )
            return surf
        except Exception as exc:  # pragma: no cover
            print(f"[display] text render failed ({exc!r}).", file=sys.stderr)
            return None

    def _load_band_image(self, path: str, band_height: float, max_width: float):
        """Load an image and scale it (aspect preserved) to be as large as it
        can be within the band: its height fills the band content area, but if
        that would make it wider than ``max_width`` it is limited by width
        instead. Returns a Surface, or None on any failure."""
        if not path or not os.path.isfile(path):
            if path:
                print(
                    f"[display] band image not found at {path!r}; "
                    f"falling back to text.",
                    file=sys.stderr,
                )
            return None
        try:
            img = pygame.image.load(path).convert_alpha()
            target_h = max(1, int(band_height * config.BAND_CONTENT_FRACTION))
            iw, ih = img.get_size()
            # Scale by height, then clamp by width so a wide banner never spills
            # off the screen. Take the smaller scale factor of the two limits.
            scale_h = target_h / ih if ih else 1.0
            scale_w = (max_width / iw) if (iw and max_width > 0) else scale_h
            scale = min(scale_h, scale_w)
            new_size = (max(1, int(iw * scale)), max(1, int(ih * scale)))
            scaled = pygame.transform.smoothscale(img, new_size)
            print(
                f"[display] band image {path!r} scaled {iw}x{ih} -> {new_size} "
                f"(band_h={int(band_height)}, max_w={int(max_width)}).",
                file=sys.stderr,
            )
            return scaled
        except Exception as exc:
            print(
                f"[display] failed to load band image {path!r} ({exc!r}); "
                f"falling back to text.",
                file=sys.stderr,
            )
            return None

    def _build_band_surface(self, mode: str, text: str, image_path,
                             band_height: float, max_width: float):
        """Build the Surface for a header/footer band based on its mode.

        mode == "image" tries the image first and falls back to text if the
        image can't be loaded. mode == "text" (or anything else) uses text.
        """
        if band_height <= 0:
            return None
        if str(mode).lower() == "image":
            surf = self._load_band_image(image_path, band_height, max_width)
            if surf is not None:
                return surf
            # fall through to text on image failure
        return self._render_band_text(text, band_height)

    def _build_band_content(self) -> None:
        """Pre-render the header and footer content once, at init.

        Skipped entirely when a background image is active in "counter only"
        mode — the background already contains that artwork, so drawing the
        header/footer bands too would just duplicate or fight with it.
        """
        if self._background_surf is not None and getattr(
            config, "BACKGROUND_IMAGE_COUNTER_ONLY", True
        ):
            self._header_surf = None
            self._footer_surf = None
            return

        # Images may use the full render-surface width (banners run edge to edge).
        max_width = self._screen.get_width()
        self._header_surf = self._build_band_surface(
            getattr(config, "HEADER_MODE", "text"),
            getattr(config, "HEADER_TEXT", ""),
            getattr(config, "HEADER_IMAGE", None),
            self._bands["header"]["height"],
            max_width,
        )
        self._footer_surf = self._build_band_surface(
            getattr(config, "FOOTER_MODE", "text"),
            getattr(config, "FOOTER_TEXT", ""),
            getattr(config, "FOOTER_IMAGE", None),
            self._bands["footer"]["height"],
            max_width,
        )

    # --- burn-in protection --------------------------------------------------

    @staticmethod
    def _pixel_shift(now: float):
        """Return the current (dx, dy) pixel-shift offset.

        The offset walks through a small set of positions on a slow cycle so no
        pixel is lit in the same place forever. Deterministic (a pure function
        of time) so the loop can detect when it changes and repaint only then.
        """
        max_shift = getattr(config, "PIXEL_SHIFT_MAX", 0)
        interval = getattr(config, "PIXEL_SHIFT_INTERVAL_SECONDS", 60)
        if max_shift <= 0 or interval <= 0:
            return (0, 0)
        # Cycle through the four corners of a small square: (+,+),(-,+),(-,-),(+,-).
        step = int(now // interval)
        offsets = [
            (max_shift, max_shift),
            (-max_shift, max_shift),
            (-max_shift, -max_shift),
            (max_shift, -max_shift),
        ]
        return offsets[step % len(offsets)]

    def _should_show_saver(self, idle: float) -> bool:
        """Return True if the screensaver image should be visible right now.

        Requires a loaded image and a positive idle threshold. While idle, the
        timeline repeats a cycle of length (IDLE + DURATION): the counter shows
        for the first IDLE seconds of each cycle, the image for the final
        DURATION seconds. This makes the image reappear periodically for as long
        as the kiosk stays untouched, then a press resets the clock.
        """
        if self._screensaver_img is None:
            return False
        idle_secs = config.SCREENSAVER_IDLE_SECONDS
        dur_secs = config.SCREENSAVER_DURATION_SECONDS
        if idle_secs <= 0 or dur_secs <= 0:
            return False
        if idle < idle_secs:
            return False
        # Position within the repeating cycle.
        phase = (idle - idle_secs) % (idle_secs + dur_secs)
        return phase < dur_secs

    def _draw_background(self) -> None:
        """Paint the background: the pre-scaled image if configured, else the
        flat BACKGROUND color. One cheap blit either way."""
        if self._background_surf is not None:
            self._screen.blit(self._background_surf, (0, 0))
        else:
            self._screen.fill(config.BACKGROUND)

    def _draw_screensaver(self) -> None:
        """Draw the screensaver frame into the back buffer (no flip)."""
        screen = self._screen
        screen.fill(config.BACKGROUND)
        if self._screensaver_img is not None:
            sw, sh = screen.get_size()
            rect = self._screensaver_img.get_rect(center=(sw / 2, sh / 2))
            screen.blit(self._screensaver_img, rect)

    def _render_screensaver(self) -> None:
        """Draw and present the screensaver, filling all buffers (see _present)."""
        self._draw_screensaver()
        self._present()

    # --- rendering -----------------------------------------------------------

    def _blit_band(self, surf, band, dx, dy) -> None:
        """Center a pre-rendered band surface within its band slot."""
        if surf is None or band is None:
            return
        sw = self._screen.get_width()
        cx = sw / 2.0 + dx
        cy = band["top"] + band["height"] / 2.0 + dy
        self._screen.blit(surf, surf.get_rect(center=(cx, cy)))

    def _draw_stacked_images(self, dx: float, dy: float) -> None:
        """Draw the four STACKED_IMAGES pieces at their fixed positions.

        Each is blitted at its precomputed y (already including its own
        STACKED_IMAGE_OFFSETS_MM y-nudge) with horizontal centering plus its
        own x-nudge, plus the shared pixel-shift (dx, dy) burn-in offset that
        applies to every element on screen."""
        screen = self._screen
        sw = screen.get_width()
        for surf, top, item_dx in self._stacked_top_items + self._stacked_bottom_items:
            x = (sw - surf.get_width()) / 2.0 + item_dx + dx
            screen.blit(surf, (x, top + dy))

    def _draw_counter(self, count: int, shift=(0, 0)) -> None:
        """Draw the full counter frame into the back buffer (no flip)."""
        screen = self._screen
        sw, _sh = screen.get_size()

        dx, dy = shift
        stacked = self._stacked_gap is not None

        if stacked:
            screen.fill(config.BACKGROUND)
            self._draw_stacked_images(dx, dy)
            # The counter renders in the leftover gap between the two image
            # stacks instead of the usual HEADER/COUNTER/FOOTER band.
            cband = self._stacked_gap
        else:
            self._draw_background()
            # Header and footer: pre-rendered surfaces (text or image), centered
            # in their bands. Either may be None (empty text / failed image / no
            # fonts available).
            self._blit_band(self._header_surf, self._bands["header"], dx, dy)
            self._blit_band(self._footer_surf, self._bands["footer"], dx, dy)
            cband = self._bands["counter"]

        # Counter: fill its band's content area, preserving the renderer's
        # aspect handling. Width is capped to 90% of the screen.
        max_counter_h = max(1.0, cband["height"] * config.BAND_CONTENT_FRACTION)
        max_counter_w = sw * 0.9
        band_center_y = cband["top"] + cband["height"] / 2.0 + dy

        # COUNTER_TOP_Y pins the TOP of the digit block to an exact pixel row,
        # overriding the default vertical centering within the band. Useful
        # when a background image needs the digits aligned to a specific spot.
        # draw_number() centers on the y we give it and draws a block of
        # height `total_h`, so to land the top at COUNTER_TOP_Y we must supply
        # center_y = COUNTER_TOP_Y + total_h / 2 — which requires computing the
        # digit size with the SAME logic draw_number() uses internally.
        top_y = getattr(config, "COUNTER_TOP_Y", None)
        if top_y is not None:
            text_len = max(len(str(abs(count))), config.MIN_DIGITS)
            digit_width = self._renderer.fit_digit_width(
                text_len, max_counter_w, max_counter_h
            )
            _total_w, total_h = self._renderer.measure(text_len, digit_width)
            band_center_y = top_y + total_h / 2.0 + dy

        self._renderer.draw_number(
            screen,
            count,
            center=(sw / 2.0 + dx, band_center_y),
            max_width=max_counter_w,
            max_height=max_counter_h,
            min_digits=config.MIN_DIGITS,
        )

    def _present(self) -> None:
        """Push the already-drawn off-screen buffer to the screen.

        The frame lives on self._screen (an off-screen surface sized to the
        SAFE AREA — the window minus the bezel margins). We copy it into the
        window at a vertical offset of ``_bezel_margin_top`` so it lands inside
        the visible area, filling the margin strips with BACKGROUND color, then
        flip. Because the physical display is typically double-buffered, a
        single flip() presents the OTHER buffer, so the frame you just pushed
        would not appear until the next flip (the "shows the previous count"
        symptom). We therefore copy + flip BUFFER_FLIPS times so every buffer in
        the chain holds the current frame. The copy is a cheap blit/scale of the
        ready-made surface, not a second full redraw, so the extra flip costs
        very little.
        """
        flips = max(1, int(getattr(config, "BUFFER_FLIPS", 2)))
        ww, wh = self._window.get_size()
        margin_top = self._bezel_margin_top
        margin_bottom = self._bezel_margin_bottom
        safe_h = wh - margin_top - margin_bottom
        dest = pygame.Rect(0, margin_top, ww, safe_h)

        for _ in range(flips):
            if margin_top or margin_bottom:
                # Fill the bezel strips every pass (cheap: two thin rects).
                if margin_top:
                    self._window.fill(config.BACKGROUND, pygame.Rect(0, 0, ww, margin_top))
                if margin_bottom:
                    self._window.fill(
                        config.BACKGROUND,
                        pygame.Rect(0, wh - margin_bottom, ww, margin_bottom),
                    )
            if self._needs_upscale:
                scaled = pygame.transform.scale(self._screen, dest.size)
                self._window.blit(scaled, dest.topleft)
            else:
                self._window.blit(self._screen, dest.topleft)
            pygame.display.flip()

    def _render(self, count: int, shift=(0, 0)) -> None:
        if self._timing:
            self._t_render_start = time.monotonic()
        # Remember what we're presenting so _redraw_current can repaint it.
        self._present_count = count
        self._draw_counter(count, shift)

        if self._timing:
            t_draw = time.monotonic()
            self._present()
            t_flip = time.monotonic()
            gap = ""
            if self._t_press:
                gap = f" press->onscreen={1000*(t_flip - self._t_press):.1f}ms"
                self._t_press = 0.0
            print(
                f"[timing] render: draw={1000*(t_draw - self._t_render_start):.1f}ms "
                f"present={1000*(t_flip - t_draw):.1f}ms count={count}{gap}",
                file=sys.stderr,
            )
        else:
            self._present()

    # --- main loop -----------------------------------------------------------

    def run(self) -> None:
        self._init_display()
        running = True
        # How long the loop sleeps between iterations when nothing has happened.
        # A button press wakes it sooner via self._wake, so this only governs
        # the cadence of time-based effects (pixel-shift, screensaver cycling),
        # not how quickly a press shows up.
        idle_poll = 1.0 / max(1, config.FPS)
        try:
            while running:
                # Wait for a press-wake or until the poll interval elapses,
                # whichever comes first. This is what makes a press appear
                # immediately regardless of pygame's event pump.
                woke = self._wake.wait(timeout=idle_poll)
                if woke:
                    self._wake.clear()

                # Pump pygame events so the window stays responsive and so the
                # keyboard-simulation path (dev machines) and quit/ESC work.
                # We do NOT depend on these events for counter latency.
                for event in pygame.event.get():
                    if event.type == pygame.QUIT:
                        running = False
                    elif event.type == pygame.KEYDOWN:
                        if event.key == pygame.K_ESCAPE:
                            running = False
                        self._buttons.handle_key(event)
                    else:
                        self._buttons.handle_key(event)

                # Pick up any count change made externally (admin web app).
                self._poll_external_count()

                count, dirty, last_activity = self._snapshot()
                now = time.monotonic()
                idle = now - last_activity

                # Decide whether the screensaver should be showing. It only
                # engages when there IS an image to show; with no image we rely
                # on pixel-shift alone (per the requested "no image" behavior).
                #
                # While idle, the display cycles: show the counter for
                # IDLE_SECONDS, then the image for DURATION_SECONDS, repeating.
                # A button press refreshes last_activity, resetting the cycle and
                # returning to the counter immediately.
                want_saver = self._should_show_saver(idle)

                if want_saver:
                    # Enter (or stay in) the screensaver. Draw once on entry.
                    if not self._saver_active:
                        self._saver_active = True
                        self._render_screensaver()
                    # A press refreshes last_activity, which drops us out of the
                    # want_saver window on the next iteration and wakes the count.
                elif self._saver_active:
                    # Leaving the screensaver (woke by press, or the window
                    # elapsed). Force a fresh counter draw.
                    self._saver_active = False
                    self._render(count, self._shift)
                else:
                    # Normal counter display. Repaint when the count changed or
                    # when the pixel-shift offset advances.
                    shift = self._pixel_shift(now)
                    if dirty or shift != self._shift:
                        self._shift = shift
                        self._render(count, shift)

                # Pacing is handled by self._wake.wait(timeout=idle_poll) at the
                # top of the loop, so no separate clock.tick() is needed here.
        finally:
            self._shutdown()

    def _shutdown(self) -> None:
        self._buttons.close()
        self._store.close()
        pygame.quit()


def main() -> None:
    app = KioskApp()
    app.run()


if __name__ == "__main__":
    main()
