"""Typed memories and scoped, rebuildable Markdown diary indexes."""
import hashlib
import json
import re
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from .history import lexical_query


class KnowledgeStore:
    def __init__(self, database):
        self.db = database
        with self.db.write() as db:
            for table in ('explicit_memories', 'explicit_memory_versions'):
                columns = {r['name'] for r in db.execute(f'PRAGMA table_info({table})')}
                for name, definition in {
                    'memory_type': "TEXT NOT NULL DEFAULT 'fact'",
                    'event_state': "TEXT NOT NULL DEFAULT 'unspecified'",
                    'source_kind': "TEXT NOT NULL DEFAULT 'quote'",
                    'reason': "TEXT NOT NULL DEFAULT ''",
                    'occurred_at': "TEXT NOT NULL DEFAULT ''",
                    'updated_at': 'INTEGER NOT NULL DEFAULT 0',
                    'source_entry_ids': "TEXT NOT NULL DEFAULT '[]'",
                }.items():
                    if name not in columns:
                        db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')
            db.executescript("""
                CREATE TABLE IF NOT EXISTS knowledge_sources (
                    memory_id TEXT REFERENCES explicit_memories(memory_id) ON DELETE CASCADE,
                    entry_id TEXT REFERENCES timeline_entries(entry_id) ON DELETE CASCADE,
                    PRIMARY KEY(memory_id,entry_id));
                CREATE TABLE IF NOT EXISTS diary_settings (
                    app_id TEXT,agent_id TEXT,person_id TEXT REFERENCES persons(person_id) ON DELETE CASCADE,
                    directory TEXT NOT NULL, PRIMARY KEY(app_id,agent_id,person_id));
                CREATE TABLE IF NOT EXISTS diary_entries (
                    diary_id TEXT PRIMARY KEY,app_id TEXT,agent_id TEXT,
                    person_id TEXT REFERENCES persons(person_id) ON DELETE CASCADE,
                    filename TEXT,title TEXT,day TEXT,content TEXT,start_line INTEGER,end_line INTEGER,
                    file_digest TEXT,version INTEGER);
                CREATE VIRTUAL TABLE IF NOT EXISTS diary_fts USING fts5(
                    content,title,content='diary_entries',content_rowid='rowid',tokenize='trigram');
                CREATE TRIGGER IF NOT EXISTS diary_ai AFTER INSERT ON diary_entries BEGIN
                    INSERT INTO diary_fts(rowid,content,title) VALUES(new.rowid,new.content,new.title); END;
                CREATE TRIGGER IF NOT EXISTS diary_ad AFTER DELETE ON diary_entries BEGIN
                    INSERT INTO diary_fts(diary_fts,rowid,content,title) VALUES('delete',old.rowid,old.content,old.title); END;
                CREATE TRIGGER IF NOT EXISTS diary_au AFTER UPDATE ON diary_entries BEGIN
                    INSERT INTO diary_fts(diary_fts,rowid,content,title) VALUES('delete',old.rowid,old.content,old.title);
                    INSERT INTO diary_fts(rowid,content,title) VALUES(new.rowid,new.content,new.title); END;
                CREATE TABLE IF NOT EXISTS knowledge_reviews (
                    review_id TEXT PRIMARY KEY,app_id TEXT,agent_id TEXT,
                    person_id TEXT REFERENCES persons(person_id) ON DELETE CASCADE,
                    memory_id TEXT REFERENCES explicit_memories(memory_id) ON DELETE CASCADE,
                    day TEXT,reason TEXT,status TEXT DEFAULT 'pending');
            """)

    def settings(self, scope):
        with self.db.connection() as db:
            row = db.execute('SELECT directory FROM diary_settings WHERE app_id=? AND agent_id=? AND person_id=?', scope).fetchone()
        return {'directory': row[0] if row else ''}

    def configure(self, scope, directory):
        if not isinstance(directory, str) or not directory.strip():
            raise ValueError('Diary directory is required')
        path = Path(directory).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise ValueError('Choose an existing absolute directory')
        canonical = str(path.resolve())
        with self.db.write() as db:
            old = db.execute('SELECT directory FROM diary_settings WHERE app_id=? AND agent_id=? AND person_id=?',scope).fetchone()
            if old and old[0] != canonical:
                db.execute('DELETE FROM diary_entries WHERE app_id=? AND agent_id=? AND person_id=?',scope)
            db.execute('INSERT OR REPLACE INTO diary_settings VALUES(?,?,?,?)',(*scope,canonical))
        return dict(self.refresh(scope),directory=canonical)

    def refresh(self, scope):
        directory = self.settings(scope)['directory']
        if not directory:
            return {'files': 0, 'entries': 0, 'skipped': 0}
        root = Path(directory)
        if not root.is_dir():
            raise ValueError('Configured diary directory is unavailable')
        entries, skipped, files = [], 0, 0
        for path in sorted(root.glob('*.md')):
            try:
                if path.is_symlink() or path.resolve().parent != root.resolve() or path.stat().st_size > 2_000_000:
                    skipped += 1
                    continue
                raw = path.read_bytes()
                text = raw.decode('utf-8-sig')
                digest = hashlib.sha256(raw).hexdigest()
                lines = text.splitlines()
                boundaries = [(i, match.group(1).strip()) for i, line in enumerate(lines)
                              if (match := re.match(r'^#{1,6}\s+(.+?)\s*#*$', line))]
                if not boundaries or boundaries[0][0] > 0:
                    boundaries.insert(0, (0, path.stem))
                for index, (start, title) in enumerate(boundaries):
                    end = boundaries[index+1][0] if index+1 < len(boundaries) else len(lines)
                    content = '\n'.join(lines[start:end]).strip()
                    if not content:
                        continue
                    key = str(uuid5(NAMESPACE_URL, json.dumps([*scope, directory, path.name, index],ensure_ascii=False)))
                    day = path.stem[:10] if re.match(r'^\d{4}-\d{2}-\d{2}', path.stem) else ''
                    entries.append((key,*scope,path.name,title,day,content,start+1,end,digest))
                files += 1
            except (OSError, UnicodeError):
                skipped += 1
        with self.db.write() as db:
            current = {r['diary_id']:r for r in db.execute('SELECT * FROM diary_entries WHERE app_id=? AND agent_id=? AND person_id=?',scope)}
            for row in entries:
                old = current.pop(row[0], None)
                if old and all(old[k] == row[i] for k,i in [('content',7),('file_digest',10),('title',5),('start_line',8),('end_line',9)]):
                    continue
                version = old['version']+1 if old else 1
                if old:
                    db.execute('''UPDATE diary_entries SET filename=?,title=?,day=?,content=?,start_line=?,end_line=?,file_digest=?,version=?
                        WHERE diary_id=?''',(*row[4:],version,row[0]))
                else:
                    db.execute('INSERT INTO diary_entries VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(*row,version))
            for key in current:
                db.execute('DELETE FROM diary_entries WHERE diary_id=?',(key,))
        return {'files':files,'entries':len(entries),'skipped':skipped}

    def read_diary(self, scope, diary_id):
        with self.db.connection() as db:
            row = db.execute('SELECT * FROM diary_entries WHERE diary_id=? AND app_id=? AND agent_id=? AND person_id=?',(diary_id,*scope)).fetchone()
        if row is None:
            raise PermissionError('Diary entry unavailable')
        directory = self.settings(scope)['directory']
        path = Path(directory) / row['filename']
        if path.is_symlink() or path.resolve().parent != Path(directory).resolve():
            raise PermissionError('Diary source outside configured directory')
        try:
            if hashlib.sha256(path.read_bytes()).hexdigest() != row['file_digest']:
                raise ValueError('Diary changed; refresh the index')
        except OSError:
            raise ValueError('Diary source unavailable; refresh the index') from None
        return dict(row, type='diary',memory_type='diary',source_kind='file',trust='historical_diary_reference',file_path=str(path))

    def search_diary(self, scope, query, limit):
        expression = lexical_query(query)
        terms=list(dict.fromkeys(re.findall(r'[A-Za-z0-9_+#.-]+|[\u4e00-\u9fff]+',query.lower())))[:32]
        with self.db.connection() as db:
            ids=[]
            if expression:
                ids = [r[0] for r in db.execute('''SELECT d.diary_id FROM diary_fts f JOIN diary_entries d ON d.rowid=f.rowid
                    WHERE diary_fts MATCH ? AND app_id=? AND agent_id=? AND person_id=?
                    ORDER BY bm25(diary_fts) LIMIT ?''',(expression,*scope,limit*5))]
            if terms:
                matches=["(instr(lower(content||' '||title),?)>0)" for _ in terms]
                sql='''SELECT diary_id, ('''+ ' + '.join(matches)+''') AS term_matches FROM diary_entries
                    WHERE app_id=? AND agent_id=? AND person_id=? AND ('''+ ' OR '.join(matches)+''')
                    ORDER BY term_matches DESC,day DESC,diary_id LIMIT ?'''
                ids.extend(r[0] for r in db.execute(sql,(*terms,*scope,*terms,limit*5)))
        results = []
        for key in dict.fromkeys(ids):
            try:
                row=self.read_diary(scope,key)
                text=(row['title']+' '+row['content']).lower()
                coverage=sum(term in text for term in terms)/max(len(terms),1)
                results.append(dict(row,score=0.05+coverage*0.01,retrieval_paths=['lexical']))
            except (ValueError,PermissionError):
                continue
        return sorted(results,key=lambda r:(r['score'],r['day'],r['diary_id']),reverse=True)[:limit]

    def list_items(self, scope, type='all', query='', limit=200):
        if type not in {'all','fact','event','diary'} or not isinstance(query,str) or len(query)>2048:
            raise ValueError('Invalid list filter')
        if isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=500:
            raise ValueError('Invalid list limit')
        with self.db.connection() as db:
            if type=='diary':
                rows=db.execute('''SELECT * FROM diary_entries WHERE app_id=? AND agent_id=? AND person_id=?
                    AND instr(lower(content),lower(?))>0 ORDER BY day DESC,filename,start_line LIMIT ?''',(*scope,query,limit)).fetchall()
                return [dict(r,type='diary',memory_type='diary',state='active') for r in rows]
            rows=db.execute('''SELECT * FROM explicit_memories WHERE app_id=? AND agent_id=? AND person_id=? AND state!='deleted'
                AND (?='all' OR memory_type=?) AND instr(lower(content),lower(?))>0
                ORDER BY updated_at DESC,memory_id LIMIT ?''',(*scope,type,type,query,limit)).fetchall()
            return [dict(r,type='memory') for r in rows]

    def details(self, scope, memory_id):
        with self.db.connection() as db:
            row=db.execute('SELECT * FROM explicit_memories WHERE memory_id=? AND app_id=? AND agent_id=? AND person_id=? AND state!=\'deleted\'',(memory_id,*scope)).fetchone()
            if row is None:
                raise PermissionError('Memory unavailable')
            versions=[dict(r) for r in db.execute('SELECT * FROM explicit_memory_versions WHERE memory_id=? ORDER BY version DESC',(memory_id,))]
            sources=[dict(r) for r in db.execute('''SELECT e.entry_id,e.content,e.speaker_role,a.event_id,a.event_time,a.session_id
                FROM knowledge_sources k JOIN timeline_entries e USING(entry_id)
                LEFT JOIN adapter_events a ON a.entry_id=e.entry_id AND a.app_id=? AND a.agent_id=? AND a.person_id=?
                WHERE k.memory_id=?''',(*scope,memory_id))]
            if not sources and row['source_entry_id']:
                sources=[dict(r) for r in db.execute('''SELECT e.entry_id,e.content,e.speaker_role,a.event_id,a.event_time,a.session_id
                    FROM timeline_entries e LEFT JOIN adapter_events a ON a.entry_id=e.entry_id
                    AND a.app_id=? AND a.agent_id=? AND a.person_id=? WHERE e.entry_id=?''',(*scope,row['source_entry_id']))]
        return dict(memory=dict(row),versions=versions,sources=sources)

    def maintain(self, scope):
        day=datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        with self.db.write() as db:
            rows=db.execute("SELECT * FROM explicit_memories WHERE app_id=? AND agent_id=? AND person_id=? AND state='active' ORDER BY memory_id",scope).fetchall()
            seen={}
            current=set()
            for row in rows:
                normalized=re.sub(r'\s+','',row['content']).lower()
                reason=None
                if normalized in seen:
                    reason='与另一条有效记录正文重复，请检查是否需要合并。'
                elif row['memory_type']=='event' and row['event_state']=='ongoing' and row['updated_at'] and time.time()-row['updated_at']>30*86400:
                    reason='事件超过30天没有更新，请核对进展，不自动认定已完成。'
                seen[normalized]=row['memory_id']
                if reason:
                    key=str(uuid5(NAMESPACE_URL,json.dumps([*scope,row['memory_id'],row['version'],reason])))
                    current.add(key)
                    db.execute('INSERT OR IGNORE INTO knowledge_reviews VALUES(?,?,?,?,?,?,?,\'pending\')',(key,*scope,row['memory_id'],day,reason))
            for previous in db.execute("SELECT review_id FROM knowledge_reviews WHERE app_id=? AND agent_id=? AND person_id=? AND status='pending'",scope).fetchall():
                if previous[0] not in current:
                    db.execute("UPDATE knowledge_reviews SET status='resolved' WHERE review_id=?",(previous[0],))
            reviews=[dict(r) for r in db.execute('''SELECT r.*,m.content,m.memory_type,m.version FROM knowledge_reviews r
                JOIN explicit_memories m USING(memory_id) WHERE r.app_id=? AND r.agent_id=? AND r.person_id=?
                AND r.status='pending' AND m.state='active' ORDER BY day DESC''',scope)]
        return {'day':day,'reviews':reviews}

    def dismiss(self, scope, review_id):
        with self.db.write() as db:
            changed=db.execute("UPDATE knowledge_reviews SET status='dismissed' WHERE review_id=? AND app_id=? AND agent_id=? AND person_id=?",(review_id,*scope)).rowcount
        if not changed:
            raise PermissionError('Review unavailable')
        return {'dismissed':True}
