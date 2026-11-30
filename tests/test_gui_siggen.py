"""Signal generator tab (stage-285), offscreen: the preview function, the
words, and the window with a real Worker that is never started, so queued
jobs can be inspected. Needs the `gui` extra; skipped without it."""
from __future__ import annotations

import dataclasses
import os
import re
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _paths  # noqa: E402,F401
from openscope import proto  # noqa: E402

import test_gui_app as app_tests  # noqa: E402  (not its TestCases by name: they would run twice)
from test_gui_app import HAVE_QT, HEX, KEY_NAME, WindowCase, state, status  # noqa: E402

if HAVE_QT:
    import numpy as np
    from PySide6 import QtCore, QtTest
    from openscope_gui import labels
    from openscope_gui import siggen_panel as sp
    from openscope_gui.siggen_tables import TABLES

NAMES = ("Sine", "Square", "Sawtooth", "Half Wave", "Full Wave", "Step", "Rev Step", "Exp Rise",
         "Exp Fall", "DC", "Multi-tone", "Sinc Pulse", "Lorentz")
SINE, SQUARE = 0, 1


def siggen_info(output_path=True):
    waves = tuple(proto.SiggenWaveform(i, n in ("Square", "Sawtooth"), n) for i, n in enumerate(NAMES))
    return proto.SiggenInfo(output_path, 1000, 50_000_000, 1000, 3000, 100, 0, 100, waves)


def gen(wave=SQUARE, hz=1000, v=2.0, duty=50, on=False, owner=None, actual_hz=None):
    owner = (2 if on else 0) if owner is None else owner
    actual = int(round((hz if actual_hz is None else actual_hz) * 1000)) if on else 0
    return proto.SiggenState(1, wave, int(round(hz * 1000)), int(round(v * 1000)), duty, on, owner, actual)


