"""Scoped Adapter API. Principals are provisioned by the trusted service host."""
import hashlib
import json
from uuid import uuid4

from .identity import ChannelIdentity
from .history import lexical_query


class AdapterConflict(ValueError):
    """A stable request ID or optimistic version conflicts with stored state."""


class AdapterAPI:
    def __init__(self, core):
        self.core = core
        self.db = core.database
        with self.db.write() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS adapter_events (
                    app_id TEXT,agent_id TEXT,person_id TEXT REFERENCES persons(person_id) ON DELETE CASCADE,
                    session_id TEXT,event_id TEXT,seq INTEGER,kind TEXT,content TEXT,
                    fingerprint TEXT,entry_id TEXT REFERENCES timeline_entries(entry_id) ON DELETE CASCADE,event_time INTEGER,
                    PRIMARY KEY(app_id,agent_id,person_id,event_id),
                    UNIQUE(app_id,agent_id,person_id,session_id,seq));
                CREATE TABLE IF NOT EXISTS adapter_revisions (
                    app_id TEXT,agent_id TEXT,person_id TEXT REFERENCES persons(person_id) ON DELETE CASCADE,
                    revision INTEGER NOT NULL,PRIMARY KEY(app_id,agent_id,person_id));
                CREATE TABLE IF NOT EXISTS adapter_mutations (
                    app_id TEXT,agent_id TEXT,person_id TEXT REFERENCES persons(person_id) ON DELETE CASCADE,
                    request_id TEXT,payload_digest TEXT NOT NULL,result TEXT NOT NULL,
                    PRIMARY KEY(app_id,agent_id,person_id,request_id));
                CREATE TABLE IF NOT EXISTS explicit_memories (
                    memory_id TEXT PRIMARY KEY,app_id TEXT,agent_id TEXT,
                    person_id TEXT REFERENCES persons(person_id) ON DELETE CASCADE,
                    source_entry_id TEXT REFERENCES timeline_entries(entry_id) ON DELETE CASCADE,
                    content TEXT,state TEXT,version INTEGER);
                CREATE VIRTUAL TABLE IF NOT EXISTS explicit_memory_fts USING fts5(
                    content,content='explicit_memories',content_rowid='rowid',tokenize='trigram');
                CREATE TRIGGER IF NOT EXISTS explicit_fts_ai AFTER INSERT ON explicit_memories BEGIN
                    INSERT INTO explicit_memory_fts(rowid,content) VALUES(new.rowid,new.content); END;
                CREATE TRIGGER IF NOT EXISTS explicit_fts_au AFTER UPDATE ON explicit_memories BEGIN
                    INSERT INTO explicit_memory_fts(explicit_memory_fts,rowid,content) VALUES('delete',old.rowid,old.content);
                    INSERT INTO explicit_memory_fts(rowid,content) VALUES(new.rowid,new.content); END;
                CREATE TRIGGER IF NOT EXISTS explicit_fts_ad AFTER DELETE ON explicit_memories BEGIN
                    INSERT INTO explicit_memory_fts(explicit_memory_fts,rowid,content) VALUES('delete',old.rowid,old.content); END;
                CREATE TABLE IF NOT EXISTS explicit_memory_versions (
                    memory_id TEXT REFERENCES explicit_memories(memory_id) ON DELETE CASCADE,
                    version INTEGER,content TEXT,state TEXT,
                    PRIMARY KEY(memory_id,version));
            """)
            if 'event_time' not in {row['name'] for row in db.execute('PRAGMA table_info(adapter_events)')}:
                db.execute('ALTER TABLE adapter_events ADD COLUMN event_time INTEGER')
            if 'observed_digest' not in {row['name'] for row in db.execute('PRAGMA table_info(adapter_revisions)')}:
                db.execute('ALTER TABLE adapter_revisions ADD COLUMN observed_digest TEXT')
        from .knowledge import KnowledgeStore
        self.knowledge = KnowledgeStore(self.db)

    def scope(self, principal, permission):
        if permission not in principal.get('permissions', []):
            raise PermissionError('Adapter capability denied')
        person = self.core._person(principal['identity'])
        self.core.identities.require_consent(person, 'timeline')
        return principal['app_id'], principal['agent_id'], person

    def revision(self, db, scope, bump=False):
        db.execute('INSERT OR IGNORE INTO adapter_revisions(app_id,agent_id,person_id,revision) VALUES(?,?,?,0)',scope)
        rows=[tuple(r) for r in db.execute('SELECT event_id,fingerprint FROM adapter_events WHERE app_id=? AND agent_id=? AND person_id=? ORDER BY event_id',scope)]
        rows += [tuple(r) for r in db.execute('SELECT purpose,granted_at,revoked_at FROM memory_consents WHERE person_id=? ORDER BY purpose',(scope[2],))]
        rows += [tuple(r) for r in db.execute('SELECT memory_id,version,state FROM explicit_memories WHERE app_id=? AND agent_id=? AND person_id=? ORDER BY memory_id',scope)]
        rows += [tuple(r) for r in db.execute('SELECT diary_id,version,file_digest FROM diary_entries WHERE app_id=? AND agent_id=? AND person_id=? ORDER BY diary_id',scope)]
        rows += [tuple(r) for r in db.execute('''SELECT DISTINCT m.memory_id,m.status,m.event_state,m.content
            FROM curated_memories m JOIN curated_evidence e USING(memory_id)
            JOIN adapter_events a ON a.entry_id=e.entry_id
            WHERE a.app_id=? AND a.agent_id=? AND a.person_id=? ORDER BY m.memory_id''',scope)]
        observed=hashlib.sha256(json.dumps(rows,ensure_ascii=False).encode()).hexdigest()
        old=db.execute('SELECT observed_digest FROM adapter_revisions WHERE app_id=? AND agent_id=? AND person_id=?',scope).fetchone()[0]
        if bump or observed!=old:
            db.execute('UPDATE adapter_revisions SET revision=revision+1,observed_digest=? WHERE app_id=? AND agent_id=? AND person_id=?',(observed,*scope))
        return db.execute('SELECT revision FROM adapter_revisions WHERE app_id=? AND agent_id=? AND person_id=?',scope).fetchone()[0]

    def record_events(self, principal, *, session_id, events):
        scope = self.scope(principal,'record')
        if not isinstance(session_id,str) or not 1<=len(session_id)<=256:
            raise ValueError('Invalid session')
        if not isinstance(events,list) or not 1<=len(events)<=32:
            raise ValueError('Invalid batch')
        for event in events:
            if (set(event)-{'event_id','seq','kind','content','event_time'} or not {'event_id','seq','kind','content'}<=set(event) or
                    not isinstance(event['event_id'],str) or not 1<=len(event['event_id'])<=256 or
                    type(event['seq']) is not int or event['seq']<0 or
                    event['kind'] not in {'user','assistant','tool_call','tool_result','checkpoint'} or
                    not isinstance(event['content'],str) or len(event['content'])>100000 or
                    ('event_time' in event and (type(event['event_time']) is not int or event['event_time']<0)) or
                    (event['kind'] in {'user','assistant'} and not event['content'].strip()) or
                    (event['kind']=='checkpoint' and event['content'])):
                raise ValueError('Invalid normalized event')
            if event['kind'] in {'tool_call','tool_result'}:
                details=json.loads(event['content'])
                allowed={'call_id','name'} if event['kind']=='tool_call' else {'call_id','is_error'}
                if (not isinstance(details,dict) or set(details)!=allowed or
                        not isinstance(details['call_id'],str) or len(details['call_id'])>256 or
                        (event['kind']=='tool_call' and (not isinstance(details['name'],str) or len(details['name'])>128)) or
                        (event['kind']=='tool_result' and type(details['is_error']) is not bool)):
                    raise ValueError('Invalid tool metadata')
        ident=ChannelIdentity(**principal['identity'])
        conv=self.core.timeline.open_private(agent_id=scope[1],identity=ident,
            external_conversation_id=f'{scope[0]}:{session_id}')
        inserted=0
        with self.db.write() as db:
            self.core.timeline._require_timeline_consent(db,scope[2])
            for event in events:
                fingerprint=hashlib.sha256(json.dumps(dict(session_id=session_id,**event),sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                existing=db.execute('SELECT fingerprint FROM adapter_events WHERE app_id=? AND agent_id=? AND person_id=? AND event_id=?',
                    (*scope,event['event_id'])).fetchone()
                if existing:
                    if existing[0]!=fingerprint:
                        raise ValueError('Conflicting event replay')
                    continue
                entry_id=None
                if event['kind'] in {'user','assistant'}:
                    role=event['kind']
                    entry=self.core.timeline._insert_or_get(db,conversation_id=conv.conversation_id,
                        role=role,person_id=scope[2] if role=='user' else None,
                        content=event['content'],state='received' if role=='user' else 'delivered',
                        message_id=event['event_id'])
                    entry_id=entry.entry_id
                db.execute('INSERT INTO adapter_events VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (*scope,session_id,event['event_id'],event['seq'],event['kind'],event['content'],fingerprint,entry_id,event.get('event_time')))
                inserted+=1
            self.revision(db,scope,bump=bool(inserted))
        return dict(inserted=inserted,**self.sync_status(principal,session_id=session_id))

    def sync_status(self, principal, *, session_id):
        scope=self.scope(principal,'read')
        with self.db.write() as db:
            rows=db.execute('SELECT seq FROM adapter_events WHERE app_id=? AND agent_id=? AND person_id=? AND session_id=? ORDER BY seq',
                (*scope,session_id)).fetchall()
            through=-1
            for row in rows:
                if row[0]!=through+1:
                    break
                through=row[0]
            return dict(through_seq=through,received_count=len(rows),revision=self.revision(db,scope))

    def _owns_entry(self,db,scope,entry_id):
        return db.execute('SELECT event_id,kind FROM adapter_events WHERE app_id=? AND agent_id=? AND person_id=? AND entry_id=?',
            (*scope,entry_id)).fetchone()

    def _search_existing(self,principal,*,query,limit=5):
        scope=self.scope(principal,'read')
        if not isinstance(query,str) or not query.strip() or len(query)>2048 or type(limit) is not int or not 1<=limit<=20:
            raise ValueError('Invalid query')
        with self.core._index_lock:
            results=self.core.history.search(agent_id=scope[1],person_id=scope[2],query=query,limit=20)
            if self.core.identities.has_consent(scope[2],'curation'):
                for hit in self.core.retriever.search(agent_id=scope[1],person_id=scope[2],query=query,limit=20):
                    results.append(dict(type='memory',memory_id=hit.memory.memory_id,content=hit.memory.content,
                        source_entry_ids=list(hit.memory.source_entry_ids),version=1,score=hit.rank_score,
                        memory_type='event' if hit.memory.kind=='episodic' else 'fact'))
            filtered=[]
            with self.db.connection() as db:
                for item in results:
                    if item['type']=='memory' and db.execute('SELECT 1 FROM explicit_memories WHERE memory_id=?', (item['memory_id'],)).fetchone():
                        continue
                    ids=[item['entry_id']] if item['type']=='source' else item['source_entry_ids']
                    owned=[self._owns_entry(db,scope,key) for key in ids]
                    if owned and all(owned):
                        item['source_event_ids']=[r['event_id'] for r in owned]
                        filtered.append(item)
                if self.core.identities.has_consent(scope[2],'curation'):
                    expression=lexical_query(query)
                    if expression:
                        explicit=db.execute("""SELECT m.* FROM explicit_memory_fts f JOIN explicit_memories m ON m.rowid=f.rowid
                            WHERE explicit_memory_fts MATCH ? AND app_id=? AND agent_id=? AND person_id=? AND state='active'
                            ORDER BY bm25(explicit_memory_fts) LIMIT ?""",(expression,*scope,limit)).fetchall()
                    else:
                        explicit=db.execute("""SELECT * FROM explicit_memories WHERE app_id=? AND agent_id=? AND person_id=?
                            AND state='active' AND instr(lower(content),lower(?))>0 LIMIT ?""",(*scope,query,limit)).fetchall()
                    for row in explicit:
                        if row['event_state']=='outdated':
                            continue
                        source=self._owns_entry(db,scope,row['source_entry_id'])
                        filtered.append(dict(type='memory',memory_id=row['memory_id'],content=row['content'],
                            source_entry_ids=[row['source_entry_id']] if row['source_entry_id'] else [],
                            source_event_ids=[source['event_id']] if source else [],memory_type=row['memory_type'],
                            event_state=row['event_state'],source_kind=row['source_kind'],version=row['version'],score=1))
        self.scope(principal,'read')
        return {'results':sorted(filtered,key=lambda r:-r['score'])[:limit]}

    def search_memory(self, principal, *, query, limit=5, type='all'):
        if type not in {'all','conversation','diary','fact','event'}:
            raise ValueError('Unknown memory type')
        if not isinstance(query,str) or not query.strip() or len(query)>2048 or isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=20:
            raise ValueError('Invalid query')
        scope=self.scope(principal,'read')
        results=[]
        if type!='diary':
            existing=self._search_existing(principal,query=query,limit=20)['results']
            results.extend(r for r in existing if type=='all' or
                (type=='conversation' and r['type']=='source') or
                (r['type']=='memory' and r.get('memory_type','fact')==type))
        if type in {'all','diary'}:
            results.extend(self.knowledge.search_diary(scope,query,limit))
        self.scope(principal,'read')
        return {'results':sorted(results,key=lambda r:-r['score'])[:limit]}

    def manage_knowledge(self, principal, *, operation, **payload):
        scope=self.scope(principal,'manage')
        self.core.identities.require_consent(scope[2],'curation')
        if operation=='settings':
            return self.knowledge.settings(scope)
        if operation=='configure':
            return self.knowledge.configure(scope,**payload)
        if operation=='refresh':
            return self.knowledge.refresh(scope)
        if operation=='list':
            return {'items':self.knowledge.list_items(scope,**payload)}
        if operation=='details':
            return self.knowledge.details(scope,**payload)
        if operation=='reviews':
            return self.knowledge.maintain(scope)
        if operation=='dismiss':
            return self.knowledge.dismiss(scope,**payload)
        raise ValueError('Unknown management operation')

    def get_context(self,principal,*,query,session_id,covered_event_ids=None,limit=3,type='all'):
        if not isinstance(covered_event_ids or [],list) or len(covered_event_ids or [])>1000:
            raise ValueError('Invalid coverage')
        candidates=self.search_memory(principal,query=query,limit=20,type=type)['results']
        covered=set(covered_event_ids or [])
        kept=[r for r in candidates if not covered.intersection(r.get('source_event_ids',[])) and r['content'].strip()!=query.strip()]
        if isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=5:
            raise ValueError('Invalid context limit')
        return dict(mode='shadow',results=kept[:limit],duplicates=len(candidates)-len(kept),
            revision=self.sync_status(principal,session_id=session_id)['revision'])

    def read_evidence(self,principal,*,event_id=None,memory_id=None,diary_id=None):
        scope=self.scope(principal,'read')
        if sum(bool(v) for v in (event_id,memory_id,diary_id))!=1:
            raise ValueError('Specify one evidence identifier')
        if diary_id:
            return {'diary':self.knowledge.read_diary(scope,diary_id)}
        with self.db.connection() as db:
            if event_id:
                row=db.execute('SELECT event_id,session_id,seq,kind,content,entry_id,event_time FROM adapter_events WHERE app_id=? AND agent_id=? AND person_id=? AND event_id=?',
                    (*scope,event_id)).fetchone()
                if not row:
                    raise PermissionError('Evidence unavailable')
                return {'event':dict(row)}
            self.core.identities.require_consent(scope[2],'curation')
            row=db.execute('SELECT * FROM explicit_memories WHERE memory_id=? AND app_id=? AND agent_id=? AND person_id=? AND state="active"',
                (memory_id,*scope)).fetchone()
            if row:
                if row['event_state']=='outdated':
                    raise PermissionError('Memory is outdated')
                details=self.knowledge.details(scope,memory_id)
                return dict(memory=details['memory'],sources=details['sources'])
        evidence=self.core.admin.evidence(agent_id=scope[1],person_id=scope[2],memory_id=memory_id)
        with self.db.connection() as db:
            if evidence['memory']['status']!='active' or evidence['memory']['event_state']=='outdated' or not evidence['sources'] or not all(self._owns_entry(db,scope,r['entry_id']) for r in evidence['sources']):
                raise PermissionError('Evidence unavailable')
        return evidence

    @staticmethod
    def _request_id(request_id):
        import re
        if not isinstance(request_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}',request_id):
            raise ValueError('Invalid mutation request ID')

    def update_status(self,principal,*,request_id):
        scope=self.scope(principal,'update')
        self.core.identities.require_consent(scope[2],'curation')
        self._request_id(request_id)
        with self.db.connection() as db:
            row=db.execute('SELECT result FROM adapter_mutations WHERE app_id=? AND agent_id=? AND person_id=? AND request_id=?',
                           (*scope,request_id)).fetchone()
        return dict(status='committed',result=json.loads(row[0])) if row else dict(status='unknown')

    def update_memory(self,principal,*,action,source_event_id=None,content='',memory_id=None,expected_version=None,
                      type=None,event_state=None,source_event_ids=None,source_kind='quote',reason='',occurred_at=None,
                      request_id=None):
        scope=self.scope(principal,'update')
        self.core.identities.require_consent(scope[2],'curation')
        digest=None
        if request_id is not None:
            self._request_id(request_id)
            digest=hashlib.sha256(json.dumps(dict(action=action,source_event_id=source_event_id,content=content,
                memory_id=memory_id,expected_version=expected_version,type=type,event_state=event_state,
                source_event_ids=source_event_ids,source_kind=source_kind,reason=reason,occurred_at=occurred_at),
                sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
        if action not in {'add','correct','progress','invalidate','delete'} or not isinstance(content,str) or len(content)>4000:
            raise ValueError('Invalid memory update')
        if action in {'add','correct'} and not content.strip():
            raise ValueError('Content required')
        if type not in {None,'fact','event'} or event_state not in {None,'unspecified','ongoing','completed','cancelled','outdated'}:
            raise ValueError('Invalid memory type or event state')
        if source_kind not in {'quote','manual','unlinked'} or not isinstance(reason,str) or len(reason)>500:
            raise ValueError('Invalid source or reason')
        if source_kind=='manual' and ('manage' not in principal['permissions'] or not reason.strip()):
            raise PermissionError('Manual confirmation requires manager permission and a reason')
        if occurred_at is not None:
            from datetime import date
            if occurred_at:
                date.fromisoformat(occurred_at)
        ids=source_event_ids if source_event_ids is not None else ([source_event_id] if source_event_id else [])
        if not isinstance(ids,list) or len(ids)>20 or not all(isinstance(key,str) for key in ids):
            raise ValueError('Invalid evidence list')
        ids=[key.strip() for key in ids if key.strip()]
        if not ids and source_kind=='quote':
            source_kind='unlinked'
        if source_kind=='unlinked' and not reason:
            reason='显式写入，未关联原话'
        with self.db.write() as db:
            self.core.timeline._require_timeline_consent(db,scope[2])
            grant=db.execute("SELECT 1 FROM memory_consents WHERE person_id=? AND purpose='curation' AND granted_at IS NOT NULL AND revoked_at IS NULL",(scope[2],)).fetchone()
            if not grant:
                raise PermissionError('Curation revoked')
            if request_id is not None:
                receipt=db.execute('SELECT payload_digest,result FROM adapter_mutations WHERE app_id=? AND agent_id=? AND person_id=? AND request_id=?',
                                   (*scope,request_id)).fetchone()
                if receipt:
                    if receipt['payload_digest']!=digest:
                        raise AdapterConflict('Request ID already used for another mutation')
                    return json.loads(receipt['result'])
            entries=[]
            for key in dict.fromkeys(ids):
                event=db.execute("SELECT entry_id FROM adapter_events WHERE app_id=? AND agent_id=? AND person_id=? AND event_id=? AND kind='user'",(*scope,key)).fetchone()
                if not event:
                    raise PermissionError('A scoped user source is required')
                entries.append(event['entry_id'])
            if source_kind=='unlinked' and entries:
                raise ValueError('Unlinked memories cannot claim source quotes')
            event={'entry_id':entries[0] if entries else None}
            if action=='add':
                if memory_id is not None or expected_version is not None:
                    raise ValueError('Unexpected memory identifier')
                memory_id=str(uuid4())
                db.execute('INSERT INTO explicit_memories(memory_id,app_id,agent_id,person_id,source_entry_id,content,state,version) VALUES(?,?,?,?,?,?,"active",1)',
                    (memory_id,*scope,event['entry_id'],content))
                version=1
            else:
                row=db.execute('SELECT * FROM explicit_memories WHERE memory_id=? AND app_id=? AND agent_id=? AND person_id=? AND state!="deleted"',
                    (memory_id,*scope)).fetchone()
                if not row:
                    curated=db.execute("SELECT * FROM curated_memories WHERE memory_id=? AND agent_id=? AND person_id=? AND status='active'",
                        (memory_id,scope[1],scope[2])).fetchone()
                    evidence=db.execute('SELECT entry_id FROM curated_evidence WHERE memory_id=?',(memory_id,)).fetchall()
                    if not curated or not evidence or not all(self._owns_entry(db,scope,r[0]) for r in evidence):
                        raise PermissionError('Memory unavailable')
                    db.execute('INSERT INTO explicit_memories(memory_id,app_id,agent_id,person_id,source_entry_id,content,state,version) VALUES(?,?,?,?,?,?,"active",1)',
                        (memory_id,*scope,event['entry_id'],curated['content']))
                    db.execute('INSERT INTO explicit_memory_versions(memory_id,version,content,state) VALUES(?,1,?,"active")',(memory_id,curated['content']))
                    inferred_type='event' if curated['kind']=='episodic' else 'fact'
                    inferred_state=curated['event_state'] if inferred_type=='event' else 'unspecified'
                    db.execute('UPDATE explicit_memories SET memory_type=?,event_state=? WHERE memory_id=?',(inferred_type,inferred_state,memory_id))
                    db.execute('UPDATE explicit_memory_versions SET memory_type=?,event_state=? WHERE memory_id=?',(inferred_type,inferred_state,memory_id))
                    db.execute("UPDATE curated_memories SET status='superseded' WHERE memory_id=?",(memory_id,))
                    row=db.execute('SELECT * FROM explicit_memories WHERE memory_id=?',(memory_id,)).fetchone()
                if isinstance(expected_version,bool) or not isinstance(expected_version,int) or row['version']!=expected_version:
                    raise AdapterConflict('Memory version conflict')
                version=row['version']+1
                state='active' if action in {'correct','progress'} else 'invalidated' if action=='invalidate' else 'deleted'
                db.execute('UPDATE explicit_memories SET content=?,state=?,version=? WHERE memory_id=?',
                    (content if action=='correct' else '' if action=='delete' else row['content'],state,version,memory_id))
                if action=='delete':
                    db.execute('DELETE FROM explicit_memory_versions WHERE memory_id=?',(memory_id,))
                    ids={memory_id}
                    while True:
                        older={r[0] for r in db.execute('SELECT supersedes_memory_id FROM curated_memories WHERE memory_id IN (%s) AND agent_id=? AND person_id=?' % ','.join('?' for _ in ids),(*ids,scope[1],scope[2])) if r[0]}
                        if older<=ids:
                            break
                        ids.update(older)
                    for key in ids:
                        refs=db.execute('SELECT entry_id FROM curated_evidence WHERE memory_id=?',(key,)).fetchall()
                        if not all(self._owns_entry(db,scope,r[0]) for r in refs):
                            raise PermissionError('Memory lineage is outside application scope')
                    db.executemany('DELETE FROM curated_memories WHERE memory_id=? AND agent_id=? AND person_id=?',[(key,scope[1],scope[2]) for key in ids])
            prior = None if action=='add' else row
            memory_type = type or (prior['memory_type'] if prior else 'fact')
            progress = event_state or (prior['event_state'] if prior else 'unspecified')
            if action=='progress' and (memory_type!='event' or event_state is None):
                raise ValueError('Progress updates require an event and a new state')
            if memory_type=='fact' and progress in {'ongoing','completed','cancelled'}:
                raise ValueError('Progress states require event type')
            date_value = occurred_at if occurred_at is not None else (prior['occurred_at'] if prior else '')
            if action=='delete':
                reason=''
                db.execute('DELETE FROM knowledge_sources WHERE memory_id=?',(memory_id,))
                db.execute('DELETE FROM knowledge_reviews WHERE memory_id=?',(memory_id,))
            else:
                if source_kind=='unlinked':
                    db.execute('DELETE FROM knowledge_sources WHERE memory_id=?',(memory_id,))
                    db.execute('UPDATE explicit_memories SET source_entry_id=NULL WHERE memory_id=?',(memory_id,))
                for entry_id in entries:
                    db.execute('INSERT OR IGNORE INTO knowledge_sources VALUES(?,?)',(memory_id,entry_id))
                if entries:
                    db.execute('UPDATE explicit_memories SET source_entry_id=? WHERE memory_id=?',(entries[0],memory_id))
            import time
            db.execute('''UPDATE explicit_memories SET memory_type=?,event_state=?,source_kind=?,reason=?,occurred_at=?,updated_at=?
                WHERE memory_id=?''',(memory_type,progress,source_kind,reason,date_value,int(time.time()),memory_id))
            linked=[r[0] for r in db.execute('SELECT entry_id FROM knowledge_sources WHERE memory_id=?',(memory_id,))]
            db.execute('UPDATE explicit_memories SET source_entry_ids=? WHERE memory_id=?',(json.dumps(linked),memory_id))
            db.execute('''INSERT INTO explicit_memory_versions(memory_id,version,content,state,memory_type,event_state,source_kind,reason,occurred_at,updated_at,source_entry_ids)
                SELECT memory_id,version,content,state,memory_type,event_state,source_kind,reason,occurred_at,updated_at,source_entry_ids
                FROM explicit_memories WHERE memory_id=?''',(memory_id,))
            revision=self.revision(db,scope,bump=True)
            result=dict(memory_id=memory_id,version=version,revision=revision)
            if request_id is not None:
                db.execute('INSERT INTO adapter_mutations VALUES(?,?,?,?,?,?)',(*scope,request_id,digest,json.dumps(result)))
        return result

    def erase_person(self,db,person_id):
        db.execute('DELETE FROM adapter_mutations WHERE person_id=?',(person_id,))
        db.execute('DELETE FROM adapter_events WHERE person_id=?',(person_id,))
        db.execute('DELETE FROM explicit_memories WHERE person_id=?',(person_id,))
        db.execute('DELETE FROM adapter_revisions WHERE person_id=?',(person_id,))
