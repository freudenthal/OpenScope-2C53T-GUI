"""gui/labels.py: practical-unit text from a real device description.

No Qt needed (labels.py is pure). The fixture is the raw DESCRIPTION payload
of bench unit #1 on guest-coldtrace-2910cef (2026-11-23, CH1 probe x10)."""
from __future__ import annotations

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _paths  # noqa: E402,F401  (this repo and the openscope library)
from openscope import proto  # noqa: E402
from openscope_gui import labels  # noqa: E402

# GET_DESCRIPTION reply payload, 239 B, from the unit (stage-087 step 1).
REAL_DESCRIPTION = bytes.fromhex(
    "01016c002000150000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000fe30100010ac30000029361000002ca3000"
    "00027f13000002bf09000002e204000002f40100000202680020000a0200000000000000000000000000000000"
    "00000000335306000173ce090002404b1300024db8270002c05a7d00018e339e00010000000000000000000000"
    "0000000000000000005a43040001666a090002a6bc120002daa3250002a77e64000100ebbe0001030c009cff64"
    "00800001ce0001fee40402000a01")
HEX = re.compile(r"0x[0-9A-Fa-f]")


def desc():
    return proto.parse_description(REAL_DESCRIPTION)


def state(tb=0x10, r1=7, r2=7, probe=(10, 1), src=0, level=38, running=True, tier=2, rate=12490,
          coupling=(0, 0)):
    ch = (proto.ScopeChannel(True, r1, 2, 26030850), proto.ScopeChannel(True, r2, 2, 2466778))
    return proto.ScopeState(1, 0, running, tb, tb, tier, 0, 0, src, level, rate, 0xAF, 32, ch, probe,
                            coupling)


class TestFixture(unittest.TestCase):
    def test_real_description_parses(self):
        d = desc()
        self.assertEqual(len(REAL_DESCRIPTION), 239)
        self.assertEqual((d.samples_per_div, d.counts_per_div, d.probe), (32, 32, (10, 1)))
        self.assertEqual(d.sample_rate(0x10), 12490)
        self.assertIsNone(d.sample_rate(0x08))


class TestNumbers(unittest.TestCase):
    def test_time_rate_volts(self):
        self.assertEqual(labels.fmt_time_div(32 / 12490), "2.56 ms/div")
        self.assertEqual(labels.fmt_time_div(32 / 123663), "259 µs/div")
        self.assertEqual(labels.fmt_time_div(None), "timebase not calibrated")
        self.assertEqual(labels.fmt_rate(12490), "12.49 kS/s")
        self.assertEqual(labels.fmt_rate(500), "500 S/s")
        self.assertEqual(labels.fmt_rate(0), "no trusted sample rate")
        self.assertEqual(labels.fmt_volts_div(1.37), "1.37 V/div")
        self.assertEqual(labels.fmt_volts_div(0.04295), "43 mV/div")
        self.assertEqual(labels.fmt_volts(0.47, signed=True), "+470 mV")
        self.assertEqual(labels.fmt_volts(-1.2, signed=True), "-1.2 V")


class TestTimebaseItems(unittest.TestCase):
    def test_measured_provisional_and_hidden(self):
        items = labels.timebase_items(desc())
        self.assertEqual([i.value for i in items], list(range(0x0D, 0x15)))   # 0x00-0x0C hidden
        by = {i.value: i for i in items}
        self.assertEqual(by[0x10].text, "2.56 ms/div")
        self.assertEqual(by[0x0D].text, "≈ 259 µs/div")
        self.assertEqual(by[0x10].tooltip, "Timebase code 0x10, 12,490 samples/s, measured")

    def test_show_uncalibrated(self):
        items = labels.timebase_items(desc(), show_uncalibrated=True)
        self.assertEqual(len(items), 21)
        self.assertEqual(items[3].text, "Not calibrated (3)")
        self.assertIn("0x03", items[3].tooltip)

    def test_current_hidden_code_is_listed_without_code(self):
        items = labels.timebase_items(desc(), current=0x08)
        cur = [i for i in items if i.value == 0x08]
        self.assertEqual(cur[0].text, "Not calibrated")

    def test_no_description(self):
        self.assertEqual(labels.timebase_items(None), [])
        self.assertEqual([i.text for i in labels.timebase_items(None, current=5)], ["Not calibrated"])


