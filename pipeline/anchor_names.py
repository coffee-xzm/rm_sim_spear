"""Deterministic anchor names when several robots share one level.

The importer places one anchor actor per URDF link, and that actor's *name* is
what the runtime binder looks up: the label first, then the ``MuJoCoBody=`` tag.
Several robots may live in ``creo_stp`` at once (which one is driven is decided
by the binding plan the config selects), and two robots share most link names --
``base_link``, ``link_1`` .. ``link_4``, ``armor_link_1`` .. ``armor_link_4``
between ``总装`` and ``新烧饼底盘2装电器设备``.

Duplicate names would be worse than an error: ``_find_actor`` matches by name
*first* and takes an arbitrary one of the matches, so the wrong robot's visuals
would be posed, silently.  So the second robot's colliding anchors are renamed,
and the rename is deterministic -- a five hex digit digest of the robot name --
so re-running the import produces the same names and the plan generator can
record exactly what the level holds.

The renamed actor keeps ``RMSimLink=<link>`` (and ``RMSimRobot=<robot>``), so the
URDF link it stands for is still readable from the level itself; only the
addressable name changes.
"""

from __future__ import annotations

import hashlib

#: Prefixes whose payload is an anchor's addressable name.  Both are written by
#: the importer; ``RMSimLink=`` is deliberately *not* in this set, because it
#: carries the URDF link name rather than an actor name and two robots are
#: expected to share those.
ANCHOR_NAME_TAG_PREFIXES = ("MuJoCoBody=", "RobotLink=")

SUFFIX_LENGTH = 5


def robot_suffix(robot: str) -> str:
    """The five hex digits appended to a colliding link name for ``robot``."""
    return hashlib.sha1(str(robot).encode("utf-8")).hexdigest()[:SUFFIX_LENGTH]


def unique_anchor_name(link: str, robot: str, taken: set[str]) -> str:
    """Return ``link``, or ``link_<hash>`` when another actor already owns it.

    ``taken`` is the set of names already used in the level by *other* actors
    (labels and anchor-name tag payloads).  The result is a pure function of
    ``(link, robot, taken)``, so re-importing a robot reproduces the same names
    and a plan generated from one import stays valid for the next.
    """
    if link not in taken:
        return link
    candidate = f"{link}_{robot_suffix(robot)}"
    # The digest makes a collision with a *third* robot's digest unlikely, not
    # impossible, and a level may also contain an actor that happens to be named
    # like one.  Extend deterministically rather than fail the import.
    counter = 2
    while candidate in taken:
        candidate = f"{link}_{robot_suffix(robot)}_{counter}"
        counter += 1
    return candidate
