"""A simulated Alpha-AN on a virtual clock, for the reconnect tests of the CCR
programs: sessions, time limits, restarts, late answers. No waiting, no window."""

VI_ERROR_TMO = -1073807339
STATUS_RESULT_VALID = 2
ZG4_INTERFACE_CODE = 5
START_SETTINGS = {"ZREFMODE": "-3", "ZLLCOR": "1", "ZSLCAL": "1", "FRS": "2", "DRS": "0 0", "ACV": "1", "MTM": "0.5"}


class SimVisaErr(Exception):
    def __init__(self, code, msg=""):
        super().__init__(f"VISA error {code}: {msg}")
        self.error_code = code


class SimClock:
    """Virtual clock for deterministic, zero-real-sleep reconnect timing tests."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(0.0, float(seconds))


class ClockStopEvent:
    """threading.Event stand-in whose wait() advances SimClock without sleeping."""

    def __init__(self, clock, on_wait=None):
        self._clock = clock
        self._set = False
        self._on_wait = on_wait
        self.waits = []

    def is_set(self):
        return self._set

    def set(self):
        self._set = True

    def clear(self):
        self._set = False

    def wait(self, timeout=None):
        if self._set:
            return True
        dt = max(0.0, float(timeout or 0.0))
        self.waits.append(dt)
        self._clock.now += dt
        if self._on_wait is not None:
            self._on_wait(dt)
        return self._set


class SimAlphaDevice:
    """Physical Alpha-AN + ZG4 state that outlives individual VISA sessions."""

    def __init__(self, clock, rst_delay_s=0.0):
        self.clock = clock
        self.rst_delay_s = float(rst_delay_s)
        self.mode = "NONE"
        self.settings = {}
        self.freq = 1000.0
        self.dead = False
        self.rebooting_until = 0.0
        self.opens = 0
        self.rst_count = 0
        self.ifc_calls = []
        self.log = []
        self.sessions = []
        self.on_command = None      # optional hook(session, cmd) -> override / raise
        self.points = []            # (frequency, settings) of every point it gave
        self.mbk_delay_s = 0.0
        self.unread = []            # answers that came after a timeout, oldest first

    def power_cycle(self, mode="IMP"):
        """Restart: a running point is lost, and the settings of a reset hold
        (Alpha-A manual: MODE=IMP and ACV=0; "NONE" is the worse guess)."""
        self.mode = mode
        self.settings = {"ACV": "0"}
        for s in self.sessions:
            s._srq_ready = False


REAL_IDN = ("ALPHA Analyzer, Novocontrol Technologies, "
            "6.25_200_40_284_ANB_16012009_G2")
REPLY_END = "\x00\r"        # after every reply of the lab Alpha (28 Dec 2026)


class SimAlphaSession:
    def __init__(self, dev, sid):
        self.dev = dev
        self.sid = sid
        self.timeout = 60000
        self.read_termination = ""
        self.write_termination = ""
        self.send_end = True
        self.closed = False
        self.broken = False
        self._srq_ready = False
        self.timeouts_seen = []

    def _check_alive(self, cmd):
        if self.closed or self.broken:
            raise OSError(f"VI_ERROR_CONN_LOST on session {self.sid}: {cmd}")
        if self.dev.dead or (cmd == "*IDN?" and self.dev.clock.now < self.dev.rebooting_until):
            self.timeouts_seen.append((cmd, self.timeout))
            self.dev.clock.now += (self.timeout or 0) / 1000.0
            raise SimVisaErr(VI_ERROR_TMO, cmd)

    def write(self, cmd):
        self._check_alive(cmd)
        self.dev.log.append((self.sid, cmd))
        if self.dev.on_command is not None:
            self.dev.on_command(self, cmd)
        if cmd == "*RST":
            self.dev.rst_count += 1
            self.dev.power_cycle()
            if self.dev.rst_delay_s > 0:
                self.dev.rebooting_until = self.dev.clock.now + self.dev.rst_delay_s
        elif cmd == "MST":
            self.point_timeout = self.timeout
            self._srq_ready = not getattr(self, "_lost_point", False)

    def query(self, cmd):
        """An answer that was not read in time is what the next query gets. (Worse
        than the lab Alpha, where the next command overwrote it, 28 Dec 2026.)"""
        self._check_alive(cmd)
        reply = self._reply(cmd)
        if cmd == "MBK" and self.dev.mbk_delay_s * 1000 > self.timeout:
            self.dev.clock.now += self.timeout / 1000.0
            self.dev.unread.append(reply)
            raise SimVisaErr(VI_ERROR_TMO, cmd)
        if self.dev.unread:
            self.dev.unread.append(reply)
            reply = self.dev.unread.pop(0)
        return reply + REPLY_END

    def _reply(self, cmd):
        self.dev.log.append((self.sid, cmd))
        if self.dev.on_command is not None:
            override = self.dev.on_command(self, cmd)
            if self.broken:
                raise OSError(f"VI_ERROR_CONN_LOST on session {self.sid}: no answer to {cmd}")
            if override is not None:
                return override
        if cmd == "*IDN?":
            return REAL_IDN
        if cmd == "INTTYP?":
            return f"INTTYP={ZG4_INTERFACE_CODE} 12345"
        if cmd == "MODE=IMP":
            self.dev.mode = "IMP"
            return "OK"
        if cmd == "MBK":
            self._srq_ready = False
            return "OK"
        if cmd == "ZTSTAT?":
            return "ZTSTAT=1 1"
        if cmd == "ACV?":                     # three decimals (bench, 28 Dec 2026)
            return f"ACV={float(self.dev.settings.get('ACV', 0)):.3f}"
        if "=" in cmd:
            if self.dev.mode != "IMP":
                return "IM"
            key, val = cmd.split("=", 1)
            if key == "GFR":
                self.dev.freq = float(val)
            else:
                self.dev.settings[key] = val
            return "OK"
        if cmd == "ZRE?":
            if self.dev.mode != "IMP":
                return "IM"
            self._srq_ready = False
            import math
            omega = 2.0 * math.pi * self.dev.freq
            R, X = 1e6, -1.0 / (omega * 1e-11)
            self.dev.points.append((self.dev.freq, dict(self.dev.settings)))
            return f"ZRE={R:.6e} {X:.6e} {self.dev.freq:.6e} {STATUS_RESULT_VALID} 1"
        return "UC"

    def read_stb(self):
        self._check_alive("read_stb")
        return 0x01 if self._srq_ready else 0x00

    def wait_for_srq(self, ms):
        if self.closed or self.broken:
            raise OSError(f"VI_ERROR_CONN_LOST wait_for_srq on session {self.sid}")
        if self.dev.dead or not self._srq_ready:
            self.dev.clock.now += ms / 1000.0
            raise SimVisaErr(VI_ERROR_TMO, "wait_for_srq")

    def clear(self):
        self._check_alive("<clear>")
        self.dev.unread.clear()
        self.dev.log.append((self.sid, "<clear>"))

    def close(self):
        self.closed = True


class SimAlphaRM:
    def __init__(self, dev):
        self.dev = dev

    def open_resource(self, addr):
        if "INTFC" in addr:
            self.dev.ifc_calls.append(addr)
            raise AssertionError(f"Unexpected GPIB IFC opened: {addr}")
        self.dev.opens += 1
        s = SimAlphaSession(self.dev, self.dev.opens)
        self.dev.sessions.append(s)
        return s


def nth(word, n, action):
    """on_command hook: action(session) at the n-th command starting with word."""
    seen = [0]

    def hook(sess, cmd):
        if cmd.startswith(word):
            seen[0] += 1
            if seen[0] == n:
                action(sess)
    return hook


def restart_loses_the_point(dev):
    """MST sets the SRQ after the hook has run: a restart in that MST clears it."""
    hook = dev.on_command

    def wrapped(sess, cmd):
        before = dev.settings
        out = hook(sess, cmd)
        sess._lost_point = cmd == "MST" and dev.settings is not before
        return out
    dev.on_command = wrapped
