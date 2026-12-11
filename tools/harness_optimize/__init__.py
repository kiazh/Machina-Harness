"""Repo-only harness optimizer.

This package is intentionally outside the runtime ``machina`` wheel and the
release source archive. The product ships only the variant *reader*
(:mod:`machina.core.harness_variant`); maintainers run this tool from a source
checkout to produce a champion variant, then apply it with
``MACHINA_HARNESS_VARIANT``.

Run with::

    python -m tools.harness_optimize --help
"""
