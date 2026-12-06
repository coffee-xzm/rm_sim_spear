"""Offline tests for the operator input layer.

These run on the system ``python3`` with no display: the GLFW station is only
imported, never instantiated, so the suite cannot open a window or touch X11.
The mapping tests exercise the exact reduction the GLFW callbacks feed, which is
why ``Bindings`` takes sets of held/pressed names instead of device objects.

The one subprocess test blocks ``glfw`` in a fresh interpreter to prove that
``inputs`` imports without the package (the lazy import is what lets CI run).
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from rm_sim_spear.control.bindings import Bindings
from rm_sim_spear.control.inputs import GlfwInput, InputSource, NullInput, ScriptedInput
from rm_sim_spear.control.intent import RawInput
from rm_sim_spear.control.profile import KeyBindings

REPO_ROOT = Path(__file__).resolve().parents[1]

DIAGONAL = math.sqrt(0.5)


class BindingsMappingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bindings = Bindings()

    def test_default_layout_maps_names_to_actions(self):
        self.assertEqual(self.bindings.action_for_key("W"), "forward")
        self.assertEqual(self.bindings.action_for_key("s"), "backward")
        self.assertEqual(self.bindings.action_for_key(" A "), "left")
        self.assertEqual(self.bindings.action_for_key("d"), "right")
        self.assertEqual(self.bindings.action_for_key("C"), "toggle_spin")
        self.assertEqual(self.bindings.action_for_key("Q"), "toggle_mode")
        self.assertEqual(self.bindings.action_for_key("ESCAPE"), "quit")
        self.assertEqual(self.bindings.action_for_button("MOUSE_LEFT"), "fire")
        self.assertEqual(self.bindings.action_for_button("mouse_right"), "auto_aim")
        self.assertIsNone(self.bindings.action_for_key("MOUSE_LEFT"))
        self.assertIsNone(self.bindings.action_for_button("W"))
        self.assertIsNone(self.bindings.action_for_key("Z"))

    def test_axes_have_signs_and_opposite_keys_cancel(self):
        cases = {
            "W": (1.0, 0.0),
            "S": (-1.0, 0.0),
            "D": (0.0, 1.0),
            "A": (0.0, -1.0),
            "WS": (0.0, 0.0),
            "AD": (0.0, 0.0),
        }
        for keys, expected in cases.items():
            with self.subTest(keys=keys):
                sample = self.bindings.resolve(held_keys=keys)
                self.assertEqual((sample.forward, sample.right), expected)

    def test_diagonals_are_normalised_to_unit_length(self):
        for keys in ("WD", "WA", "SD", "SA"):
            with self.subTest(keys=keys):
                sample = self.bindings.resolve(held_keys=keys)
                self.assertAlmostEqual(abs(sample.forward), DIAGONAL, places=12)
                self.assertAlmostEqual(abs(sample.right), DIAGONAL, places=12)
                self.assertAlmostEqual(
                    math.hypot(sample.forward, sample.right), 1.0, places=12)

    def test_diagonal_is_not_faster_than_straight(self):
        straight = self.bindings.resolve(held_keys="W")
        diagonal = self.bindings.resolve(held_keys="WD")
        self.assertAlmostEqual(
            math.hypot(straight.forward, straight.right),
            math.hypot(diagonal.forward, diagonal.right),
            places=12)

    def test_fire_and_auto_aim_are_held_levels(self):
        both = self.bindings.resolve(held_buttons=("MOUSE_LEFT", "MOUSE_RIGHT"))
        self.assertTrue(both.fire)
        self.assertTrue(both.auto_aim)
        left = self.bindings.resolve(held_buttons=("MOUSE_LEFT",))
        self.assertTrue(left.fire)
        self.assertFalse(left.auto_aim)
        released = self.bindings.resolve()
        self.assertFalse(released.fire)
        self.assertFalse(released.auto_aim)

    def test_toggle_edges_fire_only_on_the_press_sample(self):
        pressed = self.bindings.resolve(pressed_keys=("Q",))
        self.assertTrue(pressed.toggle_mode)
        self.assertFalse(pressed.toggle_spin)
        held = self.bindings.resolve(held_keys=("Q", "C"))
        self.assertFalse(held.toggle_mode)
        self.assertFalse(held.toggle_spin)
        spin = self.bindings.resolve(pressed_keys=("c",))
        self.assertTrue(spin.toggle_spin)
        self.assertFalse(spin.toggle_mode)
        both = self.bindings.resolve(pressed_keys=("C", "Q"))
        self.assertTrue(both.toggle_spin)
        self.assertTrue(both.toggle_mode)

    def test_mouse_deltas_pass_through_in_pixels(self):
        sample = self.bindings.resolve(mouse_dx_px=3.5, mouse_dy_px=-2.25)
        self.assertEqual(sample.mouse_dx_px, 3.5)
        self.assertEqual(sample.mouse_dy_px, -2.25)

    def test_negative_dt_is_clamped_and_positive_is_kept(self):
        self.assertEqual(self.bindings.resolve(-0.5).dt_s, 0.0)
        self.assertEqual(self.bindings.resolve(0.016).dt_s, 0.016)

    def test_unknown_device_names_are_ignored(self):
        sample = self.bindings.resolve(
            held_keys=("Z",), held_buttons=("MOUSE_9",), pressed_keys=("X",))
        self.assertEqual(sample, RawInput())

    def test_custom_keymap_can_move_triggers_onto_the_keyboard(self):
        bindings = Bindings(KeyBindings(
            forward="I",
            backward="K",
            toggle_spin="R",
            fire="SPACE",
            auto_aim="MOUSE_MIDDLE",
        ))
        move = bindings.resolve(held_keys="I")
        self.assertEqual(move.forward, 1.0)
        self.assertEqual(bindings.resolve(held_keys=("SPACE",)).fire, True)
        self.assertEqual(bindings.resolve(held_buttons=("MOUSE_MIDDLE",)).auto_aim, True)
        self.assertTrue(bindings.resolve(pressed_keys=("R",)).toggle_spin)

    def test_empty_binding_is_rejected(self):
        with self.assertRaises(ValueError):
            Bindings(KeyBindings(forward=" "))

    def test_key_and_button_maps_are_read_only(self):
        with self.assertRaises(TypeError):
            self.bindings.key_actions["W"] = "backward"


class ScriptedInputTests(unittest.TestCase):
    def test_replays_samples_in_order(self):
        samples = (
            RawInput(dt_s=0.01, forward=1.0, fire=True),
            RawInput(dt_s=0.02, right=-1.0, toggle_mode=True),
        )
        source = ScriptedInput(samples)
        self.assertEqual(source.remaining, 2)
        self.assertEqual(source.poll(0.0), samples[0])
        self.assertEqual(source.remaining, 1)
        self.assertEqual(source.poll(0.0), samples[1])
        self.assertTrue(source.exhausted)

    def test_positive_dt_overrides_recorded_timing(self):
        source = ScriptedInput((
            RawInput(dt_s=0.01, forward=1.0),
            RawInput(dt_s=0.03, forward=-1.0),
        ))
        self.assertEqual(source.poll(0.02).dt_s, 0.02)
        self.assertEqual(source.poll(0.0).dt_s, 0.03)

    def test_exhausted_source_returns_empty_sample_instead_of_raising(self):
        source = ScriptedInput((RawInput(dt_s=0.01, fire=True),))
        source.poll(0.01)
        self.assertTrue(source.exhausted)
        self.assertEqual(source.remaining, 0)
        empty = source.poll(0.02)
        self.assertEqual(empty, RawInput(dt_s=0.02))
        self.assertFalse(empty.moving)
        self.assertTrue(source.exhausted)

    def test_from_json_loads_samples_and_defaults_missing_fields(self):
        payload = [
            {"dt_s": 0.01, "forward": 1.0, "fire": True},
            {"toggle_mode": True},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "script.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            source = ScriptedInput.from_json(path)
            self.assertEqual(
                source.poll(0.0),
                RawInput(dt_s=0.01, forward=1.0, fire=True))
            self.assertEqual(source.poll(0.0), RawInput(toggle_mode=True))
            self.assertTrue(source.exhausted)

    def test_from_json_rejects_unknown_field(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "script.json"
            path.write_text('[{"jump": 1.0}]', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "jump"):
                ScriptedInput.from_json(path)

    def test_from_json_rejects_non_list_and_non_object_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "script.json"
            path.write_text('{"forward": 1.0}', encoding="utf-8")
            with self.assertRaises(ValueError):
                ScriptedInput.from_json(path)
            path.write_text("[1]", encoding="utf-8")
            with self.assertRaises(ValueError):
                ScriptedInput.from_json(path)

    def test_quit_requested_defaults_to_false(self):
        self.assertFalse(ScriptedInput(()).quit_requested)
        self.assertFalse(NullInput().quit_requested)


class NullInputTests(unittest.TestCase):
    def test_returns_empty_sample_with_the_tick_length(self):
        source = NullInput()
        self.assertEqual(source.poll(0.02), RawInput(dt_s=0.02))
        self.assertEqual(source.poll(0.0), RawInput())
        self.assertFalse(source.poll(0.02).moving)

    def test_close_is_idempotent(self):
        source = NullInput()
        source.close()
        source.close()


class InputSourceProtocolTests(unittest.TestCase):
    def test_protocol_provides_a_default_quit_requested(self):
        class _MinimalSource(InputSource):
            def poll(self, dt_s: float) -> RawInput:
                return RawInput(dt_s=dt_s)

            def close(self) -> None:
                pass

        self.assertFalse(_MinimalSource().quit_requested)


class _FakeGlfwModule(types.ModuleType):
    """Stand-in for the ``glfw`` package: records calls, dispatches nothing.

    ``GlfwInput`` imports ``glfw`` in its constructor, so patching
    ``sys.modules["glfw"]`` lets the tests drive the real callbacks without
    creating a window.  The constants must live in the instance ``__dict__``
    because the station builds its key/button name tables from ``vars(glfw)``.
    """

    def __init__(self) -> None:
        super().__init__("glfw")
        self.VISIBLE = 0x00020000
        self.TRUE = 1
        self.CURSOR = 0x00033001
        self.CURSOR_DISABLED = 0x00034003
        self.RAW_MOUSE_MOTION = 0x00033005
        self.PRESS = 1
        self.RELEASE = 0
        self.KEY_W = 87
        self.KEY_Q = 81
        self.KEY_C = 67
        self.KEY_ESCAPE = 256
        self.KEY_SPACE = 32
        self.MOUSE_BUTTON_LEFT = 0
        self.MOUSE_BUTTON_RIGHT = 1
        self.MOUSE_BUTTON_MIDDLE = 2
        self.MOUSE_BUTTON_4 = 3
        self.MOUSE_BUTTON_5 = 4
        self.MOUSE_BUTTON_6 = 5
        self.MOUSE_BUTTON_7 = 6
        self.MOUSE_BUTTON_8 = 7
        self.raw_supported = True
        self.should_close = False
        self.callbacks: dict[str, object] = {}
        self.input_modes: list[tuple[int, int]] = []
        self.window_hints: list[tuple[int, int]] = []
        self.poll_count = 0
        self.destroyed: list[object] = []
        self.terminated = False

    def init(self) -> bool:
        return True

    def get_error(self) -> tuple[int, bytes]:
        return (0, b"no error")

    def default_window_hints(self) -> None:
        pass

    def window_hint(self, hint: int, value: int) -> None:
        self.window_hints.append((hint, value))

    def create_window(self, width, height, title, monitor, share):
        self.created_size = (width, height)
        self.created_title = title
        return "fake-window"

    def make_context_current(self, window) -> None:
        pass

    def set_input_mode(self, window, mode: int, value: int) -> None:
        self.input_modes.append((mode, value))

    def raw_mouse_motion_supported(self) -> bool:
        return self.raw_supported

    def set_key_callback(self, window, callback) -> None:
        self.callbacks["key"] = callback

    def set_mouse_button_callback(self, window, callback) -> None:
        self.callbacks["button"] = callback

    def set_cursor_pos_callback(self, window, callback) -> None:
        self.callbacks["cursor"] = callback

    def set_window_close_callback(self, window, callback) -> None:
        self.callbacks["close"] = callback

    def set_window_focus_callback(self, window, callback) -> None:
        self.callbacks["focus"] = callback

    def poll_events(self) -> None:
        self.poll_count += 1

    def window_should_close(self, window) -> bool:
        return self.should_close

    def destroy_window(self, window) -> None:
        self.destroyed.append(window)

    def terminate(self) -> None:
        self.terminated = True


def _fake_glfw_source(test: unittest.TestCase) -> tuple[_FakeGlfwModule, GlfwInput]:
    """Build a ``GlfwInput`` against the fake module, closing it after the test."""
    fake = _FakeGlfwModule()
    with mock.patch.dict(sys.modules, {"glfw": fake}):
        source = GlfwInput(Bindings())
    test.addCleanup(source.close)
    return fake, source


class GlfwInputStationTests(unittest.TestCase):
    def test_mouse_delta_accumulates_since_previous_poll_and_is_cleared(self):
        fake, source = _fake_glfw_source(self)
        cursor = fake.callbacks["cursor"]
        cursor("fake-window", 100.0, 100.0)
        cursor("fake-window", 104.0, 97.0)
        first = source.poll(0.016)
        self.assertEqual((first.mouse_dx_px, first.mouse_dy_px), (4.0, -3.0))
        second = source.poll(0.016)
        self.assertEqual((second.mouse_dx_px, second.mouse_dy_px), (0.0, 0.0))
        cursor("fake-window", 105.0, 97.0)
        cursor("fake-window", 106.0, 99.0)
        third = source.poll(0.016)
        self.assertEqual((third.mouse_dx_px, third.mouse_dy_px), (2.0, 2.0))

    def test_every_poll_pumps_events_once(self):
        fake, source = _fake_glfw_source(self)
        for _ in range(3):
            source.poll(0.01)
        self.assertEqual(fake.poll_count, 3)

    def test_toggle_edge_is_consumed_by_exactly_one_poll(self):
        fake, source = _fake_glfw_source(self)
        key = fake.callbacks["key"]
        key("fake-window", fake.KEY_Q, 0, fake.PRESS, 0)
        self.assertTrue(source.poll(0.01).toggle_mode)
        self.assertFalse(source.poll(0.01).toggle_mode)
        key("fake-window", fake.KEY_Q, 0, fake.RELEASE, 0)
        key("fake-window", fake.KEY_Q, 0, fake.PRESS, 0)
        self.assertTrue(source.poll(0.01).toggle_mode)

    def test_escape_requests_quit_without_raising(self):
        fake, source = _fake_glfw_source(self)
        fake.callbacks["key"]("fake-window", fake.KEY_ESCAPE, 0, fake.PRESS, 0)
        sample = source.poll(0.01)
        self.assertTrue(source.quit_requested)
        self.assertFalse(sample.fire)

    def test_window_close_requests_quit(self):
        fake, source = _fake_glfw_source(self)
        fake.should_close = True
        source.poll(0.01)
        self.assertTrue(source.quit_requested)

    def test_fire_is_a_held_mouse_button_level(self):
        fake, source = _fake_glfw_source(self)
        button = fake.callbacks["button"]
        button("fake-window", fake.MOUSE_BUTTON_LEFT, fake.PRESS, 0)
        self.assertTrue(source.poll(0.01).fire)
        button("fake-window", fake.MOUSE_BUTTON_LEFT, fake.RELEASE, 0)
        self.assertFalse(source.poll(0.01).fire)

    def test_close_destroys_window_terminates_and_is_idempotent(self):
        fake, source = _fake_glfw_source(self)
        source.close()
        self.assertEqual(fake.destroyed, ["fake-window"])
        self.assertTrue(fake.terminated)
        self.assertTrue(source.closed)
        self.assertIsNone(source.window)
        polls_before = fake.poll_count
        self.assertEqual(source.poll(0.02), RawInput(dt_s=0.02))
        self.assertEqual(fake.poll_count, polls_before)
        source.close()

    def test_raw_mouse_motion_is_enabled_when_supported(self):
        fake, source = _fake_glfw_source(self)
        self.assertIn(
            (fake.RAW_MOUSE_MOTION, fake.TRUE), fake.input_modes)
        self.assertIn((fake.CURSOR, fake.CURSOR_DISABLED), fake.input_modes)

    def test_unsupported_raw_mouse_motion_warns_and_still_locks_cursor(self):
        fake = _FakeGlfwModule()
        fake.raw_supported = False
        with mock.patch.dict(sys.modules, {"glfw": fake}):
            with self.assertWarns(RuntimeWarning):
                source = GlfwInput(Bindings())
        self.addCleanup(source.close)
        self.assertNotIn((fake.RAW_MOUSE_MOTION, fake.TRUE), fake.input_modes)
        self.assertIn((fake.CURSOR, fake.CURSOR_DISABLED), fake.input_modes)



class GlfwLazyImportTests(unittest.TestCase):
    def test_glfw_is_not_imported_at_module_import_time(self):
        import rm_sim_spear.control.inputs as inputs_module

        self.assertFalse(hasattr(inputs_module, "glfw"))
        self.assertTrue(callable(GlfwInput))

    def test_inputs_imports_and_glfw_input_fails_cleanly_without_glfw(self):
        code = (
            "import sys; sys.modules['glfw'] = None\n"
            "import rm_sim_spear.control.inputs as inputs\n"
            "from rm_sim_spear.control.bindings import Bindings\n"
            "assert not hasattr(inputs, 'glfw')\n"
            "try:\n"
            "    inputs.GlfwInput(Bindings())\n"
            "except RuntimeError as exc:\n"
            "    assert 'glfw' in str(exc).lower(), str(exc)\n"
            "else:\n"
            "    raise AssertionError('GlfwInput must fail without glfw')\n"
            "print('ok')\n"
        )
        environment = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=REPO_ROOT,
            env=environment,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
