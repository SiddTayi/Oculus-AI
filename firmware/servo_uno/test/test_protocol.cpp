#include <regex>
#include <string>
#include <cstring>
#include "doctest.h"
#include "protocol.h"
#include "controller.h"
#include "vectors_gen.h"

using namespace oculus;

static std::string fmt(const Reply& r) {
  char b[96];
  int n = formatReply(r, b, sizeof b);
  REQUIRE(n >= 0);
  return std::string(b, n);
}

TEST_CASE("parseLine: commands") {
  Command c;
  CHECK(parseLine("A97.5", c) == PR_OK);
  CHECK(c.type == CMD_A);
  CHECK(c.value == doctest::Approx(97.5));
  CHECK(parseLine("A-5", c) == PR_OK);
  CHECK(c.value == doctest::Approx(-5.0));
  CHECK(parseLine("A97.55", c) == PR_PARSE);
  CHECK(parseLine("a90", c) == PR_UNKNOWN);
  CHECK(parseLine("", c) == PR_EMPTY);
  CHECK(parseLine(" \t ", c) == PR_EMPTY);
  CHECK(parseLine("  A90 ", c) == PR_OK);
  CHECK(parseLine("A90\r", c) == PR_OK);
  CHECK(parseLine("L", c) == PR_OK);
  CHECK_FALSE(c.hasValue);
  CHECK(parseLine("L45.5", c) == PR_OK);
  CHECK(c.hasValue);
  CHECK(parseLine("S120", c) == PR_OK);
  CHECK(c.num == 120);
  CHECK(parseLine("S0", c) == PR_RANGE);
  CHECK(parseLine("S361", c) == PR_RANGE);
  CHECK(parseLine("V1", c) == PR_OK);
  CHECK(parseLine("V2", c) == PR_RANGE);
  CHECK(parseLine("Q x", c) == PR_PARSE);
  CHECK(parseLine(std::string(40, 'A').c_str(), c) == PR_TOOLONG);
}

TEST_CASE("LineReader: framing") {
  LineReader lr;
  std::string in = "A90\r\nP\n";
  std::string lines;
  for (char ch : in) {
    if (lr.feed(ch) == LineReader::LINE) lines += std::string(lr.text()) + "|";
  }
  CHECK(lines == "A90|P|");

  // overlong line is discarded up to the newline, then the parser recovers
  LineReader::Event last = LineReader::NONE;
  for (char ch : std::string(100, 'x')) CHECK(lr.feed(ch) == LineReader::NONE);
  last = lr.feed('\n');
  CHECK(last == LineReader::TOOLONG);
  for (char ch : std::string("Q")) lr.feed(ch);
  CHECK(lr.feed('\n') == LineReader::LINE);
  CHECK(std::strcmp(lr.text(), "Q") == 0);

  // exactly 32 chars is fine, 33 is not
  for (int i = 0; i < 32; ++i) lr.feed('A');
  CHECK(lr.feed('\n') == LineReader::LINE);
  for (int i = 0; i < 33; ++i) lr.feed('A');
  CHECK(lr.feed('\n') == LineReader::TOOLONG);
}

TEST_CASE("formatReply") {
  Reply r;
  r.kind = R_OK_A; r.value = 97.5f;
  CHECK(fmt(r) == "OK A 97.5");
  r.value = 170; r.clamped = true;
  CHECK(fmt(r) == "OK A 170.0 CLAMP");
  r = Reply(); r.kind = R_EV_DONE; r.gesture = 'H';
  CHECK(fmt(r) == "EV DONE H");
  r = Reply(); r.kind = R_OK_X; r.value = -0.04f;
  CHECK(fmt(r) == "OK X 0.0");
  r = Reply(); r.kind = R_ERR; r.err = E_TOOLONG;
  CHECK(fmt(r) == "ERR TOOLONG");
  char tiny[4];
  r = Reply(); r.kind = R_OK_P;
  CHECK(formatReply(r, tiny, sizeof tiny) == -1);
}

static void feedLine(Controller& c, const char* line, Reply& r, bool& got) {
  got = false;
  for (const char* p = line; *p; ++p) {
    bool g = c.onChar(*p, 0, r);
    got = got || g;
  }
  bool g = c.onChar('\n', 0, r);
  got = got || g;
}

TEST_CASE("shared vectors") {
  for (const Vec& v : kVectors) {
    INFO("vector: " << v.name << "  line: '" << v.line << "'");
    Controller c(v.tilt);
    c.begin(0);
    Reply r;
    bool got;
    for (int i = 0; i < v.nsetup; ++i) feedLine(c, v.setup[i], r, got);
    feedLine(c, v.line, r, got);
    if (v.reply == nullptr) {
      CHECK_FALSE(got);
    } else {
      REQUIRE(got);
      std::string s = fmt(r);
      INFO("reply: " << s);
      CHECK(std::regex_match(s, std::regex(v.reply)));
    }
    if (v.hasTarget) CHECK(c.panTarget() == doctest::Approx(v.target));
    if (v.hasTilt) CHECK(c.tiltTarget() == doctest::Approx(v.tiltTarget));
    if (v.hasSpeed) CHECK(c.speed() == v.speed);
    if (v.hasGesture) CHECK((c.gesture() ? c.gesture() : '-') == v.gesture);
    if (v.hasQuiet) CHECK(c.quiet() == v.quiet);
  }
}

TEST_CASE("READY on boot") {
  Controller c(false);
  c.begin(0);
  Reply r;
  REQUIRE(c.pollEvent(r));
  CHECK(fmt(r) == "READY oculus-servo 1.0 tilt=0");
  CHECK_FALSE(c.pollEvent(r));
  Controller t(true);
  t.begin(0);
  REQUIRE(t.pollEvent(r));
  CHECK(fmt(r) == "READY oculus-servo 1.0 tilt=1");
}