def desc21():
    """A stage-250 DESCRIPTION: all 21 codes have a rate (EXP-74 ladder),
    0x00-0x0B provisional, 0x0C-0x14 measured."""
    rates = ([125_000_000] * 5 + [50_000_000, 25_000_000, 12_500_000, 5_000_000, 2_500_000,
             1_250_000, 500_000, 250_000, 125_000, 50_000, 25_000, 12_500, 5_000, 2_500, 1_250, 500])
    tiers = [1] * 12 + [2] * 9
    return proto.Description(1, samples_per_div=32, rates=tuple(zip(rates, tiers)), counts_per_div=32)


class TestTimebaseDuplicates(unittest.TestCase):
    def test_one_item_per_rate(self):
        items = labels.timebase_items(desc21())
        texts = [i.text for i in items]
        self.assertEqual(len(texts), len(set(texts)))
        self.assertEqual(len(items), 17)                  # 0x00-0x04 give one item
        self.assertEqual(items[0].value, 0x00)
        self.assertEqual(items[0].text, "≈ 256 ns/div")
        self.assertIn("0x01, 0x02, 0x03, 0x04 give the same rate", items[0].tooltip)
        self.assertEqual(items[1].value, 0x05)
        self.assertNotIn("same rate", items[1].tooltip)
        self.assertEqual([i.value for i in items][-9:], list(range(0x0C, 0x15)))

    def test_current_duplicate_code_takes_the_item(self):
        items = labels.timebase_items(desc21(), current=0x03)
        self.assertEqual(len(items), 17)
        self.assertEqual(items[0].value, 0x03)            # the combo can select what is in force
        self.assertIn("Timebase code 0x03", items[0].tooltip)
        self.assertIn("0x00, 0x01, 0x02, 0x04 give the same rate", items[0].tooltip)

    def test_show_uncalibrated_lists_every_code(self):
        items = labels.timebase_items(desc21(), show_uncalibrated=True)
        self.assertEqual([i.value for i in items], list(range(21)))
        self.assertIn("0x00, 0x01, 0x03, 0x04 give the same rate", items[2].tooltip)

    def test_real_fixture_unchanged(self):
        self.assertEqual([i.value for i in labels.timebase_items(desc())], list(range(0x0D, 0x15)))


class TestVdivItems(unittest.TestCase):
    def test_probe_included_and_sorted(self):
        items = labels.vdiv_items(desc(), 1, probe=10)
        self.assertEqual([i.value for i in items], [4, 5, 6, 7, 8, 9])         # 0-3 hidden
        by = {i.value: i for i in items}
        self.assertEqual(by[6].text, "12.6 V/div")
        self.assertEqual(by[4].text, "≈ 4.15 V/div")
        self.assertEqual(by[6].tooltip, "Range 6, 39.51 mV/count at the BNC, measured, probe ×10")
        x1 = {i.value: i.text for i in labels.vdiv_items(desc(), 1, probe=1)}
        self.assertEqual(x1[6], "1.26 V/div")

    def test_ch2_and_uncalibrated(self):
        items = labels.vdiv_items(desc(), 2, probe=1, show_uncalibrated=True)
        self.assertEqual(len(items), 10)
        self.assertEqual(items[-1].text, "Not calibrated (3)")     # no-volts ranges sort last


class TestNoCodesVisible(unittest.TestCase):
    def test_item_texts_have_no_hex(self):
        d = desc()
        texts = [i.text for i in labels.timebase_items(d, True)]
        for ch in (1, 2):
            texts += [i.text for i in labels.vdiv_items(d, ch, 10, True)]
        texts += labels.state_lines(state(), d)
        texts.append(labels.scope_status(state(), d))
        self.assertFalse([t for t in texts if HEX.search(t)])


