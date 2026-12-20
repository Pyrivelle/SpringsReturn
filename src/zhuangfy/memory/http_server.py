"""Existing SpringsReturn service entrypoint and relationship routes."""
from spring_memory import http_server as transport
from spring_memory.http_server import MAX_REQUEST_BYTES
from .coordinator import MemoryCore
from zhuangfy.paths import Paths

EXTENSIONS = {'/v1/relationship/snapshot': ('relationship_snapshot', None), '/v1/relationship/apply': ('relationship_apply', None), '/v1/admin/relationship/enroll': ('admin_relationship_enroll', None), '/v1/admin/relationship/correct': ('admin_relationship_correct', None), '/v1/admin/relationship/get': ('admin_relationship_get', None), '/v1/admin/relationship/events': ('admin_relationship_events', None), '/v1/admin/relationship/erase': ('admin_relationship_erase', None)}
PUBLIC_ENDPOINTS = frozenset(k for k in {**transport.ROUTES, **EXTENSIONS} if "/admin/" not in k)
ADMIN_ENDPOINTS = frozenset(k for k in {**transport.ROUTES, **EXTENSIONS} if "/admin/" in k)

def build_handler(core, *, client_token, admin_token):
    return transport.build_handler(core, client_token=client_token, admin_token=admin_token, extensions=EXTENSIONS)

def serve(core, **kwargs):
    return transport.serve(core, extensions=EXTENSIONS, **kwargs)

def main():
    transport.main(core_factory=MemoryCore,
        default_root=Paths.current().project_data_root / "memory_core", extensions=EXTENSIONS)

if __name__ == "__main__":
    main()
