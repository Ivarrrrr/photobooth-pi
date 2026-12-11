# Fotoboks (photobooth)

A kid-friendly photobooth built on a Raspberry Pi 3: a Bluetooth mouse click
starts a countdown, a USB webcam takes the picture, and the Pi's own HDMI
screen gives clear, unmistakable feedback - a live "mirror" view of the
camera most of the time, with a big 3-2-1 number and a white flash overlaid
at the moment of capture. Optionally, a *second* Raspberry Pi with its own
screen shows a carousel of the photos taken so far, fed over a direct
Ethernet cable - no Wi-Fi, no router, no internet anywhere in this project.
Photos are always saved straight to local disk and never uploaded or sent
anywhere; the network link (if used at all) only ever reaches the other Pi.

(Earlier versions of this project used a Sense HAT's LED matrix for the
countdown instead, on the theory that the screen wouldn't be visible to
whoever was posing. It was removed outright - not just disabled - after
real-hardware testing showed it pulling enough extra current to trigger
undervoltage warnings on a Pi 3, and the screen turned out to be just as
visible to people posing as the LEDs ever were.)

## The two Pis

- **Pi 1 (capture)** - has the webcam and the Bluetooth mouse. Runs
  `main.py`. Required - this is the actual photobooth.
- **Pi 2 (carousel)** - optional. Just a screen, nothing else. Runs
  `carousel.py`, which shows a rotating carousel of the photos Pi 1 has
  taken, pushed over to it one at a time as they're captured.

If you only have one Pi, just skip the "Two-Pi setup" section below -
everything else works standalone.

## How Pi 1 behaves

The whole thing is one state machine (`Photobooth.update` in `main.py`):

| State | Pi 1's own screen | What ends it |
|---|---|---|
| **Idle** | Live mirror view of the camera | A mouse click |
| **Countdown** | Mirror view keeps running, with a big number overlaid - ~0.6 seconds each: **3 (amber) -> 2 (orange) -> 1 (red)**, getting warmer as it nears the flash | Finishing the countdown |
| **Flash** | Full screen **white** | ~0.35s |
| **Cooldown** | Mirror view keeps running, no overlay, ignoring further clicks | ~4 seconds, then back to idle |

A mouse click is only acted on while idle - clicks during the countdown,
flash, or cooldown are simply ignored, so an excited group mashing the
button doesn't restart or skip the countdown.

Pi 1's screen is the *only* feedback the people being photographed get - a
live mirror of the camera the rest of the time, which is genuinely useful
for posing, with the countdown number and flash overlaid directly on top of
it so it's impossible to miss. The mirror view is flipped left-right for
display (so it behaves like looking in an actual mirror); the photo that
actually gets saved is **not** flipped - it matches exactly what the camera
saw.

Every captured photo is saved permanently to local disk under
`photos/<YYYY-MM-DD>/<HH-MM-SS>.jpg`, for as long as the SD card has room
(consider clearing old folders occasionally if the card is small) - this
happens regardless of whether a second Pi is even connected.

**Deleting photos**: they're plain `.jpg` files on Pi 1 under
`/opt/photobooth/photos/<YYYY-MM-DD>/` - no app, database, or special tool
involved. SSH into Pi 1 and either delete a single day's folder or
everything:

```bash
ssh photopi@photopi
ls /opt/photobooth/photos/                    # see which dates exist
sudo rm -rf /opt/photobooth/photos/2026-10-28 # delete just that day
sudo rm -rf /opt/photobooth/photos/*          # delete everything
```

Safe to do this while the service is running - it doesn't need to be
stopped first, since `main.py` only ever creates new dated folders/files, it
never reads old ones back. If you're using the two-Pi carousel, deleting
files on Pi 1 only affects what's on disk there; Pi 2's carousel only shows
whatever it already received this session (see the troubleshooting entry
below about the carousel "resetting") and has no way to delete from Pi 1
remotely - restart `photobooth-carousel` on Pi 2 (`sudo systemctl restart
photobooth-carousel`) to clear its on-screen session list too, if wanted.

