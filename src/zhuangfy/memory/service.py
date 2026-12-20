"""Compatibility alias for spring_memory.service."""
import sys
from importlib import import_module
sys.modules[__name__] = import_module("spring_memory.service")
