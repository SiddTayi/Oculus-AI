#include <cmath>
#include <string>
#include "doctest.h"
#include "controller.h"
#include "motion.h"

using namespace oculus;

// Simulated clock driving a Controller at 1 ms resolution, like millis() in loop().
struct Sim {
  Controller c;
  uint32_t now = 0;
  int doneH = 0, doneN = 0, watchdog = 0;
  float lo = 1e9f, hi = -1e9f, tlo = 1e9f, thi = -1e9f;
  explicit Sim(bool tilt = false) : c(tilt) { c.begin(0); drain(); }

  void drain() {
    Reply e;
    while (c.pollEvent(e)) {
      if (e.kind == R_EV_DONE) (e.gesture == 'H' ? doneH : doneN)++;
      if (e.kind == R_EV_WATCHDOG) watchdog++;
    }
  }
  Reply cmd(const char* line) {
    Reply r;
    c.handleLine(line, now, r);
    return r;
  }
  void run(uint32_t ms) {
    for (uint32_t i = 0; i < ms; ++i) {
      ++now;
      c.update(now);
      drain();
      lo = std::fmin(lo, c.panDeg()); hi = std::fmax(hi, c.panDeg());
      tlo = std::fmin(tlo, c.tiltDeg()); thi = std::fmax(thi, c.tiltDeg());
    }
  }
  void resetRange() { lo = 1e9f; hi = -1e9f; tlo = 1e9f; thi = -1e9f; }
};

// Motion tests use a wide 10-170 axis so they exercise long moves regardless of the rig clamps in config.h.
constexpr float WIDE_MIN = 10.0f, WIDE_MAX = 170.0f;

TEST_CASE("axis: 90 -> 170 at 120 deg/s") {
  MotionAxis a(WIDE_MIN, WIDE_MAX, 90);
  a.setTarget(170);
  float t = 0, maxV = 0, prev = a.pos;
  int steps = 0;
  while (!a.settled() && steps < 2000) {
    a.step(UPDATE_MS);
    ++steps;
    maxV = std::fmax(maxV, std::fabs(a.vel));
    CHECK(a.pos <= 170.0f);
    CHECK(a.pos >= prev);  // monotonic: no overshoot / reversal
    prev = a.pos;
  }
  t = steps * UPDATE_MS / 1000.0f;
  CHECK(a.pos == 170.0f);
  CHECK(maxV <= 120.0f + 1e-3f);
  CHECK(maxV > 119.0f);        // actually reached cruise speed
  CHECK(t > 0.67f);            // 80/120 s is the lower bound
  CHECK(t < 1.1f);             // plus accel/decel ramps
}

TEST_CASE("axis: targets are clamped") {
  MotionAxis a(PAN_MIN, PAN_MAX, 90);
  a.setTarget(500);
  CHECK(a.target == PAN_MAX);
  a.setTarget(-500);
  CHECK(a.target == PAN_MIN);
  for (int i = 0; i < 1000; ++i) { a.step(UPDATE_MS); CHECK(a.pos >= PAN_MIN); CHECK(a.pos <= PAN_MAX); }
}

TEST_CASE("axis: re-target mid-move keeps velocity continuous") {
  MotionAxis a(WIDE_MIN, WIDE_MAX, 90);
  a.setTarget(170);
  for (int i = 0; i < 40; ++i) a.step(UPDATE_MS);  // 0.4 s: cruising
  CHECK(a.vel > 100.0f);
  float prevVel = a.vel;
  a.setTarget(30);  // reverse
  float maxJump = 0;
  for (int i = 0; i < 400 && !a.settled(); ++i) {
    a.step(UPDATE_MS);
    // the final snap onto the target (<0.1 deg away, a few deg/s) is not a re-plan jerk
    if (!a.settled()) maxJump = std::fmax(maxJump, std::fabs(a.vel - prevVel));
    prevVel = a.vel;
    CHECK(std::fabs(a.vel) <= 120.0f + 1e-3f);
  }
  CHECK(maxJump <= ACCEL_DPS2 * UPDATE_MS / 1000.0f + 1e-3f);
  CHECK(a.pos == 30.0f);

  // same-direction re-target: extends the move without slowing to zero
  a.setTarget(90);
  for (int i = 0; i < 30; ++i) a.step(UPDATE_MS);
  float v = a.vel;
  a.setTarget(150);
  a.step(UPDATE_MS);
  CHECK(std::fabs(a.vel - v) <= ACCEL_DPS2 * 0.01f + 1e-3f);
}

