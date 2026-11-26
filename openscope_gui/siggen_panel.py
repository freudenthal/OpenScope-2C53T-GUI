"""Signal generator tab (stage-285).

* `SiggenView` (the tab): one large line with the waveform, frequency and
  amplitude in force, the output state, and a preview plot of two periods
  drawn from the reported state (`preview()`, a pure function that builds the
  cycle the way the firmware does, siggen_wave.c).
* `SiggenPanel` (the control panel): waveform, frequency (Hz or kHz),
  amplitude and duty cycle. Each field sends one `set("siggen", ...)` when its
  edit is finished (panels.EditSender). The set names only the edited field;
  the other fields go as None, so the library reads them from the unit first
  (Device.set_siggen) and a field edit never changes the output switch or a
  value changed at the unit's keys. Ranges and steps come from description
  section 6 (stage-282).
* The output button shows the reported `output_on`, never the click: large and
  red with "Output ON", grey with "Output off". A click sends only the output
  switch. Nothing in the GUI sends Output On by itself: not at connect, not
  after a tab change, not after a lost port.
* When the unit puts another value in force than the one sent (rounding,
  clamping), the field shows the unit's value and a line says so.
* Firmware without GET_SIGGEN: one line of text, everything disabled.

Codes (waveform numbers) are in tooltips only.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from . import labels
from .panels import EditSender, Panel, write_value
from .siggen_tables import TABLES

MODE_SIGGEN = 2
CYCLE = 100                 # samples per cycle (siggen_wave.h)
CODE_FLOOR = 20             # SIGGEN_CODE_FLOOR: the lowest DAC code of every cycle
DAC_FULL = 4095
VREF_V = 3.3                # DAC reference: code 4095 = 3.3 V
STEP_LEVELS = 8
OUT_STYLE_ON = ("QPushButton { background:#d32f2f; color:white; font-size:18px; font-weight:bold; "
                "padding:12px; border:2px solid #7f0000; border-radius:4px; }")
OUT_STYLE_OFF = ("QPushButton { background:#bdbdbd; color:black; font-size:18px; padding:12px; "
                 "border:1px solid #616161; border-radius:4px; }")
FREQ_UNITS = (("Hz", 1), ("kHz", 1000))
# Used only when the firmware has no description section 6 (stage-282 values).
DEFAULT_LIMITS = {"freq_min_hz": 1, "freq_max_hz": 50000, "amp_max_v": 3.0, "amp_step_v": 0.1,
                  "duty_min": 0, "duty_max": 100}


# ── pure functions ────────────────────────────────────────────────────
def cycle_codes(name: str, amp_dv: int, duty: int) -> Optional[List[int]]:
    """The 100 DAC codes of one cycle, as siggen_wave_build() makes them;
    None for a waveform name this program does not know."""
    amp = max(0, min(30, int(amp_dv)))
    duty = max(0, min(100, int(duty)))
    high = amp * DAC_FULL // 33
    tbl = TABLES.get(name)
    if tbl is not None:
        return [CODE_FLOOR + v * amp // 33 for v in tbl]
    out = []
    for i in range(CYCLE):
        if name == "Square":
            v = CODE_FLOOR + high if i < duty else CODE_FLOOR
        elif name == "Sawtooth":
            v = (CODE_FLOOR + i * high // duty) if i < duty else \
                (CODE_FLOOR + (CYCLE - i) * high // (CYCLE - duty))
        elif name == "Step":
            v = CODE_FLOOR + (i * STEP_LEVELS // CYCLE) * (high // 7)
        elif name == "Rev Step":
            v = CODE_FLOOR + high - (i * STEP_LEVELS // CYCLE) * (high // 7)
        elif name == "DC":
            v = CODE_FLOOR + high
        else:
            return None
        out.append(v)
    return out


def preview(name: str, freq_hz: float, amp_v: float, duty: int,
            periods: int = 2) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """Two periods of the output as the DAC holds them: (t, volts) with
    len(t) == len(volts) + 1 (step edges). t is in seconds; with frequency 0
    it is in periods. None for an unknown waveform."""
    codes = cycle_codes(name, int(round(amp_v * 10)), duty)
    if codes is None:
        return None
    v = np.array(codes * periods, dtype=float) * VREF_V / DAC_FULL
    n = len(v)
    period = 1.0 / freq_hz if freq_hz > 0 else 1.0
    t = np.arange(n + 1, dtype=float) * period / CYCLE
    return t, v


def time_scale(period_s: float) -> Tuple[float, str]:
    """(factor, unit) for a time axis of about two periods."""
    for k, unit in ((1.0, "s"), (1e3, "ms"), (1e6, "µs")):
        if period_s * k >= 1.0:
            return k, unit
    return 1e6, "µs"


def limits(info) -> Dict[str, float]:
    if info is None:
        return dict(DEFAULT_LIMITS)
    return {"freq_min_hz": max(1, info.freq_min_mhz // 1000), "freq_max_hz": info.freq_max_mhz // 1000,
            "amp_max_v": info.amp_max_mvpp / 1000.0, "amp_step_v": (info.amp_step_mv or 100) / 1000.0,
            "duty_min": info.duty_min, "duty_max": info.duty_max}


# ── the tab ───────────────────────────────────────────────────────────
class SiggenView(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        self.summary = QtWidgets.QLabel("—")
        f = self.summary.font()
        f.setPointSize(20)
        self.summary.setFont(f)
        self.output = QtWidgets.QLabel("")
        self.output.setStyleSheet("font-size:16px; font-weight:bold")
        self.note = QtWidgets.QLabel("")
        self.note.setWordWrap(True)
        self.plot = pg.PlotWidget()
        self.plot.showGrid(x=True, y=True, alpha=0.3)
        self.plot.setLabel("left", "Output", units="V")
        self.plot.setMouseEnabled(x=False, y=False)
        self.plot.hideButtons()
        self.curve = self.plot.plot([0, 1], [0], stepMode="center", pen=pg.mkPen("#f2994a", width=2))
        lay.addWidget(self.summary)
        lay.addWidget(self.output)
        lay.addWidget(self.note)
        lay.addWidget(self.plot, 1)
        self.state = None
        self.clear()

    def show_state(self, name: Optional[str], s, max_v: float = 3.0) -> None:
        self.state = s
        self.summary.setText(labels.siggen_summary(name, s))
        if s.output_on:
            self.output.setText(labels.SIGGEN_OUTPUT_ON)
            self.output.setStyleSheet("font-size:16px; font-weight:bold; color:#d32f2f")
            self.note.setText("")
        else:
            self.output.setText(labels.SIGGEN_OUTPUT_OFF)
            self.output.setStyleSheet("font-size:16px; font-weight:bold; color:#616161")
            self.note.setText(labels.SIGGEN_PREVIEW_OFF)
        p = preview(name or "", s.freq_hz, s.amplitude_v, s.duty_pct)
        if p is None:
            self.curve.setData([0, 1], [0])
            self.curve.hide()
            return
        t, v = p
        k, unit = time_scale(1.0 / s.freq_hz) if s.freq_hz > 0 else (1.0, "periods")
        self.plot.getAxis("bottom").setLabel(f"Time ({unit})" if s.freq_hz > 0 else "Periods")
        self.curve.setPen(pg.mkPen("#f2994a", width=2) if s.output_on else
                          pg.mkPen("#9e9e9e", width=2, style=QtCore.Qt.DashLine))
        self.curve.setData(t * k, v)
        self.curve.show()
        self.plot.setYRange(0, max(max_v, 0.1) * 1.1, padding=0)
        self.plot.setXRange(0, t[-1] * k, padding=0.02)

    def clear(self, text: str = "") -> None:
        self.state = None
        self.summary.setText("—")
        self.output.setText("")
        self.note.setText(text)
        self.curve.setData([0, 1], [0])
        self.curve.hide()


# ── the control panel ─────────────────────────────────────────────────
class SiggenPanel(Panel):
    mode = MODE_SIGGEN

    def __init__(self, worker, view: SiggenView, parent=None):
        super().__init__(parent)
        self.worker = worker
        self.view = view
        self.info = None                        # proto.SiggenInfo (section 6) or None
        self.lim = limits(None)
        self.waves: Dict[int, object] = {}      # id -> proto.SiggenWaveform
        self.s = None                           # the last reported proto.SiggenState
        self.pending: Optional[Tuple[str, object]] = None   # (field, value sent)
        self._check = False                     # set_done ok came: compare at the next state
        self.out_pending: Optional[bool] = None
        self.absent = False
        self._shown_hz: Optional[float] = None
        self._scale = 1

        lay = QtWidgets.QVBoxLayout(self)
        self.out_btn = QtWidgets.QPushButton(labels.SIGGEN_OUTPUT_OFF)
        self.out_btn.setMinimumHeight(56)
        self.out_btn.clicked.connect(self._toggle)
        lay.addWidget(self.out_btn)
        self.owner_lbl = QtWidgets.QLabel("")
        self.owner_lbl.setWordWrap(True)
        lay.addWidget(self.owner_lbl)

        box = QtWidgets.QGroupBox("Signal")
        fl = QtWidgets.QFormLayout(box)
        self.wave = QtWidgets.QComboBox()
        self.wave.setToolTip("The waveform at the output jack")
        fl.addRow("Waveform", self.wave)
        self.freq = QtWidgets.QDoubleSpinBox()
        self.freq.setKeyboardTracking(False)
        self.freq.setCorrectionMode(QtWidgets.QAbstractSpinBox.CorrectToNearestValue)
        self.freq_unit = QtWidgets.QComboBox()
        for name, k in FREQ_UNITS:
            self.freq_unit.addItem(name, k)
        self.freq_unit.activated.connect(self._unit_chosen)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.freq, 1)
        row.addWidget(self.freq_unit)
        fl.addRow("Frequency", row)
        self.amp = QtWidgets.QDoubleSpinBox()
        self.amp.setKeyboardTracking(False)
        self.amp.setSuffix(" V")
        self.amp.setToolTip("Peak-to-peak amplitude. The output goes from about 0 V up to this "
                            "value (no offset).")
        self.amp.setCorrectionMode(QtWidgets.QAbstractSpinBox.CorrectToNearestValue)
        fl.addRow("Amplitude (peak to peak)", self.amp)
        self.duty = QtWidgets.QSpinBox()
        self.duty.setKeyboardTracking(False)
        self.duty.setSuffix(" %")
        self.duty.setCorrectionMode(QtWidgets.QAbstractSpinBox.CorrectToNearestValue)
        fl.addRow("Duty cycle", self.duty)
        self.signal_box = box
        lay.addWidget(box)

        self.clamp_lbl = QtWidgets.QLabel("")
        self.clamp_lbl.setWordWrap(True)
        self.clamp_lbl.setStyleSheet("color:#b26a00; font-weight:bold")
        self.info_lbl = QtWidgets.QLabel("")
        self.info_lbl.setWordWrap(True)
        self.note_lbl = QtWidgets.QLabel(labels.SIGGEN_WAITING)
        self.note_lbl.setWordWrap(True)
        for w in (self.clamp_lbl, self.info_lbl, self.note_lbl):
            lay.addWidget(w)
        lay.addStretch(1)

        self.senders = {
            "waveform": EditSender(self.wave, lambda v: self._send_field("waveform", v)),
            "freq": EditSender(self.freq, lambda v: self._send_field("freq", v), value=self._freq_hz),
            "amp": EditSender(self.amp, lambda v: self._send_field("amp", v),
                              value=lambda: round(self.amp.value(), 1)),
            "duty": EditSender(self.duty, lambda v: self._send_field("duty", v)),
        }
        self._apply_limits()
        self._set_scale(1, keep=False)
        self.set_enabled(False)
        self._show_button()

    # ── Panel interface ───────────────────────────────────────────
    def set_description(self, d) -> None:
        self.info = getattr(d, "siggen", None) if d is not None else None
        self.lim = limits(self.info)
        self.waves = {w.id: w for w in (self.info.waveforms if self.info is not None else ())}
        self.wave.blockSignals(True)
        self.wave.clear()
        for w in self.waves.values():
            self.wave.addItem(w.name, w.id)
            self.wave.setItemData(self.wave.count() - 1, labels.waveform_tooltip(w), QtCore.Qt.ToolTipRole)
        self.wave.setCurrentIndex(-1)
        self.wave.blockSignals(False)
        self.senders["waveform"].reported(None)
        self._apply_limits()
        if self.s is not None:
            self._show_fields(self.s, force=False)
        self._show_notes()

    def set_state(self, s) -> None:
        """A reported proto.SiggenState: show it; sends nothing."""
        if not hasattr(s, "output_on") or not hasattr(s, "freq_mhz"):
            return
        self.absent = False
        force = None
        if self.pending is not None and self._check:
            field, asked = self.pending
            self.clamp_lbl.setText(self._clamp_text(field, asked, s))
            force = field                       # the edit is finished: show the unit's value
            self.pending = None
            self._check = False
        if self.out_pending is not None and s.output_on == self.out_pending:
            self.out_pending = None
        self.s = s
        self.set_enabled(True)
        self._show_fields(s, force=force)
        self._show_button()
        self._show_notes()
        self.view.show_state(self._name(s.waveform), s, self.lim["amp_max_v"])

    def clear(self) -> None:
        """No unit: nothing from the last connection."""
        self.absent = False
        self.stale()

    def stale(self) -> None:
        """The unit left generator mode (its output goes off): the last state
        is not true any more; wait for a new GET_SIGGEN."""
        self.s = None
        self.pending = None
        self._check = False
        self.out_pending = None
        self._shown_hz = None
        for snd in self.senders.values():
            snd.reported(None)
        self.clamp_lbl.setText("")
        self.set_enabled(False)
        self._show_button()
        self._show_notes()
        self.view.clear()

    def set_absent(self) -> None:
        """Firmware without generator control (GET_SIGGEN refused)."""
        self.stale()
        self.absent = True
        self._show_notes()
        self.view.clear(labels.SIGGEN_ABSENT)

    def set_enabled(self, on: bool) -> None:
        self.signal_box.setEnabled(on)
        self.wave.setEnabled(on and self.wave.count() > 0)
        self.out_btn.setEnabled(on and self.out_pending is None)
        self._duty_enabled()

    def set_done(self, what: str, ok: bool) -> None:
        """The worker's set_done for a generator set."""
        if what != "siggen":
            return
        if ok:
            self._check = self.pending is not None
            return
        self.pending = None
        self._check = False
        self.out_pending = None
        self.clamp_lbl.setText(labels.SIGGEN_REFUSED)
        if self.s is not None:
            self._show_fields(self.s, force="all")
        self.set_enabled(self.s is not None)
        self._show_button()

    # ── sending ───────────────────────────────────────────────────
    def _send_field(self, field: str, v) -> None:
        if self.s is None:                      # no state yet: nothing to change
            return
        self.pending = (field, v)
        self._check = False
        self.clamp_lbl.setText("")
        args = {"waveform": None, "freq": None, "amp": None, "duty": None}
        args[field] = v
        self.worker.set("siggen", args["waveform"], args["freq"], args["amp"], args["duty"], None)

    def _toggle(self) -> None:
        """A user click: the opposite of the reported output switch."""
        if self.s is None or self.out_pending is not None:
            return
        want = not self.s.output_on
        self.out_pending = want
        self.clamp_lbl.setText("")
        self._show_button()
        self.worker.set("siggen", None, None, None, None, want)

    # ── showing ───────────────────────────────────────────────────
    def _name(self, wid: int) -> Optional[str]:
        w = self.waves.get(wid)
        return w.name if w is not None else None

    def _freq_hz(self) -> int:
        return int(round(self.freq.value() * self._scale))

    def _apply_limits(self) -> None:
        lim = self.lim
        self.amp.blockSignals(True)
        self.amp.setDecimals(1 if lim["amp_step_v"] >= 0.1 else 2)
        self.amp.setRange(0.0, lim["amp_max_v"])
        self.amp.setSingleStep(lim["amp_step_v"])
        self.amp.blockSignals(False)
        self.duty.blockSignals(True)
        self.duty.setRange(int(lim["duty_min"]), int(lim["duty_max"]))
        self.duty.setSingleStep(5)
        self.duty.blockSignals(False)
        self._set_scale(self._scale, keep=True)

    def _set_scale(self, k: int, keep: bool) -> None:
        """Show the frequency in Hz (k=1) or kHz (k=1000); keep the value in Hz."""
        hz = self._freq_hz() if keep else None
        self._scale = k
        lo, hi = self.lim["freq_min_hz"] / k, self.lim["freq_max_hz"] / k
        self.freq.blockSignals(True)
        self.freq.setDecimals(0 if k == 1 else 3)
        self.freq.setRange(lo, hi)
        self.freq.setSingleStep(10 if k == 1 else 0.1)
        if hz is not None:
            self.freq.setValue(hz / k)
        self.freq.blockSignals(False)
        i = self.freq_unit.findData(k)
        if self.freq_unit.currentIndex() != i:
            self.freq_unit.blockSignals(True)
            self.freq_unit.setCurrentIndex(i)
            self.freq_unit.blockSignals(False)
        self.freq.setToolTip(f"From {labels.fmt_freq(self.lim['freq_min_hz'])} to "
                             f"{labels.fmt_freq(self.lim['freq_max_hz'])}")

    def _unit_chosen(self, _i) -> None:
        """A user change of the unit: the same frequency on the other scale; sends nothing."""
        self._set_scale(self.freq_unit.currentData(), keep=True)

    def _show_fields(self, s, force=None) -> None:
        """Write the reported values. A widget with the focus keeps its text,
        except the field named by `force` (an edit that just ended) or all."""
        hz = s.freq_mhz / 1000.0
        if hz != self._shown_hz and (not self.freq.hasFocus() or force in ("freq", "all")):
            self._shown_hz = hz                 # a new value: choose Hz or kHz for it
            self._set_scale(1000 if hz >= 1000 else 1, keep=False)
        values = {"waveform": (s.waveform, s.waveform),
                  "freq": (int(round(hz)), hz / self._scale),
                  "amp": (round(s.amp_mvpp / 1000.0, 1), s.amp_mvpp / 1000.0),
                  "duty": (s.duty_pct, s.duty_pct)}
        widgets = {"waveform": self.wave, "freq": self.freq, "amp": self.amp, "duty": self.duty}
        for field, (value, shown) in values.items():
            snd = self.senders[field]
            if force in (field, "all"):
                snd.reported(value)
                write_value(widgets[field], shown)
            else:
                snd.show_reported(value, shown)
        self._duty_enabled()

    def _duty_enabled(self) -> None:
        w = self.waves.get(self.s.waveform) if self.s is not None else None
        uses = w.has_duty if w is not None else self.s is not None and not self.waves
        self.duty.setEnabled(bool(uses) and self.signal_box.isEnabled())
        self.duty.setToolTip("" if uses else labels.SIGGEN_NO_DUTY)

    def _show_button(self) -> None:
        b = self.out_btn
        if self.out_pending is not None:
            b.setText(labels.SIGGEN_TURNING_ON if self.out_pending else labels.SIGGEN_TURNING_OFF)
            b.setEnabled(False)
        elif self.s is None:
            b.setText(labels.SIGGEN_OUTPUT_OFF if self.absent else "Output —")
            b.setEnabled(False)
        else:
            b.setText(labels.SIGGEN_OUTPUT_ON if self.s.output_on else labels.SIGGEN_OUTPUT_OFF)
            b.setEnabled(True)
        on = self.s is not None and self.s.output_on
        b.setStyleSheet(OUT_STYLE_ON if on else OUT_STYLE_OFF)
        b.setToolTip(labels.SIGGEN_ON_TIP if on else labels.SIGGEN_OFF_TIP)

    def _show_notes(self) -> None:
        s = self.s
        if self.absent:
            note = labels.SIGGEN_ABSENT
        elif s is None:
            note = labels.SIGGEN_WAITING
        elif self.info is not None and not self.info.output_path:
            note = labels.SIGGEN_NO_OUTPUT_PATH
        else:
            note = ""
        self.note_lbl.setText(note)
        self.note_lbl.setVisible(bool(note))
        lines = []
        if s is not None and s.output_on:
            lines.append(labels.SIGGEN_OWNER_HOST if s.owner == 2 else labels.SIGGEN_OWNER_UNIT)
            if s.actual_mhz == 0:
                if self.info is None or self.info.output_path:
                    lines.append(labels.SIGGEN_NO_SIGNAL)
            elif s.freq_mhz and abs(s.actual_mhz - s.freq_mhz) * 10000 >= s.freq_mhz:
                lines.append(labels.actual_freq_line(s.freq_hz, s.actual_hz))
        self.owner_lbl.setText("\n".join(lines))
        self.owner_lbl.setVisible(bool(lines))

    def _clamp_text(self, field: str, asked, s) -> str:
        lim = self.lim
        if field == "freq":
            got = s.freq_mhz / 1000.0
            if int(round(got)) == int(asked):
                return ""
            return labels.clamp_line(field, asked, got, got in (lim["freq_min_hz"], lim["freq_max_hz"]))
        if field == "amp":
            got = s.amp_mvpp / 1000.0
            if int(round(got * 10)) == int(round(asked * 10)):
                return ""
            return labels.clamp_line(field, asked, got, got in (0.0, lim["amp_max_v"]))
        if field == "duty":
            if s.duty_pct == asked:
                return ""
            return labels.clamp_line(field, asked, s.duty_pct,
                                     s.duty_pct in (lim["duty_min"], lim["duty_max"]))
        if field == "waveform" and s.waveform != asked:
            return labels.clamp_line(field, self._name(asked) or "?", self._name(s.waveform) or "?", False)
        return ""
