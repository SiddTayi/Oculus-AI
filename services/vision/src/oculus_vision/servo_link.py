"""Serial driver for the Oculus servo firmware (firmware/servo_uno, spec 02). Implements `servo.Servo`.

Threads: one writer/connection-manager thread (latest-wins coalescing of A/T, FIFO for everything
else, heartbeat, reconnect with backoff) and one reader thread per connection (parses READY/OK/ERR/EV).
`set_angle` and friends never block and never raise; `ping`/`query` block for at most ~request_timeout_s.
"""
from __future__ import annotations

import glob
import logging
import math
import threading
import time
from collections import deque
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Any, Callable, Protocol, Sequence

log = logging.getLogger(__name__)

# macOS first (Arduino Uno = usbmodem), then Linux ACM, then USB-serial clones (CH340/FTDI).
_PORT_PATTERNS = (
    "/dev/cu.usbmodem*",
    "/dev/ttyACM*",
    "/dev/cu.usbserial*",
    "/dev/cu.wchusbserial*",
    "/dev/ttyUSB*",
)
_PING_FAILS_MAX = 3


class ServoError(Exception):
    pass


class ServoTimeout(ServoError):
    pass


class NotSupported(ServoError):
    pass


def detect_port(patterns: Sequence[str] = _PORT_PATTERNS, globber: Callable[[str], list[str]] = glob.glob) -> str | None:
    """First likely Arduino serial device on macOS/Linux, or None."""
    for pat in patterns:
        found = sorted(globber(pat))
        if found:
            return found[0]
    return None


class Transport(Protocol):
    def open(self) -> None: ...
    def close(self) -> None: ...
    def write(self, data: bytes) -> None: ...
    def read_line(self, timeout: float) -> str | None: ...  # None on timeout; raises OSError if the port is gone


class SerialTransport:
    """pyserial transport. Port 'auto'/None is resolved on every (re)open."""

    def __init__(self, port: str | None, baud: int = 115200, serial_factory: Callable[..., Any] | None = None) -> None:
        self.port, self.baud = port, baud
        self._factory = serial_factory
        self._ser = None
        self._buf = b""

    def open(self) -> None:
        port = self.port
        if port in (None, "", "auto"):
            port = detect_port()
            if port is None:
                raise OSError("no Arduino serial port found (looked for usbmodem/ttyACM/ttyUSB)")
        self.close()
        self._buf = b""
        # Opening toggles DTR, which resets the Uno; the link waits for READY.
        factory = self._factory
        if factory is None:
            import serial  # lazy: injected transports/factories need no pyserial

            factory = serial.Serial
        self._ser = factory(port, self.baud, timeout=0.05, write_timeout=1.0)
        self.resolved_port = port

    def close(self) -> None:
        ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:  # noqa: BLE001
                pass

    def write(self, data: bytes) -> None:
        ser = self._ser
        if ser is None:
            raise OSError("serial port closed")
        ser.write(data)

    def read_line(self, timeout: float) -> str | None:
        ser = self._ser
        if ser is None:
            raise OSError("serial port closed")
        deadline = time.monotonic() + timeout
        while True:
            if b"\n" in self._buf:
                line, _, self._buf = self._buf.partition(b"\n")
                return line.decode("ascii", "replace").strip("\r")
            if time.monotonic() >= deadline:
                return None
            chunk = ser.read(ser.in_waiting or 1)
            if chunk:
                self._buf += chunk
                if len(self._buf) > 4096:  # garbage with no newline: don't grow forever
                    self._buf = self._buf[-256:]


@dataclass
class ServoStatus:
    pan: float
    target: float
    tilt: float | None
    speed: int
    moving: bool
    gesture: str | None


@dataclass
class _Pending:
    letter: str
    deadline: float
    future: Future | None


@dataclass
class _Item:
    seq: int
    text: str
    future: Future | None = None


def _fmt(deg: float) -> str:
    return f"{deg:.1f}"


