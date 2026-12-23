"""
Plugin system for Modern Gopher.

This module provides the plugin architecture that allows extending
Modern Gopher with custom item type handlers, content processors,
and UI extensions.
"""

from .base import BasePlugin, ContentProcessor, ItemTypeHandler, ProtocolExtension
from .manager import PluginManager
from .registry import PluginRegistry

__all__ = [
    "PluginManager",
    "BasePlugin",
    "ItemTypeHandler",
    "ContentProcessor",
    "ProtocolExtension",
    "PluginRegistry",
]
