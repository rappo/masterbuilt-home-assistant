"""Load one integration module by path: importing the package would pull in Home Assistant."""

import importlib.util
import sys
from pathlib import Path

PACKAGE = Path(__file__).parents[1] / "custom_components" / "masterbuilt"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, PACKAGE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve annotations through it
    spec.loader.exec_module(module)
    return module
