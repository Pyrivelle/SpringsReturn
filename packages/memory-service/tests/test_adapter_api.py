import tempfile
import json
import unittest
from pathlib import Path

from spring_memory.adapter_api import AdapterAPI, AdapterConflict
from spring_memory.coordinator import MemoryCore
from test_standalone import Embed,Index


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.core=MemoryCore(Path(self.temp.name),embedding=Embed(),index=Index())
        self.addCleanup(self.core.close)
        self.api=AdapterAPI(self.core)
        identity=dict(platform='dsh',channel_account_id='test',external_user_id='verified')
        person=self.core.admin_create_person('test')['person_id']
        self.person=person
        self.core.admin_link(person_id=person,identity=identity,verification_reference='test-admin')
        for purpose in ('timeline','curation'):
            self.core.admin_consent(person_id=person,purpose=purpose,granted=True)
        self.principal=dict(app_id='dsh-test',agent_id='agent-test',identity=identity,permissions=['read','record','update'])

    def record(self,seq=0,text='港口工程偏好',session='window-a'):
        return self.api.record_events(self.principal,session_id=session,events=[dict(event_id=f'{session}-{seq}',seq=seq,kind='user',content=text)])

    def test_idempotence_gap_watermark_and_conflict(self):
        self.record(1)
        self.assertEqual(self.api.sync_status(self.principal,session_id='window-a')['through_seq'],-1)
        self.record(0)
        revision=self.record(0)['revision']
        self.assertEqual(self.record(0)['revision'],revision)
        self.assertEqual(self.record(0)['through_seq'],1)
        with self.assertRaises(ValueError):
            self.record(0,'篡改')

    def test_mutation_receipt_is_atomic_scoped_and_survives_restart(self):
        from concurrent.futures import ThreadPoolExecutor
        args=dict(action='add',content='幂等事实',request_id='request-test-000001')
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _: self.api.update_memory(self.principal,**args),range(4)))
        self.assertTrue(all(row==results[0] for row in results))
        restarted=AdapterAPI(self.core)
        self.assertEqual(restarted.update_memory(self.principal,**args),results[0])
        self.assertEqual(restarted.update_status(self.principal,request_id=args['request_id']),
                         dict(status='committed',result=results[0]))
        with self.assertRaises(AdapterConflict):
            restarted.update_memory(self.principal,**dict(args,content='另一个事实'))
        other=dict(self.principal,app_id='another-app')
        self.assertEqual(restarted.update_status(other,request_id=args['request_id']),dict(status='unknown'))
        self.core.admin_consent(person_id=self.person,purpose='curation',granted=False)
        with self.assertRaises(PermissionError):
            restarted.update_memory(self.principal,**args)
        with self.core.database.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM explicit_memories').fetchone()[0],1)
        self.core.erase_self(identity=self.principal['identity'])
        with self.core.database.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM adapter_mutations').fetchone()[0],0)

    def test_rejected_mutation_does_not_leave_receipt_or_memory(self):
        args=dict(action='add',content='',request_id='request-test-000002')
        with self.assertRaises(ValueError):
            self.api.update_memory(self.principal,**args)
        self.assertEqual(self.api.update_status(self.principal,request_id=args['request_id']),dict(status='unknown'))
        with self.core.database.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM explicit_memories').fetchone()[0],0)
        from unittest.mock import patch
        with patch.object(self.api,'revision',side_effect=RuntimeError('injected failure before commit')):
            with self.assertRaises(RuntimeError):
                self.api.update_memory(self.principal,**dict(args,content='事务回滚测试'))
        self.assertEqual(self.api.update_status(self.principal,request_id=args['request_id']),dict(status='unknown'))
        with self.core.database.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM explicit_memories').fetchone()[0],0)

    def test_cross_window_read_coverage_and_memory_lifecycle(self):
        self.record()
        self.core.project()
        hits=self.api.get_context(self.principal,query='港口',session_id='window-b')
        self.assertTrue(hits['results'])
        self.assertEqual(self.api.get_context(self.principal,query='港口',session_id='window-a',covered_event_ids=['window-a-0'])['results'],[])
        evidence=self.api.read_evidence(self.principal,event_id='window-a-0')
        self.assertEqual(evidence['event']['content'],'港口工程偏好')
        result=self.api.update_memory(self.principal,action='add',source_event_id='window-a-0',content='港口工程偏好')
        result=self.api.update_memory(self.principal,action='correct',source_event_id='window-a-0',memory_id=result['memory_id'],expected_version=1,content='港口工程新偏好')
        with self.assertRaises(ValueError):
            self.api.update_memory(self.principal,action='invalidate',source_event_id='window-a-0',memory_id=result['memory_id'],expected_version=1)
        self.api.update_memory(self.principal,action='invalidate',source_event_id='window-a-0',memory_id=result['memory_id'],expected_version=2)
        self.assertFalse(any(r.get('memory_id')==result['memory_id'] for r in self.api.search_memory(self.principal,query='港口')['results']))
        self.api.update_memory(self.principal,action='delete',source_event_id='window-a-0',memory_id=result['memory_id'],expected_version=3)
        with self.core.database.connection() as db:
            self.assertFalse(any('偏好' in r[0] for r in db.execute('SELECT content FROM explicit_memory_versions')))

    def test_scope_capability_consent_and_full_erasure(self):
        self.record()
        self.core.project()
        other=dict(self.principal,app_id='other')
        self.assertEqual(self.api.search_memory(other,query='港口')['results'],[])
        with self.assertRaises(PermissionError):
            self.api.read_evidence(other,event_id='window-a-0')
        with self.assertRaises(PermissionError):
            self.api.update_memory(dict(self.principal,permissions=['read']),action='add',source_event_id='window-a-0',content='港口')
        self.api.update_memory(self.principal,action='add',source_event_id='window-a-0',content='港口')
        self.core.erase_self(identity=self.principal['identity'])
        with self.assertRaises(PermissionError):
            self.record(1)
        with self.core.database.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM explicit_memory_versions').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM adapter_events').fetchone()[0],0)

    def test_tool_content_cannot_become_fact_and_atomic_batch(self):
        with self.assertRaises(ValueError):
            self.api.record_events(self.principal,session_id='a',events=[dict(event_id='tool',seq=0,kind='tool_result',content='未经验证的用户事实')])
        self.record()
        with self.assertRaises(ValueError):
            self.api.record_events(self.principal,session_id='window-a',events=[
                dict(event_id='new',seq=1,kind='user',content='新内容'),
                dict(event_id='window-a-0',seq=0,kind='user',content='冲突')])
        self.assertEqual(self.api.sync_status(self.principal,session_id='window-a')['received_count'],1)

    def test_curated_memory_can_be_corrected_and_deleted_with_scoped_evidence(self):
        self.record()
        source=self.api.read_evidence(self.principal,event_id='window-a-0')['event']
        with self.core.database.connection() as db:
            conversation=db.execute('SELECT conversation_id FROM timeline_entries WHERE entry_id=?',(source['entry_id'],)).fetchone()[0]
        self.core.curated.schedule(conversation_id=conversation,person_id=self.person)
        from spring_memory.curator import MemoryCurator
        class Model:
            def extract(self,**kwargs):
                return json.dumps({'operations':[dict(action='add',kind='semantic',content='用户偏好港口工程',
                    event_state='ongoing',source_entry_ids=[source['entry_id']],
                    evidence=[dict(entry_id=source['entry_id'],quote='港口工程偏好')])]})
        result=MemoryCurator(self.core.curated,Model()).process_next()
        self.assertEqual(result.status,'done')
        key=result.created_memory_ids[0]
        before=self.api.sync_status(self.principal,session_id='window-a')['revision']
        with self.core.database.write() as db:
            db.execute('UPDATE curated_memories SET content=? WHERE memory_id=?',('后台更新的港口偏好',key))
        self.assertGreater(self.api.sync_status(self.principal,session_id='window-a')['revision'],before)
        self.core.project()
        self.api.update_memory(self.principal,action='correct',source_event_id='window-a-0',memory_id=key,
            expected_version=1,content='用户修改后的港口偏好')
        hits=self.api.search_memory(self.principal,query='港口')['results']
        self.assertEqual(next(r for r in hits if r.get('memory_id')==key)['content'],'用户修改后的港口偏好')
        self.api.update_memory(self.principal,action='delete',source_event_id='window-a-0',memory_id=key,expected_version=2)
        with self.core.database.connection() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM curated_memories WHERE memory_id=?',(key,)).fetchone())