class TestLevel(unittest.TestCase):
    def test_volts_on_source_channel_with_probe(self):
        ls = labels.level_scale(desc(), state(r1=7, probe=(10, 1)))
        self.assertEqual(ls.unit, "V")
        # 26.03 V/div / 32 counts/div * 256/206 counts per level step
        self.assertAlmostEqual(ls.step, 2603085 * 10 / 1e6 / 32 * 256 / 206, places=6)
        self.assertEqual(ls.level(ls.value(38)), 38)
        self.assertEqual(ls.level(1e9), 100)

    def test_percent_when_no_volts_meaning(self):
        ls = labels.level_scale(desc(), state(r1=2))
        self.assertEqual(ls.unit, "%")
        self.assertIn("% of screen", ls.text(10))

    def test_tooltip_has_the_register(self):
        self.assertIn("0xAF", labels.level_tooltip(state()))


class TestStateWords(unittest.TestCase):
    def test_lines(self):
        lines = labels.state_lines(state(), desc())
        self.assertEqual(lines[0], "Running · 2.56 ms/div · 12.49 kS/s (measured)")
        self.assertEqual(lines[1], "CH1 26 V/div (probe ×10, measured)")
        self.assertTrue(lines[3].startswith("Trigger Auto · Rising edge · CH1 · level +"))

    def test_coupling_words(self):
        """stage-352: AC shows in the channel words; DC (the normal case) does not."""
        lines = labels.state_lines(state(coupling=(1, 0)), desc())
        self.assertEqual(lines[1], "CH1 26 V/div (probe ×10, AC, measured)")
        self.assertNotIn("DC", lines[2])
        self.assertNotIn("AC", labels.state_lines(state(coupling=None), desc())[1])

    def test_coupling_items(self):
        items = labels.coupling_items()
        self.assertEqual([(i.value, i.text) for i in items], [(0, "DC"), (1, "AC")])
        self.assertIn("7.5 Hz", items[1].tooltip)

    def test_coupling_info_row(self):
        st = proto.Status(1, 0, 90, proto.FLAG_CAPTURE_READY, 4100, 1000, 0, 0, "fw")
        rows = dict(labels.info_lines("fw", "COM7", st, state(coupling=(0, 1)), None))
        self.assertEqual(rows["Coupling"], "CH1 DC, CH2 AC")
        rows = dict(labels.info_lines("fw", "COM7", st, state(coupling=None), None))
        self.assertEqual(rows["Coupling"], "not reported by this firmware")

    def test_single_in_words(self):
        s = proto.ScopeState(1, 0, True, 0x10, 0x10, 2, 2, 0, 0, 0, 12490, 0x80, 32, state().ch, (10, 1))
        self.assertTrue(labels.state_lines(s, desc())[0].startswith("Single capture (Run returns to continuous)"))
        self.assertTrue(labels.scope_status(s, desc()).startswith("Single capture · 2.56 ms/div"))
        self.assertEqual(labels.frame_notes(FakeFrame(), s, desc())[0], "single record")

    def test_stopped_and_uncalibrated(self):
        s = state(running=False, tb=0x08, tier=0, rate=0)
        line = labels.state_lines(s, desc())[0]
        self.assertEqual(line, "Stopped (held record) · timebase not calibrated · no trusted sample rate")


class FakeFrame:
    def __init__(self, tb=0x10, r1=7, rate=12490, tier="measured"):
        self.timebase_idx, self.sample_rate_hz, self.timebase_tier = tb, rate, tier
        self.waves = (proto.Waveform(1, 0, proto.WAVE_FLAG_TB_MEASURED, tb, r1, 1024, 24, rate,
                                     26030850 if r1 == 7 else 12600000, 32, 24, bytes(range(256)) * 4),)


class TestFrameNotes(unittest.TestCase):
    def test_held_record_in_words(self):
        f = FakeFrame(tb=0x0F, r1=6)
        notes = labels.frame_notes(f, state(running=False, tb=0x10, r1=7), desc())
        self.assertEqual(notes[0], "held record")
        self.assertIn("record taken at 1.28 ms/div (now 2.56 ms/div)", notes[1])
        self.assertIn("CH1 12.6 V/div (now 26 V/div)", notes[1])
        self.assertFalse(HEX.search(" ".join(notes)))

    def test_status_bar(self):
        txt = labels.scope_status(state(), desc(), FakeFrame())
        self.assertEqual(txt, "Running · 2.56 ms/div · 12.49 kS/s (measured)")
        txt = labels.scope_status(None, desc(), FakeFrame(tb=0x08, rate=0, tier="none"))
        self.assertIn("timebase not calibrated", txt)


