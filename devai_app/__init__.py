"""Import every module that registers Functions or classes on the shared Modal app."""

from . import controller, github

__all__ = ["controller", "github"]
