"""Composition root for domain-owned definitions; extend here, not in runtime."""
from .admission import registry as interaction_registry

__all__ = ["interaction_registry"]
