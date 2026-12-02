#include "controller.h"

namespace oculus {

namespace {
struct Key { int8_t off; uint16_t ms; };
// Offsets relative to the gesture base; the final 0 key returns exactly to the base.
const Key kShake[] = {{12, 180}, {-12, 180}, {12, 180}, {-12, 180}, {0, 180}};
const Key kNodPan[] = {{4, 125}, {-4, 125}, {4, 125}, {0, 125}};
const Key kNodTilt[] = {{10, 150}, {-4, 150}, {10, 150}, {0, 150}};

struct Seq { const Key* k; uint8_t n; };
Seq seqFor(char kind, bool tilt) {
  if (kind == 'H') return {kShake, (uint8_t)(sizeof(kShake) / sizeof(Key))};
  if (tilt) return {kNodTilt, (uint8_t)(sizeof(kNodTilt) / sizeof(Key))};
  return {kNodPan, (uint8_t)(sizeof(kNodPan) / sizeof(Key))};
}
}  // namespace

Controller::Controller(bool hasTilt)
    : hasTilt_(hasTilt), pan_(PAN_MIN, PAN_MAX, PAN_CENTER), tilt_(TILT_MIN, TILT_MAX, TILT_CENTER),
      userSpeed_(DEFAULT_SPEED) {}

void Controller::begin(uint32_t now) {
  lastStep_ = now;
  lastCmd_ = now;
  evReady_ = true;
}

bool Controller::moving() const {
  return !pan_.settled() || (hasTilt_ && !tilt_.settled());
}

void Controller::applyProfile() {
  if (gestKind_) {
    pan_.setProfile(GESTURE_SPEED, GESTURE_ACCEL);
    tilt_.setProfile(GESTURE_SPEED, GESTURE_ACCEL);
  } else {
    pan_.setProfile(userSpeed_, ACCEL_DPS2);
    tilt_.setProfile(userSpeed_, ACCEL_DPS2);
  }
}

void Controller::touch(uint32_t now) {
  lastCmd_ = now;
  wdTripped_ = false;
}

float Controller::gestureCenter() const {
  // Shift the centre inward so the full amplitude fits inside the clamps.
  const Seq s = seqFor(gestKind_, gestOnTilt_);
  int8_t hi = 0, lo = 0;
  for (uint8_t i = 0; i < s.n; ++i) {
    if (s.k[i].off > hi) hi = s.k[i].off;
    if (s.k[i].off < lo) lo = s.k[i].off;
  }
  const MotionAxis& a = gestOnTilt_ ? tilt_ : pan_;
  float c = gestBase_;
  if (c > a.maxPos - hi) c = a.maxPos - hi;
  if (c < a.minPos - lo) c = a.minPos - lo;
  return c;
}

void Controller::gestureEnter(uint8_t idx) {
  const Seq s = seqFor(gestKind_, gestOnTilt_);
  gestIdx_ = idx;
  gestElapsed_ = 0;
  gestAxis().setTarget(idx + 1 == s.n ? gestBase_ : gestureCenter() + s.k[idx].off);
}

void Controller::startGesture(char kind) {
  const bool onTilt = (kind == 'N') && hasTilt_;
  if (gestKind_ && gestOnTilt_ != onTilt) {
    gestAxis().setTarget(gestBase_);  // gesture moves to the other axis: send the old one home
    gestKind_ = 0;
  }
  if (!gestKind_) {
    gestOnTilt_ = onTilt;
    gestBase_ = gestAxis().target;
  }
  gestKind_ = kind;
  applyProfile();
  gestureEnter(0);
}

void Controller::cancelGesture() {
  if (!gestKind_) return;
  gestKind_ = 0;
  applyProfile();
}

void Controller::gestureTick(uint16_t dt) {
  if (!gestKind_) return;
  const Seq s = seqFor(gestKind_, gestOnTilt_);
  gestElapsed_ += dt;
  if (gestElapsed_ < s.k[gestIdx_].ms) return;
  if (gestIdx_ + 1 < s.n) {
    gestureEnter(gestIdx_ + 1);
    return;
  }
  if (gestAxis().settled()) {  // last key: wait until we are actually home
    evDone_ = gestKind_;
    cancelGesture();
  }
}

void Controller::update(uint32_t now) {
  uint8_t guard = 0;
  while ((uint32_t)(now - lastStep_) >= UPDATE_MS && guard < 4) {
    pan_.step(UPDATE_MS);
    if (hasTilt_) tilt_.step(UPDATE_MS);
    gestureTick(UPDATE_MS);
    lastStep_ += UPDATE_MS;
    ++guard;
  }
  if ((uint32_t)(now - lastStep_) >= UPDATE_MS) lastStep_ = now;  // fell far behind: resync

  if (!wdTripped_ && (uint32_t)(now - lastCmd_) >= WATCHDOG_MS) {
    wdTripped_ = true;
    cancelGesture();
    pan_.stop();
    if (hasTilt_) tilt_.stop();
    evWatchdog_ = true;
  }
}

bool Controller::pollEvent(Reply& r) {
  r = Reply();
  if (evReady_) { evReady_ = false; r.kind = R_READY; r.hasTilt = hasTilt_; return true; }
  if (evDone_) { r.kind = R_EV_DONE; r.gesture = evDone_; evDone_ = 0; return true; }
  if (evWatchdog_) { evWatchdog_ = false; r.kind = R_EV_WATCHDOG; return true; }
  return false;
}

void Controller::fillQ(Reply& r) const {
  r.kind = R_OK_Q;
  r.value = pan_.pos;
  r.target = pan_.target;
  r.hasTilt = hasTilt_;
  r.tilt = tilt_.pos;
  r.num = (int32_t)userSpeed_;
  r.moving = moving();
  r.gesture = gestKind_;
}

bool Controller::onChar(char c, uint32_t now, Reply& r) {
  switch (reader_.feed(c)) {
    case LineReader::LINE: return handleLine(reader_.text(), now, r);
    case LineReader::TOOLONG:
      r = Reply();
      r.kind = R_ERR;
      r.err = E_TOOLONG;
      return true;
    default: return false;
  }
}

bool Controller::handleLine(const char* line, uint32_t now, Reply& r) {
  r = Reply();
  Command c;
  const ParseResult pr = parseLine(line, c);
  if (pr == PR_EMPTY) return false;
  if (pr != PR_OK) {
    r.kind = R_ERR;
    r.err = pr == PR_UNKNOWN ? E_UNKNOWN : pr == PR_RANGE ? E_RANGE : pr == PR_TOOLONG ? E_TOOLONG : E_PARSE;
    return true;
  }
  touch(now);

  switch (c.type) {
    case CMD_A: {
      const float v = pan_.clamp(c.value);
      if (gestKind_ && !gestOnTilt_) gestBase_ = v;  // A during a pan gesture moves its base
      else pan_.setTarget(v);
      r.kind = R_OK_A; r.value = v; r.clamped = (v != c.value);
      return !quiet_;
    }
    case CMD_T: {
      if (!hasTilt_) { r.kind = R_ERR; r.err = E_NOTILT; return true; }
      const float v = tilt_.clamp(c.value);
      if (gestKind_ && gestOnTilt_) gestBase_ = v;
      else tilt_.setTarget(v);
      r.kind = R_OK_T; r.value = v; r.clamped = (v != c.value);
      return !quiet_;
    }
    case CMD_S:
      userSpeed_ = (float)c.num;
      applyProfile();
      r.kind = R_OK_S; r.num = c.num;
      return true;
    case CMD_C:
      cancelGesture();
      pan_.setTarget(PAN_CENTER);
      if (hasTilt_) tilt_.setTarget(TILT_CENTER);
      r.kind = R_OK_C;
      return true;
    case CMD_N:
      startGesture('N');
      r.kind = R_OK_N; r.num = hasTilt_ ? NOD_TILT_MS : NOD_PAN_MS;
      return true;
    case CMD_H:
      startGesture('H');
      r.kind = R_OK_H; r.num = SHAKE_MS;
      return true;
    case CMD_L: {
      cancelGesture();
      pan_.setTarget(c.hasValue ? c.value : LOOK_AWAY_PAN);
      if (hasTilt_) tilt_.setTarget(LOOK_AWAY_TILT);
      r.kind = R_OK_L; r.value = pan_.target;
      return true;
    }
    case CMD_X:
      cancelGesture();
      pan_.stop();
      if (hasTilt_) tilt_.stop();
      r.kind = R_OK_X; r.value = pan_.target;
      return true;
    case CMD_P:
      r.kind = R_OK_P; r.hasTilt = hasTilt_;
      return true;
    case CMD_Q:
      fillQ(r);
      return true;
    case CMD_V:
      quiet_ = (c.num == 0);
      r.kind = R_OK_V; r.num = c.num;
      return true;
    default:
      return false;
  }
}

}  // namespace oculus