## Try it on your Mac first

You don't need a Pi, or even a working webcam, to try the whole flow out:

```bash
python3 -m venv venv
source venv/bin/activate
pip install pygame opencv-python

python3 main.py --test
```

In test mode:

- It opens in a regular, resizable window instead of taking over the whole
  screen.
- **Click anywhere in the window, or press Space**, to fire the trigger
  (on the real Pi this is any button on the Bluetooth mouse, read directly
  via `evdev` - see `trigger.py`).
- If no webcam is available (or permission is denied), it automatically
  shows/saves a clearly-labeled "NO CAMERA" placeholder instead of
  crashing, so you can still exercise the whole pipeline.
- **Esc quits immediately** (on the real Pi kiosk it instead requires a
  3-second hold, so it can't be exited by accident).
- Photos are saved under `./photos/` relative to wherever you ran the
  command from.

Once you're happy with the timing/colors (or after tweaking the constants at
the top of `main.py`), move on to deploying it to the Pi below.

## Setup on Pi 1 (capture)

### 1. Flash the OS

Use **Raspberry Pi Imager** to flash **Raspberry Pi OS Lite (32-bit)**. In
the Imager's advanced options (gear icon / Ctrl+Shift+X) you can
pre-configure hostname, username/password, Wi-Fi, **and enable SSH** so you
don't need a keyboard attached for initial setup, and can copy files over
from your Mac later with no extra configuration.

### 2. First boot & basic setup

SSH in (or use a temporary keyboard+monitor) and run:

```bash
sudo apt update
sudo apt install -y python3-pygame python3-opencv python3-evdev \
                     fonts-dejavu-core libgl1-mesa-dri libgbm1 libegl1 libgles2

# A dedicated, low-privilege user to run the kiosk (not your login user,
# and not root):
sudo adduser --disabled-password --gecos "" photobooth
sudo usermod -aG video,render,input,tty photobooth
```

(`render` is needed for the `kmsdrm` display driver, see step 6.
`libgl1-mesa-dri`/`libgbm1`/`libegl1`/`libgles2` matter too, even though
`python3-pygame` sounds like it should pull them in on its own - on at
least one image it didn't, and without them SDL's `kmsdrm` backend fails
outright with `pygame.error: EGL not initialized`, with nothing useful in
`dmesg` since it never reaches the kernel. See "Troubleshooting" if you hit
that anyway.)

### 3. Pair the Bluetooth mouse (and, optionally, a shutter remote)

```bash
bluetoothctl
power on
agent on
scan on
# wait for your mouse to show up, then note its MAC address, e.g. AA:BB:CC:DD:EE:FF
pair AA:BB:CC:DD:EE:FF
trust AA:BB:CC:DD:EE:FF
connect AA:BB:CC:DD:EE:FF
exit
```

Once paired and trusted, the mouse reconnects automatically on every future
boot - no need to repeat this step. `trigger.py` finds it automatically (it
looks for *any* input device that reports mouse buttons, not a specific
model), so no device name/path needs to be configured.

You can also pair a dedicated Bluetooth "shutter remote" clicker (the cheap
ones sold for phone selfies) the exact same way, as an addition to the
mouse rather than a replacement - repeat the steps above with its MAC
address. Any number of mice and/or shutter remotes can be connected at
once; a press on any of them takes a photo. These almost always pair as a
tiny Bluetooth keyboard rather than a mouse, which `trigger.py` already
accounts for (see `REMOTE_KEY_NAMES` under "Tuning it").

### 4. Plug in the webcam

Check it shows up and note its index if you have more than one camera:

```bash
v4l2-ctl --list-devices
```

The default is index `0` (`/dev/video0`), which is right for a single
webcam. If you need a different one, set `PHOTOBOOTH_CAMERA_INDEX` in
`photobooth.service` (already there, commented with instructions).

### 5. Copy the app over

From your Mac, inside this `photobooth-pi` folder:

