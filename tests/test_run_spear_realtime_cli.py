"""Offline tests for the ``tools/run_spear_realtime.py`` command line.

The point of this file is the *equality* of the two entry points: real-time mode
is supposed to differ from lockstep mode only in the loop, so the command line is
pinned to be byte-identical (same flags, same defaults, same help).  Anything
that makes this file fail is a second dialect growing.
"""

import importlib.util
from pathlib import Path
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
REALTIME_PATH = REPO_ROOT / "tools" / "run_spear_realtime.py"


def _load_tool():
    spec = importlib.util.spec_from_file_location("rm_sim_run_spear_realtime", REALTIME_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Register before executing: dataclasses resolves ``cls.__module__`` through
    # sys.modules, so a by-path load without this fails inside dataclasses.py.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class SameCommandLineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()
        cls.realtime_parser = cls.tool.build_parser()
        cls.lockstep_parser = cls.tool.load_lockstep_tool().build_parser()

    def test_the_two_entry_points_accept_the_same_flags(self) -> None:
        self.assertEqual(
            self.realtime_parser.format_usage(),
            self.lockstep_parser.format_usage(),
        )
        self.assertEqual(
            self.realtime_parser.format_help(),
            self.lockstep_parser.format_help(),
        )

    def test_defaults_are_identical(self) -> None:
        # Every value, not a hand-picked subset: a new default on either side
        # has to show up here.
        self.assertEqual(
            vars(self.realtime_parser.parse_args(["--user-config", "x.yaml"])),
            vars(self.lockstep_parser.parse_args(["--user-config", "x.yaml"])),
        )

    def test_the_realtime_tool_adds_no_flag_of_its_own(self) -> None:
        self.assertIn("--forever", self.realtime_parser.format_help())
        self.assertIn("--frames", self.realtime_parser.format_help())
        self.assertIn("--physics-timestep", self.realtime_parser.format_help())


class PrepareIsSharedTest(unittest.TestCase):
    """The real-time loop must run over the same Unreal bootstrap, not a copy.

    ``prepare()`` is ~250 lines of ordered Unreal sequencing.  A copy would drift
    from the lockstep tool, so the invariant is pinned structurally: the
    bootstrap is defined in ``run_spear_sim.py`` and *only* there.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tool = _load_tool()
        cls.lockstep = cls.tool.load_lockstep_tool()

    def test_the_lockstep_tool_exposes_the_shared_bootstrap(self) -> None:
        for name in ("prepare", "pose_columns", "log_captures", "build_parser", "SimRun"):
            self.assertTrue(hasattr(self.lockstep, name), name)

    def test_the_realtime_tool_defines_no_bootstrap_of_its_own(self) -> None:
        for name in ("prepare", "SimRun", "pose_columns", "log_captures", "require_drive_wheels_for_arena"):
            self.assertNotIn(name, vars(self.tool), name)


if __name__ == "__main__":
    unittest.main()
