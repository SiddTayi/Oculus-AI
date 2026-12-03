# 02: Servo Firmware (`firmware/servo_uno`) & Host Driver

The Arduino Uno drives a single pan servo, with an optional tilt servo, under commands from the vision service over USB
serial. Vision decides *where* to look. The firmware decides *how* to get there smoothly and safely. Requirement IDs: **SRV-n**.

> The user **already has a working face-follower sketch**. When they share it, we will reconcile with it: keep their pin,
> angle-limit and direction choices, and adopt anything that already works well (§10). This spec defines the target
> behaviour and protocol, and is not a mandate to discard their code.

## 1. Goals / non-goals

Goals
- SRV-1 Smooth, jitter-free pan motion toward a host-supplied target, eased on the device in a non-blocking `millis()` loop (no `delay()` anywhere).
- SRV-2 A simple, line-based ASCII protocol that is readable in a serial monitor and testable on the host.
- SRV-3 Body-language gestures (nod, shake, look-away) executed on the device, so their timing does not depend on USB/host jitter.
- SRV-4 Safe by construction: hard angle clamps, bounded line buffer, and a watchdog that *holds* position.

Non-goals: face detection on the Uno, closed-loop position feedback (hobby servos have none), EEPROM config UI (v1).

## 2. Hardware

- SRV-5 Board: Arduino Uno (ATmega328P, 2 KB SRAM). Library: `Servo.h` only. Pan servo signal on **D9**, optional tilt servo on **D10** (compile-time constants).
- SRV-6 Power: run the servo(s) from a separate 5-6 V supply (≥1 A per servo), with the ground shared with the Uno and a 470-1000 µF capacitor across the servo supply. Do **not** power the servos from the Uno 5 V pin: stall current browns out the board, which resets and recentres mid-session.
- SRV-7 The Uno auto-resets when the host opens the port (DTR). The host must wait for `READY` (§3) before sending commands.

## 3. Serial protocol (115200 8N1, ASCII)

- SRV-8 **Framing.** One command per line, terminated by `\n`. A `\r` is ignored. Surrounding whitespace is trimmed. Command letters are upper-case. The maximum line length is **32 chars**. A longer line is discarded up to the next `\n` and answered with `ERR TOOLONG`.
- SRV-9 **Numbers.** Decimal with an optional sign, up to 1 decimal place (e.g. `A97.5`). Anything else gives `ERR PARSE`. No `String` class: parse from a fixed `char[33]` buffer.
- SRV-10 **Replies** are one line each: `OK <cmd> [values]`, `ERR <CODE> [detail]`, or an unsolicited `EV <name> [values]`. Every command gets exactly one `OK` or `ERR` reply, unless quiet mode suppresses it (`V0`, below).

| Cmd | Meaning | Reply (examples) |
|---|---|---|
| `A<deg>` | Pan absolute target. Clamped to `[PAN_MIN, PAN_MAX]` | `OK A 97.5`, or `OK A 135.0 CLAMP` |
| `T<deg>` | Tilt absolute target (tilt builds only) | `OK T 80.0`, or `ERR NOTILT` |
| `S<dps>` | Max speed in deg/s, range `1..MAX_SPEED` | `OK S 120` / `ERR RANGE` |
| `C` | Centre (pan, and tilt if present). Cancels any gesture | `OK C` |
| `N` | Nod gesture (§5) | `OK N 500` (duration ms) |
| `H` | Shake gesture | `OK H 900` |
| `L[<deg>]` | Look-away. Default `LOOK_AWAY_PAN` (and `LOOK_AWAY_TILT`) | `OK L 10.0` |
| `X` | Stop: target = current position. Cancels any gesture | `OK X 93.2` |
| `P` | Ping / heartbeat | `OK P oculus-servo 1.0 tilt=0` |
| `Q` | Query state | `OK Q pan=97.5 target=100.0 tilt=- speed=120 moving=1 gesture=-` |
| `V0` / `V1` | Quiet / verbose. Quiet suppresses `OK` for `A`/`T` only; errors are always sent | `OK V 0` |

