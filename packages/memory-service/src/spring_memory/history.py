"""Rebuildable transcript chunks and durable, leased vector projection jobs."""
import hashlib
import re
import time
from uuid import NAMESPACE_URL, uuid4, uuid5

from .vector import checked_vector

CHUNK_VERSION = "chars-800-overlap-100-v1"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def lexical_query(text):
    terms = []
    for token in re.findall(r"[A-Za-z0-9_+#.-]+|[\u4e00-\u9fff]+", text):
        if re.fullmatch(r"[\u4e00-\u9fff]+", token) and len(token) > 3:
            terms.extend(token[i:i+3] for i in range(len(token)-2))
        else:
            terms.append(token)
    return " OR ".join('"' + word.replace('"', '""') + '"'
                       for word in dict.fromkeys(terms) if len(word) >= 3)


class HistoryIndex:
    def __init__(self, database, identities, embedding, index):
        self.db, self.identities = database, identities
        self.embedding, self.index = embedding, index
        self.version = f"{embedding.model_id}@{embedding.dimension}/{CHUNK_VERSION}"
        with self.db.write() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS memory_schema_versions (
                    component TEXT PRIMARY KEY, version INTEGER NOT NULL);
                INSERT OR IGNORE INTO memory_schema_versions VALUES('history',1);
                CREATE TABLE IF NOT EXISTS history_chunks (
                    chunk_id TEXT PRIMARY KEY,
                    entry_id TEXT NOT NULL REFERENCES timeline_entries(entry_id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL, start_offset INTEGER NOT NULL,
                    end_offset INTEGER NOT NULL, content TEXT NOT NULL,
                    source_digest TEXT NOT NULL, chunk_version TEXT NOT NULL,
                    UNIQUE(entry_id,ordinal,chunk_version));
                CREATE VIRTUAL TABLE IF NOT EXISTS history_fts USING fts5(
                    content,content='history_chunks',content_rowid='rowid',tokenize='trigram');
                CREATE TRIGGER IF NOT EXISTS history_fts_ai AFTER INSERT ON history_chunks BEGIN
                    INSERT INTO history_fts(rowid,content) VALUES(new.rowid,new.content); END;
                CREATE TRIGGER IF NOT EXISTS history_fts_ad AFTER DELETE ON history_chunks BEGIN
                    INSERT INTO history_fts(history_fts,rowid,content)
                    VALUES('delete',old.rowid,old.content); END;
                CREATE TABLE IF NOT EXISTS history_index_jobs (
                    chunk_id TEXT NOT NULL, version TEXT NOT NULL,
                    agent_id TEXT NOT NULL, person_id TEXT NOT NULL,
                    digest TEXT NOT NULL, operation TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                    lease_token TEXT, lease_until INTEGER, error_type TEXT,
                    PRIMARY KEY(chunk_id,version));
            """)
            if db.execute("SELECT version FROM memory_schema_versions WHERE component='history'").fetchone()[0] != 1:
                raise RuntimeError("Unsupported history schema")

    def discover(self):
        """Reconcile SQLite sources, including rows predating extraction."""
        with self.db.write() as db:
            rows = db.execute("""SELECT e.*,c.agent_id,c.person_id FROM timeline_entries e
                JOIN private_conversations c USING(conversation_id)
                JOIN memory_consents p ON p.person_id=c.person_id AND p.purpose='timeline'
                WHERE p.granted_at IS NOT NULL AND p.revoked_at IS NULL
                AND ((e.speaker_role='user' AND e.state='received')
                  OR (e.speaker_role='assistant' AND e.state='delivered'))""").fetchall()
            valid = {r['entry_id']: r for r in rows}
            for chunk in db.execute('SELECT * FROM history_chunks').fetchall():
                source = valid.get(chunk['entry_id'])
                if (not source or chunk['source_digest'] != digest(source['content'])
                        or chunk['chunk_version'] != CHUNK_VERSION):
                    db.execute('DELETE FROM history_chunks WHERE chunk_id=?', (chunk['chunk_id'],))
            for source in rows:
                for ordinal, start in enumerate(range(0, len(source['content']), 700)):
                    end = min(start + 800, len(source['content']))
                    text = source['content'][start:end]
                    chunk_id = str(uuid5(NAMESPACE_URL, f"spring-memory/{source['entry_id']}/{CHUNK_VERSION}/{ordinal}/{digest(text)}"))
                    db.execute('INSERT OR IGNORE INTO history_chunks VALUES(?,?,?,?,?,?,?,?)',
                        (chunk_id, source['entry_id'], ordinal, start, end, text,
                         digest(source['content']), CHUNK_VERSION))
                    db.execute("""INSERT OR IGNORE INTO history_index_jobs
                        (chunk_id,version,agent_id,person_id,digest,operation)
                        VALUES(?,?,?,?,?,'upsert')""",
                        (chunk_id, self.version, source['agent_id'], source['person_id'], digest(text)))
                    if end == len(source['content']):
                        break
            db.execute("""UPDATE history_index_jobs SET operation='delete', status='pending',
                attempts=0,lease_token=NULL,lease_until=NULL
                WHERE operation!='delete' AND chunk_id NOT IN(SELECT chunk_id FROM history_chunks)""")

    def _source(self, db, chunk_id, agent_id, person_id):
        return db.execute("""SELECT h.*,e.conversation_id,e.speaker_role,e.state,e.recorded_at,
                   e.content AS original FROM history_chunks h
            JOIN timeline_entries e USING(entry_id)
            JOIN private_conversations c USING(conversation_id)
            JOIN memory_consents p ON p.person_id=c.person_id AND p.purpose='timeline'
            WHERE h.chunk_id=? AND c.agent_id=? AND c.person_id=?
              AND p.granted_at IS NOT NULL AND p.revoked_at IS NULL
              AND ((e.speaker_role='user' AND e.state='received')
                OR (e.speaker_role='assistant' AND e.state='delivered'))""",
            (chunk_id, agent_id, person_id)).fetchone()

    def sync(self, limit=100):
        if type(limit) is not int or not 1 <= limit <= 2000:
            raise ValueError('Invalid index limit')
        self.discover()
        counts = dict(indexed=0, removed=0, failed=0)
        for _ in range(limit):
            token, now = str(uuid4()), int(time.time())
            with self.db.write() as db:
                job = db.execute("""SELECT * FROM history_index_jobs WHERE version=?
                    AND attempts<3 AND (status IN ('pending','failed')
                    OR (status='running' AND lease_until<?))
                    ORDER BY operation='delete' DESC,attempts,chunk_id LIMIT 1""", (self.version, now)).fetchone()
                if not job:
                    break
                db.execute("""UPDATE history_index_jobs SET status='running',lease_token=?,
                    lease_until=?,attempts=attempts+1 WHERE chunk_id=? AND version=?""",
                    (token, now+180, job['chunk_id'], self.version))
            try:
                if job['operation'] == 'delete':
                    self.index.delete(job['chunk_id'])
                else:
                    with self.db.connection() as db:
                        source = self._source(db, job['chunk_id'], job['agent_id'], job['person_id'])
                    if source is None or digest(source['original']) != source['source_digest']:
                        raise RuntimeError('Source changed')
                    vector = checked_vector(self.embedding.embed_document(source['content']), self.embedding.dimension)
                    self.index.upsert(job['chunk_id'], job['agent_id'], job['person_id'], vector)
                with self.db.write() as db:
                    changed = db.execute("""UPDATE history_index_jobs SET status='done',error_type=NULL,
                        lease_token=NULL,lease_until=NULL WHERE chunk_id=? AND version=? AND lease_token=?""",
                        (job['chunk_id'], self.version, token)).rowcount
                if changed:
                    counts['removed' if job['operation']=='delete' else 'indexed'] += 1
            except Exception as error:
                with self.db.write() as db:
                    db.execute("""UPDATE history_index_jobs SET status='failed',error_type=?,
                        lease_token=NULL,lease_until=NULL WHERE chunk_id=? AND version=? AND lease_token=?""",
                        (type(error).__name__, job['chunk_id'], self.version, token))
                counts['failed'] += 1
        return counts

    def retry(self):
        with self.db.write() as db:
            return db.execute("""UPDATE history_index_jobs SET status='pending', attempts=0,
                error_type=NULL WHERE version=? AND status='failed'""", (self.version,)).rowcount

    def search(self, *, agent_id, person_id, query, limit=5):
        if not isinstance(query, str) or not query.strip() or len(query)>2048:
            raise ValueError('Invalid query')
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError('Invalid limit')
        self.identities.require_consent(person_id, 'timeline')
        lexical, semantic = [], []
        with self.db.connection() as db:
            expression = lexical_query(query)
            if expression:
                lexical = [r[0] for r in db.execute("""SELECT h.chunk_id FROM history_fts f
                    JOIN history_chunks h ON h.rowid=f.rowid
                    JOIN timeline_entries e USING(entry_id)
                    JOIN private_conversations c USING(conversation_id)
                    WHERE history_fts MATCH ? AND c.agent_id=? AND c.person_id=?
                    ORDER BY bm25(history_fts) LIMIT ?""", (expression,agent_id,person_id,limit*4))]
            if not lexical:
                lexical = [r[0] for r in db.execute("""SELECT h.chunk_id FROM history_chunks h
                    JOIN timeline_entries e USING(entry_id)
                    JOIN private_conversations c USING(conversation_id)
                    WHERE c.agent_id=? AND c.person_id=? AND instr(lower(h.content),lower(?))>0
                    ORDER BY e.sequence DESC LIMIT ?""", (agent_id,person_id,query,limit*4))]
        try:
            vector = checked_vector(self.embedding.embed_query(query), self.embedding.dimension)
            semantic = [hit.memory_id for hit in self.index.search(agent_id,person_id,vector,min(50,limit*4))]
        except (OSError, RuntimeError):
            pass
        scores, paths = {}, {}
        for path, ids in [('lexical',lexical),('semantic',semantic)]:
            for rank, chunk_id in enumerate(dict.fromkeys(ids),1):
                if path=='semantic':
                    with self.db.connection() as db:
                        job = db.execute("""SELECT * FROM history_index_jobs WHERE chunk_id=? AND version=?
                            AND operation='upsert' AND status='done' AND agent_id=? AND person_id=?""",
                            (chunk_id,self.version,agent_id,person_id)).fetchone()
                        source = self._source(db,chunk_id,agent_id,person_id)
                    if not job or not source or job['digest']!=digest(source['content']):
                        continue
                scores[chunk_id] = scores.get(chunk_id,0)+1/(60+rank)
                paths.setdefault(chunk_id,[]).append(path)
        results=[]
        with self.db.connection() as db:
            for chunk_id in sorted(scores,key=lambda k:(-scores[k],k)):
                row=self._source(db,chunk_id,agent_id,person_id)
                if row is None or digest(row['original'])!=row['source_digest']:
                    continue
                memories=[r[0] for r in db.execute("""SELECT DISTINCT m.memory_id FROM curated_evidence v
                    JOIN curated_memories m USING(memory_id) WHERE v.entry_id=?
                    AND m.agent_id=? AND m.person_id=? AND m.status='active'""",
                    (row['entry_id'],agent_id,person_id))] if self.identities.has_consent(person_id,'curation') else []
                results.append(dict(type='source',chunk_id=chunk_id,entry_id=row['entry_id'],
                    conversation_id=row['conversation_id'],content=row['content'],
                    speaker_role=row['speaker_role'],recorded_at=row['recorded_at'],
                    start_offset=row['start_offset'],end_offset=row['end_offset'],
                    memory_ids=memories,score=scores[chunk_id],retrieval_paths=paths[chunk_id],
                    version=CHUNK_VERSION))
                if len(results)==limit:
                    break
        self.identities.require_consent(person_id,'timeline')
        return results
