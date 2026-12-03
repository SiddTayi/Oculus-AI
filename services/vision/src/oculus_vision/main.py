"""Wiring + entry point: `uv run oculus-vision [--preview]`."""
from __future__ import annotations

import argparse
import logging
import threading
import time
from pathlib import Path

import uvicorn

from .api import Components, create_app
from .capture import MockSource, make_source
from .config import Settings, get_settings
from .face import FaceDetector, MediaPipeDetector, MockDetector
from .pipeline import Pipeline
from .presence import PresenceTracker
from .servo import NullServo, Servo
from .tracking import TrackingConfig, TrackingController
from .vitals_hook import RealVitalsHook, VitalsConfig

log = logging.getLogger(__name__)


def make_servo(settings: Settings) -> Servo:
    """NullServo unless SERVO=serial. ServoLink construction is non-blocking and reconnects in the background."""
    if settings.servo != "serial":
        return NullServo(settings.servo_center_deg)
    try:
        from .servo_link import ServoLink

        return ServoLink(
            settings.serial_port or None,
            settings.serial_baud,
            min_deg=settings.servo_min_deg,
            max_deg=settings.servo_max_deg,
            center_deg=settings.servo_center_deg,
        )
    except Exception as e:
        log.warning("SERVO=serial but ServoLink unavailable (%s); falling back to NullServo", e)
        return NullServo(settings.servo_center_deg)


def build_components(settings: Settings) -> Components:
    source = make_source(settings.camera_source, settings.frame_width, settings.frame_height, settings.camera_fps)
    detector: FaceDetector
    if isinstance(source, MockSource):
        detector = MockDetector(source)
    else:
        detector = MediaPipeDetector(settings.model_file, settings.max_faces)
    servo = make_servo(settings)
    cfg = TrackingConfig(
        fov_deg=settings.camera_hfov_deg,
        kp=settings.track_kp,
        deadband_deg=settings.track_deadband_deg,
        max_deg_per_s=settings.track_max_deg_per_s,
        min_delta_deg=settings.serial_min_delta_deg,
        min_angle=settings.servo_min_deg,
        max_angle=settings.servo_max_deg,
        center_angle=settings.servo_center_deg,
        invert=settings.servo_invert,
        recenter_after_s=settings.recenter_after_s,
    )
    controller = TrackingController(servo, cfg, time.monotonic)
    presence = PresenceTracker(
        time.monotonic, settings.absent_grace_s, settings.break_min_s, settings.session_gap_min * 60
    )
    pipeline = Pipeline(
        source, detector, controller, presence, save_frames_dir=Path(settings.debug_dir) if settings.save_frames else None
    )
    if settings.vitals == "on":
        pipeline.vitals_hook = RealVitalsHook(
            locked=lambda: controller.locked,
            servo_angle=lambda: controller.angle,
            mode=lambda: "privacy" if pipeline.paused else pipeline.mode,
            cfg=VitalsConfig(baseline_minutes=settings.stress_baseline_minutes),
        )
    fetch = None
    if settings.dashboard_url:
        from .vitals.backfill import http_fetcher

        fetch = http_fetcher(settings.dashboard_url)
    return Components(source, servo, pipeline, history_fetch=fetch)


def _preview(comps: Components) -> None:
    import cv2

    while True:
        fr = comps.source.latest()
        if fr is not None:
            img = fr.image.copy()
            face = comps.pipeline.last_face
            if face is not None:
                x0, y0, x1, y1 = (int(v) for v in face.bbox)
                cv2.rectangle(img, (x0, y0), (x1, y1), (0, 255, 0), 2)
            s = comps.pipeline.state()
            cv2.putText(img, f"{comps.pipeline.controller.mode.value} angle={s.tracking.servo_angle:.0f} "
                        f"{s.expression.dominant}", (10, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
            cv2.imshow("oculus-vision", img)
        if cv2.waitKey(30) & 0xFF in (27, ord("q")):
            return


def main() -> None:
    ap = argparse.ArgumentParser(prog="oculus-vision")
    ap.add_argument("--preview", action="store_true", help="show a debug window (cv2.imshow; q/Esc quits)")
    args = ap.parse_args()
    settings = get_settings()
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    comps = build_components(settings)
    app = create_app(settings, comps)
    config = uvicorn.Config(app, host=settings.host, port=settings.port, log_level=settings.log_level.lower())
    if not args.preview:
        uvicorn.Server(config).run()
        return
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()
    try:
        _preview(comps)
    finally:
        server.should_exit = True


if __name__ == "__main__":
    main()