- SRV-11 **Unsolicited lines.** `READY oculus-servo 1.0 tilt=<0|1>` at boot. `EV DONE <N|H>` when a gesture finishes. `EV WATCHDOG` once when the watchdog trips.
- SRV-12 **Error codes:** `UNKNOWN` (unknown letter), `PARSE`, `RANGE`, `TOOLONG`, `NOTILT`.
- SRV-13 **Idempotent and stateless per line.** A dropped or garbled line never leaves the parser in a bad state. A new `A` simply overrides the previous target.
- SRV-14 **Watchdog.** If no valid command (including `P`) arrives for `WATCHDOG_MS` (default 3000), the firmware **holds** position: target = current, any gesture is cancelled, and it emits `EV WATCHDOG`. It does **not** recentre or go limp. The servo stays attached and powered, unless the optional compile flag `DETACH_ON_WATCHDOG` is set, which removes servo hum at the cost of holding torque. The next valid command resumes normal operation. The host therefore sends `P` at ≥1 Hz when idle (VIS-16).

Example session:
```
< READY oculus-servo 1.0 tilt=0
> P            < OK P oculus-servo 1.0 tilt=0
> S120         < OK S 120
> A112.5       < OK A 112.5
> H            < OK H 900
               < EV DONE H
> Q            < OK Q pan=112.5 target=112.5 tilt=- speed=120 moving=0 gesture=-
```

## 4. Motion & easing

- SRV-15 Each axis is a pure `MotionAxis` object: `{pos, vel, target, maxSpeed, accel, min, max}`, plus `step(dt_ms)`. The main loop calls `step` every `UPDATE_MS` (default 10 ms = 100 Hz), scheduled with `millis()`. Loop time must stay <2 ms so serial is never starved.
- SRV-16 Profile: trapezoidal velocity. Accelerate at `ACCEL_DPS2` (default 600°/s²) up to `maxSpeed` (default `DEFAULT_SPEED` 120°/s, cap `MAX_SPEED` 360°/s). Decelerate so that it stops at the target. Snap to the target when within 0.1°. A new target mid-move re-plans from the current pos/vel, with no jerk back to zero.
- SRV-17 Output uses `writeMicroseconds()`, mapping `[0,180]°` linearly to `[SERVO_MIN_US, SERVO_MAX_US]` (default 544-2400), for roughly 0.1° resolution. The microsecond value is only written when it changes.
- SRV-18 Clamps: `PAN_MIN=45`, `PAN_MAX=135`, `PAN_CENTER=90` (from the Follow-Cam rig, WI-7) (and `TILT_*`) are `constexpr` values in `config.h`. Every target, including gesture offsets, is clamped. Host config (`SERVO_MIN_DEG`/`MAX`) must match these values.
- SRV-19 Boot: call `write()` with the centre position *before* `attach()` to minimise the power-on jump. Then print `READY`.

## 5. Gestures

Gestures are non-blocking keyframe sequences of offsets relative to the **base** position (the position when the gesture started). They run on the same `MotionAxis` (with a temporary speed of `GESTURE_SPEED`, 250°/s) and return to the base at the end.

- SRV-20 `H` shake: pan offsets `+12, −12, +12, −12, 0`, about 900 ms in total.
- SRV-21 `N` nod. With tilt: tilt offsets `+10, −4, +10, 0` (about 600 ms). **Pan-only (default build):** a real nod is impossible, so `N` is a small, quick pan wiggle `+4, −4, +4, 0` (about 500 ms). It reads as an "acknowledging twitch", visibly different from the larger, slower shake. This limitation is documented to the user, and the recommendation is the tilt extension (§6).
- SRV-22 `L` look-away is not a sequence. It sets the target to `LOOK_AWAY_PAN` (default `PAN_MIN`, or `L<deg>`), plus `LOOK_AWAY_TILT` when tilt is fitted (pointing down). It holds there until another command arrives.
- SRV-23 Gesture interactions. A new `N`/`H` replaces the running gesture, using the same base. `A`/`T` during a gesture update the **base** instead of interrupting, and the gesture ends at the new base. `C`, `L` and `X` cancel the gesture immediately. Gestures near a limit shift their centre inward so the full amplitude fits within the clamps.