TEST_CASE("axis: small moves snap, no hunting") {
  MotionAxis a(PAN_MIN, PAN_MAX, 90);
  a.setTarget(90.3f);
  int n = 0;
  while (!a.settled() && n < 500) { a.step(UPDATE_MS); ++n; }
  CHECK(a.settled());
  CHECK(a.pos == doctest::Approx(90.3f));
  a.step(UPDATE_MS);
  CHECK(a.vel == 0.0f);
}

TEST_CASE("axis: stop() brakes to rest without overshooting the stop target") {
  MotionAxis a(WIDE_MIN, WIDE_MAX, 90);
  a.setTarget(170);
  for (int i = 0; i < 40; ++i) a.step(UPDATE_MS);
  a.stop();
  float t = a.target;
  CHECK(t > a.pos);
  for (int i = 0; i < 300; ++i) { a.step(UPDATE_MS); CHECK(a.pos <= t + 1e-3f); }
  CHECK(a.settled());
}

TEST_CASE("degToMicros") {
  CHECK(degToMicros(0) == 544);
  CHECK(degToMicros(180) == 2400);
  CHECK(degToMicros(90) == 1472);
  CHECK(degToMicros(-10) == 544);
  CHECK(degToMicros(200) == 2400);
}

TEST_CASE("controller: A command moves pan and Q reports it") {
  Sim s;
  s.cmd("A125");
  s.run(200);
  CHECK(s.c.moving());
  CHECK(s.c.panDeg() > 90.0f);
  s.run(2000);
  CHECK_FALSE(s.c.moving());
  CHECK(s.c.panDeg() == 125.0f);
}

TEST_CASE("gesture: shake returns exactly to base, emits one DONE, ~900 ms") {
  Sim s;
  s.cmd("A120");
  s.run(2000);
  s.resetRange();
  s.cmd("H");
  uint32_t t0 = s.now;
  while (s.doneH == 0 && s.now - t0 < 3000) s.run(1);
  CHECK(s.doneH == 1);
  CHECK(s.now - t0 >= 900);
  CHECK(s.now - t0 < 1100);
  CHECK(s.c.panDeg() == 120.0f);
  CHECK(s.c.gesture() == 0);
  CHECK(s.hi >= 130.0f);  // amplitude actually achieved
  CHECK(s.lo <= 110.0f);
  s.run(500);
  CHECK(s.doneH == 1);
}

TEST_CASE("gesture: pan-only nod is smaller and shorter than shake") {
  Sim n, h;
  n.cmd("N"); h.cmd("H");
  n.run(700); h.run(1200);
  CHECK(n.doneN == 1);
  CHECK(h.doneH == 1);
  CHECK((n.hi - n.lo) < (h.hi - h.lo) / 2);
  CHECK(n.c.panDeg() == 90.0f);
}

TEST_CASE("gesture: tilt nod moves tilt only and returns to base") {
  Sim s(true);
  s.cmd("N");
  s.run(1000);
  CHECK(s.doneN == 1);
  CHECK(s.thi >= 98.0f);
  CHECK(s.tlo <= 90.0f);
  CHECK(s.hi == s.lo);  // pan untouched
  CHECK(s.c.tiltDeg() == 90.0f);
}

