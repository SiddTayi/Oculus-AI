// Oculus servo firmware: glue only. All logic lives in controller/motion/protocol (host-tested).
// Libraries: Servo (bundled with the Arduino IDE / arduino-cli core).
#include <Servo.h>
#include "config.h"
#include "controller.h"

using namespace oculus;

static Controller ctl(ENABLE_TILT != 0);
static Servo panServo;
#if ENABLE_TILT
static Servo tiltServo;
#endif
static uint16_t lastPanUs = 0, lastTiltUs = 0;
static bool attached = false;

static void attachAll() {
  panServo.attach(PAN_PIN, SERVO_MIN_US, SERVO_MAX_US);
#if ENABLE_TILT
  tiltServo.attach(TILT_PIN, SERVO_MIN_US, SERVO_MAX_US);
#endif
  attached = true;
  lastPanUs = lastTiltUs = 0;  // force a write on the next output sync
}

static void detachAll() {
  panServo.detach();
#if ENABLE_TILT
  tiltServo.detach();
#endif
  attached = false;
}

static void send(const Reply& r) {
  char buf[96];
  int n = formatReply(r, buf, sizeof(buf) - 1);
  if (n < 0) return;
  buf[n++] = '\n';
  Serial.write((const uint8_t*)buf, n);
}

static void syncOutputs() {
  if (!attached) return;
  uint16_t us = degToMicros(ctl.panDeg());
  if (us != lastPanUs) { panServo.writeMicroseconds(us); lastPanUs = us; }
#if ENABLE_TILT
  uint16_t ts = degToMicros(ctl.tiltDeg());
  if (ts != lastTiltUs) { tiltServo.writeMicroseconds(ts); lastTiltUs = ts; }
#endif
}

void setup() {
  Serial.begin(115200);
  // Write the centre position before attach() so the first pulse is already at centre (less power-on jump).
  panServo.write((int)PAN_CENTER);
#if ENABLE_TILT
  tiltServo.write((int)TILT_CENTER);
#endif
  attachAll();
  ctl.begin(millis());
}

void loop() {
  const uint32_t now = millis();
  Reply r;

  while (Serial.available() > 0) {
    if (ctl.onChar((char)Serial.read(), now, r)) send(r);
  }
  ctl.update(now);
  while (ctl.pollEvent(r)) send(r);

#if DETACH_ON_WATCHDOG
  if (ctl.watchdogTripped() && attached && !ctl.moving()) detachAll();
  if (!ctl.watchdogTripped() && !attached) attachAll();
#endif
  syncOutputs();
}
