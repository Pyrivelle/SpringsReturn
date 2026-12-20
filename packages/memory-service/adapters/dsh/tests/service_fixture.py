import json
import tempfile
import threading
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'src'))
sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'tests'))
from spring_memory.coordinator import MemoryCore
from spring_memory.http_server import build_handler
from test_standalone import Embed,Index

with tempfile.TemporaryDirectory() as folder:
    core=MemoryCore(Path(folder),embedding=Embed(),index=Index())
    identity=dict(platform='dsh',channel_account_id='isolated-test',external_user_id='confirmed-test-user')
    person=core.admin_create_person('test')['person_id']
    core.admin_link(person_id=person,identity=identity,verification_reference='isolated-test-admin')
    for purpose in ('timeline','curation'):
        core.admin_consent(person_id=person,purpose=purpose,granted=True)
    principal=dict(app_id='dsh-acceptance',agent_id='dsh-test-agent',identity=identity,permissions=['read','record','update'])
    token='isolated-adapter-token-'+'x'*40
    handler=build_handler(core,client_token='v1-'+'a'*40,admin_token='admin-'+'b'*40,adapter_principals={token:principal})
    server=ThreadingHTTPServer(('127.0.0.1',0),handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    print(json.dumps(dict(url=f'http://127.0.0.1:{server.server_port}',token=token,personId=person)),flush=True)
    try:
        for line in sys.stdin:
            if line.strip()=='index':
                core.project()
                print('indexed',flush=True)
            if line.strip()=='quit':
                break
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        core.close()
