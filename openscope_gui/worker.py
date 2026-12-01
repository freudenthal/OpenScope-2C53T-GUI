"""Reader thread: the only code in the GUI that touches the serial port.

The protocol has no request ids (link.py opens the port exclusive), so every
request — polls, button presses, screenshots — goes through this one thread,
in order. The GUI thread only queues jobs and receives signals.

One loop iteration (`step()`):
  * not connected: try `Device.open()`; on failure wait `retry_s` and report
    "searching" (once per state change, not every attempt);
  * connected: run queued jobs; poll STATUS (and SCOPE_STATE, stage-085) every
    `status_s`; in scope mode ask for one capture, in meter mode for one meter
    reading; emit only NEW data (a frame_id / update_count that changed), so a
    stopped or held scope does not repaint the same record as if it were live.

Scope sets (stage-085) are jobs too: `set("timebase", 0x10)` etc. call the
Device method on this thread, then read SCOPE_STATE and emit it, so the window
shows the state in force, never the value it asked for. A refusal is a failed
job with the reason. Firmware without GET_SCOPE_STATE is noted once and not
polled again until the next connect.

Stage-087: at connect the worker asks once for the device description
(GET_DESCRIPTION; `Device` caches it per connection) and emits it, or None
for firmware without it. `set("probe", ch, f)` sets the probe;
`set("coupling", ch, c)` the DC/AC relay (stage-352, API level 6). The window can
choose the port (`set_port`, None = automatic) and go offline (`set_online`).
`request_info()` collects the `openscope info` data for a dialog; `shell()`
runs one debug-shell line, and refuses the lines of the library's refuse list
(`openscope.device.shell_refusal()`, stage-336: I-40, G-330, I-90) before they
reach the job queue.

Stage-338: a local file error (screenshot PNG, backup folder) is a failed job
(`LocalFileError`), never a link loss: the device stays connected.

NAKs are normal (NO_CAPTURE_DATA before the first capture, NOT_READY when no
tear-free copy could be taken or the meter is blank — G-220, G-230): they are
reported as notes and polled again. A lost port (unplug, reboot, IAP) drops
the Device and goes back to searching, so a replug recovers without a restart.

Stage-180: the worker owns reconnect. The GUI opener is
`Device.open(reopen_wait=0)`, so a lost port raises at once instead of
blocking up to 6 s inside a request: the window shows "Connection lost" at
once, and every loss goes through a new connect and a new description (a
reboot or a reflash can change it). Each job always emits `job_done`, also
for an unexpected error; a job error that is a link loss then drops the
device. A busy port stays "searching" with the reason as the detail.

Stage-210: the worker reports firmware compatibility (`compat`, a
labels.Compat): at connect the section 7 API level; when the open fails
because the binary protocol does not answer, one firmware probe
(update.probe_firmware) tells an old shell-only image; while no port is
found, a drive poll every `drive_s` tells an IAP drive (upgrade mode) or the
stock firmware's USB Sharing drive. The poll only lists the drives (library
iapdrive.list_drives); it never opens a file on a drive. Offline (the update
wizard sets it) the worker sends nothing and polls nothing; `offline_done` is
set once the device is closed and the port is free. `backup()` runs
calbackup.make_backup() on the worker's Device.

Stage-260: one structure for every unit mode. `POLLERS` maps each mode to its
poller (the generator entry sends nothing until stage-285). `SETTERS` maps
each setting to (Device method, read-back kind), and a set runs only the
read-back of its kind (`READBACKS`). Stage-275: `set("meter_function", id)`
(SET_METER_MODE); a refusal names the hint for that request when the library
has one (proto.NAK_HINTS_BY_CMD). `caps` holds one capability flag per
kind, None ("not asked") after each connect; `has_state` is the read-only
scope flag. The `event` signal carries a typed `Event` (nak, meter_blank,
meter_ok, job, protocol, timeout) next to the text signals. A blank meter
(NAK NOT_READY) is one `meter_blank` event and one note per blank period, then
one `meter_ok`; it never drops the link (review Q-7).

Stage-285: in generator mode the worker reads GET_SIGGEN each `status_s` and
emits the `siggen` signal (proto.SiggenState). `set("siggen", waveform,
freq_hz, amp_v, duty_pct, output_on)` calls Device.set_siggen (None keeps the
unit's value: the library reads GET_SIGGEN first), then reads GET_SIGGEN back.
Firmware without GET_SIGGEN (NAK UNKNOWN_CMD or UNSUPPORTED), or a library
without Device.siggen, sets caps["siggen"] False, gives one note, and emits
`siggen(None)` once; it is not asked again until the next connect. The
worker never sends a generator set by itself (no restore after a connect).

Stage-315: in scope mode the worker asks for a waveform newer than the
frame_id it holds for that channel mask (library 0.7.0, `newer_than`); the
unit answers NAK NO_NEW_DATA with no transfer while the record is the same.
That NAK is not an error: no note, not in `stats["naks"]`, a pause of
`idle_s`. `stats` counts `waves` (transfers), `dups` (a transfer of a record
already held: firmware before stage-315) and `no_new`.
"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional, Tuple

import numpy as np
from PySide6 import QtCore

from openscope import proto
from openscope.device import Device, DeviceError, Nak, Timeout, shell_refusal
from openscope.link import NoDevice

from .labels import Compat

MODE_SCOPE, MODE_METER, MODE_SIGGEN = 0, 1, 2

# Stage-260: one table entry per unit mode -> the Worker method that polls it.
# Stage-285: the generator entry reads GET_SIGGEN each status_s.
POLLERS = {MODE_SCOPE: "_poll_scope", MODE_METER: "_poll_meter", MODE_SIGGEN: "_poll_siggen"}
# Read-back kind -> the Worker method that reads the state in force after a set.
READBACKS = {"scope": "_poll_state", "meter": "_read_meter", "siggen": "_read_siggen", "none": None}
# Capability flags, one per read-back kind: None = not asked on this connection.
CAPS = ("scope", "meter", "siggen")
# set(what, *args) -> (Device method, read-back kind) (stage-085 control surface;
# stage-260 read-back kinds). A set runs only its own read-back.
SETTERS = {"mode": ("set_mode", "scope"), "timebase": ("set_timebase", "scope"),
           "vdiv": ("set_vdiv", "scope"), "trigger": ("set_trigger", "scope"),
           "run": ("run_stop", "scope"), "probe": ("set_probe", "scope"),
           # stage-352: SET_COUPLING (stage-351); the relay read back via SCOPE_STATE
           "coupling": ("set_coupling", "scope"),
           # stage-275: SET_METER_MODE (stage-272); ACK = queued, the reading's
           # submode shows the function in force
           "meter_function": ("set_meter_function", "meter"),
           # stage-285: SET_SIGGEN (stage-282); the reply is the state in force,
           # read again with GET_SIGGEN
           "siggen": ("set_siggen", "siggen")}


def _nak_code(name: str) -> int:
    """The NAK code of an error name in the library's proto.ERRORS (stage-339).
    A name the library does not have fails at import, not on the first NAK."""
    for code, n in proto.ERRORS.items():
        if n == name:
            return code
    raise ImportError(f"openscope.proto.ERRORS has no {name}: library too old for this GUI")


NOT_READY = _nak_code("NOT_READY")
NO_NEW_DATA = proto.ERR_NO_NEW_DATA     # stage-315: GET_WAVEFORM newer_than = the record in force (not an error)
# NAKs of GET_SIGGEN that mean "this firmware has no generator control"
SIGGEN_ABSENT_NAKS = (_nak_code("UNKNOWN_CMD"), _nak_code("UNSUPPORTED"))
METER_BLANK_NOTE = "meter blank: NOT_READY"


class LocalFileError(Exception):
    """A file on this computer could not be written (stage-338). Not an
    OSError, so link_lost() is False: the job fails, the link stays."""


def link_lost(e: BaseException) -> bool:
    """True if a job error means the port is gone (the device must be dropped)."""
    if isinstance(e, (OSError, NoDevice)):
        return True
    if isinstance(e, DeviceError) and not isinstance(e, (Nak, Timeout)):
        text = str(e).lower()
        return "port lost" in text or "reconnect" in text
    return False


def port_busy(detail: str) -> bool:
    """True if a connect error says that another program holds the port."""
    return "in use by another process" in detail


def shell_refused(line: str) -> bool:
    """True if the library refuses `line` (Device.shell()'s refuse list)."""
    return shell_refusal(line) is not None


def local_file_error(e: OSError, path=None) -> LocalFileError:
    """`<path>: <error>` for a file error (the OS words without the repeated path)."""
    return LocalFileError(f"{path if path is not None else e.filename}: {e.strerror or e}")


@dataclass(frozen=True)
class ScopeFrame:
    """One capture as numpy, plus the header fields the views need."""
    t_unix: float
    frame_id: int
    channels: Tuple[int, ...]       # 0 = CH1, 1 = CH2, in row order of `samples`
    samples: np.ndarray             # uint8, shape (len(channels), sample_count)
    sample_rate_hz: int             # 0 = no trustworthy rate
    timebase_idx: int
    head_skip: int
    flags: int                      # first channel's WAVEFORM flags
    timebase_tier: str              # "measured" / "provisional" / "none"
    calibrated: bool
    waves: tuple                    # the proto.Waveform objects, unchanged

    @classmethod
    def from_waves(cls, waves, t_unix: float) -> "ScopeFrame":
        w0 = waves[0]
        return cls(t_unix=t_unix, frame_id=w0.frame_id,
                   channels=tuple(w.channel for w in waves),
                   samples=np.array([np.frombuffer(w.samples, dtype=np.uint8) for w in waves]),
                   sample_rate_hz=w0.sample_rate_hz, timebase_idx=w0.timebase_idx,
                   head_skip=w0.head_skip, flags=w0.flags, timebase_tier=w0.timebase_tier,
                   calibrated=w0.calibrated, waves=tuple(waves))


@dataclass(frozen=True)
class MeterSample:
    t_unix: float
    reading: proto.MeterReading


EVENT_KINDS = ("nak", "meter_blank", "meter_ok", "job", "protocol", "timeout")


@dataclass(frozen=True)
class Event:
    """A typed worker event (stage-260). `kind` is one of EVENT_KINDS; `data`
    holds the fields: nak {"error", "request"}, job {"job"}, meter_* {"t_unix"}.
    The text signals (`note`, `job_done`) still come for the status bar, the
    --events log and the bench scripts."""
    kind: str
    ok: bool
    text: str = ""
    data: Any = None


def cmd_name(cmd: int) -> str:
    """The protocol request name of a command byte (GET_METER, SET_TIMEBASE, ...)."""
    for k, v in vars(proto).items():
        if k.startswith("CMD_") and v == cmd:
            return k[4:]
    return f"0x{cmd:02X}"


class Worker(QtCore.QThread):
    connection = QtCore.Signal(str, str)    # state ("searching"/"connected"/"disconnected"), detail
    status = QtCore.Signal(object)          # proto.Status
    frame = QtCore.Signal(object)           # ScopeFrame (new frame_id only)
    meter = QtCore.Signal(object)           # MeterSample (new update_count only)
    note = QtCore.Signal(str)               # a NAK or soft error, for the status bar
    job_done = QtCore.Signal(str, bool, str)  # job ("press"/"screenshot"/"set"), ok, message
    scope_state = QtCore.Signal(object)     # proto.ScopeState (with STATUS, and after each set)
    description = QtCore.Signal(object)     # proto.Description at connect, or None (old firmware)
    set_done = QtCore.Signal(str, bool)     # setting name, ok (after each set job)
    info = QtCore.Signal(object)            # dict for the device information dialog
    shell_out = QtCore.Signal(str, str)     # command, output (or the error text)
    compat = QtCore.Signal(object)          # labels.Compat (stage-210), on each change
    backup_progress = QtCore.Signal(str, int, int)   # part ("cal"), done, total
    backup_result = QtCore.Signal(object)   # dict: folder, uid, crc32s, verified, problems; or error
    event = QtCore.Signal(object)           # Event (stage-260): typed nak/meter/job/protocol/timeout
    siggen = QtCore.Signal(object)          # proto.SiggenState (stage-285); None = no generator control

    MAX_TIMEOUTS = 3        # consecutive request timeouts before the link counts as lost

    def __init__(self, opener: Callable[[], Device] = Device.open, *,
                 status_s: float = 0.5, retry_s: float = 1.0, idle_s: float = 0.03,
                 meter_s: float = 0.1, nak_s: float = 0.15, drive_s: float = 2.0,
                 drive_probe: Optional[Callable[[], list]] = None,
                 firmware_probe: Optional[Callable[[Optional[str]], str]] = None,
                 clock: Callable[[], float] = time.monotonic, parent=None):
        super().__init__(parent)
        self._opener = opener
        self.status_s, self.retry_s, self.idle_s = status_s, retry_s, idle_s
        self.meter_s, self.nak_s = meter_s, nak_s
        self._clock = clock
        self._jobs: "queue.Queue[tuple]" = queue.Queue()
        self._halt = threading.Event()
        self.dev: Optional[Device] = None
        self.mask = proto.WAVE_MASK_CH1     # set from the GUI thread only (an int: atomic)
        self.paused = False
        self.mode: Optional[int] = None
        self._state = ""
        self._detail = ""
        self._last_status = -1e9
        self._last_key: Optional[Tuple[int, int]] = None    # (frame_id, mask used): worker thread only
        self._last_uc: Optional[int] = None
        self._last_siggen = -1e9            # clock of the last GET_SIGGEN (stage-285)
        self._timeouts = 0
        self.caps = {k: None for k in CAPS}     # per read-back kind; None = not asked on this connection
        self._meter_blank = False           # in a blank meter period (NOT_READY), worker thread only
        self._need_desc = False
        self.port: Optional[str] = None     # None = automatic (VID:PID); read by the opener
        self.online = True                  # False = stay disconnected (Device > Disconnect)
        # waves: waveform transfers; dups: of those, a record already held; no_new: NAK
        # NO_NEW_DATA (stage-315, not counted in naks)
        self.stats = {"frames": 0, "meter": 0, "naks": 0, "connects": 0, "losses": 0,
                      "waves": 0, "dups": 0, "no_new": 0}
        self.drive_s = drive_s
        self._drive_probe = drive_probe if drive_probe is not None else default_drive_probe
        self._firmware_probe = firmware_probe if firmware_probe is not None else default_firmware_probe
        self._last_drive_poll = -1e9
        self._probed = False                # firmware probe done since the last NoDevice / connect
        self._compat: Optional[Compat] = None
        self._compat_api: Optional[tuple] = None    # (api level or None) to report with the next STATUS
        self.offline_done = threading.Event()   # set: offline, device closed, port free
        self._backup_cancel = threading.Event()

    # ── called from the GUI thread ────────────────────────────────
    def set_channels(self, mask: int) -> None:
        proto.channel_mask([c for c in (1, 2) if mask & (1 << (c - 1))])   # validates 1..3
        self.mask = mask    # the worker dedupes on (frame_id, mask): a new set repaints a held record

    def press(self, button) -> None:
        self._jobs.put(("press", proto.button_id(button)))

    def screenshot(self, path: str, hold: bool = False) -> None:
        """hold=True: STOP the scope for the dump if it runs, then RUN again
        (a held screen passes the CRC; a live one is torn, G-260)."""
        self._jobs.put(("screenshot", (path, hold)))

    def set(self, what: str, *args) -> None:
        """Queue one set: mode, timebase, vdiv, trigger, run, probe (stage-085),
        meter_function (stage-275) or siggen (stage-285)."""
        if what not in SETTERS:
            raise ValueError(f"unknown setting {what!r}; one of {', '.join(SETTERS)}")
        self._jobs.put(("set", (what, args)))

    def set_probe(self, channel: int, factor: int) -> None:
        self.set("probe", channel, factor)

    def set_port(self, port: Optional[str]) -> None:
        """Use this port from the next connect (None = automatic); reconnects now."""
        self.port = port
        self._jobs.put(("reconnect", None))

    def set_online(self, on: bool) -> None:
        if on:
            self.offline_done.clear()
        self.online = on

    def is_offline(self) -> bool:
        """True once the worker sends nothing and the port is free (also for a
        worker thread that does not run)."""
        return not self.online and (self.offline_done.is_set() or not self.isRunning())

    def backup(self, root=None) -> None:
        """Queue a calibration backup (calbackup.make_backup) into `root`
        (None = the library default folder)."""
        self._backup_cancel.clear()
        self._jobs.put(("backup", root))

    def cancel_backup(self) -> None:
        self._backup_cancel.set()

    def request_info(self) -> None:
        self._jobs.put(("info", None))

    def shell(self, line: str) -> None:
        why = shell_refusal(line)
        if why is not None:
            raise ValueError(f"refused: '{line}' is never sent to the unit ({why}); nothing was sent")
        self._jobs.put(("shell", line))

    def stop(self, wait_ms: int = 5000) -> bool:
        self._halt.set()
        return self.wait(wait_ms) if self.isRunning() else True

    # ── the thread ────────────────────────────────────────────────
    def run(self) -> None:
        try:
            while not self._halt.is_set():
                self.step()
        finally:
            self._drop(None)

    def _pause(self, s: float) -> None:
        self._halt.wait(s)

    def _set_state(self, state: str, detail: str) -> None:
        # A new detail is news too (e.g. "not found" -> "in use by another process").
        if state != self._state or detail != self._detail or state == "connected":
            self._state, self._detail = state, detail
            self.connection.emit(state, detail)

    def _drop(self, why: Optional[str]) -> None:
        if self.dev is not None:
            try:
                self.dev.close()
            except Exception:
                pass
            self.dev = None
            if why is not None:
                self.stats["losses"] += 1
                self._set_state("disconnected", why)
        self.mode = None
        self._compat = self._compat_api = None      # the next connect or drive poll reports again

    def step(self) -> None:
        if not self.online:
            if self.dev is not None:
                self._drop(None)
            self._fail_queued_jobs("disconnected by the user")
            self._set_state("offline", "")
            self._compat = None             # a new connect reports again
            self.offline_done.set()
            self._pause(self.retry_s)
            return
        if self.dev is None:
            self._fail_queued_jobs("not connected")
            try:
                self.dev = self._opener(self.port) if self.port else self._opener()
            except Exception as e:          # NoDevice, busy port, version refusal
                self._set_state("searching", str(e))
                self._no_port(e)
                self._pause(self.retry_s)
                return
            self._probed = False
            self.stats["connects"] += 1
            self._last_status, self._last_key, self._last_uc, self._timeouts = -1e9, None, None, 0
            self._last_siggen = -1e9
            self.caps = {k: None for k in CAPS}
            self._meter_blank = False
            self._need_desc = True
            self._set_state("connected", getattr(self.dev.link, "port", "") or "")
        try:
            if self._need_desc:
                self._get_description()
            self._run_jobs()
            if self.dev is None:            # a reconnect job dropped the device
                return
            if self._clock() - self._last_status >= self.status_s:
                st = self.dev.status()
                self._last_status = self._clock()
                self.mode = st.mode
                self.status.emit(st)
                if self._compat_api is not None:     # stage-210: API level + firmware text
                    self._emit_compat(Compat("binary", self._compat_api[0], st.fw_version))
                    self._compat_api = None
                self._poll_state()
            poller = None if self.paused else POLLERS.get(self.mode)
            if poller is None:              # paused, Settings mode, or no STATUS yet
                self._pause(self.idle_s)
            else:
                getattr(self, poller)()
            self._timeouts = 0
        except Nak as e:
            self._timeouts = 0
            self.stats["naks"] += 1
            name = proto.ERRORS.get(e.code, hex(e.code))
            self.note.emit(name)
            self.event.emit(Event("nak", False, name, {"error": name, "request": cmd_name(e.cmd)}))
            self._pause(self.nak_s)
        except Timeout as e:
            self._timeouts += 1
            self.event.emit(Event("timeout", False, str(e), {"count": self._timeouts}))
            if self._timeouts >= self.MAX_TIMEOUTS:
                self._drop(f"{self._timeouts} timeouts in a row: {e}")
            else:
                self.note.emit(f"timeout: {e}")
        except proto.ProtocolError as e:
            self.note.emit(f"protocol: {e}")
            self.event.emit(Event("protocol", False, str(e)))
            self._pause(self.nak_s)
        except Exception as e:              # DeviceError, NoDevice (port lost), OSError, a job's link loss
            self._drop(f"{type(e).__name__}: {e}")

    def _done(self, job: str, ok: bool, msg: str) -> None:
        """A finished job: the text signal and the typed event."""
        self.job_done.emit(job, ok, msg)
        self.event.emit(Event("job", ok, msg, {"job": job}))

    def _emit_compat(self, c: Compat) -> None:
        if c != self._compat:
            self._compat = c
            self.compat.emit(c)

    def _no_port(self, e: BaseException) -> None:
        """The open failed. No port: poll the drives every drive_s. A port
        whose binary protocol does not answer: probe the firmware once."""
        if isinstance(e, NoDevice) and not port_busy(str(e)):
            self._probed = False
            if self._clock() - self._last_drive_poll < self.drive_s:
                return
            self._last_drive_poll = self._clock()
            try:
                kinds = {getattr(d, "kind", "") for d in self._drive_probe()}
            except Exception:
                kinds = set()
            self._emit_compat(Compat("iap") if "IAP" in kinds else
                              Compat("stock") if "STOCK_SHARING" in kinds else Compat("none"))
        elif isinstance(e, (Timeout, Nak, proto.ProtocolError)) and not self._probed:
            self._probed = True
            try:
                kind = self._firmware_probe(self.port)
            except Exception:
                kind = "none"
            self._emit_compat(Compat("shell_only") if kind == "shell_only" else Compat("none"))

    def _poll_scope(self) -> None:
        """Stage-315: ask only for a record newer than the one held for this mask
        (a new mask asks for any record, so a held record repaints). NAK
        NO_NEW_DATA is not an error: no note, no NAK count, a pause of idle_s.
        Firmware before stage-315 sends the record again (the library falls
        back); the key compare still drops it."""
        mask = self.mask                    # read once: the GUI thread may change it
        last = self._last_key
        try:
            if last is not None and last[1] == mask:
                waves = self.dev.waveform(mask, newer_than=last[0])
            else:
                waves = self.dev.waveform(mask)
        except Nak as e:
            if e.code != NO_NEW_DATA:
                raise
            self.stats["no_new"] += 1
            self._pause(self.idle_s)
            return
        self.stats["waves"] += 1
        key = (waves[0].frame_id, mask)
        if key != last:
            self._last_key = key
            self.stats["frames"] += 1
            self.frame.emit(ScopeFrame.from_waves(waves, time.time()))
        else:
            self.stats["dups"] += 1         # a transfer spent on a record already held
            self._pause(self.idle_s)

    def _get_description(self) -> None:
        """Once per connection. A NAK means firmware before stage-086; a bad
        reply (ProtocolError) is treated the same, so a description that cannot
        be parsed does not block every poll after it (review Q-6)."""
        fn = getattr(self.dev, "description", None)
        if fn is None:
            self._need_desc = False
            self.description.emit(None)
            self._compat_api = (None,)
            return
        try:
            d = fn()
        except (Nak, proto.ProtocolError) as e:
            self._need_desc = False
            why = proto.ERRORS.get(e.code, hex(e.code)) if isinstance(e, Nak) else f"bad reply: {e}"
            self.note.emit(f"no device description on this firmware ({why})")
            self.description.emit(None)
            self._compat_api = (None,)
            return
        self._need_desc = False
        self.description.emit(d)
        ident = getattr(d, "identity", None)
        self._compat_api = (ident.api_level if ident is not None else None,)

    @property
    def has_state(self) -> Optional[bool]:
        """The scope capability flag (read-only alias of caps["scope"])."""
        return self.caps["scope"]

    def _poll_state(self) -> None:
        """SCOPE_STATE, unless this firmware has shown it has none."""
        if self.caps["scope"] is False:
            return
        try:
            s = self.dev.scope_state()
        except Nak as e:
            if self.caps["scope"] is None:      # older image: no control surface
                self.caps["scope"] = False
                self.note.emit(f"no scope controls on this firmware "
                               f"(GET_SCOPE_STATE: {proto.ERRORS.get(e.code, hex(e.code))})")
                return
            raise
        self.caps["scope"] = True
        self.scope_state.emit(s)

    def _poll_meter(self) -> None:
        """One GET_METER, then a pause of meter_s. A blank meter (NAK NOT_READY,
        G-220) is a period, not an error: one `meter_blank` event and one note
        when it starts, one `meter_ok` when a reading comes back (review Q-7)."""
        self._read_meter()
        self._pause(self.meter_s)

    def _read_meter(self) -> None:
        try:
            m = self.dev.meter()
        except Nak as e:
            if e.code != NOT_READY:
                raise
            self.stats["naks"] += 1
            if not self._meter_blank:
                self._meter_blank = True
                self.note.emit(METER_BLANK_NOTE)
                self.event.emit(Event("meter_blank", False, "NOT_READY", {"t_unix": time.time()}))
            return
        self.caps["meter"] = True
        if self._meter_blank:
            self._meter_blank = False
            self.event.emit(Event("meter_ok", True, "", {"t_unix": time.time()}))
        if m.update_count != self._last_uc:
            self._last_uc = m.update_count
            self.stats["meter"] += 1
            self.meter.emit(MeterSample(time.time(), m))

    def _poll_siggen(self) -> None:
        """Generator mode: one GET_SIGGEN each status_s (the GUI's STATUS
        polls already hold the host lease of a host-owned output)."""
        if self.caps["siggen"] is not False and self._clock() - self._last_siggen >= self.status_s:
            self._read_siggen()
        else:
            self._pause(self.idle_s)

    def _read_siggen(self) -> None:
        """GET_SIGGEN -> the `siggen` signal. Firmware without it: the flag
        goes False, one note, `siggen(None)` once."""
        if self.caps["siggen"] is False:
            return
        self._last_siggen = self._clock()
        fn = getattr(self.dev, "siggen", None)
        try:
            if fn is None:
                raise Nak(proto.CMD_GET_SIGGEN, _nak_code("UNSUPPORTED"))
            s = fn()
        except Nak as e:
            if e.code in SIGGEN_ABSENT_NAKS and self.caps["siggen"] is None:
                self.caps["siggen"] = False
                self.note.emit(f"no generator control on this firmware "
                               f"(GET_SIGGEN: {proto.ERRORS.get(e.code, hex(e.code))})")
                self.siggen.emit(None)
                return
            raise
        self.caps["siggen"] = True
        self.siggen.emit(s)

    def _run_jobs(self) -> None:
        while True:
            try:
                job, arg = self._jobs.get_nowait()
            except queue.Empty:
                return
            if job == "reconnect":
                self._drop(None)
                self._fail_queued_jobs("reconnecting")
                self._set_state("searching", "port changed")
                return
            try:
                if job == "press":
                    self.dev.press(arg)
                    self._done(job, True, proto_button_name(arg))
                    self._last_status = -1e9        # a press may change the mode: poll now
                elif job == "screenshot":
                    self._screenshot_job(*arg)
                elif job == "set":
                    what, args = arg
                    method, readback = SETTERS[what]
                    try:
                        getattr(self.dev, method)(*args)
                    except Exception:
                        self.set_done.emit(what, False)
                        raise
                    self._done(job, True, f"{what} {' '.join(str(a) for a in args)}".strip())
                    self.set_done.emit(what, True)
                    if what == "mode":
                        self._last_status = -1e9    # STATUS knows the mode first: poll now
                    if READBACKS[readback] is not None:
                        getattr(self, READBACKS[readback])()
                elif job == "info":
                    self._info_job()
                elif job == "backup":
                    self._backup_job(arg)
                elif job == "shell":
                    try:
                        out = self.dev.shell(arg, timeout=5.0)
                    except Exception as e:
                        self.shell_out.emit(arg, f"error: {e}")
                        raise
                    self.shell_out.emit(arg, out)
                    self._done(job, True, arg)
            except Nak as e:
                name = proto.ERRORS.get(e.code, hex(e.code))
                what = f"{arg[0]} " if job == "set" else ""
                hint = (getattr(proto, "NAK_HINTS_BY_CMD", {}).get((e.cmd, name))
                        or proto.NAK_HINTS.get(name, ""))
                self._done(job, False, f"{what}refused: {name}: {hint}".rstrip(": "))
            except LocalFileError as e:
                self._done(job, False, str(e))      # stage-338: the link stays
            except Exception as e:
                # Every job reports (review Q-5: a non-ASCII shell line raised
                # UnicodeEncodeError and the job never ended). A link loss then
                # goes on to step(), which drops the device; any other error
                # leaves the link up and the next STATUS poll decides.
                self._done(job, False, f"{type(e).__name__}: {e}")
                if link_lost(e):
                    raise

    def _info_job(self) -> None:
        version = self.dev.ping()
        st = self.dev.status()
        state = desc = None
        if self.has_state:
            state = self.dev.scope_state()
        try:
            desc = self.dev.description()
        except Nak:
            pass
        self.info.emit({"version": version, "port": getattr(self.dev.link, "port", "") or "",
                        "status": st, "state": state, "description": desc})
        self._done("info", True, "")

    def _backup_job(self, root) -> None:
        from openscope import calbackup as cb
        try:
            folder = cb.make_backup(
                self.dev, root=root,
                progress=lambda part, done, total: self.backup_progress.emit(part, done, total),
                cancel=lambda: self._halt.is_set() or self._backup_cancel.is_set())
        except OSError as e:
            # make_backup reads the unit first, then writes the folder. A file
            # error names its file; a serial error (also an OSError) does not.
            if e.filename is None:
                self.backup_result.emit({"error": f"{type(e).__name__}: {e}"})
                raise
            err = local_file_error(e)
            self.backup_result.emit({"error": str(err)})
            raise err from e
        except Exception as e:
            self.backup_result.emit({"error": f"{type(e).__name__}: {e}"})
            raise
        v = cb.verify_backup(folder)
        info = cb.read_info(folder)
        self.backup_result.emit({"folder": str(folder), "uid": info["unit"]["uid"],
                                 "cal_crc32": info["files"][cb.CAL_FILE]["crc32"],
                                 "block_crc32": info["cal"]["block_crc32"],
                                 "verified": v.ok, "problems": list(v.problems)})
        self._done("backup", v.ok, "" if v.ok else "; ".join(v.problems))

    def _screenshot_job(self, path: str, hold: bool) -> None:
        from openscope.screen import save_png
        held = kept = False
        try:
            if hold and self.has_state:
                st = self.dev.scope_state()
                if st.running and st.trig_mode == 2:
                    # Trigger Single holds its one record already. STOP ... RUN would
                    # re-arm it on stage-300 firmware (RUN in Single takes a new
                    # record) and replace the record the user is looking at.
                    kept = True
                elif st.running:
                    self.dev.run_stop(False)
                    held = True
            s = self.dev.screenshot(cancel=self._halt.is_set)     # a close stops the dump
        finally:
            if held:
                self.dev.run_stop(True)     # a failed dump must not leave the scope stopped
        if held or hold:
            self._poll_state()
        try:
            save_png(path, s.w, s.h, s.indexed4, scale=2)
        except OSError as e:
            raise local_file_error(e, path) from e
        crc = "transport CRC ok, screen changed during capture" if s.torn else "CRC ok"
        how = ", held" if held else (", Single record kept" if kept else "")
        self._done("screenshot", True, f"{path} ({s.w}x{s.h}, {crc}{how})")

    def _fail_queued_jobs(self, why: str) -> None:
        while True:
            try:
                job, arg = self._jobs.get_nowait()
            except queue.Empty:
                return
            if job == "reconnect":
                continue
            if job == "set":
                self.set_done.emit(arg[0], False)
            if job == "shell":
                self.shell_out.emit(arg, f"error: {why}")
            if job == "backup":
                self.backup_result.emit({"error": why})
            self._done(job, False, why)


def proto_button_name(bid: int) -> str:
    return next((k for k, v in proto.BUTTONS.items() if v == bid), str(bid))


def default_drive_probe() -> list:
    """Removable drives, classified (library iapdrive; Windows only)."""
    import sys
    if sys.platform != "win32":
        return []
    from openscope import iapdrive
    return iapdrive.list_drives()


def default_firmware_probe(port: Optional[str]) -> str:
    from openscope.update import probe_firmware
    return probe_firmware(port)
