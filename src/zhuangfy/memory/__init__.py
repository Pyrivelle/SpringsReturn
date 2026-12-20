# Source-checkout compatibility; installed distributions depend on spring-memory.
import importlib.util
import sys
from pathlib import Path
if importlib.util.find_spec("spring_memory") is None:
    _source = Path(__file__).resolve().parents[3] / "packages/memory-service/src/spring_memory/__init__.py"
    if not _source.is_file():
        raise ImportError("Install spring-memory before importing zhuangfy.memory")
    _spec = importlib.util.spec_from_file_location("spring_memory", _source, submodule_search_locations=[str(_source.parent)])
    _module = importlib.util.module_from_spec(_spec)
    sys.modules["spring_memory"] = _module
    _spec.loader.exec_module(_module)

"""ZhuangFY memory package.

The new vector prototype is opt-in and does not replace existing Mem0 or QQ
user memories. Importing this package has no filesystem or network effects.
"""

from .database import MemoryDatabase
from .identity import ChannelIdentity, IdentityProof, IdentityRepository, Person
from .timeline import PrivateConversation, TimelineEntry, TimelineRepository
from .curator import CuratorModel, CuratorRunResult, MemoryCurator, parse_and_validate
from .curator_store import CuratedMemory, CuratorOperation, CuratorStore, Evidence, ReflectionJob
from .admin_store import MemoryAdminStore
from .evaluation import MemoryEvalCase, MemoryEvalReport, evaluate_memory_retrieval
from .client import MemoryChannel, MemoryClient, MemoryClientError
from .projector import CuratedIndexProjector, SyncResult
from .retrieval import HybridMemoryRetriever, MemoryHit
from .context import assemble_memory_context
from .repository import MemoryEntry, SQLiteMemoryRepository
from .service import MemoryVectorService, RecallResult, RepairResult, StoreResult
from .vector import EmbeddingProvider, FastEmbedProvider, QdrantLocalIndex, VectorHit, VectorIndex


def __getattr__(name: str):
    # RelationshipCore imports memory.database while the relationship package
    # initializes. Load the coordinator only when callers request it.
    if name == "MemoryCore":
        from .coordinator import MemoryCore
        return MemoryCore
    raise AttributeError(name)

__all__ = [
    "MemoryAdminStore", "MemoryEvalCase", "MemoryEvalReport",
    "evaluate_memory_retrieval", "MemoryChannel", "MemoryClient", "MemoryClientError", "MemoryCore",
    "CuratedIndexProjector", "SyncResult", "HybridMemoryRetriever", "MemoryHit",
    "assemble_memory_context", "CuratorModel", "CuratorRunResult", "MemoryCurator", "CuratedMemory",
    "CuratorOperation", "CuratorStore", "Evidence", "ReflectionJob", "parse_and_validate",
    "MemoryDatabase", "ChannelIdentity", "IdentityProof", "IdentityRepository",
    "Person", "PrivateConversation", "TimelineEntry", "TimelineRepository",
    "EmbeddingProvider", "FastEmbedProvider", "MemoryEntry", "MemoryVectorService",
    "QdrantLocalIndex", "RecallResult", "RepairResult", "SQLiteMemoryRepository",
    "StoreResult", "VectorHit", "VectorIndex",
]