## 6. Optional tilt extension

- SRV-24 `ENABLE_TILT` (compile-time, default `0`) adds a second `MotionAxis` on D10 with its own clamps (`TILT_MIN=60`, `TILT_MAX=120`, `TILT_CENTER=90`). `P`/`READY` report `tilt=1`.
- SRV-25 The protocol is the same in both builds. Without tilt, `T` returns `ERR NOTILT` and `Q` reports `tilt=-`, so the host can detect the capability from `P`.
- SRV-26 A real nod (SRV-21) and vertical face tracking become possible. Vertical tracking (a second PID) is a vision v3 item, not in scope here.

## 7. Host driver: `ServoLink` (`services/vision/oculus_vision/servo_link.py`)

```python
@dataclass
class ServoStatus:
    pan: float; target: float; tilt: float | None; speed: int; moving: bool; gesture: str | None

class ServoLink:
    def __init__(self, port: str | None, baud: int = 115200, *, transport: Transport | None = None,
                 min_deg: float = 45, max_deg: float = 135, heartbeat_s: float = 1.0): ...
    def open(self, ready_timeout_s: float = 3.0) -> None   # opens, waits for READY or a P reply
    def close(self) -> None
    @property
    def connected(self) -> bool
    @property
    def has_tilt(self) -> bool
    def ping(self) -> str                                 # version string; raises ServoTimeout
    def set_angle(self, deg: float) -> None               # non-blocking, latest-wins
    def set_tilt(self, deg: float) -> None                # raises NotSupported if no tilt
    def set_speed(self, dps: int) -> None
    def center(self) -> None
    def nod(self) -> float                                # returns gesture duration in s
    def shake(self) -> float
    def look_away(self, deg: float | None = None) -> None
    def stop(self) -> None
    def query(self) -> ServoStatus
    last_angle: float | None                              # last commanded (clamped) pan angle
```

- SRV-27 **Threads.** A writer thread keeps a latest-wins slot for `A`/`T` plus a FIFO for the other commands, and sends `P` when idle for `heartbeat_s`. A reader thread parses lines, completes pending request futures (200 ms timeout), and dispatches `EV` lines to callbacks (`on_event`).
- SRV-28 **Quiet mode.** The driver sends `V0` after connecting, so high-rate `A` traffic produces no reply chatter. Errors are logged.
- SRV-29 **Resilience.** On a serial exception or 3 consecutive ping timeouts: `connected=False`, then reopen with backoff (2 s, then a 10 s cap). Commands issued while disconnected are dropped (except the latest angle, which is re-sent after reconnect). The driver never raises from `set_angle`, so the vision loop never crashes.
- SRV-30 The driver clamps to its own `min_deg`/`max_deg` as well as relying on the firmware. A clamp mismatch with the firmware (it replies `CLAMP` to an in-range value) is logged as a WARNING.
- SRV-31 **Transport injection.** `transport` (with `read_line()`/`write()`/`close()`) defaults to pyserial. Tests pass `FakeServoDevice`.

## 8. Test plan

