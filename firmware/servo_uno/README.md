# servo_uno: pan-servo firmware for Oculus-AI

Arduino Uno firmware that drives one pan servo (optionally a tilt servo) from the vision service over USB serial.
Vision decides where to look. The firmware eases there smoothly (trapezoidal velocity, `millis()` loop, no `delay()`),
runs nod/shake/look-away gestures on the device, and holds position if the host goes quiet. Spec: `docs/specs/02-servo-firmware.md`.

## Wiring

```
 Servo supply 5-6 V (>= 1 A) ──┬── servo red   (V+)
                               └── 470-1000 uF capacitor across the supply
 Servo supply GND ─────────────┬── servo brown/black (GND)
                               └── Uno GND            <-- common ground is REQUIRED
 Uno D9  ──────────────────────── pan servo signal (orange/yellow)
 Uno D10 ──────────────────────── tilt servo signal (only with ENABLE_TILT=1)
 Uno USB ──────────────────────── host (data + Uno power only)
```

- Power the servo from its own supply, not from the Uno 5 V pin. Stall current browns the Uno out, so it resets and recentres mid-session.
- Do not connect the servo supply V+ to the Uno 5 V pin. Only the grounds are joined.
- Opening the serial port resets the Uno (DTR). The host waits for `READY` before sending commands (`ServoLink` does this).

## Configuration (`config.h`)

Pins (`PAN_PIN=9`, `TILT_PIN=10`), clamps (`PAN_MIN=45`, `PAN_MAX=135`, `PAN_CENTER=90`, taken from the Follow-Cam rig, and `TILT_*`), speeds, the watchdog (`WATCHDOG_MS=3000`),
and the pulse range (`SERVO_MIN_US=544`, `SERVO_MAX_US=2400`). The vision `.env` `SERVO_MIN_DEG`/`SERVO_MAX_DEG` must match the pan clamps.
Compile-time flags: `ENABLE_TILT` (default 0), `DETACH_ON_WATCHDOG` (default 0: hold torque after the watchdog trips).
If the look-away direction is wrong for your mounting, set `LOOK_AWAY_PAN = PAN_MAX`.

## Build, flash, test

```
# host tests of the pure C++ core (protocol, motion, gestures, watchdog); needs c++ and curl (fetches doctest once)
make -C firmware/servo_uno/test test

# compile and flash (arduino-cli; the Servo library ships with the AVR core)
arduino-cli core install arduino:avr
arduino-cli compile --fqbn arduino:avr:uno firmware/servo_uno
arduino-cli compile --fqbn arduino:avr:uno --build-property build.extra_flags=-DENABLE_TILT=1 firmware/servo_uno   # tilt build
arduino-cli upload -p /dev/cu.usbmodemXXXX --fqbn arduino:avr:uno firmware/servo_uno    # Linux: /dev/ttyACM0
```

Arduino IDE: open `servo_uno.ino`, choose Board "Arduino Uno" and upload. For the tilt build, set `ENABLE_TILT` to 1 in `config.h`.
Build size is listed under "Measured build size" below.

## Running without hardware

```
cd services/vision
uv run python tools/fake_uno.py [--tilt]      # prints a pty path; use it as SERIAL_PORT
uv run pytest -q tests/test_servo_link.py
```

`tools/fake_uno.py` is a Python port of the firmware. Both it and the C++ tests check `test/vectors.json`,
so the two cannot drift apart. To add a protocol case, add it to `vectors.json`. `make test` regenerates the C++ side.

## Protocol reference (115200 8N1, ASCII, one command per line ending in `\n`)

`\r` is ignored and whitespace is trimmed. Commands are upper-case. A line is at most 32 chars; a longer one is discarded and answered `ERR TOOLONG`.
Numbers are decimal with an optional sign and at most 1 decimal place (`A97.5`); anything else gives `ERR PARSE`.

