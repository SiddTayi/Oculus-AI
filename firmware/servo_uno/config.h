// Compile-time configuration. Pure constants: no Arduino dependency, so host tests can include it.
// Host config (SERVO_MIN_DEG / SERVO_MAX_DEG in the vision .env) must match the PAN_* clamps.
#pragma once
#include <stdint.h>

#ifndef ENABLE_TILT
#define ENABLE_TILT 0          // 1 = second servo on TILT_PIN
#endif
#ifndef DETACH_ON_WATCHDOG
#define DETACH_ON_WATCHDOG 0   // 1 = release the servo(s) after the watchdog trips (no hum, no holding torque)
#endif

#define FW_NAME "oculus-servo"
#define FW_VERSION "1.0"

constexpr uint8_t PAN_PIN = 9;
constexpr uint8_t TILT_PIN = 10;

// Clamps (degrees). Every target, including gesture offsets, is clamped to these.
// Pan range 45-135 and pin 9 come from the working Follow-Cam rig (Follow-Cam firmware/FollowCam/FollowCam.ino:
// SERVO_PIN=9, MIN_PAN_ANGLE=45, MAX_PAN_ANGLE=135, HOME_ANGLE=90, pulses 544-2400 us). Keep the mount's cable slack in mind
// before widening them.
constexpr float PAN_MIN = 45.0f;
constexpr float PAN_MAX = 135.0f;
constexpr float PAN_CENTER = 90.0f;
constexpr float TILT_MIN = 60.0f;
constexpr float TILT_MAX = 120.0f;
constexpr float TILT_CENTER = 90.0f;

// Look-away targets. Flip LOOK_AWAY_PAN to PAN_MAX if your mounting looks away the other way.
constexpr float LOOK_AWAY_PAN = PAN_MIN;
constexpr float LOOK_AWAY_TILT = 70.0f;

// Motion
constexpr uint16_t UPDATE_MS = 10;            // 100 Hz motion loop
constexpr float DEFAULT_SPEED = 120.0f;       // deg/s
constexpr float MAX_SPEED = 360.0f;           // deg/s, cap for S
constexpr float ACCEL_DPS2 = 600.0f;          // deg/s^2 for normal moves
constexpr float GESTURE_SPEED = 250.0f;       // deg/s during N/H
constexpr float GESTURE_ACCEL = 4000.0f;      // deg/s^2 during N/H (gestures are short and snappy)
constexpr float SNAP_DEG = 0.1f;              // snap to target within this distance

// Safety
constexpr uint32_t WATCHDOG_MS = 3000;

// Servo pulse mapping: [0,180] deg -> [SERVO_MIN_US, SERVO_MAX_US]
constexpr uint16_t SERVO_MIN_US = 544;
constexpr uint16_t SERVO_MAX_US = 2400;

// Protocol
constexpr uint8_t MAX_LINE = 32;
