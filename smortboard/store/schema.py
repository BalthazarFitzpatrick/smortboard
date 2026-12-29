"""the whole schema. a change adds a step to MIGRATIONS, never edits one that shipped"""

# marks a file as ours, so the first version's database is never opened by mistake
APPLICATION_ID = 0x534D4F33

BASE = """
CREATE TABLE projects (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE, base TEXT NOT NULL,
    test_command TEXT, merge TEXT NOT NULL DEFAULT 'ask' CHECK (merge IN ('ask', 'free')),
    position INTEGER NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE cards (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'to do'
        CHECK (status IN ('to do', 'doing', 'attention', 'checking', 'accepted', 'rejected')),
    reason TEXT, branch TEXT, sha TEXT, pr_url TEXT,
    position INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE sessions (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    card_id TEXT REFERENCES cards(id) ON DELETE CASCADE,
    name TEXT NOT NULL, vm TEXT NOT NULL, branch TEXT NOT NULL, workdir TEXT,
    state TEXT NOT NULL DEFAULT 'idle'
        CHECK (state IN ('idle', 'queued', 'working', 'waiting', 'done')),
    planning TEXT NOT NULL DEFAULT 'medium' CHECK (planning IN ('low', 'medium', 'high')),
    reviewing TEXT NOT NULL DEFAULT 'medium' CHECK (reviewing IN ('low', 'medium', 'high')),
    phase TEXT NOT NULL DEFAULT 'new', steps TEXT NOT NULL DEFAULT '[]',
    data TEXT NOT NULL DEFAULT '{}', ended INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX one_session_per_card ON sessions (card_id) WHERE card_id IS NOT NULL;
CREATE TABLE agents (
    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    name TEXT NOT NULL, lab TEXT NOT NULL, profile TEXT NOT NULL, model TEXT NOT NULL, effort TEXT,
    builds INTEGER NOT NULL DEFAULT 0, plans INTEGER NOT NULL DEFAULT 0,
    reviews INTEGER NOT NULL DEFAULT 0,
    position INTEGER NOT NULL, stopped INTEGER NOT NULL DEFAULT 0, gone INTEGER NOT NULL DEFAULT 0,
    busy INTEGER NOT NULL DEFAULT 0, thread TEXT, totals TEXT NOT NULL DEFAULT '{}',
    summary TEXT NOT NULL DEFAULT '{}', seen INTEGER NOT NULL DEFAULT 0, tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0, context_pct REAL
);
CREATE UNIQUE INDEX one_builder_per_session ON agents (session_id) WHERE builds = 1 AND gone = 0;
CREATE TABLE teams (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    at TEXT NOT NULL, kind TEXT NOT NULL, author TEXT NOT NULL, target TEXT NOT NULL,
    text TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX messages_by_session ON messages (session_id, id);
CREATE TABLE objections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    number INTEGER NOT NULL, author TEXT NOT NULL, claim TEXT NOT NULL, evidence TEXT NOT NULL,
    round INTEGER NOT NULL, closed_by TEXT, closing TEXT, outcome TEXT,
    test TEXT NOT NULL DEFAULT '{}',
    UNIQUE (session_id, number)
);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE windows (
    lab TEXT NOT NULL, profile TEXT NOT NULL, value TEXT NOT NULL, at TEXT NOT NULL,
    PRIMARY KEY (lab, profile)
);
"""

PLANS = """
ALTER TABLE cards ADD COLUMN plan_key TEXT;
ALTER TABLE cards ADD COLUMN waits_for TEXT NOT NULL DEFAULT '[]';
ALTER TABLE cards ADD COLUMN starts INTEGER NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX one_card_per_key ON cards (project_id, plan_key) WHERE plan_key IS NOT NULL;
ALTER TABLE sessions ADD COLUMN kind TEXT NOT NULL DEFAULT 'work' CHECK (kind IN ('work', 'plan'));
CREATE UNIQUE INDEX one_plan_session ON sessions (project_id) WHERE kind = 'plan';
CREATE TABLE plans (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    number INTEGER NOT NULL, author TEXT NOT NULL, at TEXT NOT NULL,
    text TEXT NOT NULL, cards TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (project_id, number)
);
"""

# planning became a mode any session can be in, so a plan belongs to its session. the talk that was a
# project's plan stays as a normal session with its versions, in plan mode if the last one is still open
PLAN_MODE = """
DROP INDEX one_card_per_key;
INSERT INTO sessions (id, project_id, name, vm, branch, kind, state, ended, created_at)
    -- an id of its own is not needed, a project's is just as unique here
    SELECT p.project_id, p.project_id, 'plan', 'sb-' || p.project_id,
        'plan/' || p.project_id, 'plan', 'done', 1, min(p.at) FROM plans p
    WHERE NOT EXISTS (SELECT 1 FROM sessions s WHERE s.project_id = p.project_id AND s.kind = 'plan')
    GROUP BY p.project_id;
DROP INDEX one_plan_session;
ALTER TABLE sessions RENAME COLUMN kind TO mode;
ALTER TABLE cards ADD COLUMN planned_in TEXT REFERENCES sessions(id) ON DELETE SET NULL;
UPDATE cards SET planned_in =
    (SELECT id FROM sessions s WHERE s.project_id = cards.project_id AND s.mode = 'plan')
    WHERE plan_key IS NOT NULL;
CREATE UNIQUE INDEX one_card_per_key ON cards (planned_in, plan_key) WHERE planned_in IS NOT NULL;
ALTER TABLE plans RENAME TO project_plans;
CREATE TABLE plans (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    number INTEGER NOT NULL, base INTEGER NOT NULL, author TEXT NOT NULL, at TEXT NOT NULL,
    text TEXT NOT NULL, cards TEXT NOT NULL, what TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft', 'accepted', 'rejected')),
    PRIMARY KEY (session_id, number)
);
INSERT INTO plans SELECT s.id, p.number, p.number - 1, p.author, p.at, p.text, p.cards, '',
    CASE p.approved WHEN 1 THEN 'accepted' ELSE 'draft' END
    FROM project_plans p JOIN sessions s ON s.project_id = p.project_id AND s.mode = 'plan';
DROP TABLE project_plans;
UPDATE sessions SET phase = 'new' WHERE mode = 'plan';
UPDATE sessions SET mode = 'work' WHERE mode = 'plan' AND NOT EXISTS (
    SELECT 1 FROM plans p WHERE p.session_id = sessions.id AND p.state = 'draft'
    AND p.number = (SELECT max(number) FROM plans WHERE session_id = sessions.id));
"""

MIGRATIONS = [BASE, PLANS, PLAN_MODE]
