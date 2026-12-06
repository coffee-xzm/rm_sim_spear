"""A first-order M3508 + C620 plant model.

This is intentionally a *model*, not a lookup table: the firmware's current
command becomes torque, torque becomes acceleration, and the encoder sees the
integrated angle.  The default parameters are placeholders with the right
order of magnitude; they must be identified from bench logs before any
sim2real claim is made.  ``output_torque_per_amp_nm`` is the output-shaft
torque per amp after the 19:1 gearbox, so the gear ratio is already folded in.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .can_codec import (
    C620Feedback,
    command_to_current,
    current_to_command,
)

_TWO_PI = 2.0 * math.pi


@dataclass
class M3508Params:
    """Parameters to identify (or replace) for a real M3508/C620 pair."""

    output_torque_per_amp_nm: float = 0.175
    max_current_a: float = 20.0
    viscous_nm_s_per_rad: float = 0.005
    coulomb_nm: float = 0.020
    inertia_kg_m2: float = 0.0005
    max_speed_rad_s: float = 50.0
    current_time_constant_s: float = 0.001
    counts_per_rev: int = 8192
    ambient_c: float = 25.0


@dataclass
class M3508State:
    omega_rad_s: float = 0.0
    angle_rad: float = 0.0
    current_a: float = 0.0
    temperature_c: float = 25.0


class M3508:
    """One motor.  ``step`` takes a raw C620 command and a fixed dt."""

    def __init__(self, params: M3508Params | None = None) -> None:
        self.params = params or M3508Params()
        self.state = M3508State(temperature_c=self.params.ambient_c)
        self.command = 0

    def set_command(self, command: int) -> None:
        self.command = int(command)

    def step(self, dt_s: float) -> None:
        p = self.params
        dt = max(0.0, min(float(dt_s), 0.01))
        if dt == 0.0:
            return

        target_a = max(
            -p.max_current_a,
            min(p.max_current_a, command_to_current(self.command)),
        )
        if p.current_time_constant_s > 0.0:
            alpha = dt / (p.current_time_constant_s + dt)
        else:
            alpha = 1.0
        self.state.current_a += alpha * (target_a - self.state.current_a)

        omega = self.state.omega_rad_s
        drive = p.output_torque_per_amp_nm * self.state.current_a
        torque = drive - p.viscous_nm_s_per_rad * omega
        if abs(omega) > 1e-6:
            torque -= p.coulomb_nm * (1.0 if omega > 0.0 else -1.0)
        elif abs(drive) <= p.coulomb_nm:
            torque = 0.0

        previous = omega
        omega += torque / p.inertia_kg_m2 * dt
        # Coulomb friction has no zero-crossing hysteresis in this first-order
        # model; without this clamp a zero command leaves a small limit cycle
        # around zero instead of stopping.
        if previous * omega <= 0.0 and abs(drive) <= p.coulomb_nm:
            omega = 0.0
        omega = max(-p.max_speed_rad_s, min(p.max_speed_rad_s, omega))
        self.state.omega_rad_s = omega
        self.state.angle_rad += omega * dt

        heating = 0.02 * self.state.current_a * self.state.current_a
        cooling = 0.01 * (self.state.temperature_c - p.ambient_c)
        self.state.temperature_c = max(
            p.ambient_c,
            min(120.0, self.state.temperature_c + (heating - cooling) * dt),
        )

    @property
    def rpm(self) -> int:
        return int(round(self.state.omega_rad_s * 60.0 / _TWO_PI))

    @property
    def angle_counts(self) -> int:
        p = self.params
        counts = int(self.state.angle_rad / _TWO_PI * p.counts_per_rev)
        return counts & (p.counts_per_rev - 1)

    def feedback(self) -> C620Feedback:
        return C620Feedback(
            angle=self.angle_counts,
            rpm=self.rpm,
            current=current_to_command(self.state.current_a),
            temperature=int(round(self.state.temperature_c)),
        )
