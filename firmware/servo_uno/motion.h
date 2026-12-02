// Pure motion + gesture logic. No Arduino dependency (C++11).
#pragma once
#include <stdint.h>
#include "config.h"

namespace oculus {

// Trapezoidal-velocity single axis. The velocity tracks a "braking curve" desired speed
// sqrt(2*a*dist), limited to maxSpeed and slewed by at most accel*dt per step, so re-targeting
// mid-move re-plans from the current pos/vel without a velocity jump.
struct MotionAxis {
  float pos, vel, target, maxSpeed, accel, minPos, maxPos;

  MotionAxis(float minP, float maxP, float center);
  float clamp(float deg) const;
  void setTarget(float deg);          // clamped
  void setProfile(float maxSpd, float acc);
  void step(uint16_t dt_ms);
  void stop();                        // target = where we would stop if braking now
  bool settled() const;               // at target and not moving
};

// deg -> servo pulse in microseconds (clamped to [0,180]).
uint16_t degToMicros(float deg);

}  // namespace oculus