class TestTriggerNotes(unittest.TestCase):
    def test_level_outside_the_ch1_signal(self):
        f = FakeFrame()
        f.waves = (proto.Waveform(1, 0, 0, 0x10, 7, 1024, 24, 12490, 26030850, 32, 24,
                                  bytes([10, 100]) * 512),)               # CH1 10..100 counts
        d = desc()
        # level +21 fires at 126 counts: above the signal (the user's case, stage-087 run 3)
        self.assertEqual(labels.trigger_counts(d, state(level=21)), 126)
        self.assertIn("trigger level outside the CH1 signal", labels.frame_notes(f, state(level=21), d))
        lv = labels.level_for_counts(d, 55)
        self.assertEqual(labels.trigger_counts(d, state(level=lv)), 55)
        self.assertNotIn("trigger level outside the CH1 signal", labels.frame_notes(f, state(level=lv), d))

    def test_ch2_source_works(self):
        # stage-091 (G-320 closed): CH2 is a plain, measured item; no warning note
        self.assertTrue(labels.CH2_TRIGGER_WORKS)
        items = labels.source_items()
        self.assertEqual([i.text for i in items], ["CH1", "CH2"])
        self.assertEqual(items[1].tier, "measured")
        self.assertNotIn(labels.CH2_SOURCE_NOTE, labels.frame_notes(FakeFrame(), state(src=1), desc()))
        self.assertNotIn("not working", labels.state_lines(state(src=1), desc())[3])
        self.assertEqual((labels.trigger_channel(state(src=0)), labels.trigger_channel(state(src=1))), (0, 1))

    def test_ch2_source_marked_on_an_older_image(self):
        labels.CH2_TRIGGER_WORKS = False
        try:
            self.assertEqual([i.text for i in labels.source_items()], ["CH1", "CH2 (not working yet)"])
            self.assertIn(labels.CH2_SOURCE_NOTE, labels.frame_notes(FakeFrame(), state(src=1), desc()))
            self.assertIn("CH2 (not working yet)", labels.state_lines(state(src=1), desc())[3])
            self.assertEqual(labels.trigger_channel(state(src=1)), 0)
        finally:
            labels.CH2_TRIGGER_WORKS = True

    def test_level_outside_the_ch2_signal(self):
        f = FakeFrame()
        f.waves = (proto.Waveform(1, 0, 0, 0x10, 7, 1024, 24, 12490, 26030850, 32, 24, bytes([10, 100]) * 512),
                   proto.Waveform(1, 1, 0, 0x10, 7, 1024, 24, 12490, 2466778, 32, 24, bytes([112, 198]) * 512))
        d = desc()
        lv1 = labels.level_for_counts(d, 55)                   # inside CH1, below CH2
        lv2 = labels.level_for_counts(d, 155)                  # inside CH2, above CH1
        self.assertIn("trigger level outside the CH2 signal", labels.frame_notes(f, state(src=1, level=lv1), d))
        self.assertEqual([n for n in labels.frame_notes(f, state(src=1, level=lv2), d) if "outside" in n], [])
        self.assertIn("trigger level outside the CH1 signal", labels.frame_notes(f, state(src=0, level=lv2), d))


# stage-342: the window made the status red when a note started with one of these
OLD_RED_PREFIXES = ("held record", "single record", "record taken", "trigger level outside",
                    "the unit triggers on CH1")


