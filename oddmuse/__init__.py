"""Oddmuse — A modernized Python (FastAPI) flat-file wiki engine."""

from .config import WikiConfig
from .app import create_app

__version__ = "3.0.0"
__all__ = ["WikiConfig", "create_app", "__version__"]
