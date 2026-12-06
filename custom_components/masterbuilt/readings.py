"""Values derived from a grill's reported shadow. No Home Assistant imports.

Shapes are Smokey's (Gravity Series 800, model C:G:P26:1:D), checked against
35,157 recorded readings across 41 cooks on 2026-12-06:
  - mainTemp: chamber temperature; heat.t2.trgt: chamber setpoint (t1/t3/t4 on other models)
  - probes.pN: {"temp", "trgt"} while probe N is plugged in, absent otherwise
  - fah: true when the grill displays Fahrenheit
  - errors: five slots, slot N holds N while "Err N" is active, else 0
"""

from __future__ import annotations

from typing import Any

# The app notifies "at temperature" a few degrees early; these margins follow
# it, so the sensor turns on when the phone does.
AT_TEMP_MARGIN_F = 5
AT_TEMP_MARGIN_C = 3

# Controller codes as the panel shows them ("Err N"). Meanings from Masterbuilt's
# Gravity troubleshooting table (manualslib 1772907 p.37; thebbqstore.com.au
# error-code page lists them per code for the 560/800/1050). Err 4 is confirmed by
# this grill's own history: all 7 occurrences came 10 min after power-on with
# mainTemp still under 150 F, which is the documented ignition check.
ERRORS: dict[int, str] = {
    1: "Grill temperature probe not connected",
    2: "Meat probe malfunction",
    3: "Grill overheated",
    4: "Charcoal failed to ignite",
    5: "Meat probe above 300°F",
}


def heat_source(reported: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
    """The active heat source as (key, values): the first of t2, t1, t3, t4 that is
    heating or has a target. Gravity grills use t2; (None, {}) when none is active.
    """
    heat = reported.get("heat") or {}
    for key in ("t2", "t1", "t3", "t4"):
        source = heat.get(key)
        if isinstance(source, dict) and (source.get("heating") or source.get("trgt")):
            return key, source
    return None, {}


def heat_target(reported: dict[str, Any]) -> float | None:
    """The chamber setpoint, or None when no heat source has one."""
    return heat_source(reported)[1].get("trgt") or None


def at_temperature(current: float | None, target: float | None, fahrenheit_unit: bool = True) -> bool:
    """Whether current is within the app's margin of a set target (no target: False)."""
    if current is None or not target:
        return False
    margin = AT_TEMP_MARGIN_F if fahrenheit_unit else AT_TEMP_MARGIN_C
    return current >= target - margin


def fahrenheit(reported: dict[str, Any]) -> bool:
    """Whether the grill displays Fahrenheit (it reports fah=false for Celsius)."""
    return reported.get("fah", True) is not False


def degrees(delta_f: float, fahrenheit_unit: bool) -> float:
    """A temperature difference given in °F, in the grill's unit."""
    return delta_f if fahrenheit_unit else delta_f * 5 / 9


def to_unit(temp_f: float, fahrenheit_unit: bool) -> int:
    """A temperature given in °F, in the grill's unit, rounded to whole degrees."""
    return round(temp_f if fahrenheit_unit else (temp_f - 32) * 5 / 9)


def grill_at_temperature(reported: dict[str, Any]) -> bool:
    if not reported.get("pwrOn"):
        return False
    return at_temperature(reported.get("mainTemp"), heat_target(reported), fahrenheit(reported))


def probe(reported: dict[str, Any], n: int) -> dict[str, Any] | None:
    """Probe n's readings, or None when it is not plugged in."""
    value = (reported.get("probes") or {}).get(f"p{n}")
    return value if isinstance(value, dict) else None


def probe_at_temperature(reported: dict[str, Any], n: int) -> bool | None:
    """None when probe n is unplugged; False when it has no target."""
    p = probe(reported, n)
    if p is None:
        return None
    return at_temperature(p.get("temp"), p.get("trgt"), fahrenheit(reported))


def active_errors(reported: dict[str, Any]) -> list[int]:
    """Codes currently active, e.g. [4] for Err 4."""
    raw = reported.get("errors") or []
    return [code for code in raw if isinstance(code, int) and code] if isinstance(raw, list) else []


def describe_errors(codes: list[int]) -> str:
    """"OK", or each active code with its meaning: "Err 4: Charcoal failed to ignite"."""
    if not codes:
        return "OK"
    return "; ".join(f"Err {c}: {ERRORS.get(c, 'unknown code')}" for c in codes)