class TestFrameNoteKinds(unittest.TestCase):
    """frame_note_items() (stage-342): every note has a kind; the red kinds are
    the 5 texts the window used to match with startswith."""

    def check(self, kind, frame, st, d=None):
        items = labels.frame_note_items(frame, st, d if d is not None else desc())
        self.assertEqual(labels.frame_notes(frame, st, d if d is not None else desc()),
                         [t for _, t in items])
        for k, t in items:
            self.assertIn(k, labels.FRAME_NOTE_KINDS, t)
            self.assertEqual(k in labels.WARN_NOTE_KINDS, t.startswith(OLD_RED_PREFIXES), t)
        self.assertIn(kind, [k for k, _ in items])
        return dict(items)[kind]

    def test_the_red_kinds_are_the_old_prefixes(self):
        self.assertEqual(len(labels.WARN_NOTE_KINDS), len(OLD_RED_PREFIXES))
        self.assertLessEqual(labels.WARN_NOTE_KINDS, set(labels.FRAME_NOTE_KINDS))

    def test_uncalibrated(self):
        t = self.check("uncalibrated", FakeFrame(tb=0x08, rate=0, tier="none"), None)
        self.assertEqual(t, "timebase not calibrated")

    def test_provisional(self):
        self.assertEqual(self.check("provisional", FakeFrame(tier="provisional"), None),
                         "sample rate provisional")

    def test_rate_withheld(self):
        f = FakeFrame()
        f.waves = (proto.Waveform(1, 0, proto.WAVE_FLAG_TB_MEASURED | proto.WAVE_FLAG_TB_DISAGREES,
                                  0x10, 7, 1024, 24, 12490, 26030850, 32, 24, bytes(range(256)) * 4),)
        self.assertTrue(self.check("rate_withheld", f, None).startswith("rate withheld"))

    def test_held(self):
        self.assertEqual(self.check("held", FakeFrame(), state(running=False)), "held record")

    def test_single(self):
        s = proto.ScopeState(1, 0, True, 0x10, 0x10, 2, 2, 0, 0, 0, 12490, 0x80, 32, state().ch, (10, 1))
        self.assertEqual(self.check("single", FakeFrame(), s), "single record")

    def test_record_taken(self):
        t = self.check("record_taken", FakeFrame(tb=0x0F), state(tb=0x10))
        self.assertEqual(t, "record taken at 1.28 ms/div (now 2.56 ms/div)")

    def test_trigger_outside(self):
        f = FakeFrame()
        f.waves = (proto.Waveform(1, 0, 0, 0x10, 7, 1024, 24, 12490, 26030850, 32, 24,
                                  bytes([10, 100]) * 512),)
        self.assertEqual(self.check("trigger_outside", f, state(level=21)),
                         "trigger level outside the CH1 signal")

    def test_ch2_source(self):
        labels.CH2_TRIGGER_WORKS = False
        try:
            self.assertEqual(self.check("ch2_source", FakeFrame(), state(src=1)), labels.CH2_SOURCE_NOTE)
        finally:
            labels.CH2_TRIGGER_WORKS = True


class TestNotes(unittest.TestCase):
    def test_note_words(self):
        self.assertEqual(labels.note_words("NO_CAPTURE_DATA"), "No capture yet")
        self.assertEqual(labels.note_words("timeout: no reply to 0x22 within 1.0 s"),
                         "No reply from the unit")
        self.assertNotIn("0x", labels.note_words("something odd 0x1F"))

    def test_job_words(self):
        self.assertEqual(labels.job_words("set", True, "timebase 16"), "Timebase changed")
        self.assertEqual(labels.job_words("set", False, "vdiv refused: BAD_ARG: x"),
                         "Volts/div not changed: the unit refused a value")
        self.assertEqual(labels.job_words("press", True, "MENU"), "Key press sent")

    def test_scope_set_outside_scope_mode_in_words(self):
        # stage-230: the firmware answers a scope set outside scope mode with
        # NAK UNSUPPORTED_IN_MODE; the worker reports "<what> refused: <NAK>: <hint>".
        for what, name in (("timebase", "Timebase"), ("vdiv", "Volts/div"), ("trigger", "Trigger"),
                           ("run", "Run/Stop")):
            text = labels.job_words("set", False, f"{what} refused: UNSUPPORTED_IN_MODE: x")
            self.assertTrue(text.startswith(f"{labels.SET_WORDS.get(what, name)} not changed"), text)
            self.assertIn("scope settings need scope mode", text)
        # a waveform NAK in another mode keeps its own words
        self.assertEqual(labels.note_words("UNSUPPORTED_IN_MODE"), "Not available in this unit mode")


if __name__ == "__main__":
    unittest.main()
