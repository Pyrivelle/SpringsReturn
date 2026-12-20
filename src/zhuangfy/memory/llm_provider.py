"""Compatibility alias for spring_memory.llm_provider."""
import sys
from importlib import import_module
sys.modules[__name__] = import_module("spring_memory.llm_provider")
