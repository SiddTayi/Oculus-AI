#include "protocol.h"

namespace oculus {

namespace {

bool isSpace(char c) { return c == ' ' || c == '\t'; }

// Decimal, optional sign, up to 4 integer digits, optionally one decimal place. Whole string must match.
bool parseTenths(const char* s, const char* end, int32_t& tenths) {
  bool neg = false;
  if (s < end && (*s == '+' || *s == '-')) { neg = (*s == '-'); ++s; }
  int digits = 0;
  int32_t v = 0;
  while (s < end && *s >= '0' && *s <= '9') {
    v = v * 10 + (*s - '0');
    ++s;
    if (++digits > 4) return false;
  }
  if (digits == 0) return false;
  v *= 10;
  if (s < end && *s == '.') {
    ++s;
    if (s >= end || *s < '0' || *s > '9') return false;
    v += *s - '0';
    ++s;
  }
  if (s != end) return false;
  tenths = neg ? -v : v;
  return true;
}

struct Out {
  char* b;
  size_t n;
  size_t len;
  bool ok;
  void ch(char c) {
    if (len + 1 < n) b[len++] = c; else ok = false;
  }
  void str(const char* s) { while (*s) ch(*s++); }
  void integer(int32_t v) {
    char t[12];
    int k = 0;
    bool neg = v < 0;
    uint32_t u = neg ? (uint32_t)(-(int64_t)v) : (uint32_t)v;
    do { t[k++] = (char)('0' + u % 10); u /= 10; } while (u);
    if (neg) ch('-');
    while (k) ch(t[--k]);
  }
  // 1 decimal place without printf float support (AVR snprintf has none).
  void tenths(float v) {
    int32_t t = (int32_t)(v * 10.0f + (v >= 0 ? 0.5f : -0.5f));
    if (t < 0) { ch('-'); t = -t; }
    integer(t / 10);
    ch('.');
    ch((char)('0' + t % 10));
  }
};

const char* errName(ErrCode e) {
  switch (e) {
    case E_UNKNOWN: return "UNKNOWN";
    case E_PARSE: return "PARSE";
    case E_RANGE: return "RANGE";
    case E_TOOLONG: return "TOOLONG";
    case E_NOTILT: return "NOTILT";
  }
  return "PARSE";
}

}  // namespace

ParseResult parseLine(const char* line, Command& out) {
  out = Command();
  size_t len = 0;
  while (line[len]) ++len;
  if (len > MAX_LINE) return PR_TOOLONG;
  const char* s = line;
  const char* end = line + len;
  while (s < end && (isSpace(*s) || *s == '\r')) ++s;
  while (end > s && (isSpace(end[-1]) || end[-1] == '\r')) --end;
  if (s == end) return PR_EMPTY;

  char c = *s++;
  const char* arg = s;
  bool hasArg = arg < end;

  switch (c) {
    case 'A': case 'T': case 'L': {
      out.type = (c == 'A') ? CMD_A : (c == 'T') ? CMD_T : CMD_L;
      if (!hasArg) return (c == 'L') ? PR_OK : PR_PARSE;
      int32_t t;
      if (!parseTenths(arg, end, t)) return PR_PARSE;
      out.hasValue = true;
      out.value = (float)t / 10.0f;
      return PR_OK;
    }
    case 'S': {
      out.type = CMD_S;
      int32_t t;
      if (!hasArg || !parseTenths(arg, end, t) || t % 10 != 0) return PR_PARSE;
      int32_t v = t / 10;
      if (v < 1 || v > (int32_t)MAX_SPEED) return PR_RANGE;
      out.num = v;
      out.hasValue = true;
      return PR_OK;
    }
    case 'V': {
      out.type = CMD_V;
      int32_t t;
      if (!hasArg || !parseTenths(arg, end, t) || t % 10 != 0) return PR_PARSE;
      if (t != 0 && t != 10) return PR_RANGE;
      out.num = t / 10;
      out.hasValue = true;
      return PR_OK;
    }
    case 'C': out.type = CMD_C; break;
    case 'N': out.type = CMD_N; break;
    case 'H': out.type = CMD_H; break;
    case 'X': out.type = CMD_X; break;
    case 'P': out.type = CMD_P; break;
    case 'Q': out.type = CMD_Q; break;
    default: return PR_UNKNOWN;
  }
  return hasArg ? PR_PARSE : PR_OK;  // argument-less commands reject trailing junk
}

LineReader::Event LineReader::feed(char c) {
  if (c == '\r') return NONE;
  if (c == '\n') {
    bool over = overflow_;
    buf_[len_] = 0;
    len_ = 0;
    overflow_ = false;
    return over ? TOOLONG : LINE;
  }
  if (overflow_) return NONE;
  if (len_ >= MAX_LINE) { overflow_ = true; return NONE; }
  buf_[len_++] = c;
  return NONE;
}

int formatReply(const Reply& r, char* buf, size_t n) {
  if (n == 0) return -1;
  Out o{buf, n, 0, true};
  switch (r.kind) {
    case R_NONE: break;
    case R_OK_A: case R_OK_T:
      o.str(r.kind == R_OK_A ? "OK A " : "OK T ");
      o.tenths(r.value);
      if (r.clamped) o.str(" CLAMP");
      break;
    case R_OK_S: o.str("OK S "); o.integer(r.num); break;
    case R_OK_C: o.str("OK C"); break;
    case R_OK_N: o.str("OK N "); o.integer(r.num); break;
    case R_OK_H: o.str("OK H "); o.integer(r.num); break;
    case R_OK_L: o.str("OK L "); o.tenths(r.value); break;
    case R_OK_X: o.str("OK X "); o.tenths(r.value); break;
    case R_OK_P:
      o.str("OK P " FW_NAME " " FW_VERSION " tilt="); o.ch(r.hasTilt ? '1' : '0');
      break;
    case R_OK_Q:
      o.str("OK Q pan="); o.tenths(r.value);
      o.str(" target="); o.tenths(r.target);
      o.str(" tilt=");
      if (r.hasTilt) o.tenths(r.tilt); else o.ch('-');
      o.str(" speed="); o.integer(r.num);
      o.str(" moving="); o.ch(r.moving ? '1' : '0');
      o.str(" gesture="); o.ch(r.gesture ? r.gesture : '-');
      break;
    case R_OK_V: o.str("OK V "); o.integer(r.num); break;
    case R_ERR: o.str("ERR "); o.str(errName(r.err)); break;
    case R_EV_DONE: o.str("EV DONE "); o.ch(r.gesture); break;
    case R_EV_WATCHDOG: o.str("EV WATCHDOG"); break;
    case R_READY:
      o.str("READY " FW_NAME " " FW_VERSION " tilt="); o.ch(r.hasTilt ? '1' : '0');
      break;
  }
  if (!o.ok) return -1;
  o.b[o.len] = 0;
  return (int)o.len;
}

}  // namespace oculus
