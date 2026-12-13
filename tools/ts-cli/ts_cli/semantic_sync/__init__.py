"""Semantic sync: a three-way TML merge engine, with no third-party dependencies. The
merge modules are pure functions; `store.py` reads and writes the local last-sync file.

Design: docs/superpowers/specs/2026-12-04-semantic-sync-design.md.
"""
from .merge import merge_bundles
from .store import load_store, save_store

__all__ = ["load_store", "merge_bundles", "save_store"]