```bash
scp main.py camera.py trigger.py photo_link.py \
  photobooth.service photopi@photopi:~/
```

Replace `photopi@photopi` with your own username/hostname (or IP address).
`scp` can't write directly into `/opt` as a non-root user, so log into the
Pi itself and move things into place:

```bash
ssh photopi@photopi
sudo mkdir -p /opt/photobooth
sudo mv ~/main.py ~/camera.py ~/trigger.py ~/photo_link.py /opt/photobooth/
sudo chown -R photobooth:photobooth /opt/photobooth
sudo cp ~/photobooth.service /etc/systemd/system/
```

> Tip: if you keep tweaking the code, `rsync -avz --progress ./ photopi@photopi:~/photobooth-pi/`
> is more convenient than repeating `scp` by hand - it only copies what
> changed.

Quick manual test before wiring up auto-start:

```bash
sudo -u photobooth PHOTOBOOTH_PHOTOS_DIR=/opt/photobooth/photos \
  SDL_VIDEODRIVER=kmsdrm python3 /opt/photobooth/main.py
```

(The explicit `PHOTOBOOTH_PHOTOS_DIR` matters here: without it, `photos`
defaults to a path *relative to your current directory* - probably your own
home folder, which the `photobooth` user can't write to. The systemd
service in step 6 always sets this env var itself via
`WorkingDirectory=/opt/photobooth`, so this only comes up in this manual
test.)

You should see the live camera mirror appear fullscreen. Click the
Bluetooth mouse - a big amber-to-red 3-2-1 countdown should appear over the
mirror, the screen should flash white at the moment of capture, and a new
photo should show up under `/opt/photobooth/photos/`. Hold Esc for 3
seconds to quit this manual test (needs a keyboard attached only for this;
the real kiosk never needs one).

If you see `pygame.error: video system not initialized`, your SDL build
doesn't recognize the driver name you gave it - current Raspberry Pi OS
images ship a modern SDL2 where the old `fbcon` driver name from
SDL1.2-era guides no longer exists, so `kmsdrm` (above) is the one to use.
If `kmsdrm` *also* fails, double-check `photobooth` is in the `video` and
`render` groups (`groups photobooth`) and that `/dev/dri/card0` exists
(`ls -l /dev/dri`).

### 6. Make it boot straight into the app (kiosk mode)

```bash
sudo systemctl disable getty@tty1.service
sudo systemctl enable photobooth.service
sudo reboot
```

The Pi should go straight from the boot splash into the mirror-showing idle
state, with no login prompt or desktop ever appearing.

**If the screen stays black (or the service keeps restarting)**, check the
logs with `journalctl -u photobooth -f`. If it shows
`pygame.error: video system not initialized`, try the older `fbcon` driver
instead of `kmsdrm` in `/etc/systemd/system/photobooth.service` - some
older Raspberry Pi OS images/SDL builds support `fbcon` but not `kmsdrm`,
though it's normally the other way around on current images:

```ini
Environment=SDL_VIDEODRIVER=fbcon
Environment=SDL_FBDEV=/dev/fb0
```

then `sudo systemctl daemon-reload && sudo systemctl restart photobooth`.
This only affects the *display* - the Bluetooth mouse trigger is read
independently via `evdev` either way, so switching video drivers never
affects whether clicks register.

### 7. Silence boot noise (optional but recommended)

So the only thing anyone ever sees is the app itself:

```bash
sudo raspi-config
```

**System Options -> Boot / Auto Login**: console auto-login isn't needed
(the systemd unit replaces the login prompt entirely). Optionally add
`quiet loglevel=0 logo.nologo consoleblank=0` to `/boot/cmdline.txt`
(`/boot/firmware/cmdline.txt` on newer OS images) to suppress boot text and
stop the screen from blanking on its own.

### 8. Done

Plug in power, the HDMI screen, the webcam, and make sure the Bluetooth
mouse is in range. It boots straight into the idle live mirror with no
login, no desktop, and no way out except the hidden hold-Esc-3-seconds
shortcut (useful if you ever attach a keyboard for maintenance).

