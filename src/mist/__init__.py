"""MisT - Misskey client with clean MVVM architecture."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version

try:
    __version__ = _pkg_version("mist")
except PackageNotFoundError:
    __version__ = "0.0.0-dev"

__all__ = ["__version__"]