@unittest.skipUnless(HAVE_QT, "PySide6/numpy/pyqtgraph not installed (pip install -e .[gui])")
class TestPreview(unittest.TestCase):
    def test_two_periods_of_a_square_as_the_dac_holds_them(self):
        t, v = sp.preview("Square", 1000, 3.0, 50)
        self.assertEqual((len(t), len(v)), (201, 200))           # step edges: one more than values
        self.assertAlmostEqual(t[-1], 0.002)                     # two periods of 1 kHz
        falls = int(np.sum(np.diff(v) < 0))
        self.assertEqual(falls, 2)                               # one high-to-low per period
        self.assertAlmostEqual(v.max(), 3742 * 3.3 / 4095, places=6)     # "3722 at 3.0 V, top 3742"
        self.assertAlmostEqual(v.min(), 20 * 3.3 / 4095, places=6)       # the code floor
        self.assertEqual(int(np.sum(v[:100] > 1.0)), 50)         # duty 50 %

    def test_sine_2_v_swings_2_v_and_duty_does_not_change_it(self):
        _, v = sp.preview("Sine", 100, 2.0, 50)
        self.assertAlmostEqual(v.max() - v.min(), 2.0, delta=0.01)
        _, v30 = sp.preview("Sine", 100, 2.0, 30)
        self.assertTrue(np.array_equal(v, v30))

    def test_every_waveform_of_section_6_has_a_preview(self):
        for name in NAMES:
            with self.subTest(name):
                codes = sp.cycle_codes(name, 30, 50)
                self.assertEqual(len(codes), 100)
                self.assertTrue(all(20 <= c <= 4095 for c in codes))
        self.assertIsNone(sp.preview("Arbitrary", 1000, 1.0, 50))
        self.assertEqual(sorted(TABLES), sorted(n for n in NAMES if n not in
                                                ("Square", "Sawtooth", "Step", "Rev Step", "DC")))

    def test_the_builder_cases_as_siggen_wave_c(self):
        self.assertEqual(sp.cycle_codes("DC", 30, 0), [3742] * 100)
        step = sp.cycle_codes("Step", 30, 0)
        self.assertEqual((step[0], step[12], step[13], step[99]), (20, 20, 20 + 531, 20 + 7 * 531))
        self.assertEqual(sp.cycle_codes("Rev Step", 30, 0)[0], 3742)
        saw = sp.cycle_codes("Sawtooth", 30, 100)
        self.assertEqual((saw[0], saw[99]), (20, 20 + 99 * 3722 // 100))   # duty 100: a pure rise
        self.assertEqual(sp.cycle_codes("Sawtooth", 30, 0)[0], 3742)        # duty 0: a pure fall
        self.assertEqual(sp.cycle_codes("Sine", 33, 0), sp.cycle_codes("Sine", 30, 0))  # clamped to 3.0 V
        self.assertEqual(sp.cycle_codes("Square", 0, 50), [20] * 100)

    def test_time_axis_unit(self):
        self.assertEqual(sp.time_scale(1 / 1000), (1e3, "ms"))
        self.assertEqual(sp.time_scale(1 / 50000), (1e6, "µs"))
        self.assertEqual(sp.time_scale(1.0), (1.0, "s"))


@unittest.skipUnless(HAVE_QT, "PySide6/numpy/pyqtgraph not installed (pip install -e .[gui])")
class TestWords(unittest.TestCase):
    def test_numbers_in_words(self):
        self.assertEqual(labels.fmt_freq(1000), "1 kHz")
        self.assertEqual(labels.fmt_freq(49019.6), "49.02 kHz")
        self.assertEqual(labels.fmt_freq(440), "440 Hz")
        self.assertEqual(labels.clamp_line("freq", 60000, 50000, True),
                         "Frequency limited to 50 kHz (asked: 60 kHz)")
        self.assertEqual(labels.clamp_line("amp", 3.3, 3.0, True), "Amplitude limited to 3.0 V (asked: 3.3 V)")
        self.assertEqual(labels.clamp_line("duty", 40, 45, False), "Duty cycle set to 45 % (asked: 40 %)")

    def test_api_level_3_is_known(self):
        self.assertGreaterEqual(labels.NEWEST_API_LEVEL, 3)
        self.assertIsNone(labels.compat_text(labels.Compat("binary", 3, "OpenScope Nov 26 2026 12:31:27")))

    def test_api_level_4_is_known(self):
        """Stage-315: level 4 (GET_WAVEFORM newer_than) gets no 'this program is older' note."""
        self.assertGreaterEqual(labels.NEWEST_API_LEVEL, 4)
        self.assertIsNone(labels.compat_text(labels.Compat("binary", 4, "OpenScope Nov 27 2026 12:00:00")))

    def test_api_level_5_is_known(self):
        """Stage-320: level 5 (section 7 flags, the update over USB) gets no note."""
        self.assertGreaterEqual(labels.NEWEST_API_LEVEL, 5)
        self.assertIsNone(labels.compat_text(labels.Compat("binary", 5, "OpenScope Nov 27 2026 12:00:00")))

    def test_api_level_6_is_known(self):
        """Stage-352: level 6 (SET_COUPLING, SCOPE_STATE coupling) gets no note."""
        self.assertEqual(labels.NEWEST_API_LEVEL, 6)
        self.assertIsNone(labels.compat_text(labels.Compat("binary", 6, "OpenScope Nov 29 2026 12:00:00")))

    def test_refusal_in_words(self):
        self.assertEqual(labels.job_words("set", False, "siggen refused: UNSUPPORTED_IN_MODE: hint"),
                         "Signal generator not changed: the unit is not in signal generator mode")
        self.assertEqual(labels.job_words("set", True, "siggen None 2000 None None None"),
                         "Signal generator changed")


class SiggenCase(WindowCase):
    """A stage-282 unit in generator mode: section 6 with 13 waveforms."""

    def setUp(self):
        super().setUp()
        self.gdesc = dataclasses.replace(self.desc, siggen=siggen_info())
        self.p = self.win.panels[2]
        self.v = self.win.gen_view

    def tearDown(self):
        super().tearDown()
        # Delete the windows now: a deferred delete would run in the next test
        # that runs an event loop (test_gui_worker's thread test has a 5 s budget).
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)

    def connect_gen(self, s=None, desc="section6"):
        w = self.win
        w._set_conn("connected", "COMFAKE")
        w._description(self.gdesc if desc == "section6" else desc)
        w._status(status(2))
        w._scope_state(state(mode=2))
        if s is not None:
            w._siggen(s)
        self.jobs()

    def focus(self, widget):
        self.win.activateWindow()
        widget.setFocus()
        self.app.processEvents()
        self.assertTrue(widget.hasFocus())

    def edit(self, widget, value):
        """A finished user edit: the value, then editingFinished."""
        widget.setValue(value)
        widget.editingFinished.emit()


class TestSiggenPanel(SiggenCase):
    def test_the_tab_has_the_panel_and_the_view(self):
        self.assertIsInstance(self.p, sp.SiggenPanel)
        self.assertIsInstance(self.v, sp.SiggenView)
        self.assertEqual(self.p.mode, 2)
        self.connect_gen(gen())
        self.assertEqual(self.win.tabs.currentIndex(), 2)
        self.assertIs(self.win.stack.currentWidget(), self.p)

    def test_disabled_and_waiting_until_a_state_comes(self):
        self.connect_gen()
        self.assertFalse(self.p.signal_box.isEnabled())
        self.assertFalse(self.p.out_btn.isEnabled())
        self.assertEqual(self.p.note_lbl.text(), labels.SIGGEN_WAITING)

    def test_a_state_fills_the_panel_and_sends_nothing(self):
        self.connect_gen(gen(SQUARE, 1000, 2.0, 30))
        p = self.p
        self.assertEqual(p.wave.currentText(), "Square")
        self.assertEqual((p.freq.value(), p.freq_unit.currentText()), (1.0, "kHz"))
        self.assertEqual((p.amp.value(), p.duty.value()), (2.0, 30))
        self.assertEqual(p.out_btn.text(), labels.SIGGEN_OUTPUT_OFF)
        self.assertTrue(p.signal_box.isEnabled())
        self.assertEqual(self.v.summary.text(), "Square · 1 kHz · 2.0 V peak to peak")
        for s in (gen(SINE, 440, 1.5, 50), gen(SQUARE, 25000, 3.0, 10, on=True)):
            self.win._siggen(s)
        self.assertEqual((p.wave.currentText(), p.freq.value(), p.amp.value()), ("Square", 25.0, 3.0))
        self.assertEqual(self.jobs(), [])
        self.assertEqual(self.p.senders["freq"].sent, 0)

    def test_each_field_change_queues_one_set_with_only_that_field(self):
        self.connect_gen(gen(SQUARE, 1000, 2.0, 50))
        p = self.p
        self.edit(p.freq, 2.5)                                   # kHz
        self.assertEqual(self.jobs(), [("set", ("siggen", (None, 2500, None, None, None)))])
        self.edit(p.amp, 1.2)
        self.assertEqual(self.jobs(), [("set", ("siggen", (None, None, 1.2, None, None)))])
        self.edit(p.duty, 25)
        self.assertEqual(self.jobs(), [("set", ("siggen", (None, None, None, 25, None)))])
        p.wave.setCurrentIndex(p.wave.findData(SINE))
        p.wave.activated.emit(p.wave.currentIndex())
        self.assertEqual(self.jobs(), [("set", ("siggen", (SINE, None, None, None, None)))])
        p.freq.editingFinished.emit()                            # no change: nothing
        self.assertEqual(self.jobs(), [])

    def test_enter_then_focus_out_is_one_set(self):
        self.connect_gen(gen(SQUARE, 1000, 2.0, 50))
        p = self.p
        self.focus(p.amp)
        p.amp.selectAll()
        QtTest.QTest.keyClicks(p.amp, "1.5")
        QtTest.QTest.keyClick(p.amp, QtCore.Qt.Key_Return)
        self.focus(p.duty)
        self.assertEqual(self.jobs(), [("set", ("siggen", (None, None, 1.5, None, None)))])

    def test_typed_text_survives_state_updates(self):
        self.connect_gen(gen(SQUARE, 1000, 2.0, 50))
        p = self.p
        self.focus(p.freq)
        p.freq.selectAll()
        QtTest.QTest.keyClicks(p.freq, "3.3")
        self.win._siggen(gen(SQUARE, 1000, 2.0, 50))
        self.win._siggen(gen(SQUARE, 1200, 2.0, 50))             # the unit's keys changed it
        self.assertEqual(p.freq.cleanText(), "3.3")
        self.assertEqual(self.jobs(), [])
        QtTest.QTest.keyClick(p.freq, QtCore.Qt.Key_Return)
        self.assertEqual(self.jobs(), [("set", ("siggen", (None, 3300, None, None, None)))])

    def test_unit_follows_the_value_and_a_unit_change_sends_nothing(self):
        self.connect_gen(gen(SQUARE, 500))
        p = self.p
        self.assertEqual((p.freq.value(), p.freq_unit.currentText()), (500.0, "Hz"))
        p.freq_unit.setCurrentIndex(p.freq_unit.findText("kHz"))
        p.freq_unit.activated.emit(p.freq_unit.currentIndex())
        self.assertEqual((p.freq.value(), p.freq.decimals()), (0.5, 3))
        p.freq.editingFinished.emit()                            # the same 500 Hz: nothing
        self.assertEqual(self.jobs(), [])
        self.win._siggen(gen(SQUARE, 20000))
        self.assertEqual((p.freq.value(), p.freq_unit.currentText()), (20.0, "kHz"))
        self.assertEqual((p.freq.minimum(), p.freq.maximum()), (0.001, 50.0))   # section 6 limits

    def test_duty_only_for_waveforms_that_use_it(self):
        self.connect_gen(gen(SINE))
        self.assertFalse(self.p.duty.isEnabled())
        self.assertEqual(self.p.duty.toolTip(), labels.SIGGEN_NO_DUTY)
        self.win._siggen(gen(SQUARE))
        self.assertTrue(self.p.duty.isEnabled())
        self.win._siggen(gen(2))                                 # Sawtooth
        self.assertTrue(self.p.duty.isEnabled())

    def test_output_click_sends_only_the_switch_and_shows_the_reported_state(self):
        self.connect_gen(gen(on=False))
        b = self.p.out_btn
        self.assertEqual((b.text(), b.styleSheet()), (labels.SIGGEN_OUTPUT_OFF, sp.OUT_STYLE_OFF))
        b.click()
        self.assertEqual(self.jobs(), [("set", ("siggen", (None, None, None, None, True)))])
        self.assertEqual((b.text(), b.isEnabled()), (labels.SIGGEN_TURNING_ON, False))
        b.click()                                                # a second click while waiting
        self.assertEqual(self.jobs(), [])
        self.win._set_done("siggen", True)
        self.win._siggen(gen(on=True))
        self.assertEqual((b.text(), b.styleSheet(), b.isEnabled()),
                         (labels.SIGGEN_OUTPUT_ON, sp.OUT_STYLE_ON, True))
        self.assertEqual(self.v.output.text(), labels.SIGGEN_OUTPUT_ON)
        b.click()
        self.assertEqual(self.jobs(), [("set", ("siggen", (None, None, None, None, False)))])

    def test_a_refused_output_set_shows_the_reported_state(self):
        self.connect_gen(gen(on=False))
        b = self.p.out_btn
        b.click()
        self.jobs()
        self.win._set_done("siggen", False)
        self.assertEqual((b.text(), b.isEnabled()), (labels.SIGGEN_OUTPUT_OFF, True))
        self.assertEqual(self.p.clamp_lbl.text(), labels.SIGGEN_REFUSED)
        b.click()                                                # it can be sent again
        self.assertEqual(self.jobs(), [("set", ("siggen", (None, None, None, None, True)))])

    def test_a_refused_field_set_goes_back_to_the_value_in_force(self):
        self.connect_gen(gen(SQUARE, 1000, 2.0, 50))
        self.edit(self.p.amp, 2.7)
        self.jobs()
        self.win._set_done("siggen", False)
        self.assertEqual(self.p.amp.value(), 2.0)
        self.edit(self.p.amp, 2.7)                               # the same edit can be sent again
        self.assertEqual(self.jobs(), [("set", ("siggen", (None, None, 2.7, None, None)))])

    def test_a_clamped_value_shows_the_units_value_and_a_line(self):
        self.connect_gen(gen(SQUARE, 1000, 2.0, 50))
        p = self.p
        p.freq.setMaximum(60.0)                                  # as the bench: wider than section 6
        self.focus(p.freq)
        p.freq.selectAll()
        QtTest.QTest.keyClicks(p.freq, "60")
        QtTest.QTest.keyClick(p.freq, QtCore.Qt.Key_Return)
        self.assertEqual(self.jobs(), [("set", ("siggen", (None, 60000, None, None, None)))])
        self.win._set_done("siggen", True)
        self.win._siggen(gen(SQUARE, 50000, 2.0, 50))            # the read-back: clamped
        self.assertEqual((p.freq.value(), p.freq_unit.currentText()), (50.0, "kHz"))   # focus or not
        self.assertEqual(p.clamp_lbl.text(), "Frequency limited to 50 kHz (asked: 60 kHz)")
        self.edit(p.amp, 1.0)                                    # the next edit clears the line
        self.assertEqual(p.clamp_lbl.text(), "")

    def test_a_value_in_force_as_sent_gives_no_line(self):
        self.connect_gen(gen(SQUARE, 1000, 2.0, 50))
        self.edit(self.p.freq, 2.0)
        self.win._set_done("siggen", True)
        self.win._siggen(gen(SQUARE, 2000, 2.0, 50))
        self.assertEqual(self.p.clamp_lbl.text(), "")

    def test_owner_and_actual_frequency_lines(self):
        self.connect_gen(gen(SQUARE, 50000, on=True, owner=2, actual_hz=49019.6))
        text = self.p.owner_lbl.text()
        self.assertIn(labels.SIGGEN_OWNER_HOST, text)
        self.assertIn("The unit makes 49.02 kHz", text)
        self.win._siggen(gen(SQUARE, 1000, on=True, owner=1, actual_hz=1000.05))
        self.assertEqual(self.p.owner_lbl.text(), labels.SIGGEN_OWNER_UNIT)   # 0.005 %: no line
        self.win._siggen(gen(on=False))
        self.assertFalse(self.p.owner_lbl.isVisibleTo(self.win))

    def test_leaving_generator_mode_forgets_the_state_and_sends_nothing(self):
        self.connect_gen(gen(on=True))
        self.win._status(status(0))                              # the unit went to scope mode
        b = self.p.out_btn
        self.assertEqual((b.text(), b.isEnabled()), ("Output —", False))
        self.assertEqual(self.v.summary.text(), "—")
        self.assertEqual(self.p.note_lbl.text(), labels.SIGGEN_WAITING)
        self.win._status(status(2))
        self.assertEqual(self.jobs(), [])

    def test_reconnect_with_output_off_sends_nothing(self):
        self.connect_gen(gen(SQUARE, 1000, 3.0, 50, on=True, owner=2))
        self.win._set_conn("disconnected", "NoDevice: port lost")
        self.assertEqual(self.p.out_btn.text(), "Output —")
        self.connect_gen(gen(SQUARE, 1000, 3.0, 50, on=False))   # the host lease turned it off
        self.assertEqual(self.p.out_btn.text(), labels.SIGGEN_OUTPUT_OFF)
        self.assertEqual(self.jobs(), [])
        self.assertEqual(sum(s.sent for s in self.p.senders.values()), 0)

    def test_firmware_without_generator_control(self):
        self.connect_gen(desc=self.desc)                         # no section 6
        self.win._siggen(None)
        self.assertEqual(self.p.note_lbl.text(), labels.SIGGEN_ABSENT)
        self.assertFalse(self.p.out_btn.isEnabled())
        self.assertFalse(self.p.signal_box.isEnabled())
        self.assertEqual(self.v.note.text(), labels.SIGGEN_ABSENT)
        self.win._set_conn("disconnected", "x")                  # forgotten at the next connect
        self.assertEqual(self.p.note_lbl.text(), labels.SIGGEN_WAITING)

    def test_no_output_path_says_so(self):
        self.connect_gen(gen(), desc=dataclasses.replace(self.desc, siggen=siggen_info(output_path=False)))
        self.assertEqual(self.p.note_lbl.text(), labels.SIGGEN_NO_OUTPUT_PATH)

    def test_the_preview_follows_the_reported_state(self):
        self.connect_gen(gen(SQUARE, 1000, 3.0, 50, on=True))
        x, y = self.v.curve.getData()
        self.assertTrue(self.v.curve.isVisible())
        self.assertAlmostEqual(x[-1], 2.0)                       # two periods, in ms
        self.assertIn("ms", self.v.plot.getAxis("bottom").labelText)
        self.win._siggen(gen(SINE, 100, 2.0, 50))                # output off: still drawn, grey
        self.assertEqual(self.v.note.text(), labels.SIGGEN_PREVIEW_OFF)


class TestNoCodesInTheSignalGeneratorTab(SiggenCase):
    visible_texts = app_tests.TestNoCodesVisible.visible_texts

    def test_no_hex_code_or_key_name_with_default_view(self):
        self.connect_gen(gen(SQUARE, 50000, 3.0, 50, on=True, owner=2, actual_hz=49019.6))
        self.p.out_btn.click()                                   # "Turning off…"
        self.win._job_done("set", False, "siggen refused: UNSUPPORTED_IN_MODE: hint")
        self.win._set_done("siggen", False)
        texts = self.visible_texts() + [self.p.owner_lbl.text(), self.v.summary.text()]
        self.assertTrue(any("Square" in t for t in texts))
        self.assertTrue(any("kHz" in t for t in texts))
        self.assertEqual([t for t in texts if HEX.search(t)], [])
        self.assertEqual([t for t in texts if KEY_NAME.search(t)], [])
        words = [re.sub(r"<[^>]+>", "", t) for t in texts]
        self.assertEqual([t for t in words if re.search(r"owner|waveform \d|UNSUPPORTED|mHz", t)], [])


if __name__ == "__main__":
    unittest.main()
