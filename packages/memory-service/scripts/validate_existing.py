"""Read-only source backup; real cached embeddings and disposable indexes.

The report contains counts only. Private transcripts stay inside TemporaryDirectory.
"""
import argparse
import json
import os
import sqlite3
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from spring_memory.coordinator import MemoryCore
from spring_memory.http_embedding import HttpEmbeddingProvider
from spring_memory.vector import FastEmbedProvider


def validate(database, cache, report):
    os.environ['HF_HUB_OFFLINE'] = '1'
    os.environ['TRANSFORMERS_OFFLINE'] = '1'
    embedding = FastEmbedProvider(cache_dir=cache)
    embedding.embed_document('本地模型验证')

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            body = json.dumps({'data':[{'embedding':embedding.embed_document(payload['input'])}]}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread = threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix='spring-memory-validation-') as folder:
            root = Path(folder)
            source = sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True)
            destination = sqlite3.connect(root/'memory.sqlite3')
            try:
                source.backup(destination)
            finally:
                source.close()
                destination.close()
            provider = HttpEmbeddingProvider(f'http://127.0.0.1:{server.server_port}/v1/embeddings',
                model_id=embedding.model_id,query_prefix='为这个句子生成表示以用于检索相关文章：')
            core = MemoryCore(root,embedding=provider)
            try:
                with core.database.connection() as db:
                    counts = {name:db.execute(f'SELECT count(*) FROM {name}').fetchone()[0]
                              for name in ('timeline_entries','curated_memories','curated_evidence')}
                    samples = db.execute("""SELECT DISTINCT m.memory_id,m.person_id,m.agent_id,
                        v.entry_id,e.content FROM curated_memories m
                        JOIN curated_evidence v USING(memory_id)
                        JOIN timeline_entries e ON e.entry_id=v.entry_id
                        JOIN memory_consents t ON t.person_id=m.person_id AND t.purpose='timeline'
                        JOIN memory_consents c ON c.person_id=m.person_id AND c.purpose='curation'
                        WHERE m.status='active' AND m.event_state!='outdated'
                        AND t.granted_at IS NOT NULL AND t.revoked_at IS NULL
                        AND c.granted_at IS NOT NULL AND c.revoked_at IS NULL LIMIT 5""").fetchall()
                sync = core.project()
                for _ in range(100):
                    batch = core.history.sync(limit=100)
                    for key in ('indexed','removed','failed'):
                        sync['history'][key] += batch[key]
                    if batch['failed']:
                        raise RuntimeError('History indexing failed')
                    if not batch['indexed'] and not batch['removed']:
                        break
                checks = dict(samples=len(samples),memory_to_source=0,source_to_memory=0,
                              raw_hybrid_hits=0,curated_search_hits=0)
                for row in samples:
                    core.agent_id=row['agent_id']
                    with core.database.connection() as db:
                        ident=db.execute('SELECT platform,channel_account_id,external_user_id FROM identities WHERE person_id=? LIMIT 1',
                            (row['person_id'],)).fetchone()
                    if not ident:
                        continue
                    evidence=core.admin_evidence(person_id=row['person_id'],memory_id=row['memory_id'])
                    checks['memory_to_source'] += int(any(s['entry_id']==row['entry_id'] for s in evidence['sources']))
                    back=core.source(identity=dict(ident),entry_id=row['entry_id'])
                    checks['source_to_memory'] += int(row['memory_id'] in back['memory_ids'])
                    hits=core.query(identity=dict(ident),query=row['content'][:60],limit=20)['results']
                    checks['raw_hybrid_hits'] += int(any(h['type']=='source' and h['entry_id']==row['entry_id']
                        and 'semantic' in h['retrieval_paths'] and 'lexical' in h['retrieval_paths'] for h in hits))
                    memory_hits=core.recall(identity=dict(ident),query=evidence['memory']['content'][:60],limit=20)['memories']
                    checks['curated_search_hits'] += int(any(h['memory_id']==row['memory_id'] for h in memory_hits))
                result=dict(source_opened_read_only=True,isolated_sqlite_backup=True,
                    actual_http_embedding=True,dimension=512,counts=counts,index_sync=sync,checks=checks)
                report.write_text(json.dumps(result,indent=2),encoding='utf-8')
                print(json.dumps(result))
                if (not samples or any(checks[key]!=len(samples) for key in
                        ('source_to_memory','memory_to_source','raw_hybrid_hits','curated_search_hits'))):
                    raise RuntimeError('Existing evidence validation failed')
            finally:
                core.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--database',type=Path,required=True)
    parser.add_argument('--cache',type=Path,required=True)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    validate(args.database,args.cache,args.report)