## Two-Pi setup: photo carousel on a second screen

Optional: a second Raspberry Pi with its own screen, showing a rotating
carousel of the photos taken so far - newest photo first, held for 15
seconds, then cycling through everything taken this run.

Why the carousel lives on a *second* Pi rather than the live mirror: the
mirror needs to feel instant (people notice even small lag watching
themselves move), so it runs locally on Pi 1 with zero network involved.
The carousel only needs an occasional update - one new photo every several
seconds at most - which tolerates network delay or a brief reconnect just
fine. That split is why photo_link.py only pushes data when there's an
actual new photo, not a continuous video stream.

The two Pis talk over a **direct Ethernet cable** - no Wi-Fi, no router, no
internet. Modern Pi Ethernet ports auto-sense cable orientation, so any
standard cable works, plugged straight from one Pi into the other.

### 1. Wire format (for context, nothing to configure)

`photo_link.py` (on Pi 1) sends each newly captured photo as a 4-byte
length prefix followed by that many bytes of JPEG data, over a single TCP
connection - one message per photo, whenever one is actually taken.
`carousel.py` (on Pi 2) connects, accumulates every photo it receives into
a list for as long as it keeps running, and reconnects automatically
(every 2 seconds) if the connection ever drops. No video codec, no
external streaming server (ffmpeg/gstreamer/RTSP) - just plain sockets,
matching the rest of this project's style.