- SRV-32 **Pure C++ core.** `protocol.h/.cpp` exposes `ParseResult parseLine(const char* line, Command& out)` and `int formatReply(const Reply&, char* buf, size_t n)`. `motion.h/.cpp` exposes `MotionAxis::step(uint16_t dt_ms)` and the gesture sequencer. Neither includes `Arduino.h`. The `.ino` file only glues `Serial`, `millis()` and `Servo` to them.
- SRV-33 **Host-compiled tests.** `firmware/servo_uno/test/` holds `test_protocol.cpp` and `test_motion.cpp`, using doctest (single header), built with `make test` (g++/clang++, `-std=c++11`, which matches the AVR toolchain's language level). Cases:
  - Every command in §3, including edge cases: `A-5` gives a clamp, `A97.55` gives `ERR PARSE`, an empty line is ignored, a 40-char line gives `TOOLONG`, `\r\n` is handled, and `a90` gives `UNKNOWN`.
  - Motion: a step from 90 to 170 at 120°/s completes in ≈0.67 s plus the accel ramps, never exceeds maxSpeed or the clamps, and does not overshoot. Re-targeting mid-move gives continuous velocity.
  - Gestures return exactly to the base. A gesture near a limit stays within the clamps. `A` during a gesture updates the base.
  - Watchdog: no command for 3000 ms (simulated clock) means holding the current position with one `EV WATCHDOG`.
- SRV-34 **Shared test vectors.** `test/vectors.json` lists `{line, reply_regex, effect}` entries. They are consumed by both the C++ tests and the Python `FakeServoDevice` tests, so the fake cannot drift from the firmware.
- SRV-35 **Python fake.** `FakeServoDevice` (in `services/vision/tests/fakes/`) implements the same protocol and motion model in Python, including READY, quiet mode, gestures, the watchdog, and injectable faults (drop line, delay, disconnect). `python -m oculus_vision.tools.fake_servo` exposes it on a pty (`os.openpty`, which works on macOS and Linux) and prints the path to use as `SERIAL_PORT`, for end-to-end runs without hardware.
- SRV-36 **ServoLink tests.** Latest-wins coalescing (100 `set_angle` calls lead to ≤ a few writes), heartbeat cadence, reconnect after a fake disconnect, ping timeout handling, tilt capability detection, and the `CLAMP` warning.
- SRV-37 **Build CI.** `arduino-cli compile --fqbn arduino:avr:uno firmware/servo_uno` must succeed for both `ENABLE_TILT=0` and `1`. Flash usage ≤60% and static RAM ≤50% (budget for the Uno's 2 KB SRAM).
- SRV-38 **Hardware checklist** (manual): no audible jitter at rest; sweep 45→135 is smooth; shake and nod are visibly distinct; unplugging USB mid-move holds position; a serial monitor session matches the §3 example.

## 9. Files & build

```
firmware/servo_uno/
  servo_uno.ino      # setup/loop glue only
  config.h           # pins, clamps, speeds, timings, ENABLE_TILT, DETACH_ON_WATCHDOG
  protocol.h/.cpp    # pure parser/formatter
  motion.h/.cpp      # MotionAxis + gesture sequencer
  test/              # doctest, Makefile, vectors.json
  README.md          # wiring, power, flashing (arduino-cli and IDE), protocol cheat-sheet
```

- SRV-39 Flash with `arduino-cli upload -p $SERIAL_PORT --fqbn arduino:avr:uno firmware/servo_uno` or with the Arduino IDE. No third-party libraries are needed on the device.

## 10. Reconciliation with the existing sketch

- SRV-40 When the user shares their working face-follower sketch, we will record its pins, angle limits, direction convention, any smoothing constants, and the existing host↔Uno message format.
- SRV-41 We will carry their tuned values into `config.h` and the vision `.env`, unless they conflict with SRV-4/14.
- SRV-42 If their host code uses a different wire format, we can add a compile-time `LEGACY_PROTOCOL` parser path rather than breaking their setup. The default remains §3.
- SRV-43 If their sketch does tracking logic on the Uno, that logic moves to the host (vision §4). The Uno keeps only motion, gestures and safety.

## 11. Acceptance criteria

- AC-1 `make test` passes, and both builds compile under arduino-cli within the budgets in SRV-37.
- AC-2 On hardware, `P` replies within 20 ms. A 20 Hz `A` stream produces smooth motion, with no stutter or audible jitter at rest.
- AC-3 The main loop never blocks: `Q` is answered within 30 ms even during a gesture.
- AC-4 After the watchdog trips the servo stays put (no recentring), and it resumes on the next command.
- AC-5 Vision's ServoLink, running against both `FakeServoDevice` and the real Uno, passes the same integration test (connect, track a step, nod, shake, look-away, centre).

## 12. Proposed contract changes

- None required for Contracts 1-4. Optional (also listed in 01 §16): extend `POST /servo` with a `tilt` field and a `"goto"` cmd once the tilt extension is fitted. Serial is internal to vision, so it is not a cross-service contract.
