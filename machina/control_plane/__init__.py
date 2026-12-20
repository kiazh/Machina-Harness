"""Governed control plane: worktree fleet, ship flow, ACP client, triggers,
durable detached turns, Web Push, and team identity.

Each submodule keeps its deterministic decision kernels at the top (pure
functions cross-checked by the Lean models and conformance fixtures) and its
runtime/IO adapters below (PostgreSQL, git/gh, subprocesses, HTTP).  Nothing
here creates a second agent loop: delegated work, trigger turns, and mobile
turns all use the shared turn lifecycle and permission broker.
"""
