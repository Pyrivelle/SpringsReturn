"""Compatibility alias for spring_memory.task_continuity."""
import sys
from importlib import import_module
sys.modules[__name__] = import_module("spring_memory.task_continuity")
