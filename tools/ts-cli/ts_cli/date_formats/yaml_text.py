"""Reading exported TML as YAML, for the date-format scan.

PyYAML's safe loader resolves a plain `=` to YAML 1.1's `tag:yaml.org,2002:value` and has
no constructor for it, so `yaml.safe_load("a: =")` raises ConstructorError. ThoughtSpot
exports such values (live 2026-12-13: 4 Models in one Org could not be read), so every
YAML read in `date_formats` uses `SafeLoader`, which drops that resolver: a plain `=`
reads as the string "=". Nothing else differs from the safe loader.

The shared `ts_cli.commands.tml.parse_edoc` still uses the stock safe loader.
"""
from __future__ import annotations

from typing import Any

import yaml

VALUE_TAG = "tag:yaml.org,2002:value"


class SafeLoader(yaml.SafeLoader):
    """`yaml.SafeLoader` without the implicit resolver for `=` (the `value` tag)."""


SafeLoader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in resolvers if tag != VALUE_TAG]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def load(text: str) -> Any:
    """``text`` read with `SafeLoader`."""
    return yaml.load(text, Loader=SafeLoader)  # noqa: S506 — a SafeLoader subclass
