from alembic import op

# Schema copied from src/newtech/app.py – creates all tables, indexes and triggers.
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL, password TEXT NOT NULL, admin INTEGER NOT NULL CHECK(admin IN (0,1)));
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER REFERENCES users,
  csrf TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS operation_notices(
  session_token TEXT PRIMARY KEY REFERENCES sessions(token) ON DELETE CASCADE,
  notice_token TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS expenses(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
  category TEXT NOT NULL, cents INTEGER NOT NULL CHECK(cents>0), day TEXT NOT NULL,
  description TEXT NOT NULL, attachment BLOB NOT NULL, mime TEXT NOT NULL, digest TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'Pendente' CHECK(status IN ('Pendente','Aprovada','Reprovada')),
  reviewer INTEGER REFERENCES users, reason TEXT, reviewed_at TEXT, request_key TEXT NOT NULL,
  UNIQUE(user_id, request_key));
CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
  actor INTEGER NOT NULL REFERENCES users, cents INTEGER NOT NULL CHECK(cents<>0),
  expense INTEGER UNIQUE REFERENCES expenses, note TEXT NOT NULL, request_key TEXT UNIQUE,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS receipt_checks(
  expense_id INTEGER PRIMARY KEY REFERENCES expenses, checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS credit_reversals(
  original_id INTEGER PRIMARY KEY REFERENCES ledger, adjustment_id INTEGER UNIQUE NOT NULL REFERENCES ledger);
CREATE INDEX IF NOT EXISTS expense_digest ON expenses(digest);
CREATE INDEX IF NOT EXISTS expense_user_status ON expenses(user_id,status);
CREATE INDEX IF NOT EXISTS ledger_user ON ledger(user_id);
CREATE INDEX IF NOT EXISTS ledger_date ON ledger(created_at);
CREATE TRIGGER IF NOT EXISTS ledger_no_update BEFORE UPDATE ON ledger BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS ledger_no_delete BEFORE DELETE ON ledger BEGIN SELECT RAISE(ABORT,'immutable'); END;
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    # Downgrade is not expected for this initial schema; leave as no‑op.
    pass