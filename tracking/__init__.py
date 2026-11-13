"""Association of temporary visits across cameras."""

from .reid import PersonEmbedder
from .visits import VisitRegistry

__all__ = ["PersonEmbedder", "VisitRegistry"]
