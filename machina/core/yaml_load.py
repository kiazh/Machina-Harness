"""Safe YAML loading with libyaml when the interpreter ships it.

Skill and agent metadata are parsed on the first turn. PyYAML's pure-Python
SafeLoader takes hundreds of milliseconds for the bundled ECC set; libyaml's
CSafeLoader accepts the same safe node set and is roughly an order of
magnitude faster. Fall back to the pure loader when libyaml is unavailable.
"""

from __future__ import annotations

from typing import Any

import yaml

_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def safe_load(text: str) -> Any:
    """Parse YAML with the safe subset, preferring libyaml."""
    # The loader is CSafeLoader/SafeLoader, never the unsafe default loader.
    return yaml.load(text, Loader=_LOADER)  # nosec B506
