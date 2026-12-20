import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from spring_memory.coordinator import MemoryCore
from spring_memory.http_embedding import HttpEmbeddingProvider
from spring_memory.http_server import build_handler
from spring_memory.client import MemoryClient, MemoryChannel, MemoryClientError
from spring_memory.identity import ChannelIdentity
from spring_memory.vector import VectorHit


class Embed:
    dimension = 3
    model_id = 'offline-v1'

    def embed_document(self, text):
        return [1, 0, 0]

    embed_query = embed_document


class Index:
    def __init__(self):
        self.rows = {}
        self.fail = False

    def upsert(self, key, agent_id, person_id, vector):
        if self.fail:
            raise OSError('offline')
        self.rows[key] = (agent_id, person_id)

    def search(self, agent_id, person_id, vector, limit):
        if self.fail:
            raise OSError('offline')
        return [VectorHit(k, 1) for k, scope in self.rows.items()][:limit]

    def delete(self, key):
        if self.fail:
            raise OSError('offline')
        self.rows.pop(key, None)

    def close(self):
        pass


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.index = Index()
        self.core = MemoryCore(Path(self.temp.name), embedding=Embed(), index=self.index)
        self.addCleanup(self.core.close)
        self.claim = dict(platform='desktop', channel_account_id='local', external_user_id='a')
        self.person = self.core.admin_create_person('a')['person_id']
        self.core.admin_link(person_id=self.person, identity=self.claim, verification_reference='test')
        self.core.admin_consent(person_id=self.person, purpose='timeline', granted=True)

    def receive(self, text, key='one'):
        return self.core.receive(identity=self.claim, chat_id='chat', message_id=key, content=text)

    def query(self, text='港口', **kwargs):
        return self.core.query(identity=self.claim, query=text, **kwargs)['results']

    def test_chunking_idempotence_and_delivery(self):
        ref = self.receive('港口工程' * 500)
        self.receive('港口工程' * 500)
        draft = self.core.timeline.generate_reply(conversation_id=ref['conversation_id'],
            in_reply_to=ref['entry_id'], source_message_id='draft', content='不应检索的草稿')
        self.core.project()
        with self.core.database.connection() as db:
            count = db.execute('SELECT count(*) FROM history_chunks').fetchone()[0]
            self.assertEqual(count, 3)
        self.core.project()
        hits = self.query()
        self.assertEqual(len(hits), 3)
        self.assertEqual({h['entry_id'] for h in hits}, {ref['entry_id']})
        self.assertTrue(all(set(h['retrieval_paths']) == {'lexical', 'semantic'} for h in hits))
        with self.assertRaises(PermissionError):
            self.core.source(identity=self.claim, entry_id=draft.entry_id)

    def test_failed_index_retry_and_restart(self):
        self.receive('港口优化')
        self.index.fail = True
        self.assertGreater(self.core.project()['failed'], 0)
        self.assertEqual(self.query()[0]['retrieval_paths'], ['lexical'])
        self.core.close()
        self.core = MemoryCore(Path(self.temp.name), embedding=Embed(), index=self.index)
        self.index.fail = False
        self.assertEqual(self.core.retry_index()['requeued'], 1)
        self.core.project()
        self.assertIn('semantic', self.query()[0]['retrieval_paths'])

    def test_erase_with_failed_vector_cleanup_never_returns_stale_data(self):
        self.receive('港口私人记录')
        self.core.project()
        self.index.fail = True
        self.assertFalse(self.core.erase_self(identity=self.claim)['index_repaired'])
        with self.assertRaises(PermissionError):
            self.query()
        self.core.admin_consent(person_id=self.person, purpose='timeline', granted=True)
        self.index.fail = False
        self.assertEqual(self.query(), [])
        self.core.retry_index()
        self.core.project()
        self.assertEqual(self.index.rows, {})

    def test_identity_and_agent_scope(self):
        self.receive('港口甲的记录')
        self.core.project()
        other = dict(self.claim, external_user_id='b')
        person = self.core.admin_create_person('b')['person_id']
        self.core.admin_link(person_id=person, identity=other, verification_reference='test')
        self.core.admin_consent(person_id=person, purpose='timeline', granted=True)
        self.assertEqual(self.core.query(identity=other,query='港口')['results'], [])
        self.core.agent_id = 'other-agent'
        self.assertEqual(self.query(), [])

    def test_model_version_requires_reindex(self):
        self.receive('港口工程')
        self.core.project()
        self.core.history.version = 'offline-v2@3/new-chunks'
        self.assertEqual(self.query()[0]['retrieval_paths'], ['lexical'])
        self.core.project()
        self.assertIn('semantic', self.query()[0]['retrieval_paths'])

    def test_source_mutation_is_not_returned_from_stale_projection(self):
        ref = self.receive('港口工程')
        self.core.project()
        with self.core.database.write() as db:
            db.execute('UPDATE timeline_entries SET content=? WHERE entry_id=?', ('修正后的原文',ref['entry_id']))
        self.assertEqual(self.query(), [])
        self.core.project()
        self.assertEqual(self.query('修正')[0]['content'], '修正后的原文')

    def test_expired_index_lease_is_recovered(self):
        self.receive('港口工程')
        self.core.history.discover()
        with self.core.database.write() as db:
            db.execute("UPDATE history_index_jobs SET status='running',lease_token='lost',lease_until=0")
        self.assertEqual(self.core.history.sync()['indexed'],1)
        self.assertIn('semantic',self.query()[0]['retrieval_paths'])

    def test_curation_revoke_keeps_raw_history_without_exposing_memories(self):
        self.test_bidirectional_evidence()
        self.core.admin_consent(person_id=self.person,purpose='curation',granted=False)
        hits=self.query()
        self.assertTrue(hits)
        self.assertTrue(all(h['type']=='source' and h['memory_ids']==[] for h in hits))

    def test_bidirectional_evidence(self):
        ref = self.receive('我正在优化港口渲染')
        self.core.admin_consent(person_id=self.person,purpose='curation',granted=True)
        job = self.core.curated.schedule(conversation_id=ref['conversation_id'],person_id=self.person)
        from spring_memory.curator import MemoryCurator
        class Model:
            def extract(self, **kwargs):
                return json.dumps({'operations':[dict(action='add',kind='semantic',
                    content='用户正在优化港口渲染',event_state='ongoing',
                    source_entry_ids=[ref['entry_id']],evidence=[dict(entry_id=ref['entry_id'],quote='我正在优化港口渲染')])]})
        result = MemoryCurator(self.core.curated,Model()).process_next()
        self.assertEqual(result.status,'done')
        memory_id = result.created_memory_ids[0]
        self.core.project()
        self.assertIn(memory_id,self.core.source(identity=self.claim,entry_id=ref['entry_id'])['memory_ids'])
        memory = next(r for r in self.query() if r['type']=='memory')
        self.assertIn(ref['entry_id'], memory['source_entry_ids'])
        source = next(r for r in self.query() if r['type']=='source')
        self.assertIn(memory_id,source['memory_ids'])

    def test_v1_and_v2_http(self):
        token, admin = 'a'*40,'b'*40
        server = ThreadingHTTPServer(('127.0.0.1',0),build_handler(self.core,client_token=token,admin_token=admin))
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            client = MemoryClient(url=f'http://127.0.0.1:{server.server_port}',token=token)
            channel = MemoryChannel(**self.claim)
            ref = client.receive(channel,chat_id='chat',message_id='http',content='港口消息')
            self.core.project()
            self.assertEqual(client.query(channel,'港口')['api_version'],2)
            self.assertEqual(client.source(channel,ref['entry_id'])['source']['content'],'港口消息')
            with self.assertRaises(MemoryClientError) as error:
                client.request('/v2/admin/retry-index',{})
            self.assertEqual(error.exception.status,401)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


class HttpEmbeddingTests(unittest.TestCase):
    def test_actual_loopback_512_vectors_and_validation(self):
        requests=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass
            def do_POST(self):
                payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(payload)
                if payload['input']=='redirect':
                    self.send_response(302)
                    self.send_header('Location','http://example.com/embeddings')
                    self.end_headers()
                    return
                values=[1]+[0]*511 if payload['input']!='bad' else [1]
                body=json.dumps({'data':[{'embedding':values}]}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            provider=HttpEmbeddingProvider(f'http://127.0.0.1:{server.server_port}/v1/embeddings',
                model_id='test-512',query_prefix='query: ')
            self.assertEqual(len(provider.embed_document('document')),512)
            self.assertEqual(len(provider.embed_query('question')),512)
            self.assertEqual(requests[-1]['input'],'query: question')
            with self.assertRaises(RuntimeError):
                provider.embed_document('bad')
            with self.assertRaises(RuntimeError):
                provider.embed_document('redirect')
            with self.assertRaises(ValueError):
                HttpEmbeddingProvider('http://example.com/embed',model_id='x')
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
