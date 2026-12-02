#include "motion.h"
#include <math.h>

namespace oculus {

namespace {
constexpr float kBrakeMargin = 0.9f;  // plan braking with 90% of accel so discretisation can't overshoot
}

MotionAxis::MotionAxis(float minP, float maxP, float center)
    : pos(center), vel(0), target(center), maxSpeed(DEFAULT_SPEED), accel(ACCEL_DPS2),
      minPos(minP), maxPos(maxP) {}

float MotionAxis::clamp(float deg) const {
  return deg < minPos ? minPos : (deg > maxPos ? maxPos : deg);
}

void MotionAxis::setTarget(float deg) { target = clamp(deg); }

void MotionAxis::setProfile(float maxSpd, float acc) {
  maxSpeed = maxSpd;
  accel = acc;
}

bool MotionAxis::settled() const { return vel == 0.0f && pos == target; }

void MotionAxis::stop() {
  float d = vel * fabsf(vel) / (2.0f * accel * kBrakeMargin);
  target = clamp(pos + d);
}

void MotionAxis::step(uint16_t dt_ms) {
  const float dt = dt_ms / 1000.0f;
  const float d = target - pos;
  const float ad = fabsf(d);
  const float snapVel = sqrtf(2.0f * accel * SNAP_DEG) * 1.5f;
  if (ad < SNAP_DEG && fabsf(vel) <= snapVel) {
    pos = target;
    vel = 0;
    return;
  }
  float vmax = sqrtf(2.0f * kBrakeMargin * accel * ad);
  if (vmax > maxSpeed) vmax = maxSpeed;
  const float vdes = d >= 0 ? vmax : -vmax;
  float dv = vdes - vel;
  const float lim = accel * dt;
  if (dv > lim) dv = lim;
  if (dv < -lim) dv = -lim;
  vel += dv;
  float np = pos + vel * dt;
  if ((np - target) * d > 0) {  // would pass the target: land on it
    np = target;
    vel = 0;
  }
  if (np < minPos) { np = minPos; vel = 0; }
  if (np > maxPos) { np = maxPos; vel = 0; }
  pos = np;
}

uint16_t degToMicros(float deg) {
  if (deg < 0) deg = 0;
  if (deg > 180) deg = 180;
  return (uint16_t)(SERVO_MIN_US + deg * (float)(SERVO_MAX_US - SERVO_MIN_US) / 180.0f + 0.5f);
}

}  // namespace oculus