The carousel's photo list resets only when `carousel.py` itself
restarts/reboots - not when the network connection merely drops and
reconnects (a flaky cable shouldn't wipe out photos already shown).

### 2. Give both Pis static IP addresses

Since there's no router handing out addresses on this link, each Pi needs a
fixed IP on its Ethernet port. Current Raspberry Pi OS manages networking
with NetworkManager, so on **each** Pi:

```bash
nmcli connection show
```

Find the name of the existing wired connection (commonly `Wired connection
1`), then give it a fixed address instead of DHCP:

```bash
# On Pi 1 (capture):
sudo nmcli connection modify "Wired connection 1" ipv4.addresses 10.10.10.1/24 ipv4.method manual
sudo nmcli connection up "Wired connection 1"

# On Pi 2 (carousel):
sudo nmcli connection modify "Wired connection 1" ipv4.addresses 10.10.10.2/24 ipv4.method manual
sudo nmcli connection up "Wired connection 1"
```

(Modifying the existing profile rather than creating a new one avoids
ending up with two competing connections fighting over the same `eth0`.)
No gateway or DNS is needed - this is an isolated link, not an internet
connection. Your Wi-Fi (if any) is untouched and can stay connected for
SSH/maintenance convenience; only the Ethernet port is dedicated to this
link.

Confirm the link works with a quick ping from Pi 2:

```bash
ping 10.10.10.1
```

### 3. Set up Pi 2 (the carousel)

Flash it the same way as Pi 1 (step 1 above: Raspberry Pi OS Lite,
pre-configure hostname/user/SSH in the Imager's advanced options), then:

```bash
sudo apt update
sudo apt install -y python3-pygame fonts-dejavu-core \
                     libgl1-mesa-dri libgbm1 libegl1 libgles2
# (no python3-opencv/python3-evdev needed - this Pi only displays images,
# it has no camera or mouse of its own. The libgl1-mesa-dri/
# libgbm1/libegl1/libgles2 packages matter, though: on at least one image,
# installing just python3-pygame did NOT pull these in as dependencies, and
# without them SDL's kmsdrm backend fails with a bare `pygame.error: EGL not
# initialized` - no kernel/dmesg errors at all, since it never gets far
# enough to touch the kernel. Install them explicitly up front.)

sudo adduser --disabled-password --gecos "" carousel
sudo usermod -aG video,render,tty carousel
```

Copy `carousel.py` and `photobooth-carousel.service` over from your Mac:

```bash
scp carousel.py photobooth-carousel.service carousel@10.10.10.2:~/
```

Then on Pi 2:

```bash
sudo mkdir -p /opt/photobooth-carousel
sudo mv ~/carousel.py /opt/photobooth-carousel/
sudo chown -R carousel:carousel /opt/photobooth-carousel
```

Quick manual test first (make sure Pi 1 is already running `main.py` so
there's something to connect to):

```bash
sudo -u carousel SDL_VIDEODRIVER=kmsdrm python3 /opt/photobooth-carousel/carousel.py --host 10.10.10.1
```

Trigger a photo on Pi 1 - it should show up on Pi 2's screen within a
second or two. Hold Esc for 3 seconds to quit this manual test (needs a
keyboard attached only for this; the real kiosk never needs one). If you
hit `pygame.error: video system not initialized`, see the `kmsdrm`/`fbcon`
troubleshooting note in step 6 above - the same fix applies here.

### 4. Make the carousel boot straight into the display

```bash
sudo cp ~/photobooth-carousel.service /etc/systemd/system/
sudo systemctl disable getty@tty1.service
sudo systemctl enable photobooth-carousel.service
sudo reboot
```

Pi 2 should now boot straight into the carousel, reconnecting on its own
any time Pi 1 reboots or the cable gets unplugged and replugged.

## Tuning it

In `main.py` (Pi 1):

- `COUNTDOWN_STEPS` - the list of `(number, badge color)` pairs shown
  overlaid on the mirror during the countdown (default: 3 amber, 2 orange,
  1 red). Add/remove/reorder steps or change colors/numbers here.
- `COUNTDOWN_FONT_SIZE` - how big the countdown number itself is (default
  260pt - deliberately huge, since this is now the only countdown feedback
  there is).
- `STEP_SECONDS` - how long each countdown number is held (default 0.6s).
- `FLASH_SECONDS` - how long the white flash shows for (default 0.35s).
- `CAPTURE_DELAY_SECONDS` - how far into the flash to wait before actually
  grabbing the frame to save (default 0.4s). Compensates for the webcam's
  own pipeline latency (sensor -> onboard processing -> USB -> driver
  buffer) - without this, the saved photo can show what people were doing a
  countdown step *earlier* than the flash, since `latest_frame()` briefly
  lags behind real life on some cameras. Doesn't delay the visible flash
  itself, only when the file gets written. If a photo still looks like it
  was taken during "2" instead of the flash, raise this; if it looks like
  it's capturing a moment *after* people have already relaxed, lower it -
  there's no way to know the right value without testing on the actual
  camera in use, and it can change if you swap webcams.
- `COOLDOWN_SECONDS` - the lockout period after a photo before a click
  re-arms the countdown (default 4.0s).
- `CAPTURE_SIZE` - resolution requested from the webcam (default 1280x720;
  falls back to the camera's default if it doesn't support this). Lower
  this if the live mirror feels choppy on a Pi 3 - converting/flipping a
  large frame 30 times a second is the most CPU-intensive thing this app
  does.
- `FLIP_LIVE_VIEW` - whether the on-screen mirror is flipped left-right
  (default `True`, classic mirror feel). The saved/pushed photo is never
  flipped, regardless of this setting.
- `PHOTOS_DIR` / env var `PHOTOBOOTH_PHOTOS_DIR` - where photos are saved.
- `CAMERA_INDEX` / env var `PHOTOBOOTH_CAMERA_INDEX` - which `/dev/videoN`
  to use.
- `PHOTO_LINK_ENABLED` / env var `PHOTOBOOTH_PHOTO_LINK_ENABLED` - set to
  `0` to turn off pushing photos to a carousel Pi entirely, if you're not
  using a second Pi. Safe to leave on otherwise - it does nothing but wait
  if no carousel Pi ever connects.

In `trigger.py` (Pi 1): `REMOTE_KEY_NAMES` - which keys a dedicated
Bluetooth "shutter remote" clicker is allowed to trigger on (default:
`KEY_VOLUMEUP`, `KEY_VOLUMEDOWN`, `KEY_CAMERA`, `KEY_PLAYPAUSE` - covers
the common cheap clickers, which almost always pair as a tiny Bluetooth
keyboard and send `KEY_VOLUMEUP`). Any number of mice and/or shutter
remotes can be paired and connected at once; all of them do the same
thing. If a specific remote you have uses a different key, run `evtest` on
the Pi while pressing its button to find out which, then add it here.

In `photo_link.py` (Pi 1): `PORT` (default 8765).

In `carousel.py` (Pi 2):

- `SLIDESHOW_SECONDS` - how long each photo shows during normal rotation
  (default 4.0s).
- `NEW_PHOTO_HOLD_SECONDS` - how long a freshly received photo stays on
  screen before normal rotation resumes (default 15.0s).
- `RECONNECT_DELAY_SECONDS` - how long to wait between reconnect attempts
  if the link to Pi 1 drops (default 2.0s).
- The capture Pi's address/port are `--host`/`--port` command-line
  arguments instead of constants (see `photobooth-carousel.service`),
  since they're specific to your network setup rather than "how it feels"
  tuning.

After editing, copy the updated file(s) to `/opt/photobooth/` (Pi 1) or
`/opt/photobooth-carousel/` (Pi 2) and run `sudo systemctl restart
photobooth` or `sudo systemctl restart photobooth-carousel` as appropriate.

## Troubleshooting

Both services set `StandardOutput=journal`, so the app's own `print()`
output shows up in `journalctl -u photobooth -f` (or `-u
photobooth-carousel -f` on Pi 2) - if you've got an older copy of the
`.service` file with `StandardOutput=tty` instead, `journalctl` will show
systemd's own start/stop messages but none of the app's own logging; update
the service file (see `photobooth.service`/`photobooth-carousel.service`
in this folder) and `sudo systemctl daemon-reload` to fix that.

Pi 1 (capture):

- **Mouse clicks don't do anything**: check the console log
  (`journalctl -u photobooth -f`) for `[trigger] No mouse-like evdev device
  found`. This means the Bluetooth mouse isn't connected - re-run the
  `bluetoothctl connect` step, and make sure `photobooth` is in the `input`
  group (`groups photobooth`).
- **No photo ever appears / "NO CAMERA" placeholder shows up**: check
  `v4l2-ctl --list-devices` to confirm the webcam is detected and at which
  index, and that `photobooth` is in the `video` group.
- **Screen stays black**, or `pygame.error: video system not initialized`:
  see the driver fallback note in step 6 above - try the other of
  `kmsdrm`/`fbcon` from whichever one is currently set.
- **Live mirror or photos look stale/laggy**: `camera.py` runs a
  background thread that continuously drains the webcam so it never hands
  back an old buffered frame - if this ever regresses, check
  `Camera._reader_loop` is still running (`journalctl -u photobooth -f`
  shouldn't show repeated camera errors).
- **Undervoltage warning (lightning bolt icon, or
  `Under-voltage detected!` in `vcgencmd get_throttled`/`dmesg`)**: a Pi 3
  running a webcam, Bluetooth, Wi-Fi, and continuously decoding/flipping
  camera frames can draw more current than a marginal USB power supply/cable
  can reliably deliver - this is what prompted removing the Sense HAT
  entirely (it was pulling enough extra current to tip this over). If you
  still see it, try a proper 2.5A+ Raspberry Pi power supply and a short,
  thick USB cable before suspecting software.
- **`GStreamer: pipeline have not been created` in the logs**: some
  Raspberry Pi OS builds of `python3-opencv` default to a GStreamer-based
  backend for USB webcams, and its auto-generated pipeline can fail to
  negotiate a format/resolution even though the camera works fine.
  `camera.py` already forces the plain V4L2 backend explicitly on Linux
  (`cv2.CAP_V4L2`) to avoid this - if you're still seeing it, make sure
  you've copied the latest `camera.py` to `/opt/photobooth/` and restarted
  the service.

Pi 2 (carousel), if you're using one:

- **Carousel screen stuck on "Kobler til fotoboks..."**: it can't reach
  Pi 1 at all. Check: the Ethernet cable is plugged into both Pis,
  `ping 10.10.10.1` works from Pi 2, the static IPs from "Two-Pi setup"
  step 2 actually took (`ip addr show eth0` on each Pi should show the
  `10.10.10.x` address), and that `main.py` is actually running on Pi 1
  (`journalctl -u photobooth -f` should show `[photo_link] Listening for a
  carousel Pi on 0.0.0.0:8765`).
- **Carousel connects but shows "Venter på første bilde..." forever**: the
  TCP connection is up but no photo has been taken yet, or Pi 1's webcam
  isn't producing frames - check the usual camera troubleshooting above on
  Pi 1 first, then trigger a test photo.
- **The carousel visibly "resets" mid-session - a brief glitch, then it
  shows "Kobler til..."/"Venter på..." again and earlier photos from this
  session are gone**: a mere network drop does NOT do this - `PhotoReceiver`
  reconnects automatically every `RECONNECT_DELAY_SECONDS` without ever
  touching the photo list. A visible reset like this means the whole
  `carousel.py` *process* crashed and systemd restarted it fresh (check
  `journalctl -u photobooth-carousel -n 100 --no-pager` around the time of
  the drop for a traceback right before a "Started photobooth-carousel"
  line). Both `main.py` and `carousel.py`'s main loops now wrap each frame
  in a broad `try/except` specifically to prevent this - a transient
  rendering/driver hiccup gets logged and skipped instead of taking the
  whole process down. If you still see a reset after updating to the latest
  version of both files, the logs will show what's actually throwing -
  worth sharing them for a proper fix rather than papering over it further.
- **`pygame.error: EGL not initialized`, with nothing relevant in
  `dmesg`**: usually means the Mesa/EGL/GBM userspace libraries SDL's
  `kmsdrm` backend needs aren't actually installed - on at least one image,
  `apt install python3-pygame` alone didn't pull these in. Install them
  explicitly: `sudo apt install -y libgl1-mesa-dri libgbm1 libegl1
  libgles2`, then retry. (Before concluding it's this, also rule out: no
  screen actually connected/powered on - check `cat
  /sys/class/drm/card0-*/status` for `connected`; and `getty@tty1` still
  holding the console - `sudo systemctl stop getty@tty1.service` before
  testing manually, though this isn't an issue once the systemd service's
  own `Conflicts=getty@tty1.service` takes over.)
- **Screen shows nothing but a mouse cursor in the corner - no crash, no
  error, `pygame.init()`/`set_mode()` all succeed**: SDL is presenting via
  legacy fixed-function desktop OpenGL by default on this image, but the
  Pi's `vc4` Mesa driver only implements OpenGL ES, which has no
  fixed-function pipeline - every draw call then fails silently (Mesa just
  logs `GL_INVALID_OPERATION`/`GL_INVALID_ENUM` warnings if you run with
  `LIBGL_DEBUG=verbose`, no Python exception at all), so nothing ever
  actually gets drawn except the cursor (a separate, unaffected code path).
  Both `.service` files already set `Environment=SDL_RENDER_DRIVER=opengles2`
  to force the correct renderer - if you're hitting this anyway, check that
  env var actually made it into the copy of the service file on the Pi
  (`systemctl cat photobooth-carousel` or `photobooth`) and that you ran
  `sudo systemctl daemon-reload` after editing it. You can confirm this
  really is the cause (vs. something else) first with: `sudo -u carousel
  LIBGL_DEBUG=verbose SDL_VIDEODRIVER=kmsdrm python3 -c "import pygame,
  time; pygame.init(); pygame.display.set_mode((0,0), pygame.FULLSCREEN);
  pygame.display.get_surface().fill((255,0,0)); pygame.display.flip();
  time.sleep(5)"` - a screen that stays black confirms it; adding
  `SDL_RENDER_DRIVER=opengles2` to the front of that same command should
  turn it solid red instead.
