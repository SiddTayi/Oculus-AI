// Whole firmware behaviour (commands, gestures, watchdog) behind a pure interface.
// The .ino only feeds it bytes + millis() and writes its outputs to Serial/Servo.
#pragma once
#include <stdint.h>
#include "config.h"
#include "motion.h"
#include "protocol.h"

namespace oculus {

class Controller {
 public:
  explicit Controller(bool hasTilt);

  void begin(uint32_t now);                          // queues READY
  bool onChar(char c, uint32_t now, Reply& r);       // true if r must be sent
  bool handleLine(const char* line, uint32_t now, Reply& r);
  void update(uint32_t now);                         // call every loop iteration
  bool pollEvent(Reply& r);                          // READY / EV DONE / EV WATCHDOG

  float panDeg() const { return pan_.pos; }
  float tiltDeg() const { return tilt_.pos; }
  float panTarget() const { return pan_.target; }
  float tiltTarget() const { return tilt_.target; }
  bool hasTilt() const { return hasTilt_; }
  int speed() const { return (int)userSpeed_; }
  bool quiet() const { return quiet_; }
  char gesture() const { return gestKind_; }         // 0 when none
  bool watchdogTripped() const { return wdTripped_; }
  bool moving() const;

 private:
  void applyProfile();
  void startGesture(char kind);
  void cancelGesture();
  void gestureTick(uint16_t dt);
  void gestureEnter(uint8_t idx);
  float gestureCenter() const;
  MotionAxis& gestAxis() { return gestOnTilt_ ? tilt_ : pan_; }
  void touch(uint32_t now);
  void fillQ(Reply& r) const;

  bool hasTilt_;
  MotionAxis pan_, tilt_;
  float userSpeed_;
  bool quiet_ = false;
  LineReader reader_;
  uint32_t lastStep_ = 0, lastCmd_ = 0;
  bool wdTripped_ = false;

  char gestKind_ = 0;       // 'N', 'H' or 0
  bool gestOnTilt_ = false;
  uint8_t gestIdx_ = 0;
  uint16_t gestElapsed_ = 0;
  float gestBase_ = 0;

  bool evReady_ = false, evWatchdog_ = false;
  char evDone_ = 0;
};

constexpr uint16_t SHAKE_MS = 900;
constexpr uint16_t NOD_PAN_MS = 500;
constexpr uint16_t NOD_TILT_MS = 600;

}  // namespace oculus
