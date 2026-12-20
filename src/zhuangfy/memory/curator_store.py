"""Compatibility alias for spring_memory.curator_store."""
import sys
from importlib import import_module
sys.modules[__name__] = import_module("spring_memory.curator_store")
