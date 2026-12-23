"""Tests for the standalone Cryocon 34 diagnostics console (17 Sep 2026):

    pica/cryocon/Diagnostics_CC34_GUI.py

It is the read-only tool that asks the instrument what it really does,
instead of trusting a manual written for a different model in the same
family. Its whole value rests on two properties, so both are pinned here:

  1. It WRITES NOTHING. It is meant to be run against a controller that
     is driving a live experiment; one stray write makes it unusable for
     its own purpose.
  2. A probe that is not answered is a RESULT, not a crash. A Cryo-con
     does not reject an unknown command with an error string - it does
     not answer at all - so every probe that matters may time out.

Also covered: the sensor-table sweep (what sensor types the controller
supports and which user curves are loaded), the deep measurement
sections, the Tk threading contract, and the Diagnostic Tools wiring in
both launchers.

No hardware. Runnable as plain Python as well as under pytest:
    python tests/test_cryocon_diagnostics.py
"""

import importlib.util
import inspect
import os
import queue
import re
import sys
import threading

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

import matplotlib                                             # noqa: E402
matplotlib.use("Agg")

MODULE_PATH = os.path.join(project_root, "pica", "cryocon",
                           "Diagnostics_CC34_GUI.py")


def _load(alias, path):
    spec = importlib.util.spec_from_file_location(alias, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


diag = _load("cc34_diagnostics_module", MODULE_PATH)
SOURCE = open(MODULE_PATH, encoding="utf-8").read()


# ===========================================================================
# A Model 34 that answers only what its own manual documents
# ===========================================================================

class FakeVisaTimeout(IOError):
    """A Cryo-con does not answer a command it does not know."""

    def __init__(self, command=""):
        super().__init__(
            "VI_ERROR_TMO (-1073807339): Timeout expired before operation "
            f"completed. ({command!r})")


DOCUMENTED = (
    "*IDN?", "*OPC?", "*ESR?", "*ESE?",
    "INPUT", "INP",
    "LOOP", "CONTROL?", "STOP",
    "SYSTEM:", "SYST:",
    "OVERTEMP:", "RELAYS?", "STATS:", "PIDTABLE", "HEATER:",
)
# ... except these, which are in NO Model 34 or 24C manual.
UNDOCUMENTED_SUFFIXES = ("OUTPWR?", "MAXPWR?", "MAXSET?",
                         "SENPR?", "ISENIX?", "USENIX?")

# A Master Sensor Table shaped like the one the lab's Rev 3.03A reports:
# the factory block at 0-14 and the twelve user slots at 15-26. That
# matches NEITHER of the two contradictory tables in the manual's
# Appendix A, which is the point of sweeping it off the instrument.
FACTORY_BLOCK = [
    ("None", "SNONE"), ("Cryocon S700", "SIDIODE"),
    ("LS DT-670", "SIDIODE"), ("LS DT-470", "SIDIODE"),
    ("SI 410 Diode", "SIDIODE"), ("Pt100 385", "R625R1MA"),
    ("Pt1K 385", "R2K100UA"), ("Pt10K 385", "R16K10UA"),
    ("RuOx 1K Ohm", "R2K100UA"), ("RuOx 2K Ohm", "R8K10UA"),
    ("TC type K", "TC80"), ("TC type E", "TC80"),
    ("TC type T", "TC40"), ("AuFe 0.07%", "TC40"),
    ("Reserved", "SNONE"),
]
USER_SLOT_FIRST = 15
USER_SLOT_NAMES = [f"User Sensor {n}" for n in
                   list("123456789") + ["A", "B", "C"]]


def _sensor_table(loaded=None):
    table = {ix: (name, stype, "1.000000")
             for ix, (name, stype) in enumerate(FACTORY_BLOCK)}
    for offset, name in enumerate(USER_SLOT_NAMES):
        table[USER_SLOT_FIRST + offset] = (name, "SNONE", "1.000000")
    for index, entry in (loaded or {}).items():
        table[index] = entry
    return table


class FakeCryoconResource:
    """The VISA resource underneath CryoconLink.

    `readings` is cycled through, so a survey can be given a drifting or
    a dead-still thermometer. `strict_syntax` refuses anything that is
    not the exact spelling PICA sends, which is how the syntax-tolerance
    section is exercised both ways.
    """

    def __init__(self, accepts_undocumented=(), fault_channels=("D",),
                 sensor_table=None, senix=None, distc="2", dres="FULL",
                 units=None, readings=None, strict_syntax=False):
        self.accepts = tuple(accepts_undocumented)
        self.fault_channels = tuple(fault_channels)
        self.sensor_table = (_sensor_table() if sensor_table is None
                             else sensor_table)
        self.senix = senix or {"A": "17", "B": "3", "C": "1", "D": "0"}
        self.distc = distc
        self.dres = dres
        self.units = units or {ch: "K" for ch in "ABCD"}
        self.readings = list(readings or ["77.3500K"])
        self.strict_syntax = strict_syntax
        self._reading_index = 0
        self.queries = []
        self.writes = []
        self.timeout = diag.CRYOCON_TIMEOUT_MS
        self.closed = False

    # -- helpers --

    def _next_reading(self):
        value = self.readings[self._reading_index % len(self.readings)]
        self._reading_index += 1
        return value

    def _sentype(self, cmd):
        match = re.match(r"SENTYPE\s*\??\s*(\d+)\s*(?::(\w+)\?)?$", cmd)
        if not match:
            return None
        entry = self.sensor_table.get(int(match.group(1)))
        if entry is None:
            raise FakeVisaTimeout(cmd)       # past the end of the table
        field = (match.group(2) or "NAME").upper()
        return {"NAME": entry[0], "TYPE": entry[1],
                "MULTIPLY": entry[2]}.get(field, entry[0])

    def _known(self, cmd):
        if any(cmd.endswith(s) for s in UNDOCUMENTED_SUFFIXES):
            return any(cmd.endswith(a) for a in self.accepts)
        return any(cmd.startswith(d) for d in DOCUMENTED)

    # -- bus --

    def query(self, command):
        raw = command
        cmd = command.strip()
        self.queries.append(raw)
        if self.strict_syntax and raw not in ("INPUT? A", "INPUT? B",
                                              "INPUT? C", "INPUT? D"):
            if raw.startswith("INPUT?") or raw.upper().startswith("INP"):
                if raw != cmd or raw != cmd.upper() or "?A" in raw.upper():
                    raise FakeVisaTimeout(raw)
        if cmd.startswith("SENTYPE"):
            reply = self._sentype(cmd)
            if reply is not None:
                return reply
        if not self._known(cmd):
            raise FakeVisaTimeout(cmd)
        if cmd == "*IDN?":
            return "Cryocon Model 34, Rev 3.03A"
        if cmd == "*OPC?":
            return "1"
        if cmd in ("*ESR?", "*ESE?"):
            return "0"
        if cmd == "SYSTEM:DISTC?":
            return self.distc
        if cmd == "SYSTEM:DRES?":
            return self.dres
        if cmd == "SYSTEM:ERROR?":
            return "0"
        units = re.match(r"INP(?:UT)? ([A-D]):UNITS?\?$", cmd)
        if units:
            return self.units.get(units.group(1), "K")
        senix = re.match(r"INPUT ([A-D]):SENIX\?$", cmd)
        if senix:
            return self.senix.get(senix.group(1), "0")
        if cmd.endswith(":UNITS?") or cmd.endswith(":UNIT?"):
            return "K"
        if "HTRREAD?" in cmd or "HTRR?" in cmd:
            return "22%"
        if (cmd.upper().startswith("INPUT?")
                or cmd.upper().startswith("INP?")
                or ":TEMPER?" in cmd.upper() or ":TEMP?" in cmd.upper()):
            channel = cmd.replace(";UNIT?", "").strip().split()[-1]
            channel = channel.split(":")[0].upper().lstrip("CH") or "A"
            if channel in self.fault_channels:
                return "-------"
            return self._next_reading()
        return "0"

    def write(self, command):
        # Nothing in this program may reach here. Recorded rather than
        # raised so a test can name the offending command.
        self.writes.append(command.strip())

    def clear(self):
        pass

    def close(self):
        self.closed = True


def _link(resource):
    """A CryoconLink bound to a fake resource, without opening anything."""
    link = object.__new__(diag.CryoconLink)
    link.address = "GPIB0::23::INSTR"
    link.timeout_ms = diag.CRYOCON_TIMEOUT_MS
    link.instrument = resource
    link.idn = "Cryocon Model 34, Rev 3.03A"
    link._log = lambda msg: None
    link._last_io = 0.0
    link.rm = None
    return link


def _run(resource, deep=(), stop=None, shrink=True):
    """Run the survey against a fake and return (lines, rows).

    The pacing gap and the timed sections are real seconds, so they are
    shortened here - the survey's behaviour is what is under test, not
    how long a Rev 3.03A takes to answer.
    """
    link = _link(resource)
    out = queue.Queue()
    stop = stop or threading.Event()
    saved = (diag.time.sleep, diag.CC34_UPDATE_RATE_SECONDS,
             diag.CC34_SOAK_QUERIES, diag.CC34_NOISE_SAMPLES)
    if shrink:
        diag.time.sleep = lambda *_a, **_k: None
        diag.CC34_UPDATE_RATE_SECONDS = 0.05
        diag.CC34_SOAK_QUERIES = 12
    try:
        diag.CryoconSurvey(link, out, stop, deep).run()
    finally:
        (diag.time.sleep, diag.CC34_UPDATE_RATE_SECONDS,
         diag.CC34_SOAK_QUERIES, diag.CC34_NOISE_SAMPLES) = saved
    lines, rows = [], None
    while True:
        try:
            item = out.get_nowait()
        except queue.Empty:
            break
        if item[0] == "line":
            lines.append(item[1])
        elif item[0] == "done":
            rows = item[1]
    return lines, rows


ALL_DEEP = tuple(key for key, _label, _cost, _default
                 in diag.CC34_DEEP_SECTIONS)


# ===========================================================================
# 1. It writes nothing
# ===========================================================================

def test_the_survey_never_writes_to_the_instrument():
    resource = FakeCryoconResource()
    _run(resource, deep=ALL_DEEP)
    assert resource.writes == [], resource.writes


def test_the_link_class_has_no_write_method_at_all():
    """A write path that exists is a write path that can be called by
    mistake."""
    assert not hasattr(diag.CryoconLink, "write")
    assert ".write(" not in inspect.getsource(diag.CryoconSurvey)


def test_every_probe_in_the_tables_is_a_query():
    commands = [p[1] for p in diag.CC34_PROBES]
    commands += [t for t, _st, _n in diag.CC34_CHANNEL_PROBES]
    commands += [v for v, _n in diag.CC34_SYNTAX_VARIANTS]
    commands.append(diag.CC34_BURST_COMMAND)
    for command in commands:
        assert "?" in command, f"{command!r} is not a query"


def test_no_dangerous_mnemonic_is_anywhere_in_the_probe_tables():
    """*RST is a ~15 s hardware reset on a Cryo-con; STOP drops the
    heaters; CONTROL engages the loops; NVSAVE burns flash."""
    for _group, command, _st, _note in diag.CC34_PROBES:
        assert command.strip() not in ("CONTROL", "STOP", "*RST", "*CLS")
    text = repr(diag.CC34_PROBES) + repr(diag.CC34_CHANNEL_PROBES)
    for banned in ("*RST", "*CLS", "NVSAVE", "CALCUR "):
        assert banned not in text, banned


# ===========================================================================
# 1b. The Advanced STOP test - the ONE thing in this program that writes
# ===========================================================================
#
# STOP is the 400 K safety kill in the passive dielectric scan. It returns
# nothing, so it cannot be tested by its reply - only by sending it and
# reading the loop state either side. That is a write, so it lives behind
# its own button, its own acknowledgement checkbox and a typed confirmation,
# and it can send nothing outside CC34_ALLOWED_WRITES.
#
# The survey's read-only guarantee above is unchanged and still tested: what
# follows is about keeping this one exception narrow and honest.

class StopTestResource(FakeCryoconResource):
    """A controller whose loop state actually responds to STOP.

    `stop_works` False models the feared case: STOP is accepted on the bus
    and changes nothing, which is exactly what would make the 400 K kill
    switch a decoration.
    """

    def __init__(self, engaged=True, stop_works=True, ignores=(), **kwargs):
        super().__init__(**kwargs)
        self.engaged = engaged
        self.stop_works = stop_works
        # Commands the unit drops without a word, as the real one does.
        self.ignores = tuple(ignores)
        self.heated = []            # every moment a loop could have heated
        # As the lab unit was found on 25 Sep 2026. TYPE is a setting, not
        # a state: it read RAMPT while SYSTEM:LOOP? read OFF.
        self.settings = {
            "HEATER:TYPE": "RAMPT", "HEATER:SETPT": "330.000000",
            "HEATER:RANGE": "5.0W", "HEATER:PMANUAL": "100",
            "HEATER:PGAIN": "0.500000", "HEATER:IGAIN": "1.000000",
            "HEATER:DGAIN": "1.000000", "HEATER:RATE": "1.000000",
            "HEATER:LOAD": "50",
            "AOUT:TYPE": "RAMPP", "AOUT:SETPT": "100.000000"}
        self.found = dict(self.settings)

    def _state(self, command):
        if command == "SYSTEM:LOOP?":
            return "ON" if self.engaged else "OFF"
        if command == "HEATER:OUTPWR?":
            return "12" if self.engaged else "0"
        value = self.settings.get(command.rstrip("?"))
        if value is not None and command.endswith("SETPT?"):
            return value + "K"
        return value

    def _note_heating(self, command):
        one, two = self.settings["HEATER:TYPE"], self.settings["AOUT:TYPE"]
        if not self.engaged:
            return
        if one.upper() not in ("OFF", "MAN") or (
                one.upper() == "MAN"
                and float(self.settings["HEATER:PMANUAL"]) > 0):
            self.heated.append(f"loop 1 after {command}")
        if two.upper() != "OFF":
            self.heated.append(f"loop 2 after {command}")

    def query(self, command):
        cmd = command.strip()
        answer = self._state(cmd)
        if answer is not None:
            self.queries.append(cmd)
            return answer
        return super().query(cmd)

    def write(self, command):
        cmd = command.strip()
        self.writes.append(cmd)
        if any(cmd.startswith(name) for name in self.ignores):
            return
        if cmd == "STOP":
            if self.stop_works:
                self.engaged = False
        elif cmd == "CONTROL":
            self.engaged = True
        else:
            # 'HEATER:RATE 1;TYPE RampP' - the prefix carries over the ';'.
            root, rest = cmd.split(":", 1)
            for part in rest.split(";"):
                key, value = part.split(" ", 1)
                self.settings[f"{root}:{key}"] = value
        self._note_heating(cmd)


def _run_stop_test(resource, arm=False, settings_test=False,
                   stop_after=None):
    """Drive one of the two writing tests against a fake.

    `stop_after` presses Stop as soon as that command has been written."""
    link = diag.CryoconLink.__new__(diag.CryoconLink)
    link.address = "GPIB1::23::INSTR"
    link.idn = "Cryocon Model 34, Rev 3.03A"
    link.instrument = resource
    link.timeout_ms = 3000
    link._last_io = 0.0
    link._log = lambda message: None
    link.rm = None

    out = queue.Queue()
    stop = threading.Event()
    if settings_test:
        test = diag.CryoconSettingsTest(link, out, stop)
    else:
        test = diag.CryoconStopTest(link, out, stop, arm=arm)
    if stop_after:
        original = resource.write

        def write(command):
            original(command)
            if command.strip() == stop_after:
                stop.set()

        resource.write = write
    saved = (diag.CC34_STOP_SETTLE_S, diag.CC34_SETTINGS_SETTLE_S,
             diag.CRYOCON_MIN_GAP_S)
    # no real waiting in a test
    diag.CC34_STOP_SETTLE_S = diag.CC34_SETTINGS_SETTLE_S = 0.0
    diag.CRYOCON_MIN_GAP_S = 0.0
    try:
        test.run()
    finally:
        (diag.CC34_STOP_SETTLE_S, diag.CC34_SETTINGS_SETTLE_S,
         diag.CRYOCON_MIN_GAP_S) = saved
    lines, verdict = [], None
    while True:
        try:
            item = out.get_nowait()
        except queue.Empty:
            break
        if item[0] == "line":
            lines.append(item[1])
        elif item[0] == "done":
            verdict = item[1]
    return lines, verdict, test


def test_the_write_gate_allows_only_the_commands_the_test_needs():
    gate = diag.CryoconWriteGate
    for allowed in ("STOP", "CONTROL", "HEATER:PMANUAL 0", "HEATER:TYPE Man",
                    "HEATER:SETPT 330", "HEATER:RANGE 5.0W",
                    "AOUT:TYPE RAMPP", "AOUT:SETPT 100"):
        assert gate.is_allowed(allowed), allowed


def test_the_write_gate_can_never_send_a_destructive_command():
    """*RST is a ~15 s hardware reset to power-up defaults; NVSAVE burns
    flash; CALCUR overwrites a calibration curve. None of them can leave
    this program even if something calls the gate with one."""
    gate = diag.CryoconWriteGate
    for banned in ("*RST", "*CLS", "SYSTEM:NVSAVE", "CALCUR 15",
                   "INPUT A:SENIX 20", "SENTYPE 15:NAME x", "STOPX",
                   "HEATER:TYPEMan", "OVERTEMP:ENABLE OFF"):
        assert not gate.is_allowed(banned), banned


def test_the_gate_refuses_at_send_time_and_not_just_in_the_predicate():
    class Recorder:
        def __init__(self):
            self.sent = []

        def write_once(self, command):
            self.sent.append(command)

    recorder = Recorder()
    gate = diag.CryoconWriteGate(recorder)
    try:
        gate.send("*RST")
    except ValueError:
        pass
    else:
        raise AssertionError("the gate sent *RST")
    assert recorder.sent == [], recorder.sent
    assert gate.sent == [], gate.sent


def test_the_survey_still_has_no_write_path_of_its_own():
    """The exception must stay in its own class. If CryoconSurvey could
    write, every deep section would become unsafe to run on a live
    experiment, which is the property the whole program rests on."""
    assert ".write(" not in inspect.getsource(diag.CryoconSurvey)
    assert "write_once" not in inspect.getsource(diag.CryoconSurvey)
    assert not hasattr(diag.CryoconLink, "write")


def test_stop_that_works_is_reported_as_working():
    resource = StopTestResource(engaged=True, stop_works=True)
    lines, verdict, _test = _run_stop_test(resource)
    text = chr(10).join(lines)
    assert verdict == "STOP WORKS", verdict
    assert "STOP WORKS on this controller" in text
    assert "STOP" in resource.writes


def test_stop_that_does_nothing_is_reported_as_a_safety_finding():
    """THE case this test was built for. If STOP is accepted and changes
    nothing, the 400 K kill in the passive dielectric scan is not
    protecting anything, and the log has to say so in those words."""
    resource = StopTestResource(engaged=True, stop_works=False)
    lines, verdict, _test = _run_stop_test(resource)
    text = chr(10).join(lines)
    assert verdict == "STOP DID NOTHING", verdict
    assert "THIS IS A SAFETY FINDING" in text
    assert "Temprature_Scan_Passive_CC34_E4980A_GUI.py" in text
    assert "Do not rely on" in text


def test_an_idle_controller_is_reported_inconclusive_not_working():
    """With nothing engaged, STOP changing nothing proves nothing. Calling
    that a pass would be worse than not running the test."""
    resource = StopTestResource(engaged=False, stop_works=True)
    lines, verdict, _test = _run_stop_test(resource)
    text = chr(10).join(lines)
    assert verdict.startswith("INCONCLUSIVE"), verdict
    assert "Arm loop 1 safely first" in text


def test_arming_commands_power_down_before_they_engage():
    """Order matters: PMANUAL 0 must reach the instrument BEFORE the loop is
    engaged, or engaging it could briefly drive the heater at whatever
    manual power was left set - 100% on the lab unit as of 25 Sep 2026."""
    commands = [c for c, _note in diag.CC34_STOP_ARM_COMMANDS]
    assert commands.index("HEATER:PMANUAL 0") < commands.index("CONTROL")
    assert commands.index("HEATER:TYPE Man") < commands.index("CONTROL")
    assert "0" in commands[0], commands[0]


def test_arming_an_idle_controller_gives_stop_something_to_do():
    resource = StopTestResource(engaged=False, stop_works=True)
    lines, verdict, test = _run_stop_test(resource, arm=True)
    assert verdict == "STOP WORKS", (verdict, chr(10).join(lines))
    # Armed at zero power with loop 2 off first, then STOP.
    assert test.gate.sent[:5] == ["HEATER:PMANUAL 0", "HEATER:TYPE Man",
                                  "AOUT:TYPE Off", "CONTROL", "STOP"], \
        test.gate.sent
    assert resource.heated == [], resource.heated
    assert resource.settings == resource.found


def test_control_is_not_sent_when_the_arming_settings_did_not_arrive():
    """The lab unit drops a command it does not take without a word. An
    ignored 'TYPE Man' followed by CONTROL would engage the ramp to 330 K
    it was found with."""
    for ignored in ("HEATER:TYPE Man", "HEATER:PMANUAL 0", "AOUT:TYPE Off"):
        resource = StopTestResource(engaged=False, ignores=(ignored,))
        lines, verdict, test = _run_stop_test(resource, arm=True)
        assert verdict == "INCONCLUSIVE - arming failed", (ignored, verdict)
        assert "CONTROL" not in test.gate.sent, ignored
        assert "CONTROL was not sent" in chr(10).join(lines), ignored
        assert resource.heated == [], (ignored, resource.heated)
        assert resource.settings == resource.found, ignored


def test_nothing_is_restored_into_a_loop_that_stop_did_not_disengage():
    """Putting RAMPT and 330 K back into an engaged loop starts it heating."""
    resource = StopTestResource(engaged=False, stop_works=False)
    lines, verdict, test = _run_stop_test(resource, arm=True)
    text = chr(10).join(lines)
    assert verdict == "STOP DID NOTHING", verdict
    assert resource.heated == [], resource.heated
    assert "HEATER:TYPE RAMPT" not in test.gate.sent, test.gate.sent
    assert resource.settings["HEATER:TYPE"] == "Man"
    assert "PRESS Stop ON THE CRYOCON" in text


def test_pressing_stop_half_way_leaves_nothing_engaged():
    for command in ("HEATER:PMANUAL 0", "HEATER:TYPE Man", "AOUT:TYPE Off",
                    "CONTROL"):
        resource = StopTestResource(engaged=False)
        _run_stop_test(resource, arm=True, stop_after=command)
        assert resource.engaged is False, command
        assert resource.heated == [], (command, resource.heated)
        assert resource.settings == resource.found, command


def test_a_fault_half_way_still_cleans_up():
    resource = StopTestResource(engaged=False)
    original = diag.CryoconStopTest._looks_engaged

    def boom(state):
        if resource.engaged:
            raise RuntimeError("cable pulled")
        return original(state)

    diag.CryoconStopTest._looks_engaged = staticmethod(boom)
    try:
        _lines, verdict, _test = _run_stop_test(resource, arm=True)
    finally:
        diag.CryoconStopTest._looks_engaged = staticmethod(original)
    assert verdict == "ABORTED", verdict
    assert resource.engaged is False
    assert resource.settings == resource.found


def test_a_setting_that_did_not_go_back_is_named():
    resource = StopTestResource(engaged=False, ignores=("HEATER:TYPE RAMPT",))
    lines, _verdict, _test = _run_stop_test(resource, arm=True)
    text = chr(10).join(lines)
    assert "NOT RESTORED - set these on the front panel" in text
    assert "HEATER:TYPE RAMPT   (reads back 'Man')" in text


# -- the settings test --

def test_the_settings_test_reports_every_setting_and_puts_them_back():
    resource = StopTestResource(engaged=False)
    lines, verdict, test = _run_stop_test(resource, settings_test=True)
    assert verdict == "ALL SETTINGS ARRIVE", (verdict, chr(10).join(lines))
    assert resource.settings == resource.found
    assert resource.heated == []
    assert "CONTROL" not in test.gate.sent


def test_the_settings_test_writes_nothing_unless_the_loops_read_off():
    for resource in (StopTestResource(engaged=True),
                     NoLoopsAtAllResource()):
        if isinstance(resource, NoLoopsAtAllResource):
            resource.query = lambda _cmd: (_ for _ in ()).throw(
                FakeVisaTimeout("dead bus"))
        _lines, verdict, _test = _run_stop_test(resource, settings_test=True)
        assert verdict == "NOT RUN - the loops are not off", verdict
        assert resource.writes == [], resource.writes


def test_a_setting_the_unit_ignores_is_named():
    resource = StopTestResource(engaged=False, ignores=("HEATER:RANGE 0",))
    lines, verdict, _test = _run_stop_test(resource, settings_test=True)
    assert verdict == "1 SETTING(S) DID NOT ARRIVE", verdict
    assert "cannot set them: heater range." in chr(10).join(lines)
    assert resource.settings == resource.found


def test_a_settings_write_that_engages_the_loops_is_stopped_at_once():
    class Surprise(StopTestResource):
        def write(self, command):
            super().write(command)
            if command.startswith("HEATER:PGAIN 1.5"):
                self.engaged = True

    resource = Surprise(engaged=False)
    _lines, verdict, _test = _run_stop_test(resource, settings_test=True)
    assert verdict.startswith("UNSAFE"), verdict
    assert resource.engaged is False
    assert resource.settings == resource.found


def test_pressing_stop_in_the_settings_test_restores_everything():
    resource = StopTestResource(engaged=False)
    probe = StopTestResource(engaged=False)
    _l, _v, dry = _run_stop_test(probe, settings_test=True)
    for command in dry.gate.sent[:9]:
        resource = StopTestResource(engaged=False)
        _run_stop_test(resource, settings_test=True, stop_after=command)
        assert resource.settings == resource.found, command


def test_the_settings_test_sends_what_direct_control_sends():
    """Combined commands included, or it would prove the wrong thing."""
    path = os.path.join(project_root, "pica", "cryocon",
                        "T_Control_CC34_DirectControl_GUI.py")
    source = open(path, encoding="utf-8").read()
    for shape in (":PGAIN {p};IGAIN {i};DGAIN {d}", ":TYPE PID;SETPT {value}",
                  ":RATE {rate_per_min};TYPE RampP;SETPT {value}"):
        assert shape in source, shape
    _lines, _verdict, test = _run_stop_test(
        StopTestResource(engaged=False), settings_test=True)
    combined = [c for c in test.gate.sent if ";" in c]
    assert len(combined) == 3, combined


def test_only_the_three_known_combined_commands_can_be_chained():
    gate = diag.CryoconWriteGate
    assert gate.is_allowed("HEATER:PGAIN 1.5;IGAIN 2.0;DGAIN 2.0")
    for banned in ("HEATER:TYPE Man;*RST", "HEATER:PGAIN 1;IGAIN 2;DGAIN 3;"
                   "TYPE PID", "STOP;CONTROL", "HEATER:TYPE PID;SETPT 1e9;X",
                   "HEATER:TYPE PID;SETPT nan", "HEATER:TYPE PID;SETPT 5\n"):
        assert not gate.is_allowed(banned), banned


# -- what is verified, what is not --

def test_the_checklist_says_what_is_still_open():
    states = {state for state, _what, _how in diag.CC34_VERIFICATION}
    assert states == {"VERIFIED", "TEST HERE", "BY HAND"}
    text = chr(10).join(diag.verification_lines())
    for _state, what, _how in diag.CC34_VERIFICATION:
        assert what in text, what
    # Nothing may call STOP or the loop writes verified before a lab run.
    for state, what, _how in diag.CC34_VERIFICATION:
        if "STOP disengages" in what or "settings arrive" in what:
            assert state != "VERIFIED", what
    lines, _rows = _run(FakeCryoconResource())
    assert "CHECKLIST" in chr(10).join(lines)


def test_an_input_that_comes_and_goes_is_reported():
    resource = FakeCryoconResource(
        fault_channels=(), readings=["77.35"] * 40 + ["-------"] * 4)
    lines, _rows = _run(resource, deep=("dropouts",))
    text = chr(10).join(lines)
    assert "reading -> no reading" in text and "no reading -> reading" in text
    assert resource.writes == []


def test_a_reading_above_the_over_temperature_trip_is_pointed_out():
    class Tripped(FakeCryoconResource):
        def query(self, command):
            answer = {"OVERTEMP:ENABLE?": "ON", "OVERTEMP:SOURCE?": "CHA",
                      "OVERTEMP:TEMP?": "310.000000"}.get(command.strip())
            return answer or super().query(command)

    lines, _rows = _run(Tripped(readings=["316.680847"]))
    assert "ALREADY ABOVE THE TRIP" in chr(10).join(lines)
    lines, _rows = _run(Tripped(readings=["77.35"]))
    assert "ALREADY ABOVE THE TRIP" not in chr(10).join(lines)
    lines, _rows = _run(Tripped(fault_channels=("A", "D")))
    assert "INPUT A HAS NO VALID READING" in chr(10).join(lines)


def test_an_armed_run_compares_against_the_armed_state_not_the_start():
    """Arming engages the loop and STOP disengages it, so before/after are
    identical. Comparing those would print "Not one state probe changed"
    directly under a verdict of STOP WORKS - a report that contradicts
    itself is worse than no report."""
    resource = StopTestResource(engaged=False, stop_works=True)
    lines, verdict, _test = _run_stop_test(resource, arm=True)
    text = chr(10).join(lines)
    assert verdict == "STOP WORKS", verdict
    assert "What changed (armed -> after)" in text
    assert "Not one state probe changed" not in text
    assert "state probe(s) changed: SYSTEM:LOOP?" in text


def test_an_unarmed_run_still_compares_against_the_starting_state():
    resource = StopTestResource(engaged=True, stop_works=True)
    lines, verdict, _test = _run_stop_test(resource, arm=False)
    text = chr(10).join(lines)
    assert verdict == "STOP WORKS", verdict
    assert "What changed (before -> after)" in text


def test_the_restore_recipe_is_printed_before_anything_is_written():
    """If the run dies half way - a crash, a closed window, a pulled cable -
    the log must already say how to put the controller back."""
    resource = StopTestResource(engaged=True)
    lines, _verdict, _test = _run_stop_test(resource)
    first_write = next(i for i, line in enumerate(lines)
                       if line.startswith(" -> WROTE"))
    recipe_at = next(i for i, line in enumerate(lines)
                     if "HEATER:SETPT 330" in line)
    assert recipe_at < first_write, (recipe_at, first_write)


def test_the_setpoint_unit_is_stripped_from_the_restore_command():
    """HEATER:SETPT? answers '330.000000K'; the SET form takes no unit, so
    writing the reply back verbatim would be rejected."""
    resource = StopTestResource(engaged=True)
    _lines, _verdict, test = _run_stop_test(resource)
    restores = [c for c in test.gate.sent if c.startswith("HEATER:SETPT ")]
    assert restores == ["HEATER:SETPT 330.000000"], restores


def test_the_state_is_put_back_after_the_test():
    resource = StopTestResource(engaged=True)
    _lines, _verdict, test = _run_stop_test(resource)
    assert "HEATER:TYPE RAMPT" in test.gate.sent, test.gate.sent
    assert "AOUT:TYPE RAMPP" in test.gate.sent, test.gate.sent
    # CONTROL is NOT re-sent: re-engaging a heater loop behind the operator
    # is not something a test may do.
    assert test.gate.sent.count("CONTROL") == 0, test.gate.sent


def test_the_log_names_every_write_it_made():
    resource = StopTestResource(engaged=True)
    lines, _verdict, test = _run_stop_test(resource)
    text = chr(10).join(lines)
    assert f"Writes sent ({len(test.gate.sent)})" in text
    for command in test.gate.sent:
        assert command in text, command


def test_the_stop_command_matches_the_one_the_measurement_module_sends():
    """A test that verifies a different string from the one the passive scan
    actually writes would be worthless."""
    path = os.path.join(
        project_root, "pica", "keysight",
        "Temprature_Scan_Passive_CC34_E4980A_GUI.py")
    source = open(path, encoding="utf-8").read()
    assert f'CRYOCON_STOP_COMMAND = "{diag.CC34_STOP_COMMAND}"' in source


def test_the_program_no_longer_claims_to_have_no_write_path():
    """It did claim that, and it was true until the STOP test was added.
    Leaving the claim in place would make the log lie about the one thing a
    reader most needs to know - which is the exact class of bug this whole
    programme exists to catch."""
    lines, _rows = _run(FakeCryoconResource())
    text = chr(10).join(lines) + SOURCE
    assert "no write path at all: no *RST" not in text
    assert "This program has no write path at all." not in text


def test_the_deliberate_omissions_are_written_down():
    lines, _rows = _run(FakeCryoconResource())
    text = "\n".join(lines)
    assert "Deliberately NOT sent" in text
    assert "CALCUR" in text
    assert "Sensor_Curve_Viewer_CC34_GUI.py" in text
    assert "no write path" in text


# ===========================================================================
# 2. An unanswered probe is a result, not a crash
# ===========================================================================

def test_a_command_the_unit_does_not_know_is_recorded_as_a_timeout():
    resource = FakeCryoconResource()
    _lines, rows = _run(resource)
    by_command = {r[1]: r for r in rows}
    outpwr = by_command["LOOP 1:OUTPWR?"]
    assert outpwr[2] == "UNDOC" and outpwr[3] == "TIMEOUT", outpwr
    htrread = by_command["LOOP 1:HTRREAD?"]
    assert htrread[3] == "OK" and "22%" in htrread[5], htrread


def test_a_unit_that_does_accept_the_old_mnemonic_is_reported_as_such():
    resource = FakeCryoconResource(accepts_undocumented=("OUTPWR?",))
    lines, rows = _run(resource)
    assert {r[1]: r for r in rows}["LOOP 1:OUTPWR?"][3] == "OK"
    assert "ACCEPTED by this unit" in "\n".join(lines)


def test_all_six_mnemonics_missing_from_the_manual_are_probed():
    probed = {p[1]: p[2] for p in diag.CC34_PROBES}
    for command in ("LOOP 1:OUTPWR?", "LOOP 1:MAXPWR?", "LOOP 1:MAXSET?",
                    "INPUT A:SENPR?", "INPUT A:ISENIX?", "INPUT A:USENIX?"):
        assert probed.get(command) == "UNDOC", (command, probed.get(command))


def test_a_dead_bus_does_not_take_the_worker_down():
    class DeadResource(FakeCryoconResource):
        def query(self, command):
            raise FakeVisaTimeout(command)

    lines, rows = _run(DeadResource(), deep=ALL_DEEP)
    assert rows is not None, "the survey did not finish on a dead bus"
    assert all(r[3] in ("TIMEOUT", "ERROR") for r in rows)
    assert "SUMMARY" in "\n".join(lines)


def test_the_worker_formats_its_own_traceback():
    """traceback.format_exc() on the Tk thread has no live exception and
    prints 'NoneType: None'."""
    src = inspect.getsource(diag.CryoconSurvey.run)
    assert "traceback.format_exc()" in src and "self._emit" in src


def test_an_unexpected_fault_still_ends_with_a_done_message():
    """Without 'done' the window's after() chain spins forever and the
    buttons never come back."""
    survey = diag.CryoconSurvey(_link(FakeCryoconResource()), queue.Queue(),
                                threading.Event())
    survey._run = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    survey.run()
    kinds = [item[0] for item in list(survey.queue.queue)]
    assert kinds[-1] == "done", kinds[-4:]


def test_the_error_queue_section_reports_what_came_back():
    """The 17 Sep 2026 runs disproved the original claim here. The queue
    was NOT empty - it answered with a short run of bare numbers - so an
    unrecognised command does leave something behind. But there were far
    fewer codes than timed-out probes and none of them is documented, so
    the log must not promise it is an audit trail, and must still say the
    call site only ever sees a VISA timeout."""
    lines, _rows = _run(FakeCryoconResource())
    text = "\n".join(lines)
    assert "Error queue after the survey" in text
    assert "probe(s) timed out during this survey" in text
    assert "DOES leave something behind" in text
    assert "not an audit trail" in text
    assert "only ever reports a VISA timeout" in text
    assert "leaves NO trace" not in text


def test_no_disproved_claim_survives_anywhere_in_the_log_or_the_source():
    """The 17 Sep 2026 corrections were made in the summary sections but
    the SAME claims had been written in three other places: the legend
    emitted at the top of every log, the SYSTEM:DRES? probe annotation,
    and the module docstring. The old guard above tested for one exact
    phrase, so the other wordings went straight through it.

    This one tests the CLAIM, not a phrase, and it tests the source file
    as well as the emitted log - a wrong sentence in a comment is still a
    wrong sentence the next reader believes.

    Disproved by the two lab logs:
      - the error queue answered '8','4','1','4',... - not nothing
      - DRES=2 still gave six-decimal replies and a 7-char fault run,
        so DRES sets neither the bus resolution nor the run length
    """
    lines, _rows = _run(FakeCryoconResource())
    joiner = chr(10)
    haystacks = {"the emitted log": joiner.join(lines),
                 "the source": SOURCE}

    claims = [
        # (regex, what the lab logs actually showed)
        (r"nothing lands in the error queue",
         "the queue came back with bare numeric codes"),
        (r"no entry in the error queue",
         "the queue came back with bare numeric codes"),
        (r"LENGTH of the '-+' fault run",
         "DRES=2 still produced a seven-character run"),
        (r"SYSTEM:DRES sets how long the runs are",
         "DRES=2 still produced a seven-character run"),
        (r"it follows SYSTEM:DRES, not the sensor",
         "the bus reply is full precision regardless of DRES"),
    ]
    for where, text in haystacks.items():
        for pattern, disproved_by in claims:
            assert not re.search(pattern, text), (
                f"{where} still carries a claim the lab runs disproved: "
                f"{pattern!r} - {disproved_by}")


# ===========================================================================
# 3. Sensor types and calibration curves
# ===========================================================================

def test_the_whole_master_sensor_table_is_read_off_the_instrument():
    resource = FakeCryoconResource()
    lines, _rows = _run(resource)
    text = "\n".join(lines)
    assert "Master Sensor Table" in text
    for index in range(0, 27):
        assert f"SENTYPE? {index}" in resource.queries, index
    assert "LS DT-470" in text and "SIDIODE" in text and "R8K10UA" in text


def test_the_sweep_stops_once_the_table_runs_out():
    resource = FakeCryoconResource()
    _run(resource)
    asked = [q for q in resource.queries if q.startswith("SENTYPE? ")]
    assert max(int(q.split()[-1]) for q in asked) <= 28, asked
    assert diag.CC34_SENSOR_TABLE_MAX_INDEX >= 26


def test_details_are_only_asked_for_an_index_that_answered():
    resource = FakeCryoconResource()
    _run(resource)
    assert "SENTYPE 27:TYPE?" not in resource.queries
    assert "SENTYPE 3:TYPE?" in resource.queries


def test_the_user_curve_index_map_is_derived_not_assumed():
    lines, _rows = _run(FakeCryoconResource())
    text = "\n".join(lines)
    assert "user curve slots are index 15-26" in text
    assert "user curve n is table index n + 14" in text


def test_a_loaded_user_curve_is_reported_with_its_type_and_sign():
    loaded = {17: ("CX-1030 X17680", "R8K10UA", "-1.000000")}
    lines, _rows = _run(FakeCryoconResource(
        sensor_table=_sensor_table(loaded)))
    text = "\n".join(lines)
    assert "index 17 (user curve 3): CX-1030 X17680" in text
    assert "type=R8K10UA multiplier=-1.000000" in text
    assert "NEGATIVE multiplier" in text


def test_an_empty_user_block_is_said_so_plainly():
    lines, _rows = _run(FakeCryoconResource())
    assert "no calibrated curve is loaded" in "\n".join(lines)


def test_the_type_vocabulary_comes_from_the_instruments_own_replies():
    """CALCUR silently discards a block whose type field it cannot
    identify, so the spellings that matter are the firmware's own."""
    lines, _rows = _run(FakeCryoconResource())
    text = "\n".join(lines)
    assert "Sensor TYPE strings this firmware actually uses" in text
    for spelling in ("SIDIODE", "R8K10UA", "SNONE", "TC80"):
        assert spelling in text, spelling


def test_each_input_is_matched_to_the_curve_it_is_running_on():
    loaded = {17: ("CX-1030 X17680", "R8K10UA", "-1.000000")}
    lines, _rows = _run(FakeCryoconResource(
        sensor_table=_sensor_table(loaded)))
    text = "\n".join(lines)
    assert "input A: SENIX 17 -> CX-1030 X17680" in text
    assert "input D: SENIX 0 -> None - this input is switched OFF" in text


def test_calcur_is_never_sent():
    resource = FakeCryoconResource()
    _run(resource, deep=ALL_DEEP)
    assert not any(q.strip().startswith("CALCUR") for q in resource.queries)


# ===========================================================================
# 3b. The lab unit, as the 17 Sep 2026 runs actually found it
# ===========================================================================
#
# Two runs twenty minutes apart agreed exactly, so these are facts about
# the instrument, not one bad reading. They are pinned here because the
# first version of the summary drew the WRONG conclusion from them.

# The real Master Sensor Table off GPIB0::23, 17 Sep 2026. Factory block
# 0-14 (and it is NOT the manual's Appendix A list), twelve user slots
# 15-26, of which the first five already hold named curves.
LAB_SENSOR_TABLE = {
    0: ("None", "SNONE", "0.0"),
    1: ("Lakeshore 10", "SIDIODE", "-1.0"),
    2: ("Lakeshore 11", "SIDIODE", "-1.0"),
    3: ("Cryocal D3", "SIDIODE", "-1.0"),
    4: ("SI 410", "SIDIODE", "-1.0"),
    5: ("Pt100 3902", "R312R1MA", "1.0"),
    6: ("Pt100 385", "R312R1MA", "1.0"),
    7: ("Pt1K 385", "R2K100UA", "10.0"),
    8: ("Pt1K 375", "R2K100UA", "10.0"),
    9: ("TC K Extern", "TC80", "0.1"),
    10: ("TC E Extern", "TC80", "0.1"),
    11: ("TC T Extern", "TC80", "0.1"),
    12: ("TC type K", "TC80", "1.0"),
    13: ("TC type E", "TC80", "1.0"),
    14: ("TC type T", "TC80", "1.0"),
    15: ("S700", "SIDIODE", "-1.0"),
    16: ("CX1030 X17680", "R8K10UA", "-1.0"),
    17: ("CX1030 X17681", "R8K10UA", "-1.0"),
    18: ("P17 R8K10UA", "R8K10UA", "-1.0"),
    19: ("DT470 STANDARD1", "SIDIODE", "-1.0"),
    20: ("User Sensor 6", "SIDIODE", "-1.0"),
    21: ("User Sensor 7", "SIDIODE", "-1.0"),
    22: ("User Sensor 8", "SIDIODE", "-1.0"),
    23: ("User Sensor 9", "SIDIODE", "-1.0"),
    24: ("User Sensor A", "SIDIODE", "-1.0"),
    25: ("User Sensor B", "SIDIODE", "-1.0"),
    26: ("User Sensor C", "SIDIODE", "-1.0"),
}
LAB_SENIX = {"A": "17", "B": "16", "C": "1", "D": "1"}


def _lab_resource(**kwargs):
    kwargs.setdefault("sensor_table", dict(LAB_SENSOR_TABLE))
    kwargs.setdefault("senix", dict(LAB_SENIX))
    kwargs.setdefault("distc", "0.5")
    kwargs.setdefault("dres", "2")
    return FakeCryoconResource(**kwargs)


def test_the_user_offset_comes_from_the_placeholder_names_not_the_index():
    """THE 17 Sep regression.

    The lab unit's first five user slots already hold named curves, so
    the lowest slot still SAYING 'User Sensor ...' is index 20 - and it
    is 'User Sensor 6'. Bracketing by index reported the user block as
    20-26 and the offset as n+19. Both wrong: the name carries the user
    number, so 20 - 6 = 14, and the block is 15-26.
    """
    lines, _rows = _run(_lab_resource())
    text = "\n".join(lines)
    assert "user curve slots are index 15-26" in text, text[-2500:]
    assert "user curve n is table index n + 14" in text
    assert "n + 19" not in text
    assert "index 20-26" not in text


def test_the_named_curves_inside_the_user_block_are_all_listed():
    lines, _rows = _run(_lab_resource())
    text = "\n".join(lines)
    assert "user slots with a curve loaded:" in text
    for index, number, name in ((15, 1, "S700"),
                                (16, 2, "CX1030 X17680"),
                                (17, 3, "CX1030 X17681"),
                                (18, 4, "P17 R8K10UA"),
                                (19, 5, "DT470 STANDARD1")):
        assert f"index {index} (user curve {number}): {name}" in text, name
    assert "no calibrated curve is loaded" not in text


def test_the_factory_block_is_flagged_as_not_matching_appendix_a():
    """The real factory list is Lakeshore 10 / Lakeshore 11 / Cryocal D3
    ..., not the Cryocon S700 / LS DT-670 / LS DT-470 of Appendix A. The
    S700 is a USER curve here."""
    lines, _rows = _run(_lab_resource())
    text = "\n".join(lines)
    assert "factory block is index 0-14" in text
    assert "NOT the list in the" in text


def test_each_input_is_matched_to_the_curve_it_is_running_on_for_real():
    lines, _rows = _run(_lab_resource())
    text = "\n".join(lines)
    assert "input A: SENIX 17 -> CX1030 X17681" in text
    assert "input B: SENIX 16 -> CX1030 X17680" in text
    assert "input C: SENIX 1 -> Lakeshore 10" in text


def test_a_table_whose_user_slots_are_all_default_still_reads_right():
    """The simple case must not regress while fixing the hard one."""
    lines, _rows = _run(FakeCryoconResource())
    text = "\n".join(lines)
    assert "user curve slots are index 15-26" in text
    assert "user curve n is table index n + 14" in text
    assert "no calibrated curve is loaded" in text


def test_the_bus_reply_is_full_precision_whatever_dres_says():
    """DRES=2 on the lab unit still gave six-decimal readings and a
    seven-character '-------'. The log used to claim DRES set both."""
    lines, _rows = _run(_lab_resource(
        readings=["316.680847", "317.405518", "315.176880"]), deep=("noise",))
    text = "\n".join(lines)
    assert "DRES shortens the DISPLAY only" in text
    assert "It does" in text and "NOT shorten what comes over the bus" in text
    assert "it follows SYSTEM:DRES" not in text


def test_the_noise_figure_is_marked_as_sensor_and_temperature_specific():
    """The lab run measured 4 K peak-to-peak - on a Cernox sitting at
    316 K, which is the flat end of its curve. Quoting that as a floor at
    30 K would be nonsense."""
    lines, _rows = _run(_lab_resource(
        readings=["316.68", "318.44", "314.37", "317.59"]), deep=("noise",))
    text = "\n".join(lines)
    assert "belongs to THIS sensor at THIS" in text
    assert "Re-measure at the working temperature" in text


# ===========================================================================
# 3c. Loop addressing - the open question from 17 Sep
# ===========================================================================

class LoopByNameResource(FakeCryoconResource):
    """A unit that answers HEATER:/AOUT: and refuses every LOOP <n>:.

    This is what the lab unit's behaviour points at: eighteen LOOP
    queries timed out while HEATER:AUTOTUNE:STATUS? answered.
    """

    def query(self, command):
        cmd = command.strip()
        if cmd.upper().startswith("LOOP") or cmd.upper().startswith("LOO "):
            self.queries.append(cmd)
            raise FakeVisaTimeout(cmd)
        if cmd.upper().startswith(("HEATER:", "AOUT:")):
            self.queries.append(cmd)
            if "HTRREAD?" in cmd.upper() or "OUTPWR?" in cmd.upper():
                return "22%"
            return "100.000000"
        return FakeCryoconResource.query(self, command)


class NoLoopsAtAllResource(FakeCryoconResource):
    """A unit where no control-loop query answers in any spelling."""

    def query(self, command):
        cmd = command.strip()
        if cmd.upper().startswith(("LOOP", "LOO ", "HEATER:", "AOUT:",
                                   "CONTROL", "CONT?")):
            self.queries.append(cmd)
            raise FakeVisaTimeout(cmd)
        return FakeCryoconResource.query(self, command)


def test_the_loop_section_is_a_checkbox_and_off_by_default():
    keys = {key: default
            for key, _label, _cost, default in diag.CC34_DEEP_SECTIONS}
    assert keys["loops"] is False
    lines, _rows = _run(_lab_resource())
    assert "--- Loop addressing" not in "\n".join(lines)


def test_it_settles_the_name_form_when_that_is_what_answers():
    resource = LoopByNameResource()
    lines, _rows = _run(resource, deep=("loops",))
    text = "\n".join(lines)
    assert "SETTLED: this firmware addresses its control loops" in text
    assert "BY NAME. HEATER is loop 1, AOUT is loop 2." in text
    assert "HEATER:HTRREAD?" in resource.queries
    assert "AOUT:SETPT?" in resource.queries


def test_it_names_the_consequence_for_the_direct_control_module():
    """Direct Control has sent the name form since its v1.4. An older copy
    does not work here, and an answered query does not prove a write."""
    lines, _rows = _run(LoopByNameResource(), deep=("loops",))
    text = "\n".join(lines)
    assert "T_Control_CC34_DirectControl_GUI.py" in text
    assert "does not work here" in text
    assert "Sensing is unaffected" in text
    assert "prove the WRITES arrive" in text


def test_it_short_circuits_instead_of_trying_every_spelling():
    """When the name form answers, the numbered spellings are not swept -
    each refusal costs a whole timeout.

    Only the spelling table is checked: the core survey sends its own
    LOOP queries earlier in the run, and those are not this section's.
    """
    resource = LoopByNameResource()
    _run(resource, deep=("loops",))
    # Only the LOOP-prefixed spellings can be attributed to this section:
    # the core survey sends CONTROL? on its own, earlier in the run.
    skipped = [s for s, _n in diag.CC34_LOOP_SPELLINGS[1:]
               if s.upper().startswith(("LOOP", "LOO "))]
    assert skipped, "nothing to check - the spelling table changed shape"
    for spelling in skipped:
        assert spelling not in resource.queries, spelling
    # The one it does try, for the record, is the documented spelling.
    assert diag.CC34_LOOP_SPELLINGS[0][0] == "LOOP 1:SETPT?"


def test_it_says_plainly_when_nothing_answers_in_any_spelling():
    resource = NoLoopsAtAllResource()
    lines, _rows = _run(resource, deep=("loops",))
    text = "\n".join(lines)
    assert "NOT SETTLED" in text
    assert "subsystem" in text and "unavailable" in text
    assert "call to Cryo-con with this" in text
    # ... and it did try every spelling before saying so.
    for spelling, _note in diag.CC34_LOOP_SPELLINGS:
        assert spelling in resource.queries, spelling


def test_the_spellings_include_the_manuals_own_double_colon():
    """The manual's Query Syntax lines write 'LOOP <no>::SOURCE?' and
    'LOOP <no>::SETPT' with two colons, in two separate places."""
    spellings = [s for s, _n in diag.CC34_LOOP_SPELLINGS]
    assert "LOOP 1::SETPT?" in spellings
    assert "LOOP1:SETPT?" in spellings
    assert "LOOP 0:SETPT?" in spellings
    assert "CONTROL?" in spellings


def test_the_loose_ends_from_the_17_sep_runs_are_all_chased():
    loose = [c for c, _n in diag.CC34_LOOSE_ENDS]
    # PIDTABLE? 1 answered 'PID Table 2' - an off-by-one worth settling.
    assert "PIDTABLE? 0" in loose and "PIDTABLE? 2" in loose
    # RELAYS? 1 answered, RELAYS? 2 timed out.
    assert "RELAYS? 0" in loose and "RELAYS?" in loose
    # SYSTEM:LINEFREQ? timed out though the manual documents it.
    assert "SYSTEM:LINEF?" in loose


def test_every_loop_section_probe_is_still_a_query():
    # 'PIDTABLE? 0' and 'RELAYS? 1' put the '?' on the keyword and the
    # index after it, so the test is that a '?' is present at all.
    for table in (diag.CC34_LOOP_BY_NAME, diag.CC34_LOOP_SPELLINGS,
                  diag.CC34_LOOSE_ENDS):
        for command, _note in table:
            assert "?" in command, command
            assert not any(command.upper().startswith(w) for w in
                           ("*RST", "*CLS", "CONTROL ", "STOP", "CALCUR")),                 command
    assert "?" in diag.CC34_LOOP_PROBE


def test_the_loop_section_writes_nothing_even_when_nothing_answers():
    resource = NoLoopsAtAllResource()
    _run(resource, deep=("loops",))
    assert resource.writes == [], resource.writes


# ===========================================================================
# 4. Settings that quietly shape every logged number
# ===========================================================================

def test_the_display_filter_is_read_and_its_effect_spelled_out():
    lines, _rows = _run(FakeCryoconResource(distc="2"))
    text = "\n".join(lines)
    assert "SYSTEM:DISTC = 2 s display filter" in text
    assert "EVERY temperature" in text


def test_a_long_display_filter_is_called_out_as_a_problem_for_ramps():
    assert "visibly smeared" in "\n".join(
        _run(FakeCryoconResource(distc="16"))[0])
    assert "visibly smeared" not in "\n".join(
        _run(FakeCryoconResource(distc="2"))[0])


def test_a_channel_left_in_celsius_is_named_in_the_summary():
    """INPUT? reports in each channel's OWN display units. A channel left
    in C logs wrong numbers against every point of a run."""
    resource = FakeCryoconResource(
        units={"A": "C", "B": "K", "C": "K", "D": "K"})
    lines, _rows = _run(resource)
    text = "\n".join(lines)
    assert "CHANNELS NOT REPORTING KELVIN" in text
    assert "input A is in 'C'" in text


def test_all_kelvin_channels_raise_no_units_warning():
    lines, _rows = _run(FakeCryoconResource())
    assert "CHANNELS NOT REPORTING KELVIN" not in "\n".join(lines)


# ===========================================================================
# 5. Reply framing and bus timing
# ===========================================================================

def test_the_unstripped_reply_is_shown_because_query_strips_it():
    """CryoconLink.query() returns reply.strip(), so a trailing unit
    character or terminator is invisible everywhere else. The '77.350K'
    bug lived in exactly that gap."""
    lines, _rows = _run(FakeCryoconResource())
    text = "\n".join(lines)
    assert "Reply framing" in text and "UNSTRIPPED" in text
    assert "read_termination" in text and "'77.3500K'" in text


def test_unpaced_traffic_keeps_the_links_clock_honest():
    """The unpaced paths go straight at the resource to skip the gap, so
    they have to put the link's own pacing clock back."""
    for name in ("_burst", "_raw", "_update_rate"):
        src = inspect.getsource(getattr(diag.CryoconSurvey, name))
        assert "_last_io" in src, name


def test_the_bus_timing_section_compares_paced_against_unpaced():
    resource = FakeCryoconResource()
    lines, _rows = _run(resource)
    text = "\n".join(lines)
    assert "Bus timing" in text and "paced" in text and "unpaced" in text
    burst = [q for q in resource.queries if q == diag.CC34_BURST_COMMAND]
    assert len(burst) >= 2 * diag.CC34_BURST_N


# ===========================================================================
# 6. The deep measurements
# ===========================================================================

def test_the_deep_sections_are_all_off_by_default():
    """Each costs real time, so none of them runs unless it is ticked."""
    for _key, _label, _cost, default in diag.CC34_DEEP_SECTIONS:
        assert default is False


def test_nothing_deep_runs_unless_it_is_asked_for():
    lines, _rows = _run(FakeCryoconResource())
    text = "\n".join(lines)
    for heading in ("Reading resolution", "How often the reading actually",
                    "Lowest workable VISA timeout", "Syntax tolerance",
                    "Soak test", "Four-channel round-robin"):
        assert heading not in text, heading


def test_resolution_and_noise_report_the_quantisation_step_and_spread():
    """Both numbers set the floor for any tolerance window: a settle-band
    narrower than the noise can never be met."""
    resource = FakeCryoconResource(
        readings=["77.3500K", "77.3510K", "77.3490K", "77.3500K"])
    lines, _rows = _run(resource, deep=("noise",))
    text = "\n".join(lines)
    assert "Reading resolution and short-term noise" in text
    assert "peak-to-peak" in text
    assert "smallest step between distinct values" in text
    assert "can never be met" in text


def test_a_dead_still_reading_is_explained_rather_than_reported_as_zero():
    lines, _rows = _run(FakeCryoconResource(readings=["77.3500K"]),
                        deep=("noise",))
    text = "\n".join(lines)
    assert "Every reading identical" in text
    assert "SYSTEM:DISTC" in text


def test_the_update_rate_section_says_what_the_shortest_dwell_is():
    resource = FakeCryoconResource(
        readings=["77.3500K", "77.3600K", "77.3700K", "77.3800K"])
    lines, _rows = _run(resource, deep=("update",))
    text = "\n".join(lines)
    assert "How often the reading actually changes" in text
    assert "queries/s unpaced" in text
    assert "shortest dwell worth using" in text or "never changed" in text


def test_a_value_that_never_changes_points_at_the_display_filter():
    lines, _rows = _run(FakeCryoconResource(readings=["77.3500K"]),
                        deep=("update",))
    text = "\n".join(lines)
    assert "never changed in the sample window" in text
    assert "SYSTEM:DISTC" in text


def test_the_timeout_ladder_restores_the_timeout_it_found_with():
    resource = FakeCryoconResource()
    before = resource.timeout
    lines, _rows = _run(resource, deep=("timeout",))
    assert resource.timeout == before, resource.timeout
    text = "\n".join(lines)
    assert "Lowest workable VISA timeout" in text
    assert "ms timeout:" in text


def test_the_timeout_ladder_explains_why_it_matters():
    """A mnemonic the firmware does not know costs one whole timeout
    every time it is sent."""
    src = inspect.getsource(diag.CryoconSurvey._timeout_ladder)
    assert "costs" in src and "timeout" in src
    lines, _rows = _run(FakeCryoconResource(), deep=("timeout",))
    assert "reliable" in "\n".join(lines)


def test_the_syntax_section_tries_the_manuals_own_query_spelling():
    """The manual's formal Query Syntax line is 'INPUT ? <channel>', with
    a space before the '?', while every worked example writes 'INPUT? B'.
    If only one of them works that is a trap."""
    variants = [v for v, _n in diag.CC34_SYNTAX_VARIANTS]
    assert "INPUT? A" in variants
    assert "INPUT ? A" in variants
    assert "input? a" in variants
    lines, _rows = _run(FakeCryoconResource(), deep=("syntax",))
    assert "Syntax tolerance" in "\n".join(lines)


def test_a_fussy_parser_is_reported_as_refused_not_as_a_crash():
    resource = FakeCryoconResource(strict_syntax=True)
    lines, rows = _run(resource, deep=("syntax",))
    text = "\n".join(lines)
    assert "REFUSED" in text
    assert rows is not None


def test_the_four_channel_scan_costs_out_a_poll():
    lines, _rows = _run(FakeCryoconResource(), deep=("scan",))
    text = "\n".join(lines)
    assert "Four-channel round-robin cost" in text
    assert "per round" in text


def test_the_soak_counts_failures_and_names_every_distinct_one():
    calls = {"n": 0}
    original = FakeCryoconResource.query

    class FlakyResource(FakeCryoconResource):
        def query(self, command):
            if command.strip() == "INPUT? A":
                calls["n"] += 1
                if calls["n"] % 4 == 0:
                    raise FakeVisaTimeout(command)
            return original(self, command)

    lines, _rows = _run(FlakyResource(), deep=("soak",))
    text = "\n".join(lines)
    assert "Soak test" in text
    assert "FAILURE" in text
    assert "no comm failure" not in text


def test_a_clean_soak_says_so():
    lines, _rows = _run(FakeCryoconResource(), deep=("soak",))
    assert "no comm failure over the whole run" in "\n".join(lines)


def test_the_banner_names_which_deep_sections_were_run():
    lines, _rows = _run(FakeCryoconResource(), deep=("noise", "soak"))
    text = "\n".join(lines)
    assert "Deep sections  : noise, soak" in text
    lines, _rows = _run(FakeCryoconResource())
    assert "Deep sections  : none" in "\n".join(lines)


# ===========================================================================
# 7. Stop, threading and session contract
# ===========================================================================

def test_stop_is_honoured_before_the_first_probe():
    resource = FakeCryoconResource()
    stop = threading.Event()
    stop.set()
    lines, _rows = _run(resource, deep=ALL_DEEP, stop=stop)
    assert any("stopped by the operator" in ln for ln in lines), lines
    assert resource.queries == [], resource.queries


def test_the_worker_never_touches_tk():
    # Comments and docstrings explain WHY; only the code is checked.
    body = [line for line in inspect.getsource(diag.CryoconSurvey).splitlines()
            if not line.lstrip().startswith("#")]
    src = re.sub(r'(?:r?""")(?:.|\n)*?"""', "", "\n".join(body))
    for banned in ("tk.", "ttk.", "messagebox", ".after(", "StringVar",
                   "self.root", "self.console"):
        assert banned not in src, f"the worker touches Tk: {banned}"


def test_the_window_drains_the_queue_from_an_after_chain():
    src = inspect.getsource(diag.DiagnosticsGUI._pump)
    assert "get_nowait" in src and "self.root.after(" in src
    assert "queue.Empty" in src


def test_the_probe_timeout_is_lowered_and_restored():
    start = inspect.getsource(diag.DiagnosticsGUI._start)
    assert "CC34_SURVEY_TIMEOUT_MS" in start and "self.saved_timeout" in start
    for name in ("_finish", "_on_closing"):
        assert "_restore_timeout" in inspect.getsource(
            getattr(diag.DiagnosticsGUI, name)), name
    assert diag.CC34_SURVEY_TIMEOUT_MS < diag.CRYOCON_TIMEOUT_MS


def test_the_log_is_saved_without_the_operator_remembering_to():
    assert "_autosave()" in inspect.getsource(diag.DiagnosticsGUI._finish)
    save = inspect.getsource(diag.DiagnosticsGUI._autosave)
    assert "os.fsync" in save and "CC34_diagnostics_" in save


def test_connecting_refuses_anything_that_is_not_a_cryocon():
    """The factory address is shared with a Lakeshore 340/350 and a
    K6221, so a survey pointed at the wrong instrument would record that
    instrument's behaviour as the Cryo-con's."""
    src = inspect.getsource(diag.DiagnosticsGUI._connect)
    assert "is_cryocon_idn" in src
    assert "link.close()" in src
    assert diag.is_cryocon_idn("Cryocon Model 34, Rev 3.03A")
    assert diag.is_cryocon_idn("CRYO-CON 32B")
    assert not diag.is_cryocon_idn("LSCI,MODEL350,LSA1234,1.5")


def test_a_reading_with_a_unit_suffix_is_a_number_not_a_fault():
    assert diag.parse_cryocon_number("77.350K", "reading") == 77.350
    assert diag.parse_cryocon_number("-12.5 C", "reading") == -12.5
    assert diag.parse_cryocon_number("22%", "heater") == 22.0


def test_status_strings_are_named_not_swallowed():
    for reply in ("-------", ".......", "N/A", "NACK", ""):
        try:
            diag.parse_cryocon_number(reply, "reading", "A")
        except diag.CryoconStatusError as exc:
            assert "A" in str(exc) or reply == ""
        else:
            raise AssertionError(f"{reply!r} parsed as a number")


# ===========================================================================
# 8. Wiring: Diagnostic Tools in both launchers
# ===========================================================================

def test_the_diagnostics_program_is_in_script_paths_and_on_disk():
    from pica.main import PICALauncherApp
    path = PICALauncherApp.SCRIPT_PATHS["Cryocon Diagnostics"]
    assert os.path.basename(path) == "Diagnostics_CC34_GUI.py"
    assert os.path.isfile(path), path


def test_the_v2_tools_menu_has_a_diagnostic_tools_submenu():
    from pica.main_v2 import DIAGNOSTIC_TOOLS
    import pica.main_v2 as v2
    source = inspect.getsource(v2.PICALauncherV2._build_menubar)
    assert "Diagnostic Tools" in source
    assert "DIAGNOSTIC_TOOLS" in source
    assert "add_cascade" in source
    assert DIAGNOSTIC_TOOLS, "no diagnostic tools registered"


def test_every_diagnostic_tool_resolves_to_a_real_script():
    from pica.main import PICALauncherApp
    from pica.main_v2 import DIAGNOSTIC_TOOLS
    paths = PICALauncherApp.SCRIPT_PATHS
    for label, script_key in DIAGNOSTIC_TOOLS:
        assert script_key in paths, script_key
        assert os.path.isfile(paths[script_key]), script_key
        assert label.strip(), script_key


def test_the_diagnostic_tools_suite_is_in_the_advanced_catalogue():
    from pica.main_v2 import CATALOG, DIAGNOSTIC_TOOLS
    suites = [s for s in CATALOG if s['category'] == "Diagnostic Tools"]
    assert len(suites) == 1, [s['category'] for s in CATALOG]
    keys = {entry[1] for entry in suites[0]['modules']}
    assert keys == {key for _label, key in DIAGNOSTIC_TOOLS}


def test_the_diagnostics_module_is_not_mistaken_for_a_measurement():
    """It has no data file, no sample name and no plot: it interrogates
    an instrument and writes a log."""
    for banned in ("sample_name", "matplotlib", "FigureCanvas"):
        assert banned not in SOURCE, banned


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS  {name}")
            except Exception as exc:
                failures += 1
                print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
    print(f"\n{failures} failure(s).")
    sys.exit(1 if failures else 0)