| Cmd | Meaning | Reply |
|---|---|---|
| `A<deg>` | Pan target, clamped to `[PAN_MIN, PAN_MAX]` | `OK A 97.5` or `OK A 135.0 CLAMP` |
| `T<deg>` | Tilt target (tilt builds) | `OK T 80.0` or `ERR NOTILT` |
| `S<dps>` | Max speed, `1..360` deg/s | `OK S 120` or `ERR RANGE` |
| `C` | Centre; cancels any gesture | `OK C` |
| `N` | Nod (pan-only builds: small quick wiggle) | `OK N 500`, then `EV DONE N` |
| `H` | Shake | `OK H 900`, then `EV DONE H` |
| `L[<deg>]` | Look away (default `LOOK_AWAY_PAN`) | `OK L 10.0` |
| `X` | Stop where it is; cancels any gesture | `OK X 93.2` |
| `P` | Ping / heartbeat | `OK P oculus-servo 1.0 tilt=0` |
| `Q` | Query | `OK Q pan=97.5 target=100.0 tilt=- speed=120 moving=1 gesture=-` |
| `V0` / `V1` | Quiet / verbose. Quiet drops `OK` for `A`/`T` only | `OK V 0` |

Unsolicited: `READY oculus-servo 1.0 tilt=<0|1>` at boot, `EV DONE <N|H>` when a gesture ends, `EV WATCHDOG` once when the watchdog trips.
Errors: `UNKNOWN`, `PARSE`, `RANGE`, `TOOLONG`, `NOTILT`.

Watchdog: with no valid command (including `P`) for 3 s the firmware holds position (target = current, gesture cancelled) and emits `EV WATCHDOG`.
It neither recentres nor goes limp, and the next command resumes normal operation. The host sends `P` at 1 Hz when idle.

```
< READY oculus-servo 1.0 tilt=0
> P            < OK P oculus-servo 1.0 tilt=0
> A112.5       < OK A 112.5
> H            < OK H 900
               < EV DONE H
```

## Reconciling with your existing sketch

You already have a working face-follower. Share it and we will record, then carry across, the following.

1. **Pin and signal.** Keep your servo pin: change `PAN_PIN` in `config.h`.
2. **Angle limits.** Put your safe min/max in `PAN_MIN`/`PAN_MAX` and set the same values as `SERVO_MIN_DEG`/`SERVO_MAX_DEG` in the vision `.env`.
3. **Direction.** If your sketch inverts the angle (for example `180 - x`) or your camera looks away the opposite way, decide where to apply the flip. Prefer the host (vision's tracking sign) so the firmware stays in plain servo degrees. For look-away only, set `LOOK_AWAY_PAN`.
4. **Pulse range.** If your servo needs a narrower or wider range than `Servo.write()` defaults, carry your `attach(pin, min, max)` values into `SERVO_MIN_US`/`SERVO_MAX_US`.
5. **Smoothing constants.** Map your step size or delay-based smoothing to `DEFAULT_SPEED` and `ACCEL_DPS2`. This sketch replaces `delay()` loops with the non-blocking easing loop.
6. **Tracking logic on the Uno.** Face-error to angle logic (P/PID, deadbands) moves to the vision service. The Uno keeps motion, gestures and safety.
7. **Wire format.** If your host code already sends something else, keep it working by adding a compile-time `LEGACY_PROTOCOL` parser path in `protocol.cpp` rather than rewriting your host. The default stays the protocol above.
8. **Startup behaviour.** This firmware writes the centre position before `attach()` and prints `READY`. If your sketch starts elsewhere, change `PAN_CENTER`.

## Hardware checklist

No audible jitter at rest; a 45 to 135 sweep is smooth; shake and nod look distinct; unplugging USB mid-move holds position;
a serial-monitor session (115200, newline) matches the example above.

## Measured build size

`arduino-cli 1.6.0`, core `arduino:avr 1.8.8`, `arduino:avr:uno` (budget: flash <= 60%, RAM <= 50%):

| Build | Flash | Static RAM |
|---|---|---|
| `ENABLE_TILT=0` | 10718 B (33%) | 628 B (30%) |
| `ENABLE_TILT=1` | 11040 B (34%) | 633 B (30%) |