class ServoLink:
    def __init__(
        self,
        port: str | None = None,
        baud: int = 115200,
        serial_factory: Callable[..., Any] | None = None,
        *,
        transport: Transport | None = None,
        min_deg: float = 45.0,  # = firmware PAN_MIN / PAN_MAX (firmware/servo_uno/config.h)
        max_deg: float = 135.0,
        center_deg: float = 90.0,
        tilt_min_deg: float = 60.0,
        tilt_max_deg: float = 120.0,
        heartbeat_s: float = 1.0,
        quiet: bool = True,
        ready_timeout_s: float = 3.0,
        request_timeout_s: float = 0.2,
        send_interval_s: float = 0.02,
        reconnect_delays: Sequence[float] = (2.0, 10.0),
        on_event: Callable[[str, list[str]], None] | None = None,
    ) -> None:
        self._transport: Transport = transport if transport is not None else SerialTransport(port, baud, serial_factory)
        self.min_deg, self.max_deg, self.center_deg = min_deg, max_deg, center_deg
        self.tilt_min_deg, self.tilt_max_deg = tilt_min_deg, tilt_max_deg
        self.heartbeat_s = heartbeat_s
        self.quiet = quiet
        self.ready_timeout_s = ready_timeout_s
        self.request_timeout_s = request_timeout_s
        self.send_interval_s = send_interval_s
        self.reconnect_delays = tuple(reconnect_delays) or (2.0,)
        self.on_event = on_event

        self.last_angle: float | None = None
        self.firmware: str | None = None
        self.writes_sent = 0   # lines written to the device (diagnostics / tests)
        self.reconnects = 0

        self._cv = threading.Condition()
        self._thread: threading.Thread | None = None
        self._reader: threading.Thread | None = None
        self._stop = False
        self._connected = False
        self._has_tilt = False
        self._gen = 0
        self._fault: Exception | None = None
        self._seq = 0
        self._fifo: deque[_Item] = deque()
        self._slots: dict[str, tuple[int, float]] = {}        # 'A'/'T' -> (seq, deg), latest wins
        self._last_text: dict[str, str | None] = {"A": None, "T": None}
        self._last_slot_send: dict[str, float] = {"A": 0.0, "T": 0.0}
        self._pending: deque[_Pending] = deque()
        self._last_probe = 0.0
        self._ping_fails = 0
        self._ready = threading.Event()
        self._tilt_cmd_deg: float | None = None
        self._durations = {"N": 0.5, "H": 0.9}

    # ------------------------------------------------------------------ properties
    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def has_tilt(self) -> bool:
        return self._has_tilt

    # ------------------------------------------------------------------ lifecycle
    def open(self, ready_timeout_s: float | None = None) -> None:
        """Start the background threads and wait (bounded) for the first connection.

        Never raises: if the device is missing the link keeps retrying in the background.
        """
        self._ensure_started()
        wait = (self.ready_timeout_s if ready_timeout_s is None else ready_timeout_s) + 1.0
        deadline = time.monotonic() + wait
        with self._cv:
            while not self._connected and not self._stop:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cv.wait(left)
        if not self._connected:
            log.warning("servo not connected after %.1fs; will keep retrying in the background", wait)

    def close(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=3.0)
        try:
            self._transport.close()
        except Exception:  # noqa: BLE001
            pass
        self._connected = False

    def _ensure_started(self) -> None:
        with self._cv:
            if self._thread is not None or self._stop:
                return
            self._thread = threading.Thread(target=self._run, name="servo-writer", daemon=True)
            self._thread.start()

    # ------------------------------------------------------------------ public commands (non-blocking)
    def set_angle(self, deg: float) -> None:
        """Pan target in degrees. Latest wins; never blocks, never raises."""
        try:
            if not math.isfinite(deg):
                return
            deg = min(max(float(deg), self.min_deg), self.max_deg)
            self.last_angle = deg
            self._ensure_started()
            with self._cv:
                self._seq += 1
                self._slots["A"] = (self._seq, deg)
                self._cv.notify_all()
        except Exception:  # noqa: BLE001
            log.exception("set_angle failed")

    set_target = set_angle  # servo.Servo Protocol name

    def set_tilt(self, deg: float) -> None:
        if not self._has_tilt:
            raise NotSupported("firmware reports tilt=0")
        if not math.isfinite(deg):
            return
        deg = min(max(float(deg), self.tilt_min_deg), self.tilt_max_deg)
        self._tilt_cmd_deg = deg
        with self._cv:
            self._seq += 1
            self._slots["T"] = (self._seq, deg)
            self._cv.notify_all()

    def set_speed(self, dps: int) -> None:
        self._command(f"S{min(max(int(dps), 1), 360)}")

    def center(self) -> None:
        self.last_angle = self.center_deg
        self._command("C", drop_slots=True)

    def nod(self) -> float:
        self._command("N")
        return self._durations["N"]

    def shake(self) -> float:
        self._command("H")
        return self._durations["H"]

    def look_away(self, deg: float | None = None) -> None:
        if deg is None:
            self.last_angle = self.min_deg  # firmware default LOOK_AWAY_PAN = PAN_MIN
            self._command("L", drop_slots=True)
        else:
            deg = min(max(float(deg), self.min_deg), self.max_deg)
            self.last_angle = deg
            self._command(f"L{_fmt(deg)}", drop_slots=True)

    def stop(self) -> None:
        self._command("X", drop_slots=True)

    def heartbeat(self) -> None:
        self._command("P")

    def current_angle(self) -> float | None:
        return self.last_angle

    # ------------------------------------------------------------------ public commands (blocking, bounded)
    def ping(self) -> str:
        """Firmware identification, e.g. 'oculus-servo 1.0'. Raises ServoTimeout."""
        reply = self._request("P")
        return reply.split(None, 2)[2].rsplit(" tilt=", 1)[0] if len(reply.split(None, 2)) > 2 else ""

    def query(self) -> ServoStatus:
        reply = self._request("Q")
        kv = dict(p.split("=", 1) for p in reply.split()[2:] if "=" in p)
        try:
            return ServoStatus(
                pan=float(kv["pan"]),
                target=float(kv["target"]),
                tilt=None if kv["tilt"] == "-" else float(kv["tilt"]),
                speed=int(kv["speed"]),
                moving=kv["moving"] == "1",
                gesture=None if kv["gesture"] == "-" else kv["gesture"],
            )
        except (KeyError, ValueError) as e:
            raise ServoError(f"bad Q reply: {reply!r}") from e

    # ------------------------------------------------------------------ internals: enqueue
    def _command(self, text: str, drop_slots: bool = False) -> None:
        try:
            self._ensure_started()
            with self._cv:
                if drop_slots:
                    self._slots.pop("A", None)
                    self._slots.pop("T", None)
                if not self._connected:
                    return  # dropped while disconnected (latest angle is kept and re-sent)
                self._seq += 1
                self._fifo.append(_Item(self._seq, text))
                self._cv.notify_all()
        except Exception:  # noqa: BLE001
            log.exception("command %r failed", text)

    def _request(self, text: str) -> str:
        self._ensure_started()
        fut: Future = Future()
        with self._cv:
            if not self._connected:
                raise ServoTimeout("servo not connected")
            self._seq += 1
            self._fifo.append(_Item(self._seq, text, fut))
            self._cv.notify_all()
        try:
            reply: str = fut.result(timeout=self.request_timeout_s + 1.0)
        except FutureTimeout as e:
            raise ServoTimeout(f"no reply to {text!r}") from e
        if reply.startswith("ERR"):
            raise ServoError(reply)
        return reply

    # ------------------------------------------------------------------ internals: writer / connection thread
    def _run(self) -> None:
        fails = 0
        last_err = ""
        while not self._stop:
            ok = False
            try:
                ok = self._connect()
            except Exception as e:  # noqa: BLE001
                msg = f"{type(e).__name__}: {e}"
                if msg != last_err:
                    log.warning("servo connect failed: %s", msg)
                    last_err = msg
            if ok:
                fails = 0
                last_err = ""
                try:
                    self._pump()
                except Exception as e:  # noqa: BLE001
                    self._set_fault(e)
                self._disconnect()
                if self._stop:
                    break
                self.reconnects += 1
            else:
                self._teardown_transport()
                delay = self.reconnect_delays[min(fails, len(self.reconnect_delays) - 1)]
                fails += 1
                with self._cv:
                    if not self._stop:
                        self._cv.wait(delay)

    def _set_fault(self, e: Exception, gen: int | None = None) -> None:
        with self._cv:
            if gen is not None and gen != self._gen:
                return
            if self._fault is None:
                self._fault = e
            self._cv.notify_all()

    def _teardown_transport(self) -> None:
        try:
            self._transport.close()
        except Exception:  # noqa: BLE001
            pass
        r = self._reader
        if r is not None and r is not threading.current_thread():
            r.join(timeout=1.0)
        self._reader = None

    def _connect(self) -> bool:
        with self._cv:
            self._gen += 1
            gen = self._gen
            self._fault = None
            self._ping_fails = 0
            self._pending.clear()
            self._ready.clear()
        self._transport.open()
        self._reader = threading.Thread(target=self._read_loop, args=(gen,), name="servo-reader", daemon=True)
        self._reader.start()

        deadline = time.monotonic() + self.ready_timeout_s
        next_probe = time.monotonic() + 1.0   # the Uno resets on open; only probe if READY is late
        probe: Future | None = None
        up = False
        while time.monotonic() < deadline and not self._stop:
            if self._fault is not None:
                raise self._fault
            if self._ready.is_set():
                up = True
                break
            if probe is not None and probe.done():
                if probe.exception() is None and probe.result().startswith("OK"):
                    up = True
                    break
                probe = None
            now = time.monotonic()
            with self._cv:
                self._expire(now, count_pings=False)
            if now >= next_probe:
                next_probe = now + 1.0
                probe = self._send_now("P")
            self._ready.wait(0.02)
        if not up:
            log.warning("servo: no READY/ping reply within %.1fs", self.ready_timeout_s)
            return False
        if self.quiet:
            fut = self._send_now("V0")
            try:
                reply = fut.result(timeout=self.request_timeout_s + 0.5)
                if not reply.startswith("OK"):
                    log.warning("servo: V0 rejected: %s", reply)
            except Exception:  # noqa: BLE001
                log.warning("servo: no reply to V0 (continuing)")
        with self._cv:
            if self._fault is not None:
                raise self._fault
            self._last_text = {"A": None, "T": None}
            self._last_probe = time.monotonic()
            if self.last_angle is not None and "A" not in self._slots:
                self._seq += 1
                self._slots["A"] = (self._seq, self.last_angle)  # resend latest target after (re)connect
            if self._has_tilt and self._tilt_cmd_deg is not None and "T" not in self._slots:
                self._seq += 1
                self._slots["T"] = (self._seq, self._tilt_cmd_deg)
            self._connected = True
            self._cv.notify_all()
        log.info("servo connected (%s, tilt=%s)", self.firmware, self._has_tilt)
        return True

    def _disconnect(self) -> None:
        with self._cv:
            was = self._connected
            self._connected = False
            err = self._fault
            for p in self._pending:
                if p.future is not None and not p.future.done():
                    p.future.set_exception(ServoError("disconnected"))
            self._pending.clear()
            for it in self._fifo:  # FIFO commands are dropped while disconnected
                if it.future is not None and not it.future.done():
                    it.future.set_exception(ServoError("disconnected"))
            self._fifo.clear()
            self._cv.notify_all()
        if was and not self._stop:
            log.warning("servo disconnected (%s); reconnecting", err)
        self._teardown_transport()

    def _send_now(self, text: str) -> Future:
        """Register a pending reply and write immediately (writer thread only)."""
        fut: Future = Future()
        with self._cv:
            self._pending.append(_Pending(text[0], time.monotonic() + self.request_timeout_s, fut))
        self._write(text)
        return fut

    def _write(self, text: str) -> None:
        self._transport.write((text + "\n").encode("ascii"))
        self.writes_sent += 1

    def _expire(self, now: float, count_pings: bool = True) -> None:
        """Caller holds the lock. Fail overdue requests; 3 consecutive ping timeouts = fault."""
        while self._pending and self._pending[0].deadline <= now:
            p = self._pending.popleft()
            if p.future is not None and not p.future.done():
                p.future.set_exception(ServoTimeout(f"no reply to {p.letter}"))
            if p.letter == "P" and count_pings:
                self._ping_fails += 1
                log.debug("servo ping timeout (%d)", self._ping_fails)
                if self._ping_fails >= _PING_FAILS_MAX and self._fault is None:
                    self._fault = ServoTimeout(f"{_PING_FAILS_MAX} consecutive ping timeouts")

    def _pump(self) -> None:
        """Connected loop: coalesce + send commands, heartbeat, watch timeouts."""
        while True:
            send: tuple[str, str | None] | None = None  # (text, slot kind)
            with self._cv:
                if self._stop or self._fault is not None:
                    return
                now = time.monotonic()
                self._expire(now)
                if self._fault is not None:
                    return
                wait = 0.5
                if self._pending:
                    wait = min(wait, max(0.001, self._pending[0].deadline - now))
                hb_in = self._last_probe + self.heartbeat_s - now
                head = self._fifo[0] if self._fifo else None
                cand: list[tuple[int, str]] = [(s, k) for k, (s, _) in self._slots.items()]
                if head is not None:
                    cand.append((head.seq, "fifo"))
                if hb_in <= 0:
                    send = ("P", None)
                    self._register("P", None, now)
                elif cand:
                    _, kind = min(cand)
                    if kind == "fifo":
                        item = self._fifo.popleft()
                        send = (item.text, None)
                        self._register(item.text[0], item.future, now)
                    else:
                        due = self._last_slot_send[kind] + self.send_interval_s - now
                        if due > 0:
                            wait = min(wait, due)
                        else:
                            _, deg = self._slots.pop(kind)
                            text = f"{kind}{_fmt(deg)}"
                            self._last_slot_send[kind] = now
                            if text != self._last_text[kind]:
                                self._last_text[kind] = text
                                send = (text, kind)
                            else:
                                continue
                    if send is None:
                        self._cv.wait(wait)
                        continue
                else:
                    self._cv.wait(min(wait, max(0.001, hb_in)))
                    continue
            self._write(send[0])  # outside the lock: serial writes may block

    def _register(self, letter: str, fut: Future | None, now: float) -> None:
        """Caller holds the lock. A/T are not registered: in quiet mode they get no reply."""
        self._last_probe = now
        self._pending.append(_Pending(letter, now + self.request_timeout_s, fut))

    # ------------------------------------------------------------------ internals: reader
    def _read_loop(self, gen: int) -> None:
        transport = self._transport
        while not self._stop and gen == self._gen:
            try:
                line = transport.read_line(0.05)
            except Exception as e:  # noqa: BLE001
                self._set_fault(e, gen)
                return
            if line:
                try:
                    self._on_line(line.strip(), gen)
                except Exception:  # noqa: BLE001
                    log.exception("bad line from servo: %r", line)

    def _on_line(self, line: str, gen: int) -> None:
        if not line:
            return
        parts = line.split()
        head = parts[0]
        if head == "READY":
            self._parse_ident(parts[1:])
            self._ready.set()
            return
        if head == "EV":
            name, args = (parts[1] if len(parts) > 1 else ""), parts[2:]
            if name == "WATCHDOG":
                log.warning("servo firmware watchdog tripped (holding position)")
            else:
                log.debug("servo event %s %s", name, args)
            cb = self.on_event
            if cb is not None:
                try:
                    cb(name, args)
                except Exception:  # noqa: BLE001
                    log.exception("on_event callback failed")
            return
        if head not in ("OK", "ERR"):
            log.debug("servo: ignoring %r", line)
            return
        letter = parts[1][0] if head == "OK" and len(parts) > 1 else None
        fut: Future | None = None
        matched = False
        with self._cv:
            if gen != self._gen:
                return
            if head == "OK":
                idx = next((i for i, p in enumerate(self._pending) if p.letter == letter), None)
            else:
                idx = 0 if self._pending else None
            if idx is not None:
                matched = True
                for _ in range(idx):  # earlier requests were skipped or lost: fail them
                    lost = self._pending.popleft()
                    if lost.future is not None and not lost.future.done():
                        lost.future.set_exception(ServoTimeout(f"no reply to {lost.letter}"))
                fut = self._pending.popleft().future
            if letter == "P":
                self._ping_fails = 0
        if letter == "P":
            self._parse_ident(parts[2:])
        elif letter in ("N", "H") and len(parts) > 2 and parts[2].isdigit():
            self._durations[letter] = int(parts[2]) / 1000.0
        if head == "ERR":
            log.warning("servo error reply: %s", line)
        elif letter in ("A", "T") and "CLAMP" in parts:
            log.warning("servo firmware clamped an in-range value (%s): host min/max_deg must match config.h", line)
        if fut is not None and not fut.done():
            fut.set_result(line)
        elif not matched and head == "OK" and letter not in ("A", "T"):
            log.debug("servo: unmatched reply %r", line)

    def _parse_ident(self, toks: list[str]) -> None:
        if toks:
            self.firmware = " ".join(t for t in toks if not t.startswith("tilt="))
        for t in toks:
            if t.startswith("tilt="):
                self._has_tilt = t == "tilt=1"
