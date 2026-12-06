import pytest
from pathlib import Path
import sqlite3
import sys
import os

# Ensure the package is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from newtech.config import settings
from newtech.logger import log


@pytest.fixture(scope='function')
def tmp_db():
    """Create a temporary SQLite database for each test."""
    db_path = Path('.tmp_test_newtech.db')
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(db_path)
    conn.execute('PRAGMA journal_mode=WAL')
    # Apply the minimal schema needed for tests
    schema = '''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL, password TEXT NOT NULL, admin INTEGER NOT NULL CHECK(admin IN (0,1)));
    CREATE TABLE IF NOT EXISTS expenses(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
        category TEXT NOT NULL, cents INTEGER NOT NULL CHECK(cents>0), day TEXT NOT NULL,
        description TEXT NOT NULL, attachment BLOB NOT NULL, mime TEXT NOT NULL, digest TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Pendente' CHECK(status IN ('Pendente','Aprovada','Reprovada')));
    '''
    for statement in schema.strip().split(';'):
        statement = statement.strip()
        if statement:
            conn.execute(statement)
    conn.commit()
    yield conn
    conn.close()
    if db_path.exists():
        db_path.unlink()

@pytest.fixture(scope='function')
def db(tmp_db):
    """Return the conn as the 'db' dependency used by app."""
    return tmp_db