"""Settings from env / .env (pydantic-settings). See .env.example."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_MODEL_PATH = Path(__file__).resolve().parents[2] / "models" / "face_landmarker.task"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    host: str = "0.0.0.0"
    port: int = 8100
    log_level: str = "INFO"

    # Capture: int index ("0"), a video file path / URL, or "mock".
    camera_source: str = "0"
    frame_width: int = 640
    frame_height: int = 480
    camera_fps: float = 30.0
    camera_hfov_deg: float = 60.0

    # Servo
    servo: Literal["none", "serial"] = "none"
    serial_port: str = ""
    serial_baud: int = 115200
    servo_min_deg: float = 45.0  # = firmware PAN_MIN (Follow-Cam rig)
    servo_max_deg: float = 135.0  # = firmware PAN_MAX
    servo_center_deg: float = 90.0
    servo_invert: bool = False

    # Tracking
    track_kp: float = 0.35
    track_deadband_deg: float = 3.0
    track_max_deg_per_s: float = 90.0
    serial_min_delta_deg: float = 1.0
    recenter_after_s: float = 20.0  # face lost this long -> recenter once; 0 disables

    # Faces / presence
    max_faces: int = 3
    model_path: str = ""  # empty -> services/vision/models/face_landmarker.task
    absent_grace_s: float = 2.0
    break_min_s: float = 300.0
    session_gap_min: float = 30.0

    # Vitals / stress (rPPG heart rate, blink, stress composite). VITALS=off keeps the no-op hook.
    vitals: Literal["on", "off"] = "on"
    stress_baseline_minutes: float = 10.0

    # Dashboard memory DB, used to backfill GET /stress/history after a restart (I-4). Empty = in-memory only.
    dashboard_url: str = ""

    # Privacy / debug
    snapshot_enabled: bool = True
    save_frames: bool = False
    debug_dir: str = "debug_frames"

    @property
    def model_file(self) -> Path:
        return Path(self.model_path).expanduser() if self.model_path else DEFAULT_MODEL_PATH


@lru_cache
def get_settings() -> Settings:
    return Settings()
