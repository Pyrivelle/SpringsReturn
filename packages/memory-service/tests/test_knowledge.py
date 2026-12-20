import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

import test_adapter_api as adapter_tests
from spring_memory.http_server import build_handler
from spring_memory.manager import ManagerClient


class KnowledgeTests(unittest.TestCase):
    record=adapter_tests.AdapterTests.record

    def setUp(self):
        adapter_tests.AdapterTests.setUp(self)
        self.manager=dict(self.principal,permissions=['read','record','update','manage'])
        self.cards=Path(self.temp.name)/'cards'
        self.cards.mkdir()
        self.card=self.cards/'2026-11-21.md'
        self.card.write_text('# 日记\n\n## 确定的事\n港口工程使用蓝色标记。\n\n## 我的理解\n这次整理是为了方便复用。\n',encoding='utf-8')

    def configure(self):
        return self.api.manage_knowledge(self.manager,operation='configure',directory=str(self.cards))

    def test_diary_sections_typed_search_edit_delete_and_path_change(self):
        result=self.configure()
        self.assertEqual(result['entries'],3)
        hits=self.api.search_memory(self.principal,query='蓝色标记',type='diary')['results']
        self.assertEqual(len(hits),1)
        key=hits[0]['diary_id']
        self.assertEqual(hits[0]['title'],'确定的事')
        self.assertEqual(self.api.search_memory(self.principal,query='蓝色标记',type='fact')['results'],[])
        self.card.write_text(self.card.read_text(encoding='utf-8').replace('蓝色标记','绿色标记'),encoding='utf-8')
        with self.assertRaises(ValueError):
            self.api.read_evidence(self.principal,diary_id=key)
        self.assertEqual(self.api.search_memory(self.principal,query='蓝色标记',type='diary')['results'],[])
        self.api.manage_knowledge(self.manager,operation='refresh')
        updated=self.api.read_evidence(self.principal,diary_id=key)['diary']
        self.assertEqual(updated['version'],2)
        self.assertIn('绿色标记',updated['content'])
        other=Path(self.temp.name)/'other';other.mkdir()
        self.api.manage_knowledge(self.manager,operation='configure',directory=str(other))
        self.assertEqual(self.api.search_memory(self.principal,query='绿色标记',type='diary')['results'],[])
        self.configure()
        self.card.unlink()
        self.api.manage_knowledge(self.manager,operation='refresh')
        self.assertEqual(self.api.manage_knowledge(self.manager,operation='list',type='diary')['items'],[])

    def test_diary_settings_require_management_and_scope(self):
        with self.assertRaises(PermissionError):
            self.api.manage_knowledge(self.principal,operation='configure',directory=str(self.cards))
        self.configure()
        other=dict(self.principal,app_id='other')
        self.assertEqual(self.api.search_memory(other,query='港口',type='diary')['results'],[])
        with self.assertRaises(ValueError):
            self.api.manage_knowledge(self.manager,operation='configure',directory='relative-path')

    def test_manual_facts_require_manager_and_never_fabricate_quotes(self):
        with self.assertRaises(PermissionError):
            self.api.update_memory(self.principal,action='add',type='fact',source_kind='manual',reason='明确补充',content='当前端口为3081')
        item=self.api.update_memory(self.manager,action='add',type='fact',source_kind='manual',reason='管理员核验',content='当前端口为3081')
        details=self.api.manage_knowledge(self.manager,operation='details',memory_id=item['memory_id'])
        self.assertEqual(details['sources'],[])
        self.assertEqual(details['memory']['source_kind'],'manual')
        self.assertEqual(self.api.search_memory(self.principal,query='3081',type='fact')['results'][0]['memory_id'],item['memory_id'])
        self.assertEqual(self.api.search_memory(self.principal,query='3081',type='event')['results'],[])
        self.assertEqual(self.api.read_evidence(self.principal,memory_id=item['memory_id'])['sources'],[])

    def test_event_progress_multiple_sources_and_versions(self):
        self.record(0,'我准备迁移港口工程')
        self.record(1,'港口工程已经迁移完成')
        item=self.api.update_memory(self.principal,action='add',type='event',event_state='ongoing',
            source_event_id='window-a-0',content='港口工程迁移',occurred_at='2026-11-21')
        self.api.update_memory(self.principal,action='progress',memory_id=item['memory_id'],expected_version=1,
            source_event_ids=['window-a-1','window-a-0'],event_state='completed',reason='收到完成确认')
        details=self.api.manage_knowledge(self.manager,operation='details',memory_id=item['memory_id'])
        self.assertEqual(len(details['sources']),2)
        self.assertEqual(details['versions'][0]['event_state'],'completed')
        self.assertEqual(details['versions'][1]['event_state'],'ongoing')
        self.assertEqual(len(json.loads(details['versions'][0]['source_entry_ids'])),2)
        with self.assertRaises(ValueError):
            self.api.update_memory(self.principal,action='progress',memory_id=item['memory_id'],expected_version=1,
                source_event_id='window-a-1',event_state='cancelled')

    def test_validation_rolls_back_and_delete_removes_version_content(self):
        self.record()
        with self.assertRaises(ValueError):
            self.api.update_memory(self.principal,action='add',type='fact',event_state='completed',source_event_id='window-a-0',content='港口偏好')
        self.assertEqual(self.api.manage_knowledge(self.manager,operation='list')['items'],[])
        item=self.api.update_memory(self.principal,action='add',type='fact',source_event_id='window-a-0',content='港口偏好')
        self.api.update_memory(self.principal,action='delete',memory_id=item['memory_id'],expected_version=1,source_event_id='window-a-0')
        self.assertEqual(self.api.search_memory(self.principal,query='港口',type='fact')['results'],[])
        with self.core.database.connection() as db:
            self.assertFalse(any('港口' in row[0] for row in db.execute('SELECT content FROM explicit_memory_versions')))

    def test_daily_review_deduplicates_and_does_not_edit_facts(self):
        for _ in range(2):
            self.api.update_memory(self.manager,action='add',source_kind='manual',reason='管理员确认',content='同一条港口偏好')
        first=self.api.manage_knowledge(self.manager,operation='reviews')
        again=self.api.manage_knowledge(self.manager,operation='reviews')
        self.assertEqual(len(first['reviews']),1)
        self.assertEqual(len(again['reviews']),1)
        self.api.manage_knowledge(self.manager,operation='dismiss',review_id=first['reviews'][0]['review_id'])
        self.assertEqual(self.api.manage_knowledge(self.manager,operation='reviews')['reviews'],[])
        self.assertEqual(len(self.api.manage_knowledge(self.manager,operation='list')['items']),2)

    def test_manager_client_actual_http_and_diary_authority_erasure(self):
        token='manager-'+'m'*40
        server=ThreadingHTTPServer(('127.0.0.1',0),build_handler(self.core,
            client_token='a'*40,admin_token='b'*40,adapter_principals={token:self.manager}))
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(lambda:(server.shutdown(),server.server_close(),thread.join()))
        tokenfile=Path(self.temp.name)/'manager.token';tokenfile.write_text(token)
        client=ManagerClient(dict(url=f'http://127.0.0.1:{server.server_port}',tokenFile=str(tokenfile),
            appId=self.manager['app_id'],agentId=self.manager['agent_id'],personId=self.person))
        self.assertEqual(client.manage('configure',directory=str(self.cards))['entries'],3)
        self.assertTrue(client.call('search_memory',query='港口',type='diary')['results'])
        self.core.erase_self(identity=self.principal['identity'])
        with self.core.database.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM diary_entries').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM diary_settings').fetchone()[0],0)

    def test_indexed_filename_cannot_escape_configured_directory(self):
        self.configure()
        row=self.api.search_memory(self.principal,query='港口',type='diary')['results'][0]
        with self.core.database.write() as db:
            db.execute('UPDATE diary_entries SET filename=? WHERE diary_id=?',('../outside.md',row['diary_id']))
        with self.assertRaises(PermissionError):
            self.api.read_evidence(self.principal,diary_id=row['diary_id'])

    def test_short_chinese_keywords_match_separated_words_and_rank_coverage(self):
        self.card.write_text('## 学习安排\n准备考研，今天练数学。\n## 其他\n数学笔记。\n',encoding='utf-8')
        self.configure()
        hits=self.api.search_memory(self.principal,query='考研 数学',limit=5,type='diary')['results']
        self.assertEqual(len(hits),2)
        self.assertIn('考研',hits[0]['content'])
        self.assertGreater(hits[0]['score'],hits[1]['score'])
        self.assertTrue(self.api.search_memory(self.principal,query='数学',type='diary')['results'])
        self.assertEqual(self.api.search_memory(dict(self.principal,app_id='other'),query='考研 数学',type='diary')['results'],[])

    def test_dsh_can_create_and_edit_without_quote_ids_but_not_forge_admin_confirmation(self):
        for source in ({},{'source_event_id':''},{'source_event_ids':[]}):
            item=self.api.update_memory(self.principal,action='add',type='fact',content='需要练习考研数学',**source)
            evidence=self.api.read_evidence(self.principal,memory_id=item['memory_id'])
            self.assertEqual(evidence['memory']['source_kind'],'unlinked')
            self.assertEqual(evidence['sources'],[])
        self.api.update_memory(self.principal,action='correct',memory_id=item['memory_id'],expected_version=1,content='每日练习考研数学')
        self.assertEqual(self.api.read_evidence(self.principal,memory_id=item['memory_id'])['memory']['version'],2)
        with self.assertRaises(PermissionError):
            self.api.update_memory(self.principal,action='add',content='不能冒充管理员',source_kind='manual',reason='未授权')
        with self.assertRaises(PermissionError):
            self.api.update_memory(self.principal,action='add',content='不能伪造来源',source_event_id='nonexistent')
