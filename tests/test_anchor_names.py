"""Offline tests for multi-robot anchor naming.

Two robots in one level share most link names, and a duplicate name is not a
loud failure: the binder matches by name first and takes an arbitrary match, so
it would silently drive the wrong robot's visuals.  The importer therefore
suffixes a colliding link name, and these tests pin the rule that makes the
suffix reproducible across re-imports.
"""

import unittest

from pipeline.anchor_names import robot_suffix, unique_anchor_name


class UniqueAnchorNameTests(unittest.TestCase):
    def test_a_free_name_is_kept_verbatim(self) -> None:
        self.assertEqual(unique_anchor_name("base_link", "总装", set()), "base_link")

    def test_a_name_another_robot_owns_is_suffixed(self) -> None:
        name = unique_anchor_name("base_link", "总装", {"base_link"})
        self.assertNotEqual(name, "base_link")
        self.assertTrue(name.startswith("base_link_"))

    def test_the_suffix_is_five_hex_digits(self) -> None:
        suffix = robot_suffix("总装")
        self.assertEqual(len(suffix), 5)
        self.assertTrue(all(character in "0123456789abcdef" for character in suffix))
        self.assertEqual(
            unique_anchor_name("base_link", "总装", {"base_link"}),
            f"base_link_{suffix}",
        )

    def test_the_suffix_is_deterministic(self) -> None:
        # Re-importing a robot must reproduce the same names, or a plan written
        # after the previous import would address actors that no longer exist.
        first = unique_anchor_name("link_1", "新烧饼底盘2装电器设备", {"link_1"})
        second = unique_anchor_name("link_1", "新烧饼底盘2装电器设备", {"link_1"})
        self.assertEqual(first, second)

    def test_two_robots_get_different_suffixes(self) -> None:
        self.assertNotEqual(robot_suffix("总装"), robot_suffix("新烧饼底盘2装电器设备"))

    def test_a_third_owner_extends_rather_than_fails(self) -> None:
        # Not reachable with the two robots in the tree today, but a level can
        # also hold an actor that happens to be named like the suffixed form.
        robot = "总装"
        taken = {"base_link", f"base_link_{robot_suffix(robot)}"}
        name = unique_anchor_name("base_link", robot, taken)
        self.assertNotIn(name, taken)
        self.assertTrue(name.startswith(f"base_link_{robot_suffix(robot)}_"))

    def test_names_do_not_depend_on_the_other_robots_in_the_script(self) -> None:
        # The caller's ``taken`` set is the whole input: the same question asked
        # about a robot that is not there must give the plain name.
        self.assertEqual(
            unique_anchor_name("armor_link_1", "总装", {"base_link", "link_1"}),
            "armor_link_1",
        )


if __name__ == "__main__":
    unittest.main()