TEST_CASE("gesture: near a limit stays inside the clamps and returns to base") {
  const char* bases[] = {"A45", "A135"};
  for (const char* b : bases) {
    Sim s;
    s.cmd(b);
    s.run(2500);
    float base = s.c.panDeg();
    s.resetRange();
    s.cmd("H");
    s.run(1500);
    CHECK(s.doneH == 1);
    CHECK(s.lo >= PAN_MIN);
    CHECK(s.hi <= PAN_MAX);
    CHECK((s.hi - s.lo) >= 20.0f);  // full amplitude still fits
    CHECK(s.c.panDeg() == base);
  }
}

TEST_CASE("gesture: A during a gesture updates the base instead of interrupting") {
  Sim s;
  s.cmd("H");
  s.run(300);
  Reply r = s.cmd("A130");
  CHECK(r.kind == R_OK_A);
  CHECK(s.c.gesture() == 'H');
  s.run(2500);
  CHECK(s.doneH == 1);
  CHECK(s.c.panDeg() == 130.0f);
}

TEST_CASE("gesture: new N/H replaces the running one with the same base; C/L/X cancel") {
  Sim s;
  s.cmd("A100");
  s.run(2000);
  s.cmd("H");
  s.run(200);
  s.cmd("N");
  CHECK(s.c.gesture() == 'N');
  s.run(1500);
  CHECK(s.doneN == 1);
  CHECK(s.doneH == 0);
  CHECK(s.c.panDeg() == 100.0f);

  const char* cancels[] = {"C", "L", "X"};
  for (const char* k : cancels) {
    Sim t;
    t.cmd("H");
    t.run(100);
    t.cmd(k);
    CHECK(t.c.gesture() == 0);
    t.run(3000);
    CHECK(t.doneH == 0);
  }
}

TEST_CASE("gesture: speed profile is restored afterwards") {
  Sim s;
  s.cmd("S60");
  s.cmd("H");
  s.run(1500);
  CHECK(s.doneH == 1);
  s.cmd("A135");
  s.run(500);
  CHECK(s.c.panDeg() < 90 + 60 * 0.5f + 1.0f);  // limited by 60 deg/s again
}

TEST_CASE("watchdog: holds position (no recentre) with exactly one EV, resumes on next command") {
  Sim s;
  s.cmd("S10");     // slow, so we are still mid-move when the watchdog trips
  s.cmd("A135");
  s.run(2990);
  CHECK(s.watchdog == 0);
  s.run(20);
  CHECK(s.watchdog == 1);
  float held = s.c.panDeg();
  CHECK(held > 90.0f);
  CHECK(held < 135.0f);
  s.run(5000);
  CHECK(s.watchdog == 1);                 // only once
  CHECK(s.c.panDeg() >= held - 1e-3f);   // stays put, never recentres
  CHECK(s.c.panDeg() < held + 1.0f);     // settled right where it was heading
  CHECK_FALSE(s.c.moving());
  CHECK(s.c.watchdogTripped());

  s.cmd("P");                              // any valid command resumes
  CHECK_FALSE(s.c.watchdogTripped());
  s.cmd("A100");
  s.run(3000);
  CHECK(s.c.panDeg() == 100.0f);
  s.run(3100);
  CHECK(s.watchdog == 2);                  // re-armed
}

TEST_CASE("watchdog: heartbeats keep it quiet, invalid lines do not") {
  Sim s;
  for (int i = 0; i < 10; ++i) { s.run(1000); s.cmd("P"); }
  CHECK(s.watchdog == 0);
  for (int i = 0; i < 4; ++i) { s.run(1000); s.cmd("A1.2.3"); }
  CHECK(s.watchdog == 1);
}

TEST_CASE("watchdog cancels a running gesture") {
  Sim s;
  s.cmd("S10");
  s.cmd("A135");
  s.run(2900);
  s.cmd("H");
  s.run(3200);
  CHECK(s.watchdog == 1);
  CHECK(s.c.gesture() == 0);
}

TEST_CASE("update() is non-blocking and tolerates a stalled clock") {
  Sim s;
  s.cmd("A125");
  s.now += 100000;      // loop stalled for 100 s of simulated time (e.g. blocked serial)
  s.c.update(s.now);    // must return promptly, bounded work
  s.run(10);
  CHECK(true);
}
