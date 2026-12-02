// Pure line-protocol parser/formatter. No Arduino dependency (C++11).
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "config.h"

namespace oculus {

enum CmdType : uint8_t {
  CMD_NONE = 0, CMD_A, CMD_T, CMD_S, CMD_C, CMD_N, CMD_H, CMD_L, CMD_X, CMD_P, CMD_Q, CMD_V
};

enum ParseResult : uint8_t {
  PR_OK = 0,
  PR_EMPTY,    // blank line: ignore silently
  PR_UNKNOWN,  // ERR UNKNOWN
  PR_PARSE,    // ERR PARSE
  PR_RANGE,    // ERR RANGE
  PR_TOOLONG   // ERR TOOLONG
};

struct Command {
  CmdType type = CMD_NONE;
  bool hasValue = false;
  float value = 0;   // degrees for A/T/L
  int32_t num = 0;   // S: deg/s, V: 0/1
};

// Parse one line (no terminator). Surrounding whitespace is trimmed.
ParseResult parseLine(const char* line, Command& out);

// Assembles lines from raw bytes: ignores '\r', bounds the buffer, discards overlong lines.
class LineReader {
 public:
  enum Event : uint8_t { NONE, LINE, TOOLONG };
  Event feed(char c);               // on LINE, text() is valid until the next feed()
  const char* text() const { return buf_; }
 private:
  char buf_[MAX_LINE + 1] = {0};
  uint8_t len_ = 0;
  bool overflow_ = false;
};

enum ReplyKind : uint8_t {
  R_NONE = 0,
  R_OK_A, R_OK_T, R_OK_S, R_OK_C, R_OK_N, R_OK_H, R_OK_L, R_OK_X, R_OK_P, R_OK_Q, R_OK_V,
  R_ERR, R_EV_DONE, R_EV_WATCHDOG, R_READY
};

enum ErrCode : uint8_t { E_UNKNOWN = 0, E_PARSE, E_RANGE, E_TOOLONG, E_NOTILT };

struct Reply {
  ReplyKind kind = R_NONE;
  float value = 0;       // A/T/L/X: degrees; Q: pan position
  float target = 0;      // Q: pan target
  float tilt = 0;        // Q: tilt position (valid if hasTilt)
  int32_t num = 0;       // S/V: value; N/H: duration ms; Q: speed
  bool clamped = false;  // A/T: value was clamped
  bool hasTilt = false;  // P/READY/Q
  bool moving = false;   // Q
  char gesture = 0;      // Q: 'N'/'H'/0; EV DONE: 'N'/'H'
  ErrCode err = E_UNKNOWN;
};

// Format without trailing newline. Returns length, or -1 if the buffer is too small.
int formatReply(const Reply& r, char* buf, size_t n);

}  // namespace oculus
