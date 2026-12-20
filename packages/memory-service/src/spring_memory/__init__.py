"""Standalone evidence-backed memory. Imports do not start services or models."""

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
from .http_embedding import HttpEmbeddingProvider


def __getattr__(name: str):
    # Load orchestration lazily for lightweight storage and client imports.
    if name == "MemoryCore":
        from .coordinator import MemoryCore
        return MemoryCore
    raise AttributeError(name)

__all__ = [
    "HttpEmbeddingProvider",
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
