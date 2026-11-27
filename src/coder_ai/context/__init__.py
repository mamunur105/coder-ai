"""Local project and conversation context for CODER AI."""

from coder_ai.context.limits import ContextOverflow, ContextSettings, ContextWindow
from coder_ai.context.manager import ContextManager
from coder_ai.context.schema import BuiltContext, FileEntry, ProjectProfile

__all__ = ["BuiltContext", "ContextManager", "ContextOverflow", "ContextSettings",
           "ContextWindow", "FileEntry", "ProjectProfile"]
