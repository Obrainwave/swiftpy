"""
SwiftPY Console CLI and extensible Command subsystem.
"""

from __future__ import annotations

from swiftpy.console.command import Command
from swiftpy.console.commands.about import AboutCommand

__all__ = [
    "AboutCommand",
    "Command",
]
