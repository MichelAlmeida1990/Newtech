import argparse
import contextlib
import csv
import datetime as dt
import errno
import hashlib
import hmac
import html
import io
import ipaddress
import logging
import os
import re
import secrets
import socket
import sqlite3
import tempfile
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit
from pathlib import Path

import json

from dotenv import load_dotenv
from newtech.logger import log

from newtech import totp
from newtech.receipts import MIME_EXTENSIONS, PDF_MIME, prepare_receipt, verify_pdf
from newtech.reporting import SAO_PAULO, approved_series, closing_period, closing_rows, operational_date

CATEGORIES = ('Combustível', 'Pedágio', 'Estacionamento', 'Refeição', 'Hospedagem', 'Compra de material')
ROOT = Path(__file__).resolve().parents[2]
LEGACY_DB = ROOT / 'newtech.sqlite3'
PRIVATE_DB = (Path(os.environ['LOCALAPPDATA']) / 'NewTech' / 'newtech.sqlite3'
              if 'LOCALAPPDATA' in os.environ else Path.home() / '.local/share/NewTech/newtech.sqlite3')
DB = Path(os.environ['NEWTECH_DATABASE']) if 'NEWTECH_DATABASE' in os.environ else (
    PRIVATE_DB if PRIVATE_DB.exists() or not LEGACY_DB.exists() else LEGACY_DB)
ASSETS = ROOT / 'assets'
BRAND_IMAGE = '/assets/newtech-identidade.jpeg'
STATIC_FILES = {
    '/style.css': ('style.css', 'text/css; charset=utf-8'),
    '/workspace.css': ('workspace.css', 'text/css; charset=utf-8'),
    '/workspace.js': ('workspace.js', 'text/javascript; charset=utf-8'),
    '/expenses.js': ('expenses.js', 'text/javascript; charset=utf-8'),
    BRAND_IMAGE: ('newtech-identidade.jpeg', 'image/jpeg'),
}
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128
APPROVAL_LIMIT_CENTS = 100_000
DEFAULT_PORT = 8765
MFA_CHALLENGE_SECONDS = 600
MFA_SETUP_SECONDS = 1800
ALL_INTERFACES = '0.0.0.0'  # noqa: S104 -- valor de --host para escutar em todas as interfaces
EXPIRED_SESSION_COOKIE = 'newtech=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0'
SCHEMA = '''
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL,
 name TEXT NOT NULL, password TEXT NOT NULL, admin INTEGER NOT NULL CHECK(admin IN (0,1)),
 mfa_secret TEXT, mfa_enabled INTEGER NOT NULL DEFAULT 0 CHECK(mfa_enabled IN (0,1)),
 mfa_last_counter INTEGER);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER REFERENCES users,
 csrf TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS mfa_pending(
 user_id INTEGER PRIMARY KEY REFERENCES users, secret TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS mfa_challenges(
 token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users, previous_token TEXT,
 expires INTEGER NOT NULL, created_at INTEGER NOT NULL DEFAULT (unixepoch()));
CREATE TABLE IF NOT EXISTS recovery_codes(
 user_id INTEGER NOT NULL REFERENCES users, code_hash TEXT NOT NULL,
 used INTEGER NOT NULL DEFAULT 0 CHECK(used IN (0,1)),
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(user_id, code_hash));
CREATE TABLE IF NOT EXISTS operation_notices(
 session_token TEXT PRIMARY KEY REFERENCES sessions(token) ON DELETE CASCADE,
 notice_token TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS expenses(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
 category TEXT NOT NULL, cents INTEGER NOT NULL CHECK(cents>0), day TEXT NOT NULL,
 description TEXT NOT NULL, attachment BLOB NOT NULL, mime TEXT NOT NULL, digest TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'Pendente' CHECK(status IN ('Pendente','Aprovada','Reprovada')),
 triaged INTEGER NOT NULL DEFAULT 0 CHECK(triaged IN (0,1)),
 reviewer INTEGER REFERENCES users, reason TEXT, reviewed_at TEXT, request_key TEXT NOT NULL,
 UNIQUE(user_id, request_key));
CREATE TABLE IF NOT EXISTS expense_edits(id INTEGER PRIMARY KEY, expense_id INTEGER NOT NULL REFERENCES expenses,
 actor INTEGER NOT NULL REFERENCES users, old_cents INTEGER NOT NULL, new_cents INTEGER NOT NULL,
 old_category TEXT NOT NULL, new_category TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
 actor INTEGER NOT NULL REFERENCES users, cents INTEGER NOT NULL CHECK(cents<>0),
 expense INTEGER UNIQUE REFERENCES expenses, note TEXT NOT NULL, request_key TEXT UNIQUE,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS receipt_checks(
 expense_id INTEGER PRIMARY KEY REFERENCES expenses, checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS expense_resubmissions(
 original_id INTEGER PRIMARY KEY REFERENCES expenses,
 replacement_id INTEGER NOT NULL UNIQUE REFERENCES expenses,
 CHECK(original_id != replacement_id));
CREATE TABLE IF NOT EXISTS expense_fields(
 expense_id INTEGER PRIMARY KEY REFERENCES expenses,
 plate TEXT NOT NULL, odometer INTEGER, site TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS expense_reversals(
 expense_id INTEGER PRIMARY KEY REFERENCES expenses,
 adjustment_id INTEGER NOT NULL UNIQUE REFERENCES ledger,
 reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS credit_reversals(
 original_id INTEGER PRIMARY KEY REFERENCES ledger, adjustment_id INTEGER UNIQUE NOT NULL REFERENCES ledger);
CREATE TABLE IF NOT EXISTS expense_approvals(
 expense_id INTEGER NOT NULL REFERENCES expenses,
 approver INTEGER NOT NULL REFERENCES users, approved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(expense_id, approver));
CREATE TABLE IF NOT EXISTS access_log(id INTEGER PRIMARY KEY, actor INTEGER NOT NULL REFERENCES users,
 action TEXT NOT NULL, target_type TEXT NOT NULL, target_id INTEGER,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TRIGGER IF NOT EXISTS access_log_no_update BEFORE UPDATE ON access_log BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS access_log_no_delete BEFORE DELETE ON access_log BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE INDEX IF NOT EXISTS expense_digest ON expenses(digest);
CREATE INDEX IF NOT EXISTS expense_user_status ON expenses(user_id,status);
CREATE INDEX IF NOT EXISTS ledger_user ON ledger(user_id);
CREATE INDEX IF NOT EXISTS ledger_date ON ledger(created_at);
CREATE TRIGGER IF NOT EXISTS ledger_no_update BEFORE UPDATE ON ledger BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS ledger_no_delete BEFORE DELETE ON ledger BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE INDEX IF NOT EXISTS access_log_created ON access_log(created_at);
CREATE TRIGGER IF NOT EXISTS expense_edits_no_update BEFORE UPDATE ON expense_edits BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS expense_edits_no_delete BEFORE DELETE ON expense_edits BEGIN SELECT RAISE(ABORT,'immutable'); END;
'''

@contextlib.contextmanager
def database():
    connection = sqlite3.connect(DB, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=ON')
    connection.execute('PRAGMA journal_mode=WAL')
    try:
        with connection:
            ensure_schema_columns(connection)
            yield connection
    finally:
        connection.close()

def ensure_mfa_columns(db):
    """Bancos criados antes do MFA não têm as colunas novas: adiciona em place."""
    columns = {row[1] for row in db.execute('PRAGMA table_info(users)').fetchall()}
    if 'mfa_secret' not in columns:
        db.execute('ALTER TABLE users ADD COLUMN mfa_secret TEXT')
    if 'mfa_enabled' not in columns:
        db.execute('ALTER TABLE users ADD COLUMN mfa_enabled INTEGER NOT NULL DEFAULT 0')
    if 'mfa_last_counter' not in columns:
        db.execute('ALTER TABLE users ADD COLUMN mfa_last_counter INTEGER')


def ensure_schema_columns(db):
    # Bancos criados antes da coluna `triaged` (I2) ganham a coluna na
    # primeira conexão; bancos novos já a têm no SCHEMA. Sem linhas no
    # PRAGMA, a tabela ainda não existe — o SCHEMA a cria depois.
    columns = {row[1] for row in db.execute('PRAGMA table_info(expenses)')}
    if not columns or 'triaged' in columns:
        return
    try:
        db.execute('ALTER TABLE expenses ADD COLUMN triaged INTEGER NOT NULL DEFAULT 0 CHECK(triaged IN (0,1))')
    except sqlite3.OperationalError:
        # Corrida com outra thread na primeira inicialização: a coluna já existe.
        if 'triaged' not in {row[1] for row in db.execute('PRAGMA table_info(expenses)')}:
            raise

def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    result = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600_000)
    return salt + ':' + result.hex()


def replace_password(db, user_id, new_hash):
    db.execute('UPDATE users SET password=? WHERE id=?', (new_hash, user_id))
    db.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))


COMMON_PASSWORDS = frozenset({
    '123456', '123456789', '12345678', '12345', '1234567', '1234567890', '123123', 'qwerty',
    'password', '111111', '1234', '000000', '123321', '654321', '666666', '987654321',
    '1q2w3e4r', 'qwerty123', 'password1', '123qwe', 'letmein', 'welcome', 'monkey', 'dragon',
    'master', 'sunshine', 'princess', 'football', 'iloveyou', 'admin', 'admin123', 'root',
    'toor', 'passw0rd', 'abc123', '1qaz2wsx', 'qazwsx', '102030', '010203', '121212',
    '7777777', '555555', '88888888', '999999', '112233', '123123123', '00000000', 'aaaaaaaa',
    'qwertyuiop', 'asdfghjkl', 'zxcvbnm', '1q2w3e', 'google', 'facebook',
    'senha', 'senha123', 'senha1234', 'senha12345', 'senha12345678', 'senhas', 'administrador',
    'empresa', 'empresa123', 'financeiro', 'financeiro123', 'newtech', 'newtech123', 'brasil',
    'brasil123', 'mudar123', '123mudar', 'teste', 'teste123', 'acesso123', 'login123',
    'trocar123', 'novasenha', 'senha2024', 'senha2025', 'admin2024', 'admin2025',
})


def validate_password(password):
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise ValueError(f'A senha deve ter entre {MIN_PASSWORD_LENGTH} e {MAX_PASSWORD_LENGTH} caracteres.')
    if password.lower() in COMMON_PASSWORDS:
        raise ValueError('Escolha uma senha menos comum.')


def create_session(db, user_id, previous_token=None):
    """Cria a sessão após o login (com MFA já verificado, se houver)."""
    token = secrets.token_hex(32)
    db.execute('DELETE FROM sessions WHERE expires<=unixepoch()')
    if previous_token:
        db.execute('DELETE FROM sessions WHERE token=?', (previous_token,))
    db.execute('INSERT INTO sessions VALUES(?,?,?,unixepoch()+28800)',
               (hashlib.sha256(token.encode()).hexdigest(), user_id, secrets.token_hex(32)))
    return token


def session_cookie(token):
    return f'newtech={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=28800'


def balances(db, user_id):
    confirmed, pending = db.execute('''
        SELECT (SELECT COALESCE(SUM(cents),0) FROM ledger WHERE user_id=:user),
               (SELECT COALESCE(SUM(cents),0) FROM expenses WHERE user_id=:user AND status='Pendente')
    ''', {'user': user_id}).fetchone()
    return confirmed, confirmed - pending


def log_access(db, user, action, target_type, target_id=None):
    db.execute('INSERT INTO access_log(actor,action,target_type,target_id) VALUES(?,?,?,?)',
               (user['id'], action, target_type, target_id))
    log.info('acesso actor=%s action=%s target=%s:%s', user['id'], action, target_type, target_id)

ACCESS_ACTION_LABELS = {'receipt_view': 'Visualização de comprovante', 'receipt_download': 'Download de comprovante',
                        'wallet_view': 'Abertura de carteira', 'csv_export': 'Exportação de CSV'}

def access_target_label(target_type, target_id):
    if target_type == 'expense':
        return f'Despesa #{target_id}'
    if target_type == 'user':
        return f'Colaborador #{target_id}'
    if target_type == 'wallet':
        return f'Carteira #{target_id}'
    if target_type == 'expenses_csv':
        return 'Despesas (CSV)'
    if target_type == 'closing_csv':
        return 'Fechamento (CSV)'
    return target_type

def money(cents):
    return ('-R$ ' if cents < 0 else 'R$ ') + f'{abs(cents)//100:,}'.replace(',', '.') + f',{abs(cents)%100:02d}'

def amount(value):
    if not re.fullmatch(r'[0-9]{1,8}(?:[,.][0-9]{1,2})?', value):
        raise FormError('Informe um valor válido em reais.', 'amount')
    whole, _, fraction = value.replace(',', '.').partition('.')
    cents = int(whole) * 100 + int(fraction.ljust(2, '0'))
    if not cents:
        raise FormError('Informe um valor maior que zero.', 'amount')
    return cents

def escape(value):
    return html.escape(str(value if value is not None else ''), quote=True)


def search_text(*values):
    """Texto normalizado (sem acento, minúsculas) para a busca instantânea (I1)."""
    joined = ' '.join(str(value) for value in values if value is not None)
    return unicodedata.normalize('NFD', joined).encode('ascii', 'ignore').decode().lower()


def display_date(value):
    try:
        return dt.date.fromisoformat(value).strftime('%d/%m/%Y')
    except ValueError:
        return escape(value)


class FormError(ValueError):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.field = field


class Conflict(FormError):
    pass


class NotFoundError(FormError):
    pass


def original_expense_id(fields):
    value = fields.get('original', '')
    if not value:
        return None
    if not re.fullmatch(r'[1-9][0-9]{0,17}', value):
        raise FormError('O número da despesa original é inválido.')
    return int(value)


def field_message(error, field):
    if error and error.field == field:
        return (' aria-invalid="true" aria-describedby="field-error"',
                f'<span class="field-error" id="field-error">{escape(error)}</span>')
    return '', ''


def receipt_link(row, is_admin):
    if row['checked']:
        return f'<a href="/attachment/{row["id"]}">Baixar comprovante</a>'
    expense_id = row['id']
    next_step = (f'Verifique no terminal com <code>python -m newtech verify-receipt {expense_id}</code>.'
                 if is_admin else 'O financeiro precisa verificar o arquivo antes da aprovação.')
    return f'<p class="notice">Comprovante #{expense_id} em verificação. {next_step}</p>'


EXPENSE_STATES = ('Pendente', 'Aprovada', 'Reprovada', 'Estornada')
CORRECTABLE_STATES = ('Reprovada', 'Estornada')
PAGE_SIZE = 20


def expense_rows(db, user, filters=None, *, item=None, limit=PAGE_SIZE + 1, offset=0, pending_first=True):
    filters = filters or {}
    return db.execute('''
        SELECT e.id,e.user_id,e.category,e.cents,e.day,e.status,e.triaged,e.description,e.reason,u.name,e.mime,
               origin.original_id, correction.replacement_id,
               er.adjustment_id,er.reason AS reversal_reason,
               reverser.name AS reversed_by,adjustment.created_at AS reversed_at,
               operator.name AS reviewed_by,e.reviewed_at,
               (SELECT u.name FROM expense_approvals a JOIN users u ON u.id=a.approver WHERE a.expense_id=e.id ORDER BY a.approved_at LIMIT 1) AS first_approver,
               (SELECT a.approver FROM expense_approvals a WHERE a.expense_id=e.id ORDER BY a.approved_at LIMIT 1) AS first_approver_id,
               (SELECT a.approved_at FROM expense_approvals a WHERE a.expense_id=e.id ORDER BY a.approved_at LIMIT 1) AS first_approved_at,
               metadata.plate,metadata.odometer,metadata.site,
               c.expense_id IS NOT NULL AS checked,
               EXISTS(SELECT 1 FROM expenses other WHERE other.digest=e.digest AND other.id<>e.id) AS duplicate,
               (SELECT MIN(o.id) FROM expenses o WHERE o.digest=e.digest AND o.id<>e.id) AS duplicate_id
        FROM expenses e
        JOIN users u ON u.id=e.user_id
        LEFT JOIN receipt_checks c ON c.expense_id=e.id
        LEFT JOIN expense_resubmissions origin ON origin.replacement_id=e.id
        LEFT JOIN expense_resubmissions correction ON correction.original_id=e.id
        LEFT JOIN expense_reversals er ON er.expense_id=e.id
        LEFT JOIN ledger adjustment ON adjustment.id=er.adjustment_id
        LEFT JOIN users reverser ON reverser.id=adjustment.actor
        LEFT JOIN users operator ON operator.id=e.reviewer
        LEFT JOIN expense_fields metadata ON metadata.expense_id=e.id
        WHERE (:admin=1 OR e.user_id=:user) AND (:item IS NULL OR e.id=:item)
          AND (:status='' OR CASE WHEN er.expense_id IS NULL THEN e.status ELSE 'Estornada' END=:status)
          AND (:category='' OR e.category=:category)
          AND (:person='' OR e.user_id=CAST(:person AS INTEGER))
          AND (:start='' OR e.day>=:start) AND (:end='' OR e.day<=:end)
          AND (:q='' OR instr(lower(e.description),lower(:q))>0 OR CAST(e.id AS TEXT)=:q)
          AND (:receipt='' OR (:receipt='verified')=(c.expense_id IS NOT NULL))
        ORDER BY (:pending_first AND e.status!='Pendente'), e.id DESC
        LIMIT :limit OFFSET :offset
    ''', {**dict.fromkeys(('status', 'category', 'person', 'start', 'end', 'q', 'receipt'), ''),
          **filters, 'admin': user['admin'], 'user': user['id'], 'item': item, 'limit': limit,
          'offset': offset, 'pending_first': pending_first})


def expense_filters(query, user):
    params = parse_qs(query, max_num_fields=12)
    filters = {key: params[key][0].strip()
               for key in ('status', 'category', 'person', 'start', 'end', 'q', 'receipt') if key in params}
    for key, options in (('status', EXPENSE_STATES), ('category', CATEGORIES),
                         ('receipt', ('verified', 'waiting'))):
        if filters.get(key) and filters[key] not in options:
            raise ValueError
    if not user['admin']:
        filters.pop('person', None)
    if filters.get('person') and not re.fullmatch(r'[0-9]{1,18}', filters['person']):
        raise ValueError
    for key in ('start', 'end'):
        if filters.get(key):
            filters[key] = dt.date.fromisoformat(filters[key]).isoformat()
    if filters.get('start') and filters.get('end') and filters['start'] > filters['end']:
        raise ValueError
    if 'q' in filters:
        filters['q'] = filters['q'][:100]
    page = int(params.get('page', ['1'])[0])
    if not 1 <= page <= 50_000:
        raise ValueError
    return filters, page


def expense_list_url(filters, page=1):
    query = urlencode({**filters, **({'page': page} if page > 1 else {})})
    return f'/expenses?{query}' if query else '/expenses'


def expense_return_url(value, user):
    # Rebuild from accepted filters instead of using an untrusted redirect target.
    path, _, query = value.partition('?')
    if path == '/expenses':
        try:
            return expense_list_url(*expense_filters(query, user))
        except ValueError:
            pass
    return '/expenses'


def expense_return_from_query(query, user):
    try:
        value = parse_qs(query, max_num_fields=12).get('return_to', [''])[0]
    except ValueError:
        value = ''
    return expense_return_url(value, user)


def with_expense_return(path, return_to):
    return path if return_to == '/expenses' else path + '?' + urlencode({'return_to': return_to})


def expense_status(row):
    return 'Estornada' if row['adjustment_id'] else row['status']


def approval_display(row):
    if row['status'] == 'Pendente' and row['first_approver']:
        return 'Aguardando 2ª aprovação'
    return expense_status(row)


def record_first_approval(db, user, expense):
    if expense['cents'] <= APPROVAL_LIMIT_CENTS:
        return False
    first = db.execute('SELECT approver FROM expense_approvals WHERE expense_id=?', (expense['id'],)).fetchone()
    if first:
        if first['approver'] == user['id']:
            raise Conflict('Você já registrou a primeira aprovação. Um segundo aprovador diferente precisa confirmar.')
        return False
    db.execute('INSERT INTO expense_approvals(expense_id,approver) VALUES(?,?)', (expense['id'], user['id']))
    return True


def format_icon(icon):
    return f'<i class="nav-icon {icon}" aria-hidden="true"></i>'


def workspace_dialogs(items, is_admin):
    shortcuts = [*items, ('/expenses?status=Pendente', 'Pendências', 'report'),
                 ('/account/password', 'Alterar senha', 'settings')]
    if is_admin:
        shortcuts.insert(-1, ('/expenses?status=Pendente&receipt=waiting', 'Comprovantes em verificação', 'expense'))
        shortcuts.insert(-1, ('/admin/access-log', 'Trilha de auditoria', 'report'))
    options = ''.join(f'<li><a href="{escape(href)}" data-command-link>{format_icon(icon)}{label}<span aria-hidden="true">↗</span></a></li>'
                      for href, label, icon in shortcuts)
    keys = [('Ctrl+K', 'Abrir a busca e os atalhos'), ('G, depois D', 'Ir para a Visão geral'),
            ('G, depois C', 'Ir para Carteiras'), ('G, depois E', 'Ir para Despesas'),
            ('G, depois R', 'Ir para as pendências de revisão')]
    keys.append(('G, depois F', 'Ir para o Fechamento') if is_admin else ('G, depois N', 'Nova despesa'))
    keys += [('?', 'Ver todos os atalhos'), ('Esc', 'Fechar a busca, a prévia ou os atalhos'),
             ('↑ ↓', 'Navegar pelos resultados da busca')]
    rows = ''.join(f'<tr><td><kbd>{escape(key)}</kbd></td><td>{label}</td></tr>' for key, label in keys)
    shortcuts_dialog = f'''<dialog class="shortcuts-dialog" aria-labelledby="shortcuts-title" data-shortcuts-dialog>
<div class="dialog-top"><h2 id="shortcuts-title">Atalhos de teclado</h2>
<button type="button" class="icon-button" data-dialog-close aria-label="Fechar atalhos">×</button></div>
<p class="panel-hint">Os atalhos com G funcionam fora de campos de texto: pressione G e, em seguida, a letra.</p>
<table class="shortcuts-table"><tbody>{rows}</tbody></table></dialog>'''
    return f'''<dialog class="command-dialog" data-command-dialog aria-labelledby="command-title">
<form action="/expenses" method="get">
<div class="dialog-top"><h2 id="command-title">Buscar ou ir para…</h2>
<button class="icon-button" type="button" data-dialog-close aria-label="Fechar busca">×</button></div>
<div class="command-form"><label>Buscar
<input type="search" name="q" autocomplete="off" placeholder="Despesas, carteiras ou páginas…" maxlength="100"></label>
<button class="button" type="submit">Buscar</button></div>
<ul class="command-list">{options}
<li hidden data-command-result><a href="/expenses" data-command-link>{format_icon('search')}<span data-command-text></span><span aria-hidden="true">↗</span></a></li>
</ul>
<p class="dialog-hint">Use ↑ ↓ para navegar e Enter para abrir. Ctrl K abre a busca.</p>
<p class="command-footer">Dica: fora de campos de texto, pressione <kbd>?</kbd> para ver todos os atalhos.
<button type="button" class="link-button" data-shortcuts-trigger>Ver atalhos</button></p>
</form></dialog>
{shortcuts_dialog}
<dialog class="record-drawer" data-expense-drawer aria-labelledby="drawer-title">
<div class="drawer-head"><div><span class="heading-label" data-drawer-caption>Despesa</span>
<h2 id="drawer-title" data-drawer-title>Prévia da despesa</h2></div>
<button class="icon-button" type="button" data-dialog-close aria-label="Fechar prévia">×</button></div>
<div class="drawer-body"><p class="drawer-feedback" data-drawer-feedback></p>
<div data-drawer-content hidden>
<p class="drawer-amount" data-drawer-amount></p>
<dl class="drawer-facts" data-drawer-facts></dl>
<figure class="drawer-receipt" data-drawer-receipt hidden><img data-drawer-image alt="Comprovante da despesa"><figcaption>Comprovante da despesa</figcaption></figure>
</div></div>
<div class="drawer-footer">
<a class="button secondary" data-drawer-open href="/expenses">Abrir despesa</a>
<a class="button secondary" data-drawer-download href="#" download>Baixar comprovante</a>
<a class="button" data-drawer-review href="/expenses" hidden>Revisar</a>
</div></dialog>'''


def expense_extra_details(row):
    details = []
    for label, value in (('Placa', row['plate']), ('Hodômetro (km)', row['odometer']),
                         ('Obra ou centro de custo', row['site'])):
        if value is not None and value != '':
            details.append(f'<dt>{label}</dt><dd>{escape(value)}</dd>')
    return f'<dl class="details">{"".join(details)}</dl>' if details else ''


def validate_category_fields(category, fields):
    if category == 'Combustível':
        plate = fields.get('plate', '').strip().upper().replace('-', '')
        odometer = fields.get('odometer', '').strip()
        if not re.fullmatch(r'[A-Z]{3}[0-9][A-Z0-9][0-9]{2}', plate):
            raise FormError('Informe a placa do veículo, como ABC1D23.', 'plate')
        if not re.fullmatch(r'[0-9]{1,8}', odometer):
            raise FormError('Informe o hodômetro em quilômetros inteiros.', 'odometer')
        return plate, int(odometer), ''
    if category == 'Compra de material':
        site = fields.get('site', '').strip()
        if not 0 < len(site) <= 120:
            raise FormError('Informe a obra ou centro de custo, com até 120 caracteres.', 'site')
        return '', None, site
    return '', None, ''


def resolve_category_fields(row, new_category, fields):
    # I3: devolve (plate, odometer, site) da edição inline — valida os dados
    # extras quando informados e limpa quando a nova categoria não os usa.
    # Trocar para Combustível/Compra de material sem os dados extras deixa
    # esses campos vazios (o detalhe só mostra o que existe); o formulário
    # continua sendo o caminho para preenchê-los.
    if new_category == 'Combustível' and (fields.get('plate') or fields.get('odometer')):
        return validate_category_fields('Combustível', fields)
    if new_category == 'Compra de material' and fields.get('site'):
        return validate_category_fields('Compra de material', fields)
    if new_category not in ('Combustível', 'Compra de material'):
        return '', None, ''
    return row['plate'], row['odometer'], row['site']


def ledger_rows(db, user_id, offset=0):
    return db.execute('''
        SELECT l.*,r.adjustment_id,er.expense_id AS expense_reversal FROM ledger l
        LEFT JOIN credit_reversals r ON r.original_id=l.id
        LEFT JOIN expense_reversals er ON er.adjustment_id=l.id
        WHERE l.user_id=? ORDER BY l.id DESC LIMIT ? OFFSET ?
    ''', (user_id, PAGE_SIZE + 1, offset)).fetchall()


def safe_csv_text(value):
    return "'" + value if value.lstrip().startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\n', '\r')) else value


def options_html(options, selected):
    return ''.join(f'<option value="{escape(value)}"{" selected" if value == selected else ""}>{escape(label)}</option>'
                   for value, label in options)


def pager(path, filters, page, has_next):
    links = []
    for label, adjacent, visible in (('Anterior', page-1, page>1), ('Próxima', page+1, has_next)):
        if visible:
            url = path + '?' + urlencode({**filters, 'page': adjacent})
            links.append(f'<a class="button secondary" href="{escape(url)}">{label}</a>')
    if not links:
        return ''
    return f'<nav class="pager" aria-label="Paginação"><span>Página {page}</span>{"".join(links)}</nav>'


def status_badge(state):
    style = {'Aprovada': 'approved', 'Reprovada': 'rejected', 'Pendente': 'pending', 'Estornada': 'reversed',
             'Aguardando 2ª aprovação': 'pending'}[state]
    return f'<span class="status status-{style}">{escape(state)}</span>'


def operation_notice(result):
    messages = {
        'credited': 'Adiantamento registrado no extrato.',
        'submitted': 'Despesa enviada para conferência.',
        'resubmitted': 'Correção enviada para uma nova conferência.',
        'expense_reversed': 'Despesa estornada. O valor foi devolvido à carteira.',
        'approved': 'Despesa aprovada e débito registrado.',
        'first_approved': 'Primeira aprovação registrada. Aguardando segundo aprovador.',
        'rejected': 'Despesa reprovada e saldo liberado.',
        'reversed': 'Estorno registrado no extrato.',
        'triaged': 'Despesa movida para Em análise.',
        'untriaged': 'Despesa movida para Recebidas.',
        'edited': 'Despesa atualizada.',
        'unchanged': 'Nenhuma mudança para salvar.',
    }
    return (f'<p class="success" role="status" id="operacao-registrada" tabindex="-1" data-toast="success">{messages[result]}</p>'
            if result in messages else '')


BRAND = f'''<a class="brand" href="/" aria-label="NewTech, início">
<span class="brand-mark"><img src="{BRAND_IMAGE}" alt="" width="640" height="640"></span>
<span class="wordmark"><span>NEW</span>TECH</span></a>'''


def wallet_metrics(confirmed, available):
    return f'''<div class="kpi-grid kpi-grid-3">
<div class="kpi-card kpi-money"><span class="kpi-label">Saldo disponível</span>
<strong class="kpi-value" data-count-up data-value="{available}" data-format="money">{money(available)}</strong></div>
<div class="kpi-card"><span class="kpi-label">Saldo confirmado</span>
<strong class="kpi-value" data-count-up data-value="{confirmed}" data-format="money">{money(confirmed)}</strong></div>
<div class="kpi-card"><span class="kpi-label">Saldo reservado</span>
<strong class="kpi-value" data-count-up data-value="{confirmed - available}" data-format="money">{money(confirmed - available)}</strong></div>
</div>'''

def duplicate_notice(row, user):
    if not user['admin'] or not row['duplicate']:
        return ''
    other = (f" — o mesmo arquivo já foi usado na despesa #{row['duplicate_id']}."
             if row['duplicate_id'] else '.')
    return (f'<p class="notice">Comprovante idêntico em outra despesa{other} '
            'Confira antes de aprovar.</p>')


def first_approval_note(row):
    if row['status'] == 'Pendente' and row['first_approver']:
        day = display_date(operational_date(row['first_approved_at']).isoformat())
        return (f'<p class="notice">Primeira aprovação registrada por {escape(row["first_approver"])} em {day}. '
                'Aguardando segundo aprovador.</p>')
    return ''


def last_edit_note(last_edit):
    if not last_edit:
        return ''
    day = display_date(operational_date(last_edit['created_at']).isoformat())
    changes = [f'valor {money(last_edit["old_cents"])} → {money(last_edit["new_cents"])}']
    if last_edit['old_category'] != last_edit['new_category']:
        changes.append(f'categoria {escape(last_edit["old_category"])} → {escape(last_edit["new_category"])}')
    return (f'<p class="expense-meta">Última edição por {escape(last_edit["actor_name"])} em {day}: '
            f'{", ".join(changes)}.</p>')


def inline_edit_attrs(row, user):
    # Edição inline (I3): só o financeiro, só despesas pendentes.
    if user['admin'] and expense_status(row) == 'Pendente':
        return (f' data-inline-edit="amount" data-expense-id="{row["id"]}" data-cents="{row["cents"]}"'
                ' tabindex="0" title="Duplo clique para editar o valor"',
                f' data-inline-edit="category" data-expense-id="{row["id"]}"'
                f' data-category="{escape(row["category"])}" data-categories="{",".join(CATEGORIES)}"'
                ' tabindex="0" title="Duplo clique para editar a categoria"')
    return '', ''


class App(BaseHTTPRequestHandler):
    timeout = 15

    def log_request(self, code='-', size='-'):
        log.info('%s %s → %s', self.command, urlsplit(self.path).path, code)

    def serve(self, status, body=b'', content_type='text/html; charset=utf-8', extra=()):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'self'; font-src 'self' data:; img-src 'self' blob:; script-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def page(self, title, content, user=None, status=200, extra=()):
        if user:
            logout = self.form('/logout', user, '<button class="account-menu-item" type="submit">Sair</button>')
            role = 'Financeiro' if user['admin'] else 'Colaborador'
            workspace = 'Carteiras' if user['admin'] else 'Carteira'
            items = [('/', 'Visão geral', 'home'), ('/wallets', workspace, 'wallet'),
                     ('/expenses', 'Despesas', 'expense')]
            if user['admin']:
                items.append(('/review', 'Revisão', 'review'))
            items.append(('/closing', 'Fechamento', 'report') if user['admin']
                         else ('/expenses/new', 'Nova despesa', 'add'))
            path = urlsplit(self.path).path
            active = path
            if re.match(r'/(wallets/|credit|reversal)', path):
                active = '/wallets'
            elif path == '/review':
                active = '/review'
            elif path.startswith('/review/') or (path.startswith('/expenses/') and path != '/expenses/new'):
                active = '/expenses'
            elif path == '/expense':
                active = '/expenses/new'
            links = ''
            for href, label, icon in items:
                current = ' aria-current="page"' if href == active else ''
                links += f'<a href="{href}"{current}>{format_icon(icon)}<span>{label}</span></a>'
            navigation = f'<nav class="top-nav" aria-label="Navegação principal">{links}</nav>'
            initials = ''.join(part[0] for part in user['name'].split()[:2]).upper() or 'NT'
            today = dt.datetime.now(SAO_PAULO).date()
            layout = f'''<a class="skip-link" href="#conteudo">Pular para o conteúdo</a>
<header class="topbar">{BRAND}{navigation}
<div class="top-actions">
<button class="command-trigger" type="button" data-command-trigger hidden aria-haspopup="dialog">
{format_icon('search')}<span>Buscar ou navegar</span><kbd>Ctrl K</kbd></button>
<details class="account-menu"><summary><span class="avatar" aria-hidden="true">{escape(initials)}</span>
<span class="account-name">{escape(user['name'])}</span></summary>
<div class="account-menu-body"><p><strong>{escape(user['name'])}</strong><span>{role}</span></p>
<a class="account-menu-item" href="/account/password">Alterar senha</a>{logout}</div></details>
</div></header>
<nav class="bottom-nav" aria-label="Navegação principal">{links}</nav>
<div class="workspace-main"><template data-skeleton-template><div class="skeleton-page" aria-hidden="true"><div class="skeleton skeleton-title"></div><div class="skeleton skeleton-line"></div><div class="skeleton skeleton-line short"></div><div class="skeleton-grid"><div class="skeleton skeleton-card"></div><div class="skeleton skeleton-card"></div><div class="skeleton skeleton-card"></div></div><div class="skeleton skeleton-block"></div></div><p class="skeleton-status" role="status">Carregando…</p></template><main class="app-main" id="conteudo" tabindex="-1"><div class="page-heading">
<div class="page-heading-title"><h1>{escape(title)}</h1></div>
<time datetime="{today.isoformat()}">{today.strftime('%d/%m/%Y')}</time>
</div>{content}</main></div>{workspace_dialogs(items, user['admin'])}'''
        else:
            login = title == 'Despesas e adiantamentos' and status == 200
            heading = 'Despesas e<br>adiantamentos' if login else escape(title)
            intro = '<p class="auth-intro">Entre com a sua conta NewTech.</p>' if login else ''
            layout = f'''<main class="auth-shell"><div class="auth-main">
<header>{BRAND}</header>
<div class="auth-inner"><p class="auth-kicker">Portal financeiro</p>
<h1>{heading}</h1>{intro}<div class="{'login-form' if login else 'message'}">{content}</div></div>
<footer class="auth-footer">Acesso para colaboradores e equipe financeira</footer>
</div><div class="auth-art" aria-hidden="true"><span class="tangram tangram-a"></span>
<span class="tangram tangram-b"></span><span class="tangram tangram-c"></span>
<figure><img src="{BRAND_IMAGE}" width="640" height="640" alt=""></figure>
<p class="auth-art-caption">Gestão de despesas e adiantamentos</p></div></main>'''
        body = f'''<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)} · NewTech</title>
<link rel="icon" href="{BRAND_IMAGE}" type="image/jpeg"><link rel="stylesheet" href="/style.css">
<link rel="stylesheet" href="/workspace.css">
<script src="/expenses.js" defer></script>
<script src="/workspace.js" defer></script>
</head><body>{layout}</body></html>'''
        self.serve(status, body.encode(), extra=extra)

    def form(self, path, user, fields, multipart=False):
        token = f'<input type="hidden" name="csrf" value="{escape(user["csrf"])}">' if user else ''
        encoding = ' enctype="multipart/form-data"' if multipart else ''
        return f'<form method="post" action="{path}"{encoding}>{token}{fields}</form>'

    def session(self, db):
        cookie = re.search(r'(?:^|;\s*)newtech=([a-f0-9]{64})(?:;|$)', self.headers.get('Cookie', ''))
        if cookie:
            token = hashlib.sha256(cookie[1].encode()).hexdigest()
            return db.execute('SELECT users.*, sessions.csrf, sessions.token FROM sessions JOIN users ON users.id=sessions.user_id WHERE sessions.token=? AND expires>unixepoch()', (token,)).fetchone()

    def redirect(self, location='/', cookie=None):
        extra = [('Location', location)]
        if cookie is not None:
            extra.append(('Set-Cookie', cookie))
        self.serve(303, extra=extra)

    def do_GET(self):
        if self.headers.get('Host') not in self.server.origins:
            return self.serve(421)
        location = urlsplit(self.path)
        path = location.path
        if path in STATIC_FILES:
            filename, mime = STATIC_FILES[path]
            return self.serve(200, (ASSETS / filename).read_bytes(), mime)
        with database() as db:
            user = self.session(db)
            if path == '/login/mfa':
                if user:
                    return self.redirect('/account/mfa/setup' if (user['admin'] and not user['mfa_enabled']) else '/')
                return self.mfa_page(db)
            if user and user['admin'] and not user['mfa_enabled'] and path != '/account/mfa/setup':
                return self.redirect('/account/mfa/setup')
            if path == '/account/mfa/setup':
                if not user:
                    return self.redirect()
                if not user['admin']:
                    return self.page('Acesso recusado', '<a href="/">Voltar</a>', user, 403)
                if user['mfa_enabled']:
                    return self.redirect()
                return self.mfa_setup_page(db, user)
            if path == '/account/password':
                if not user:
                    return self.redirect()
                return self.password_page(user)
            if path.startswith('/attachment/'):
                match = re.fullmatch(r'/attachment/([0-9]{1,18})(/view)?', path)
                if match and user:
                    expense = db.execute('''
                        SELECT e.attachment,e.mime FROM expenses e JOIN receipt_checks c ON c.expense_id=e.id
                        WHERE e.id=? AND (e.user_id=? OR ?=1)
                    ''', (int(match[1]), user['id'], user['admin'])).fetchone()
                    if expense and (not match[2] or expense['mime'] in ('image/jpeg', 'image/png')):
                        log_access(db, user, 'receipt_view' if match[2] else 'receipt_download', 'expense', int(match[1]))
                        extension = MIME_EXTENSIONS[expense['mime']]
                        disposition = 'inline' if match[2] else 'attachment'
                        return self.serve(200, expense['attachment'], expense['mime'], [('Content-Disposition', f'{disposition}; filename="comprovante.{extension}"')])
                return self.page('Comprovante indisponível', '<a href="/">Voltar</a>', user, 404)
            if path == '/admin/access-log':
                if not user or not user['admin']:
                    return self.page('Acesso recusado', '<a href="/">Voltar</a>', user, 403)
                return self.access_log_page(db, user, location.query)
            review = re.fullmatch(r'/review/([0-9]{1,18})/(approve|reject|reverse)', path)
            reversal = re.fullmatch(r'/reversal/([0-9]{1,18})', path)
            if review or reversal or path in ('/closing', '/closing.csv', '/review'):
                if not user or not user['admin']:
                    return self.page('Acesso recusado', '<a href="/">Voltar</a>', user, 403)
                if path == '/review':
                    return self.review_board(db, user, location.query)
                if review:
                    return self.review_page(db, user, int(review[1]), review[2],
                                            return_to=expense_return_from_query(location.query, user))
                if reversal:
                    return self.reversal_page(db, user, int(reversal[1]))
                return self.closing(db, user, path, location.query)
            wallet = re.fullmatch(r'/wallets/([0-9]{1,18})', path)
            expense = re.fullmatch(r'/expenses/([0-9]{1,18})(/resubmit|/preview)?', path)
            if wallet or expense or path in ('/wallets', '/expenses', '/expenses/new', '/expenses.csv'):
                if not user:
                    return self.redirect()
                if (path == '/expenses.csv' and not user['admin']) or (path == '/expenses/new' and user['admin']):
                    return self.page('Acesso recusado', '<a href="/expenses">Voltar às despesas</a>', user, 403)
                if wallet or path == '/wallets':
                    return self.wallet_page(db, user, location.query, int(wallet[1]) if wallet else None)
                if expense:
                    expense_id = int(expense[1])
                    if expense[2] == '/resubmit':
                        return self.resubmit_page(db, user, expense_id)
                    if expense[2] == '/preview':
                        return self.expense_preview(db, user, expense_id, location.query)
                    return self.expense_detail(db, user, expense_id, location.query)
                if path == '/expenses/new':
                    return self.new_expense_page(db, user)
                return self.expenses_page(db, user, location.query, export=path == '/expenses.csv')
            if path != '/':
                return self.page('Página indisponível', '<a href="/">Voltar</a>', user, 404)
            if user:
                return self.dashboard(db, user, days=7 if location.query == 'period=7' else 28)
            challenge = secrets.token_hex(32)
            fields = f'''<input type="hidden" name="login_csrf" value="{challenge}">
<label>E-mail<input type="email" name="email" autocomplete="username" placeholder="nome@empresa.com" required></label>
<label>Senha<input type="password" name="password" autocomplete="current-password" required></label>
<button class="button">Entrar <span aria-hidden="true">→</span></button>'''
            cookie = ('Set-Cookie', f'newtech_login={challenge}; Path=/login; HttpOnly; SameSite=Strict; Max-Age=1800')
            return self.page('Despesas e adiantamentos', self.form('/login', None, fields), extra=[cookie])

    def notice_for_request(self, db, user, query):
        match = re.search(r'(?:^|&)notice=([a-f0-9]{32})(?:&|$)', query)
        if not match:
            return ''
        notice = db.execute('SELECT result FROM operation_notices WHERE session_token=? AND notice_token=?',
                            (user['token'], match[1])).fetchone()
        return operation_notice(notice['result']) if notice else ''

    def dashboard(self, db, user, *, days=28):
        today = dt.datetime.now(SAO_PAULO).date()
        start = today.replace(day=1).isoformat()
        scope = (user['admin'], user['id'])
        summary = db.execute("""
            SELECT COUNT(*) FILTER (WHERE e.status='Pendente') AS pending,
                   COUNT(*) FILTER (WHERE e.status='Pendente' AND c.expense_id IS NULL) AS waiting,
                   COALESCE(SUM(e.cents) FILTER (WHERE e.status='Aprovada' AND er.expense_id IS NULL AND e.day BETWEEN ? AND ?),0) AS approved
            FROM expenses e LEFT JOIN receipt_checks c ON c.expense_id=e.id
            LEFT JOIN expense_reversals er ON er.expense_id=e.id
            WHERE ?=1 OR e.user_id=?
        """, (start, today.isoformat(), *scope)).fetchone()
        flow = db.execute("""
            SELECT CASE WHEN er.expense_id IS NOT NULL THEN 'Estornada' ELSE e.status END AS state,
                   COUNT(*) AS total
            FROM expenses e LEFT JOIN expense_reversals er ON er.expense_id=e.id
            WHERE e.day BETWEEN ? AND ? AND (?=1 OR e.user_id=?)
            GROUP BY state
        """, (start, today.isoformat(), *scope)).fetchall()
        groups = db.execute("""
            SELECT category,SUM(cents) AS total
            FROM expenses e WHERE status='Aprovada' AND day BETWEEN ? AND ? AND (?=1 OR user_id=?)
                AND NOT EXISTS (SELECT 1 FROM expense_reversals er WHERE er.expense_id=e.id)
            GROUP BY category ORDER BY total DESC,category
        """, (start, today.isoformat(), *scope)).fetchall()
        if user['admin']:
            confirmed, reserved = db.execute("""
                SELECT (SELECT COALESCE(SUM(cents),0) FROM ledger),
                       (SELECT COALESCE(SUM(cents),0) FROM expenses WHERE status='Pendente')
            """).fetchone()
            queue_link = '/review'
            queue_label = 'Abrir fila de revisão'
            balance_sub = 'Carteiras da equipe'
        else:
            confirmed, available = balances(db, user['id'])
            queue_link = '/expenses?status=Pendente'
            queue_label = 'Ver pendências'
            balance_sub = 'Minha carteira'
        available = confirmed - reserved if user['admin'] else available
        first = user['name'].split()[0]
        kpis = f'''<div class="kpi-grid">
<a class="kpi-card kpi-money" href="/wallets"><span class="kpi-label">Saldo disponível</span>
<strong class="kpi-value" data-count-up data-value="{available}" data-format="money">{money(available)}</strong>
<span class="kpi-sub">{balance_sub}</span></a>
<a class="kpi-card" href="{queue_link}"><span class="kpi-label">Pendências de revisão</span>
<strong class="kpi-value" data-count-up data-value="{summary['pending']}" data-format="number">{summary['pending']}</strong>
<span class="kpi-sub">Aguardando decisão</span></a>
<a class="kpi-card" href="/expenses?status=Pendente&amp;receipt=waiting"><span class="kpi-label">Comprovantes em verificação</span>
<strong class="kpi-value" data-count-up data-value="{summary['waiting']}" data-format="number">{summary['waiting']}</strong>
<span class="kpi-sub">Verificação manual</span></a>
<a class="kpi-card" href="/expenses?status=Aprovada&amp;start={start}&amp;end={today}"><span class="kpi-label">Despesas aprovadas no mês</span>
<strong class="kpi-value" data-count-up data-value="{summary['approved']}" data-format="money">{money(summary['approved'])}</strong>
<span class="kpi-sub">Por data da despesa</span></a>
</div>'''
        flow_total = sum(row['total'] for row in flow)
        flow_states = (('Aprovada', 'flow-approved', 'Aprovadas'), ('Pendente', 'flow-pending', 'Pendentes'),
                       ('Reprovada', 'flow-rejected', 'Reprovadas'), ('Estornada', 'flow-reversed', 'Estornadas'))
        flow_by_state = {row['state']: row['total'] for row in flow}
        if flow_total:
            segments = ''.join(
                f'<span class="flow-segment {css}" style="width:{100*flow_by_state[state]/flow_total:.1f}%"></span>'
                for state, css, _label in flow_states if flow_by_state.get(state))
            legend = ''.join(
                f'<li><span class="flow-dot {css}"></span>{label} <strong>{flow_by_state[state]}</strong></li>'
                for state, css, label in flow_states if flow_by_state.get(state))
            flow_card = f'''<section class="card flow-card"><div class="panel-head"><h2>Fluxo do mês</h2></div>
<div class="flow-bar" role="img" aria-label="Fluxo de despesas do mês: {", ".join(f"{label} {flow_by_state[state]}" for state, _css, label in flow_states if flow_by_state.get(state))}">{segments}</div>
<ul class="flow-legend">{legend}</ul></section>'''
        else:
            flow_card = ('<section class="card flow-card"><div class="panel-head"><h2>Fluxo do mês</h2></div>'
                         '<p class="empty">Nenhuma despesa neste mês.</p></section>')
        if user['admin']:
            queue = self.expense_table(expense_rows(db, user, {'status': 'Pendente'}, limit=5, pending_first=False), user)
            queue_panel = f'''<section class="card activity"><div class="panel-head"><h2>Fila de revisão</h2>
<a href="/review">{queue_label} <span aria-hidden="true">→</span></a></div>{queue}</section>'''
        else:
            recent = self.expense_table(expense_rows(db, user, limit=6, pending_first=False), user)
            queue_panel = f'''<section class="card activity"><div class="panel-head"><h2>Despesas recentes</h2>
<a href="/expenses">Ver todas</a></div>{recent}</section>'''
        chart = '<p class="empty">Nenhuma despesa aprovada no mês.</p>'
        if groups:
            maximum = groups[0]['total']
            bars = ''.join(f'''<li><div><span>{escape(row['category'])}</span><strong>{money(row['total'])}</strong></div>
<meter min="0" max="{maximum}" value="{row['total']}" aria-hidden="true"></meter></li>'''
                           for row in groups)
            chart = f'<ul class="spend-bars">{bars}</ul>'
        trends = self.spend_chart(db, user, today, days)
        content = f'''{kpis}<div class="overview-lead">{flow_card}{trends}</div><div class="overview-grid overview-layout">
{queue_panel}
<section class="card insight"><div class="panel-head"><h2>Gastos por categoria</h2></div>
<p class="panel-hint">Aprovadas neste mês pela data da despesa</p>{chart}</section></div>'''
        return self.page(f'Bom ter você aqui, {first}', content, user)

    @staticmethod
    def spend_chart(db, user, today, days):
        series = approved_series(db, today, days, None if user['admin'] else user['id'])
        maximum = max(1, *(total for _, _, total in series))
        total = sum(value for _, _, value in series)
        ranges = []
        for period, label, href in ((7, '7 dias', '/?period=7'), (28, '4 semanas', '/')):
            current = ' aria-current="page"' if period == days else ''
            ranges.append(f'<a href="{href}"{current}>{label}</a>')
        columns = []
        for start, end, value in series:
            href = expense_list_url({'status': 'Aprovada', 'start': start.isoformat(), 'end': end.isoformat()})
            span = start.strftime('%d/%m') if start == end else f'{start:%d/%m} a {end:%d/%m}'
            label = escape(f'{span} · {money(value)}')
            columns.append(f'''<li><a class="trend-column" href="{escape(href)}" aria-label="{label}" title="{label}">
<span class="trend-track"><meter class="trend-meter" max="{maximum}" value="{value}" aria-hidden="true"></meter></span>
<span class="trend-day" aria-hidden="true">{end:%d/%m}</span></a></li>''')
        return f'''<section class="card trend-card"><div class="panel-head"><h2>Gastos no período</h2>
<nav class="period-picker" aria-label="Período do gráfico">{"".join(ranges)}</nav></div>
<p class="trend-total">{money(total)}</p><p class="trend-note">Aprovadas por data da despesa</p>
<ul class="trend-chart" aria-label="Valores por período">{"".join(columns)}</ul></section>'''

    def wallet_page(self, db, user, query, person_id=None):
        try:
            params = parse_qs(query, max_num_fields=6)
            page = int(params.get('page', ['1'])[0])
            if not 1 <= page <= 50_000:
                raise ValueError
        except ValueError:
            return self.page('Parâmetros inválidos', '<a href="/wallets">Voltar à carteira</a>', user, 400)
        notice = self.notice_for_request(db, user, query)
        if user['admin'] and person_id is None:
            search = params.get('q', [''])[0][:100].strip()
            rows = db.execute("""
                SELECT u.id,u.name,
                    COALESCE((SELECT SUM(cents) FROM ledger WHERE user_id=u.id),0) AS confirmed,
                    COALESCE((SELECT SUM(cents) FROM expenses WHERE user_id=u.id AND status='Pendente'),0) AS reserved
                FROM users u WHERE u.admin=0 AND instr(lower(u.name),lower(?))>0
                ORDER BY u.name,u.id LIMIT ? OFFSET ?
            """, (search, PAGE_SIZE+1, (page-1)*PAGE_SIZE)).fetchall()
            people = ''.join(f'''<article class="wallet-card" data-search="{search_text(row['name'])}">
<h3><a href="/wallets/{row['id']}">{escape(row['name'])}</a></h3>
<dl class="wallet-card-values"><div><dt>Disponível</dt><dd class="money">{money(row['confirmed']-row['reserved'])}</dd></div>
<div><dt>Reservado</dt><dd>{money(row['reserved'])}</dd></div>
<div><dt>Confirmado</dt><dd>{money(row['confirmed'])}</dd></div></dl>
<a class="row-link" href="/wallets/{row['id']}" aria-label="Abrir carteira de {escape(row['name'])}">Abrir carteira <span aria-hidden="true">→</span></a></article>'''
                             for row in rows[:PAGE_SIZE])
            filters = f'''<form class="search-bar" method="get" action="/wallets">
<label>Colaborador<input type="search" name="q" value="{escape(search)}" placeholder="Buscar por nome" maxlength="100" data-instant-search data-filter-for="wallets"></label>
<button class="button">Buscar</button>{'<a href="/wallets">Limpar</a>' if search else ''}</form>'''
            report = f'''<div class="wallet-grid" data-filter-list="wallets">{people}</div>
<p class="filter-count" data-filter-count="wallets" hidden></p>
<p class="filter-empty" data-filter-empty="wallets" hidden>Nenhuma carteira corresponde à busca.
<button type="button" data-filter-clear="wallets">Limpar filtros</button></p>''' if people else '<p class="empty">Nenhuma carteira encontrada.</p>'
            return self.page('Carteiras da equipe', notice + f'<section class="card directory">{filters}{report}</section>'
                             + pager('/wallets', {'q': search}, page, len(rows)>PAGE_SIZE), user)

        person_id = person_id if person_id is not None else user['id']
        person = db.execute('SELECT id,name FROM users WHERE admin=0 AND id=? AND (?=1 OR id=?)',
                            (person_id, user['admin'], user['id'])).fetchone()
        if not person:
            return self.page('Carteira indisponível', '<a href="/wallets">Voltar às carteiras</a>', user, 404)
        if user['admin']:
            log_access(db, user, 'wallet_view', 'wallet', person_id)
        confirmed, available = balances(db, person_id)
        credit = ''
        if user['admin']:
            fields = f'''<input type="hidden" name="employee" value="{person_id}">{request_field()}
<label>Valor do adiantamento<input name="amount" inputmode="decimal" placeholder="0,00" required></label>
<label>Referência<input name="note" maxlength="200" required></label>
<button class="button">Revisar adiantamento</button>'''
            credit = f'''<section class="card"><h2>Novo adiantamento</h2>{self.form('/credit/confirm', user, fields)}</section>'''
        path = f'/wallets/{person_id}' if user['admin'] else '/wallets'
        history, more = self.history(db, person_id, page, user['admin'])
        title = person['name'] if user['admin'] else 'Minha carteira'
        back = '<a class="back-link" href="/wallets">← Carteiras da equipe</a>' if user['admin'] else ''
        content = f'''{back}{notice}{wallet_metrics(confirmed, available)}
<div class="{'overview-grid' if credit else 'wallet-detail'}">
<section class="card"><div class="panel-head"><h2>Extrato</h2></div>{history}{pager(path, {}, page, more)}</section>{credit}</div>'''
        return self.page(title, content, user)

    def resubmit_page(self, db, user, expense_id):
        if user['admin']:
            return self.page('Acesso recusado', '<a href="/expenses">Voltar às despesas</a>', user, 403)
        original = expense_rows(db, user, item=expense_id, limit=1).fetchone()
        if not original:
            return self.page('Despesa indisponível', '<a href="/expenses">Voltar às despesas</a>', user, 404)
        if expense_status(original) not in CORRECTABLE_STATES or original['replacement_id']:
            return self.redirect(f'/expenses/{expense_id}')
        values = dict(original)
        values['amount'] = f"{original['cents']//100},{original['cents']%100:02d}"
        return self.new_expense_page(db, user, values, original=original)

    def new_expense_page(self, db, user, fields=None, error=None, status=200, *, original=None):
        confirmed, available = balances(db, user['id'])
        fields = fields if fields is not None else {'day': dt.datetime.now(SAO_PAULO).date().isoformat()}
        reserved = confirmed - available
        summary = f'<aside class="card summary-dark"><h2>Minha carteira</h2>{wallet_metrics(confirmed, available)}<p class="summary-dark-note">Valores atuais da sua carteira.</p><section class="live-summary" data-live-summary data-available-cents="{available}" data-reserved-cents="{reserved}"><h3>Resumo ao vivo</h3><dl><div><dt>Valor da despesa</dt><dd data-summary-amount>—</dd></div><div><dt>Saldo após o lançamento</dt><dd data-summary-after>{money(available)}</dd></div><div><dt>Reservado após o envio</dt><dd data-summary-reserved>{money(reserved)}</dd></div></dl><p data-summary-note>Vai para a fila de Revisão assim que enviar.</p></section></aside>'
        explanation = ''
        if original:
            label = 'Motivo do estorno' if original['adjustment_id'] else 'Motivo da reprovação'
            message = original['reversal_reason'] or original['reason']
            explanation = f'''<p class="notice"><a href="/expenses/{original['id']}">Despesa original #{original['id']}</a>
<br><strong>{label}</strong> · {escape(message)}
<br>Anexe um comprovante para a nova conferência.</p>'''
        content = f'{explanation}<div class="overview-grid">{self.expense_form(user, fields, error, original=original)}{summary}</div>'
        return self.page('Corrigir despesa' if original else 'Nova despesa', content, user, status)

    def expenses_page(self, db, user, query, export=False):
        try:
            filters, page = expense_filters(query, user)
        except ValueError:
            return self.page('Filtros inválidos', '<p>Confira o período e os filtros.</p><a href="/expenses">Voltar às despesas</a>', user, 400)
        if export:
            rows = list(expense_rows(db, user, filters, limit=10_001))
            if len(rows)>10_000:
                return self.page('Refine os filtros', '<p>O CSV aceita até 10 mil despesas. Selecione um período menor.</p><a href="/expenses">Voltar às despesas</a>', user, 400)
            log_access(db, user, 'csv_export', 'expenses_csv')
            output = io.StringIO(newline='')
            writer = csv.writer(output, delimiter=';')
            writer.writerow(['ID', 'ID do colaborador', 'Colaborador', 'Data da despesa', 'Categoria',
                             'Descrição', 'Valor em reais', 'Status', 'Comprovante', 'ID da despesa original',
                             'Placa', 'Hodômetro (km)', 'Obra ou centro de custo'])
            for row in rows:
                writer.writerow([row['id'], row['user_id'], safe_csv_text(row['name']), row['day'],
                                 row['category'], safe_csv_text(row['description']),
                                 money(row['cents']).replace('R$ ', '').replace('.', ''),
                                 expense_status(row), 'Verificado' if row['checked'] else 'Em verificação',
                                 row['original_id'], row['plate'], row['odometer'], safe_csv_text(row['site'] or '')])
            return self.serve(200, output.getvalue().encode('utf-8-sig'), 'text/csv; charset=utf-8',
                              [('Content-Disposition', 'attachment; filename="despesas-newtech.csv"')])

        rows = list(expense_rows(db, user, filters, offset=(page-1)*PAGE_SIZE))
        current = filters.get('status','')
        chips = []
        for state, label in (('', 'Todas'), ('Pendente', 'Pendentes'), ('Aprovada', 'Aprovadas'),
                             ('Reprovada', 'Reprovadas'), ('Estornada', 'Estornadas')):
            destination = '/expenses?' + urlencode({**filters, 'status': state})
            active = ' aria-current="page"' if state == current else ''
            chips.append(f'<a href="{escape(destination)}"{active} data-status-filter="{escape(state)}" data-filter-for="expenses">{label}</a>')
        selected = lambda key: escape(filters.get(key))
        categories = options_html([('', 'Todas as categorias'), *((item, item) for item in CATEGORIES)], filters.get('category',''))
        receipts = options_html([('', 'Todos'), ('verified', 'Verificado'), ('waiting', 'Em verificação')],
                                filters.get('receipt',''))
        people = ''
        if user['admin']:
            staff = db.execute('SELECT id,name FROM users WHERE admin=0 ORDER BY name,id')
            options = options_html([('', 'Toda a equipe'), *((str(row['id']), row['name']) for row in staff)], filters.get('person',''))
            people = f'<label>Colaborador<select name="person">{options}</select></label>'
        export_url = escape('/expenses.csv?' + urlencode(filters))
        action = (f'<a class="button secondary" href="{export_url}">Baixar CSV</a>' if user['admin'] else
                  '<a class="button" href="/expenses/new">Nova despesa</a>')
        form = f'''<form class="expense-filters" action="/expenses" method="get">
<input type="hidden" name="status" value="{escape(current)}" data-status-input>
<label class="search-filter">Buscar despesa<input type="search" name="q" value="{selected('q')}" placeholder="Descrição ou número" maxlength="100" data-instant-search data-filter-for="expenses"></label>
<label>Categoria<select name="category">{categories}</select></label>
{people}<label>Comprovante<select name="receipt">{receipts}</select></label>
<label>De<input type="date" name="start" value="{selected('start')}"></label>
<label>Até<input type="date" name="end" value="{selected('end')}"></label>
<div class="filter-actions"><button class="button">Filtrar</button><a href="/expenses">Limpar</a></div></form>'''
        notice = self.notice_for_request(db, user, query)
        return_to = expense_list_url(filters, page)
        hint = ('<p class="filter-hint" data-filter-hint="expenses" hidden>Busca aplicada nesta página — '
                'pressione Enter para buscar em todas as despesas.</p>' if len(rows) > PAGE_SIZE else '')
        listing = f'''{notice}<section class="card directory">
<div class="panel-head"><nav class="state-tabs" aria-label="Status das despesas">{"".join(chips)}</nav>{action}</div>
{form}{hint}<p class="filter-count" data-filter-count="expenses" hidden></p>
{self.expense_table(rows[:PAGE_SIZE], user, return_to, filterable=True)}
<p class="filter-empty" data-filter-empty="expenses" hidden>Nenhuma despesa corresponde à busca.
<button type="button" data-filter-clear="expenses">Limpar filtros</button></p></section>{pager('/expenses', filters, page, len(rows)>PAGE_SIZE)}'''
        return self.page('Despesas da equipe' if user['admin'] else 'Minhas despesas', listing, user)

    @staticmethod
    def expense_table(rows, user, return_to='/expenses', filterable=False):
        rows = list(rows)
        if not rows:
            return '<p class="empty">Nenhuma despesa encontrada.</p>'
        people = '<th scope="col" role="columnheader">Colaborador</th>' if user['admin'] else ''
        items = []
        for row in rows:
            author = f'<td role="cell"><span class="mobile-label" aria-hidden="true">Colaborador</span>{escape(row["name"])}</td>' if user['admin'] else ''
            waiting = '<small class="warning-text">Comprovante em verificação</small>' if not row['checked'] else ''
            href = escape(with_expense_return(f'/expenses/{row["id"]}', return_to))
            peek = escape(with_expense_return(f'/expenses/{row["id"]}/preview', return_to))
            value_attrs, category_attrs = inline_edit_attrs(row, user)
            category = (f'<span{category_attrs}>{escape(row["category"])}</span>'
                        if category_attrs else escape(row['category']))
            items.append(f'''<tr role="row" data-status="{expense_status(row)}" data-search="{search_text(row['description'], row['id'], row['name'], row['category'])}"><th scope="row" role="rowheader"><a href="{href}">{escape(row['description'])}</a>
<div class="entry-tools"><small>#{row['id']} · {category}</small>
<button class="peek-button" type="button" data-peek="{peek}" data-peek-full="{href}" hidden aria-haspopup="dialog"
aria-label="Prévia da despesa #{row['id']}">Prévia <span aria-hidden="true">↗</span></button></div></th>{author}
<td role="cell"><span class="mobile-label" aria-hidden="true">Data</span>{display_date(row['day'])}</td>
<td role="cell">{status_badge(approval_display(row))}{waiting}</td>
<td role="cell" class="numeric"{value_attrs}><span class="mobile-label" aria-hidden="true">Valor</span>{money(row['cents'])}</td></tr>''')
        filter_attr = ' data-filter-list="expenses"' if filterable else ''
        return f'''<div class="table-scroll" role="region" aria-label="Lançamentos de despesas" tabindex="0"{filter_attr}>
<table class="responsive-table" role="table"><thead role="rowgroup"><tr role="row"><th scope="col" role="columnheader">Despesa</th>{people}
<th scope="col" role="columnheader">Data</th><th scope="col" role="columnheader">Status</th><th class="numeric" scope="col" role="columnheader">Valor</th>
</tr></thead><tbody role="rowgroup">{"".join(items)}</tbody></table></div>'''

    def expense_detail(self, db, user, expense_id, query=''):
        row = expense_rows(db, user, item=expense_id, limit=1).fetchone()
        if not row:
            return self.page('Despesa indisponível', '<a href="/expenses">Voltar às despesas</a>', user, 404)
        return_to = expense_return_from_query(query, user)
        last_edit = db.execute('''
            SELECT e.*, u.name AS actor_name FROM expense_edits e JOIN users u ON u.id=e.actor
            WHERE e.expense_id=? ORDER BY e.id DESC LIMIT 1
        ''', (expense_id,)).fetchone()
        content = (f'<a class="back-link" href="{escape(return_to)}">← Despesas</a>'
                   + self.notice_for_request(db, user, query)
                   + self.expense_card(row, user, return_to, last_edit=last_edit))
        return self.page(f'Despesa #{expense_id}', content, user)

    def expense_preview(self, db, user, expense_id, query):
        row = expense_rows(db, user, item=expense_id, limit=1).fetchone()
        if not row:
            return self.serve(404, b'{}', 'application/json')
        return_to = expense_return_from_query(query, user)
        status = expense_status(row)
        facts = [('Situação', status), ('Categoria', row['category']), ('Data', display_date(row['day']))]
        if user['admin']:
            facts.append(('Colaborador', row['name']))
        checked = row['checked']
        attachment = f'/attachment/{expense_id}' if checked else ''
        preview = attachment + '/view' if checked and row['mime'] in ('image/jpeg', 'image/png') else ''
        review = ''
        if user['admin'] and status == 'Pendente' and checked:
            review = with_expense_return(f'/review/{expense_id}/approve', return_to)
        payload = {'id': expense_id, 'description': row['description'], 'value': money(row['cents']),
                   'facts': facts, 'attachment': attachment, 'image': preview, 'review': review}
        return self.serve(200, json.dumps(payload, ensure_ascii=False).encode(), 'application/json; charset=utf-8')

    def expense_form(self, user, values=None, error=None, *, original=None):
        values = values or {}
        options = ''.join(f'<option{" selected" if category == values.get("category") else ""}>{escape(category)}</option>'
                          for category in CATEGORIES)
        category_attr, category_message = field_message(error, 'category')
        amount_attr, amount_message = field_message(error, 'amount')
        date_attr, date_message = field_message(error, 'day')
        desc_attr, desc_message = field_message(error, 'description')
        file_attr, file_message = field_message(error, 'attachment')
        plate_attr, plate_message = field_message(error, 'plate')
        odometer_attr, odometer_message = field_message(error, 'odometer')
        site_attr, site_message = field_message(error, 'site')
        alert = f'<p class="notice" role="alert">{escape(error)} Verifique o arquivo e envie novamente.</p>' if error else ''
        original_field = f'<input type="hidden" name="original" value="{original["id"]}">' if original else ''
        button_label = 'Enviar correção' if original else 'Enviar despesa'
        fields = f'''{request_field()}{original_field}<div class="form-row">
<div><label>Categoria<select name="category"{category_attr}>{options}</select></label>{category_message}</div>
<div><label>Valor em reais<input name="amount" inputmode="decimal" placeholder="0,00" value="{escape(values.get('amount'))}" required{amount_attr}></label>{amount_message}</div></div>
<div class="form-row"><div><label>Data da despesa<input type="date" name="day" value="{escape(values.get('day'))}" required{date_attr}></label>{date_message}</div>
<div><label>Descrição<input name="description" maxlength="300" value="{escape(values.get('description'))}" required{desc_attr}></label>{desc_message}</div></div>
<fieldset class="category-fields" data-expense-category="Combustível">
<legend>Dados do abastecimento</legend><div class="form-row">
<div><label>Placa<input name="plate" value="{escape(values.get('plate'))}" placeholder="ABC1D23" maxlength="8" data-required{plate_attr}></label>{plate_message}</div>
<div><label>Hodômetro (km)<input name="odometer" value="{escape(values.get('odometer'))}" inputmode="numeric" maxlength="8" data-required{odometer_attr}></label>{odometer_message}</div></div>
</fieldset>
<fieldset class="category-fields" data-expense-category="Compra de material">
<legend>Destino da compra</legend><label>Obra ou centro de custo
<input name="site" value="{escape(values.get('site'))}" maxlength="120" data-required{site_attr}></label>{site_message}
</fieldset>
<fieldset class="receipt-upload" data-drop-zone><legend>Comprovante</legend><p>JPEG, PNG ou PDF até 5 MB.</p>
<p class="drop-hint" data-drop-hint>Arraste o comprovante aqui ou clique em Escolher arquivo.</p>
<label>Escolher arquivo<input type="file" name="attachment" accept="image/jpeg,image/png,application/pdf"{file_attr}></label>
<label class="camera-input">Tirar foto<input type="file" name="camera_attachment" accept="image/jpeg,image/png" capture="environment"></label>
{file_message}<p class="file-feedback" role="status" data-file-feedback></p>
<img class="upload-preview" alt="Prévia do comprovante escolhido" data-upload-preview hidden>
</fieldset>
<button class="button">{button_label}</button>'''
        return f'<section class="card" id="nova-despesa"><h2>Dados da despesa</h2>{alert}{self.form("/expense", user, fields, True)}</section>'

    def history(self, db, user_id, page, allow_reversal=False):
        rows = ledger_rows(db, user_id, (page-1)*PAGE_SIZE)
        items = []
        for row in rows[:PAGE_SIZE]:
            reversal = ''
            if allow_reversal and row['cents'] > 0 and not row['expense_reversal']:
                reversal = ('<small>Estornado</small>' if row['adjustment_id'] else
                            f'<a href="/reversal/{row["id"]}">Estornar crédito</a>')
            direction = 'incoming' if row['cents'] > 0 else 'outgoing'
            items.append(f'''<li><span>{escape(row['note'])}<small>{display_date(operational_date(row['created_at']).isoformat())}</small>
{reversal}</span><strong class="{direction}">{money(row['cents'])}</strong></li>''')
        content = f'<ul class="history">{"".join(items)}</ul>' if items else '<p class="empty">Nenhuma movimentação.</p>'
        return content, len(rows)>PAGE_SIZE

    def expense_card(self, row, user, return_to, last_edit=None):
        action = ''
        if user['admin'] and row['status'] == 'Pendente':
            review_path = f'/review/{row["id"]}'
            approve = escape(with_expense_return(review_path + '/approve', return_to))
            reject = escape(with_expense_return(review_path + '/reject', return_to))
            approval_link = f'<a class="button" href="{approve}">Aprovar</a>' if row['checked'] else ''
            action = f'<div class="review-actions">{approval_link}<a class="button secondary" href="{reject}">Reprovar</a></div>'
        elif user['admin'] and expense_status(row) == 'Aprovada':
            reverse = escape(with_expense_return(f'/review/{row["id"]}/reverse', return_to))
            action = f'<div class="review-actions"><a class="button secondary" href="{reverse}">Estornar despesa</a></div>'
        if not user['admin'] and expense_status(row) in CORRECTABLE_STATES and not row['replacement_id']:
            action = f'<div class="review-actions"><a class="button" href="/expenses/{row["id"]}/resubmit">Corrigir e reenviar</a></div>'
        links = []
        for column, label in (('original_id', 'Despesa original'), ('replacement_id', 'Correção enviada')):
            if row[column]:
                href = escape(with_expense_return(f'/expenses/{row[column]}', return_to))
                links.append(f'<p><a href="{href}">{label} #{row[column]}</a></p>')
        lineage = f'<div class="expense-lineage">{"".join(links)}</div>' if links else ''
        duplicate = duplicate_notice(row, user)
        first_approval = first_approval_note(row)
        reason = f'<p class="notice">Justificativa: {escape(row["reason"])}</p>' if row['reason'] else ''
        if row['reversal_reason']:
            reason += f'<p class="notice">Motivo do estorno: {escape(row["reversal_reason"])}</p>'
        audit = ''
        if row['reviewed_by'] and row['reviewed_at']:
            day = display_date(operational_date(row['reviewed_at']).isoformat())
            audit = f'<p class="expense-meta">Decisão registrada por {escape(row["reviewed_by"])} em {day}.</p>'
        if row['reversed_by'] and row['reversed_at']:
            day = display_date(operational_date(row['reversed_at']).isoformat())
            audit += f'<p class="expense-meta">Estorno registrado por {escape(row["reversed_by"])} em {day}.</p>'
        author = f'{escape(row["name"])} · ' if user['admin'] else ''
        audit += last_edit_note(last_edit)
        value_attrs, category_attrs = inline_edit_attrs(row, user)
        return f'''<article class="card expense"><div class="expense-top"><div>
{status_badge(approval_display(row))}
<h3{category_attrs}>{escape(row['category'])}</h3><p class="expense-meta">{author}{display_date(row['day'])}</p></div>
<div class="expense-amount"{value_attrs}>{money(row['cents'])}</div></div>
<p class="expense-description">{escape(row['description'])}</p>{expense_extra_details(row)}{audit}{reason}{first_approval}{lineage}
{receipt_link(row, user['admin'])}{duplicate}{action}</article>'''

    def review_page(self, db, user, expense_id, decision, error=None, reason='', *, return_to='/expenses'):
        row = expense_rows(db, user, item=expense_id, limit=1).fetchone()
        if not row:
            return self.page('Despesa indisponível', '<a href="/expenses">Voltar às despesas</a>', user, 404)
        title, expected, message, reason_label = {
            'approve': ('Confirmar aprovação', 'Pendente', 'A aprovação registra um débito no extrato.', ''),
            'reject': ('Confirmar reprovação', 'Pendente', 'A reprovação libera a reserva de saldo.', 'Justificativa da reprovação'),
            'reverse': ('Confirmar estorno', 'Aprovada', 'O estorno registra um ajuste e devolve o valor à carteira.', 'Motivo do estorno'),
        }[decision]
        awaiting_second = row['status'] == 'Pendente' and row['first_approver']
        already_approved = bool(awaiting_second and row['first_approver_id'] == user['id'])
        if decision == 'approve' and awaiting_second:
            message = 'A segunda aprovação registra o débito no extrato.'
        details = f'''<dl class="details"><dt>Colaborador</dt><dd>{escape(row['name'])}</dd>
<dt>Despesa</dt><dd>#{expense_id} · {display_date(row['day'])}</dd>
<dt>Valor</dt><dd>{money(row['cents'])}</dd><dt>Categoria</dt><dd>{escape(row['category'])}</dd>
<dt>Descrição</dt><dd>{escape(row['description'])}</dd></dl>{expense_extra_details(row)}'''
        if decision == 'approve' and row['duplicate']:
            details += '<p class="notice" role="alert">Comprovante idêntico em outra despesa. Confira antes de aprovar.</p>'
        state = expense_status(row)
        blocked_receipt = decision == 'approve' and not row['checked']
        if state != expected:
            details += f'<p class="notice" role="alert">A situação registrada é: {escape(state)}.</p>'
        elif blocked_receipt:
            details += '<p class="notice" role="alert">O comprovante deve ser verificado antes da aprovação.</p>'
        elif already_approved:
            details += '<p class="notice" role="alert">Você já registrou a primeira aprovação. Um segundo aprovador diferente precisa confirmar.</p>'
        else:
            if awaiting_second:
                day = display_date(operational_date(row['first_approved_at']).isoformat())
                details += (f'<p class="notice">Primeira aprovação registrada por {escape(row["first_approver"])} em {day}. '
                            f'Despesas acima de {money(APPROVAL_LIMIT_CENTS)} precisam de dois aprovadores diferentes.</p>')
            reason_attr, reason_message = field_message(error, 'reason')
            field = ('' if not reason_label else f'''<label>{reason_label}
<input name="reason" value="{escape(reason)}" maxlength="300" required{reason_attr}></label>{reason_message}''')
            alert = f'<p class="notice" role="alert">{escape(error)}</p>' if error else ''
            fields = f'''<input type="hidden" name="return_to" value="{escape(return_to)}">
{alert}<p>{message}</p>{field}<button class="button">{title}</button>'''
            details += self.form(f'/review/{expense_id}/{decision}', user, fields)
        status = 409 if state != expected or blocked_receipt or already_approved or isinstance(error, Conflict) else (400 if error else 200)
        preview = ''
        if row['checked'] and row['mime'] in ('image/jpeg', 'image/png'):
            url = f'/attachment/{expense_id}/view'
            preview = f'''<a class="receipt-image" href="{url}" aria-label="Abrir comprovante em tamanho original">
<img src="{url}" alt="Imagem do comprovante da despesa #{expense_id}"></a>'''
        receipt = f'<aside class="card review-receipt"><h2>Comprovante</h2>{preview}{receipt_link(row, True)}</aside>'
        back = with_expense_return(f'/expenses/{expense_id}', return_to)
        return self.page(title, f'<div class="review-grid">{receipt}{self.confirmation_card(details, back)}</div>', user, status)

    def review_board(self, db, user, query=''):
        # Kanban da Revisão (I2): Recebidas (pendente, sem triagem), Em análise
        # (pendente, triada) e Decididas no mês. Sem JS, as colunas são listas
        # com os controles existentes (detalhe, Aprovar/Reprovar e o menu
        # "Mover para…" de cada cartão, que envia o mesmo POST da triagem).
        start = dt.datetime.now(SAO_PAULO).date().replace(day=1).isoformat()
        pending = [row for row in expense_rows(db, user, limit=500) if row['status'] == 'Pendente']
        received = [row for row in pending if not row['triaged']]
        analysis = [row for row in pending if row['triaged']]
        decided = []
        for state in ('Aprovada', 'Reprovada', 'Estornada'):
            for row in expense_rows(db, user, {'status': state}, limit=100):
                stamp = row['reversed_at'] if state == 'Estornada' else row['reviewed_at']
                if stamp and operational_date(stamp).isoformat() >= start:
                    decided.append(row)
        decided.sort(key=lambda row: row['reviewed_at'] or row['reversed_at'] or '', reverse=True)
        duplicates = [row for row in pending if row['duplicate']]
        notice = ''
        if duplicates:
            ids = ', '.join(f'#{row["id"]}' for row in duplicates)
            notice = (f'<p class="notice" role="alert">Comprovante idêntico em outra despesa: {ids} — '
                      'o mesmo arquivo já foi usado em outra despesa. Confira antes de aprovar.</p>')
        sections = []
        for key, label, rows in (('received', 'Recebidas', received),
                                 ('analysis', 'Em análise', analysis),
                                 ('decided', 'Decididas no mês', decided)):
            cards = ''.join(self.review_card(row, key, user) for row in rows)
            empty = '<p class="empty">Nenhuma despesa aqui.</p>' if not rows else ''
            hint = ('<p class="kanban-hint">Solte aqui para decidir — abre o detalhe da despesa.</p>'
                    if key == 'decided' else '')
            sections.append(f'''<section class="kanban-column" data-column="{key}">
<h2>{label} <span class="kanban-count">{len(rows)}</span></h2>
<ul class="kanban-list" data-kanban-list="{key}">{cards}</ul>{hint}{empty}</section>''')
        search_form = '''<form class="search-bar" method="get" action="/review">
<label>Buscar na fila<input type="search" name="q" placeholder="Descrição, número ou colaborador" maxlength="100" data-instant-search data-filter-for="review"></label>
<button class="button">Buscar</button></form>'''
        content = (self.notice_for_request(db, user, query) + notice + search_form +
                   '<p class="filter-count" data-filter-count="review" hidden></p>'
                   f'<div class="kanban" data-kanban data-filter-list="review">{"".join(sections)}</div>'
                   '<p class="filter-empty" data-filter-empty="review" hidden>Nenhuma despesa corresponde à busca. '
                   '<button type="button" data-filter-clear="review">Limpar filtros</button></p>'
                   '<p class="kanban-help">Arraste um cartão entre as colunas, use as setas ← → com o cartão '
                   'focado, ou o menu “Mover para…” de cada cartão. Sem JavaScript, os botões do menu e os '
                   'links de decisão continuam funcionando.</p>')
        return self.page('Revisão', content, user)

    def review_card(self, row, column, user):
        href = escape(f'/expenses/{row["id"]}')
        state = expense_status(row)
        receipt = 'Comprovante em verificação' if not row['checked'] else 'Comprovante verificado'
        duplicate = (' <span class="kanban-duplicate">Comprovante duplicado</span>' if row['duplicate'] else '')
        move = ''
        handle = ''
        if column != 'decided':
            handle = '<span class="kanban-handle" aria-hidden="true" title="Arrastar para outra coluna">⠿</span>'
            move = f'''<details class="kanban-move"><summary>Mover para…</summary>
<div class="kanban-move-options">{self.form(f'/review/{row["id"]}/triage', user,
    '<button class="button secondary" type="submit" name="target" value="received">Recebidas</button>'
    '<button class="button secondary" type="submit" name="target" value="analysis">Em análise</button>')}
<a class="button secondary" href="{href}">Decidir (abrir detalhe)</a></div></details>'''
        return f'''<li class="kanban-card" data-kanban-card data-expense-id="{row["id"]}" data-column="{column}" data-search="{search_text(row['description'], row['id'], row['name'], row['category'])}" tabindex="0">
{handle}<div class="kanban-card-body"><a href="{href}">#{row["id"]} · {escape(row["name"])}</a>
<p>{escape(row["description"])}</p>
<p>{escape(row["category"])} · {display_date(row["day"])}</p>
<strong>{money(row["cents"])}</strong> {status_badge(state)}{duplicate}
<p class="kanban-receipt">{receipt}</p></div>{move}</li>'''

    def credit_page(self, db, user, fields, error=None, editing=False):
        employee = db.execute('SELECT id,name FROM users WHERE id=? AND admin=0', (int(fields['employee']),)).fetchone()
        if not employee:
            return self.page('Colaborador indisponível', '<a href="/wallets">Voltar às carteiras</a>', user, 404)
        if error or editing:
            value = escape(fields.get('amount'))
            note = escape(fields.get('note'))
            amount_attr, amount_message = field_message(error, 'amount')
            note_attr, note_message = field_message(error, 'note')
            inputs = f'''<input type="hidden" name="employee" value="{employee['id']}">{request_field()}
<label>Valor do adiantamento<input name="amount" inputmode="decimal" required value="{value}"{amount_attr}></label>{amount_message}
<label>Referência<input name="note" maxlength="200" required value="{note}"{note_attr}></label>{note_message}
<button class="button">Revisar adiantamento</button>'''
            alert = f'<p class="notice" role="alert">{escape(error)}</p>' if error else ''
            content = alert + self.form('/credit/confirm', user, inputs)
            status = 409 if isinstance(error, Conflict) else (400 if error else 200)
            return self.page('Editar adiantamento', self.confirmation_card(content, '/wallets'), user, status)

        cents = amount(fields['amount'])
        note = fields['note'].strip()
        if not 0 < len(note) <= 200:
            raise FormError('Informe uma referência de até 200 caracteres.', 'note')
        request_key(user, fields)
        detail = f'''<dl class="details"><dt>Colaborador</dt><dd>{escape(employee['name'])}</dd>
<dt>Valor</dt><dd>{money(cents)}</dd><dt>Referência</dt><dd>{escape(note)}</dd></dl>'''
        hidden = ''.join(f'<input type="hidden" name="{key}" value="{escape(fields[key])}">'
                         for key in ('employee', 'amount', 'note', 'request_key'))
        content = detail + self.form('/credit', user, hidden + '<button class="button">Confirmar crédito</button>')
        content += self.form('/credit/edit', user, hidden + '<button class="button secondary">Editar dados</button>')
        return self.page('Confirmar adiantamento', self.confirmation_card(content, '/wallets'), user)

    def access_log_page(self, db, user, query):
        try:
            params = parse_qs(query, max_num_fields=6)
            page = int(params.get('page', ['1'])[0])
            if not 1 <= page <= 50_000:
                raise ValueError
        except ValueError:
            return self.page('Parâmetros inválidos', '<a href="/admin/access-log">Voltar à trilha de auditoria</a>', user, 400)
        rows = db.execute('''
            SELECT a.*, u.name AS actor_name FROM access_log a JOIN users u ON u.id=a.actor
            ORDER BY a.id DESC LIMIT ? OFFSET ?
        ''', (PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)).fetchall()
        has_next = len(rows) > PAGE_SIZE
        rows = rows[:PAGE_SIZE]
        items = ''.join(f'''<tr><td>{escape(operational_date(row['created_at']).strftime('%d/%m/%Y'))}</td>
<td>{escape(row['actor_name'])}</td><td>{escape(ACCESS_ACTION_LABELS.get(row['action'], row['action']))}</td>
<td>{escape(access_target_label(row['target_type'], row['target_id']))}</td></tr>'''
                        for row in rows)
        body = '<p class="empty">Nenhum acesso registrado.</p>' if not rows else f'''<div class="table-scroll"><table>
<thead><tr><th>Data</th><th>Usuário</th><th>Ação</th><th>Alvo</th></tr></thead><tbody>{items}</tbody></table></div>'''
        content = f'''<section class="card"><p class="panel-hint">Trilha somente leitura dos acessos a comprovantes, carteiras e exportações.</p>
{body}{pager('/admin/access-log', {}, page, has_next)}</section>'''
        return self.page('Trilha de auditoria', content, user)

    def reversal_page(self, db, user, credit_id, error=None, reason=''):
        row = db.execute('''
            SELECT l.id,l.cents,l.note,u.name,r.adjustment_id
            FROM ledger l JOIN users u ON u.id=l.user_id
            LEFT JOIN credit_reversals r ON r.original_id=l.id
            WHERE l.id=? AND l.cents>0 AND l.expense IS NULL
              AND NOT EXISTS (SELECT 1 FROM expense_reversals er WHERE er.adjustment_id=l.id)
        ''', (credit_id,)).fetchone()
        if not row:
            return self.page('Crédito indisponível', '<a href="/wallets">Voltar às carteiras</a>', user, 404)
        content = f'''<dl class="details"><dt>Colaborador</dt><dd>{escape(row['name'])}</dd>
<dt>Crédito original</dt><dd>#{credit_id} · {money(row['cents'])}</dd>
<dt>Referência</dt><dd>{escape(row['note'])}</dd></dl>'''
        if row['adjustment_id']:
            content += f'<p class="notice" role="alert">Crédito já estornado na movimentação #{row["adjustment_id"]}.</p>'
        else:
            alert = f'<p class="notice" role="alert">{escape(error)}</p>' if error else ''
            attr, message = field_message(error, 'reason')
            fields = f'''{alert}<p>O estorno integral gera um lançamento de ajuste no extrato.</p>
<label>Motivo do estorno<input name="reason" value="{escape(reason)}" maxlength="250" required{attr}></label>{message}
<button class="button">Confirmar estorno</button>'''
            content += self.form(f'/reversal/{credit_id}', user, fields)
        status = 409 if row['adjustment_id'] else (400 if error else 200)
        return self.page('Confirmar estorno de crédito', self.confirmation_card(content, '/wallets'), user, status)

    @staticmethod
    def confirmation_card(content, back):
        return f'<section class="card confirmation">{content}<p><a href="{back}">Voltar</a></p></section>'

    def closing(self, db, user, path, query):
        today = dt.datetime.now(SAO_PAULO).date()
        try:
            params = parse_qs(query, max_num_fields=12, keep_blank_values=True)
        except ValueError:
            return self.page('Período inválido', '<a href="/closing">Voltar ao fechamento</a>', user, 400)
        start = params.get('start', [today.replace(day=1).isoformat()])[0]
        end = params.get('end', [today.isoformat()])[0]
        filters = f'''<form action="/closing" method="get"><div class="form-row">
<label>Início<input type="date" name="start" value="{escape(start)}" required></label>
<label>Fim<input type="date" name="end" value="{escape(end)}" required></label></div>
<button class="button">Consultar período</button></form>'''
        try:
            first, last, start_utc, end_utc = closing_period(start, end)
        except ValueError as exc:
            content = f'<section class="card confirmation"><p class="notice" role="alert">{escape(exc)}</p>{filters}</section>'
            return self.page('Fechamento por período', content, user, 400)
        rows = closing_rows(db, start_utc, end_utc)
        columns = ('opening', 'credited', 'approved', 'adjustments', 'closing')
        column_names = ('Saldo inicial', 'Adiantamentos', 'Despesas aprovadas', 'Ajustes', 'Saldo final')
        if path == '/closing.csv':
            log_access(db, user, 'csv_export', 'closing_csv')
            output = io.StringIO(newline='')
            writer = csv.writer(output, delimiter=';')
            writer.writerow(['ID do colaborador', 'Colaborador', 'Início', 'Fim', *column_names])
            for row in rows:
                name = safe_csv_text(row['name'])
                values = [money(row[key]).replace('R$ ', '').replace('.', '') for key in columns]
                writer.writerow([row['id'], name, first.isoformat(), last.isoformat(), *values])
            headers = [('Content-Disposition', f'attachment; filename="fechamento-{first}-{last}.csv"')]
            return self.serve(200, output.getvalue().encode('utf-8-sig'), 'text/csv; charset=utf-8', headers)
        csv_url = '/closing.csv?' + urlencode({'start': first, 'end': last})
        periods = f'''<section class="card confirmation">{filters}
<p><a href="{escape(csv_url)}">Baixar CSV do período</a></p></section>'''
        period_totals = {key: sum(row[key] for row in rows) for key in columns}
        cascade = f'''<section class="card cascade-card"><div class="panel-head"><h2>Fluxo do período</h2></div>
<ol class="cascade">
<li><span>Saldo inicial</span><strong>{money(period_totals['opening'])}</strong></li>
<li><span>Adiantamentos</span><strong>+ {money(period_totals['credited'])}</strong></li>
<li><span>Despesas aprovadas</span><strong>− {money(period_totals['approved'])}</strong></li>
<li><span>Ajustes</span><strong>{money(period_totals['adjustments'])}</strong></li>
<li class="cascade-total"><span>Saldo final</span><strong>{money(period_totals['closing'])}</strong></li>
</ol></section>'''
        headers = ''.join(f'<th scope="col">{label}</th>' for label in column_names)
        body = ''.join(f'<tr><th scope="row">{escape(row["name"])} <small>#{row["id"]}</small></th>' +
                       ''.join(f'<td>{money(row[key])}</td>' for key in columns) + '</tr>' for row in rows)
        totals = ''.join(f'<td>{money(sum(row[key] for row in rows))}</td>' for key in columns)
        table = f'''<div class="card closing-table" tabindex="0" role="region" aria-label="Tabela de fechamento">
<table><caption>Movimentações de {display_date(first.isoformat())} a {display_date(last.isoformat())}</caption>
<thead><tr><th scope="col">Colaborador</th>{headers}</tr></thead><tbody>{body}</tbody>
<tfoot><tr><th scope="row">Total</th>{totals}</tr></tfoot></table></div>'''
        note = '<p class="closing-note">O relatório usa a data de movimentação no extrato em São Paulo. Despesas pendentes aparecem na carteira.</p>'
        return self.page('Fechamento por período', periods + cascade + note + table, user)

    def read_form(self):
        from email import policy
        from email.parser import BytesParser
        length = int(self.headers.get('Content-Length', '0'))
        kind = self.headers.get('Content-Type', '')
        encoded = kind == 'application/x-www-form-urlencoded'
        multipart = kind.startswith('multipart/form-data;') and self.path == '/expense'
        if not (encoded or multipart):
            raise ValueError('Formato de envio inválido.')
        limit = 5_300_000 if multipart else 8192
        if not 0 < length <= limit:
            raise ValueError('Envio vazio ou acima do limite.')
        data = self.rfile.read(length)
        if encoded:
            return {key: values[0] for key, values in parse_qs(data.decode(), keep_blank_values=True, max_num_fields=20).items()}
        if multipart:
            message = BytesParser(policy=policy.default).parsebytes(b'Content-Type: ' + kind.encode('ascii') + b'\r\n\r\n' + data)
            fields = {}
            for part in message.iter_parts():
                name = part.get_param('name', header='content-disposition')
                payload = part.get_payload(decode=True)
                if name in fields or not name or len(fields) >= 20 or payload is None:
                    raise ValueError('Formulário inválido.')
                # O formulário de despesa usa hoje 12 campos; o limite 20 deixa folga
                # para campos futuros sem aceitar envios fora do padrão.
                if name in ('attachment', 'camera_attachment'):
                    fields[name] = payload
                elif len(payload) <= 2048:
                    fields[name] = payload.decode('utf-8')
                else:
                    raise ValueError('Campo acima do limite.')
            return fields
        raise ValueError('Formato de envio inválido.')

    def do_POST(self):
        user = None
        fields = {}
        path = self.path
        review = re.fullmatch(r'/review/([0-9]{1,18})/(approve|reject|reverse)', path)
        triage = re.fullmatch(r'/review/([0-9]{1,18})/triage', path)
        edit = re.fullmatch(r'/expenses/([0-9]{1,18})/edit', path)
        reversal = re.fullmatch(r'/reversal/([0-9]{1,18})', path)
        # Os endpoints de I2/I3 respondem JSON quando o cliente pede
        # (fetch do kanban/edição inline); o envio por formulário segue o
        # fluxo normal de redirecionamento com aviso.
        json_response = bool(triage or edit) and 'application/json' in self.headers.get('Accept', '')
        try:
            expected_origin = self.server.origins.get(self.headers.get('Host'))
            origin = self.headers.get('Origin')
            if expected_origin is None or origin not in (None, 'null', expected_origin) or self.headers.get('Sec-Fetch-Site') == 'cross-site':
                log.warning('Origem recusada: host=%s origin=%s sec_fetch_site=%s', self.headers.get('Host'), origin, self.headers.get('Sec-Fetch-Site'))
                if json_response:
                    return self.serve(403, json.dumps({'status': 'error', 'error': 'Origem recusada.'}, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
                return self.page('Acesso recusado', '<p>Reabra a página do aplicativo no navegador e tente novamente.</p><a href="/">Voltar</a>', status=403)
            write_endpoint = path in ('/expense', '/credit', '/credit/confirm', '/credit/edit') or bool(review or triage or edit or reversal)
            if write_endpoint:
                write_lock = getattr(self.server, 'write_lock', None)
                if write_lock is not None:
                    now = time.monotonic()
                    key = self.client_address[0]
                    with write_lock:
                        attempts = self.server.write_attempts
                        attempts.setdefault(key, []).append(now)
                        attempts[key] = [t for t in attempts[key] if now - t < 60]
                        if len(attempts[key]) > 30:
                            log.warning('Rate limite excedido para escrita: ip=%s', key)
                            if json_response:
                                return self.serve(429, json.dumps({'status': 'error', 'error': 'Muitas tentativas. Aguarde um momento e tente novamente.'}, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
                            return self.page('Muitas tentativas', '<p>Aguarde um momento e tente novamente.</p><a href="/">Voltar</a>', status=429)
            with database() as db:
                user = self.session(db)
                finance_action = triage or edit or review or reversal or path in ('/credit', '/credit/confirm', '/credit/edit')
                if not finance_action and path not in ('/login', '/login/mfa', '/logout', '/expense', '/account/password', '/account/mfa/setup'):
                    return self.page('Página indisponível','<a href="/">Voltar</a>',user,404)
                if path not in ('/login', '/login/mfa') and not user:
                    if json_response:
                        return self.serve(401, json.dumps({'status': 'error', 'error': 'Sessão expirada.'}, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
                    return self.page('Sessão expirada','<a href="/">Entrar</a>',status=401)
                fields = self.read_form()
                if path in ('/login', '/login/mfa'):
                    cookie = re.search(r'(?:^|;\s*)newtech_login=([a-f0-9]{64})(?:;|$)', self.headers.get('Cookie', ''))
                    challenge = fields.get('login_csrf', '')
                    if not cookie or not hmac.compare_digest(cookie[1].encode(), challenge.encode()):
                        return self.page('Formulário de login expirado', '<a href="/">Reabrir o formulário</a>', status=403)
                    if path == '/login':
                        return self.login(db, fields, user)
                    return self.verify_mfa(db, fields)
                csrf = fields.get('csrf', '')
                if not isinstance(csrf, str) or not hmac.compare_digest(csrf.encode(), user['csrf'].encode()):
                    if json_response:
                        return self.serve(403, json.dumps({'status': 'error', 'error': 'Acesso recusado.'}, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
                    return self.page('Acesso recusado','<a href="/">Voltar</a>',user,403)
                if path == '/logout':
                    db.execute('DELETE FROM sessions WHERE token=?', (user['token'],))
                    return self.redirect(cookie=EXPIRED_SESSION_COOKIE)
                if user['admin'] and not user['mfa_enabled'] and path != '/account/mfa/setup':
                    return self.redirect('/account/mfa/setup')
                if path == '/account/password':
                    return self.change_own_password(db, user, fields)
                if path == '/account/mfa/setup':
                    if not user['admin']:
                        return self.page('Acesso recusado', '<a href="/">Voltar</a>', user, 403)
                    return self.confirm_mfa_setup(db, user, fields)
                if bool(user['admin']) != bool(finance_action):
                    if json_response:
                        return self.serve(403, json.dumps({'status': 'error', 'error': 'Acesso recusado.'}, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
                    return self.page('Acesso recusado','<a href="/">Voltar</a>',user,403)
                original_id = None
                return_to = expense_return_url(fields.get('return_to', ''), user) if review else '/expenses'
                try:
                    if path in ('/credit/confirm', '/credit/edit'):
                        return self.credit_page(db, user, fields, editing=path == '/credit/edit')
                    receipt = None
                    if path == '/expense':
                        original_id = original_expense_id(fields)
                        camera = fields.get('camera_attachment')
                        if camera:
                            if fields.get('attachment'):
                                raise FormError('Selecione apenas um comprovante.', 'attachment')
                            fields['attachment'] = camera
                        try:
                            receipt = prepare_receipt(fields.get('attachment'))
                        except ValueError as exc:
                            raise FormError(str(exc), 'attachment') from exc
                    db.execute('BEGIN IMMEDIATE')
                    if not self.session(db):
                        db.rollback()
                        if json_response:
                            return self.serve(401, json.dumps({'status': 'error', 'error': 'Sessão expirada.'}, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
                        return self.page('Sessão expirada', '<a href="/">Entrar novamente</a>', status=401)
                    if triage:
                        outcome = self.triage_expense(db, user, int(triage[1]), fields)
                        if json_response:
                            return self.serve(200, json.dumps(outcome, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
                        result = 'triaged' if outcome['changed'] and outcome['triaged'] else ('untriaged' if outcome['changed'] else 'unchanged')
                    elif edit:
                        outcome = self.edit_expense(db, user, int(edit[1]), fields)
                        if json_response:
                            return self.serve(200, json.dumps(outcome, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
                        result = 'edited' if outcome['changed'] else 'unchanged'
                    elif path == '/credit':
                        self.credit(db, user, fields)
                        result = 'credited'
                    elif path == '/expense':
                        expense_id = self.expense(db, user, fields, receipt, original_id=original_id)
                        result = 'resubmitted' if original_id else 'submitted'
                    elif review:
                        if review[2] == 'reverse':
                            self.reverse_expense(db, user, int(review[1]), fields)
                            result = 'expense_reversed'
                        else:
                            outcome = self.review(db, user, int(review[1]), review[2], fields)
                            result = {'approved': 'approved', 'first_approval': 'first_approved',
                                      'rejected': 'rejected'}[outcome]
                    else:
                        self.reverse_credit(db, user, int(reversal[1]), fields)
                        result = 'reversed'
                    notice_token = secrets.token_hex(16)
                    db.execute('''
                        INSERT INTO operation_notices(session_token,notice_token,result) VALUES(?,?,?)
                        ON CONFLICT(session_token) DO UPDATE SET notice_token=excluded.notice_token,result=excluded.result
                    ''', (user['token'], notice_token, result))
                except FormError as exc:
                    db.rollback()
                    status = 404 if isinstance(exc, NotFoundError) else (409 if isinstance(exc, Conflict) else 400)
                    if json_response:
                        return self.serve(status, json.dumps({'status': 'error', 'error': str(exc)}, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
                    if triage:
                        if isinstance(exc, NotFoundError):
                            return self.page('Despesa indisponível', '<a href="/review">Voltar à revisão</a>', user, 404)
                        return self.page('Não foi possível concluir', f'<p class="notice">{escape(exc)}</p><a href="/review">Voltar à revisão</a>', user, status)
                    if edit:
                        if isinstance(exc, NotFoundError):
                            return self.page('Despesa indisponível', '<a href="/expenses">Voltar às despesas</a>', user, 404)
                        return self.page('Não foi possível concluir', f'<p class="notice">{escape(exc)}</p><a href="/expenses">Voltar às despesas</a>', user, status)
                    if path == '/expense':
                        original = expense_rows(db, user, item=original_id, limit=1).fetchone() if original_id else None
                        if original_id and (not original or expense_status(original) not in CORRECTABLE_STATES):
                            return self.page('Correção indisponível', '<a href="/expenses">Voltar às despesas</a>', user, 404)
                        if original and original['replacement_id']:
                            content = f'<p class="notice">{escape(exc)}</p><a href="/expenses/{original["replacement_id"]}">Abrir correção já enviada</a>'
                            return self.page('Correção já enviada', content, user, 409)
                        return self.new_expense_page(db, user, fields, exc, status, original=original)
                    if path in ('/credit', '/credit/confirm'):
                        return self.credit_page(db, user, fields, exc)
                    if review:
                        return self.review_page(db, user, int(review[1]), review[2], exc, fields.get('reason', ''),
                                                return_to=return_to)
                    if reversal:
                        return self.reversal_page(db, user, int(reversal[1]), exc, fields.get('reason', ''))
                    raise
            if result == 'credited':
                target = f'/wallets/{int(fields["employee"])}'
            elif result == 'reversed':
                target = '/wallets'
            elif result == 'resubmitted':
                target = f'/expenses/{expense_id}'
            elif review:
                target = return_to
            elif triage:
                target = '/review'
            elif edit:
                target = f'/expenses/{edit[1]}'
            else:
                target = '/expenses'
            separator = '&' if '?' in target else '?'
            return self.redirect(f'{target}{separator}notice={notice_token}#operacao-registrada')
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            message = str(exc) if type(exc) is ValueError and str(exc).endswith('.') else 'Confira os dados e tente novamente.'
            if json_response:
                return self.serve(400, json.dumps({'status': 'error', 'error': message}, ensure_ascii=False).encode(), 'application/json; charset=utf-8')
            return self.page('Não foi possível concluir', f'<p class="notice">{escape(message)}</p><a href="/">Voltar</a>', user, 400)
        except sqlite3.OperationalError as exc:
            if 'locked' in str(exc) or 'busy' in str(exc):
                return self.page('Banco ocupado', '<p>Aguarde alguns segundos e volte para tentar novamente.</p><a href="/">Voltar</a>', user, 503, [('Retry-After', '5')])
            log.exception('Erro inesperado do banco: %s', exc)
            return self.page('Erro interno', '<p>Não foi possível concluir a operação. Tente novamente.</p><p><a href="/">Voltar</a></p>', user, 500)

    def reserve_auth_attempt(self, email):
        import time

        now = time.monotonic()
        keys = (('account', email[:254]), ('source', self.client_address[0]))
        with self.server.login_lock:
            attempts = self.server.login_attempts
            for key, timestamps in list(attempts.items()):
                timestamps[:] = [timestamp for timestamp in timestamps if now - timestamp < 60]
                if not timestamps:
                    del attempts[key]
            if len(attempts.get(keys[0], [])) >= 8 or len(attempts.get(keys[1], [])) >= 80:
                return False
            for key in keys:
                attempts.setdefault(key, []).append(now)
        return True

    def clear_account_attempts(self, email):
        with self.server.login_lock:
            self.server.login_attempts.pop(('account', email[:254]), None)

    def password_page(self, user, error='', status=200):
        notice = f'<p class="notice" role="alert">{escape(error)}</p>' if error else ''
        fields = f'''{notice}<label>Senha atual<input type="password" name="current_password" autocomplete="current-password" required></label>
<label>Nova senha <small>Mínimo de {MIN_PASSWORD_LENGTH} caracteres</small>
<input type="password" name="new_password" autocomplete="new-password" minlength="{MIN_PASSWORD_LENGTH}" required></label>
<label>Confirme a nova senha<input type="password" name="confirmation" autocomplete="new-password" required></label>
<p>Ao salvar, você sairá das sessões abertas desta conta.</p>
<button class="button">Salvar nova senha</button>'''
        form = self.form('/account/password', user, fields)
        return self.page('Alterar senha', self.confirmation_card(form, '/'), user, status)

    def change_own_password(self, db, user, fields):
        new = fields.get('new_password', '')
        try:
            validate_password(new)
        except ValueError as exc:
            return self.password_page(user, str(exc), 400)
        if new != fields.get('confirmation'):
            return self.password_page(user, 'A confirmação da senha está diferente.', 400)
        if not self.reserve_auth_attempt(user['email']):
            return self.password_page(user, 'Aguarde um minuto para tentar novamente.', 429)
        current = fields.get('current_password', '')[:129]
        reference = user['password']
        candidate = password_hash(current, reference.split(':')[0])
        if not hmac.compare_digest(candidate, reference):
            return self.password_page(user, 'A senha atual está incorreta.', 400)

        new_hash = password_hash(new)
        db.execute('BEGIN IMMEDIATE')
        active = self.session(db)
        if not active or active['password'] != reference:
            db.rollback()
            return self.page('Sessão expirada', '<a href="/">Entrar novamente</a>', status=401)
        replace_password(db, user['id'], new_hash)
        db.commit()
        self.clear_account_attempts(user['email'])
        return self.page('Senha atualizada', '<a href="/">Entrar com a nova senha</a>',
                         extra=[('Set-Cookie', EXPIRED_SESSION_COOKIE)])

    def login(self, db, fields, previous_session):
        email = fields.get('email','').strip().lower()
        password = fields.get('password','')[:129]
        if not self.reserve_auth_attempt(email):
            return self.page('Aguarde para tentar novamente','<a href="/">Voltar</a>',status=429)
        row = db.execute('SELECT * FROM users WHERE email=?', (email,)).fetchone()
        reference = row['password'] if row else '0'*32 + ':' + '0'*64
        candidate = password_hash(password, reference.split(':')[0])
        if not (hmac.compare_digest(candidate, reference) and row):
            return self.page('Credenciais inválidas','<a href="/">Tentar novamente</a>',status=401)
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM users WHERE id=? AND password=?', (row['id'], reference)).fetchone():
            db.rollback()
            return self.page('Credenciais inválidas','<a href="/">Tentar novamente</a>',status=401)
        if row['admin'] and row['mfa_enabled']:
            challenge = secrets.token_hex(32)
            db.execute('INSERT INTO mfa_challenges(token,user_id,previous_token,expires) VALUES(?,?,?,unixepoch()+?)',
                       (hashlib.sha256(challenge.encode()).hexdigest(), row['id'],
                        previous_session['token'] if previous_session else None, MFA_CHALLENGE_SECONDS))
            db.commit()
            cookie = f'newtech_mfa={challenge}; Path=/login; HttpOnly; SameSite=Strict; Max-Age={MFA_CHALLENGE_SECONDS}'
            return self.redirect('/login/mfa', cookie=cookie)
        self.clear_account_attempts(email)
        token = create_session(db, row['id'], previous_session['token'] if previous_session else None)
        db.commit()
        return self.redirect(cookie=session_cookie(token))

    def mfa_page(self, db, error='', status=200):
        cookie = re.search(r'(?:^|;\s*)newtech_mfa=([a-f0-9]{64})(?:;|$)', self.headers.get('Cookie', ''))
        challenge = None
        if cookie:
            challenge = db.execute('SELECT 1 FROM mfa_challenges WHERE token=? AND expires>unixepoch()',
                                   (hashlib.sha256(cookie[1].encode()).hexdigest(),)).fetchone()
        if not challenge:
            return self.redirect()
        challenge_token = secrets.token_hex(32)
        notice = f'<p class="notice" role="alert">{escape(error)}</p>' if error else ''
        fields = f'''{notice}<input type="hidden" name="login_csrf" value="{challenge_token}">
<label>Código de verificação<input type="text" name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="12" required></label>
<p>Digite o código de 6 dígitos do aplicativo autenticador ou um código de recuperação.</p>
<button class="button">Verificar <span aria-hidden="true">→</span></button>'''
        cookie_header = ('Set-Cookie', f'newtech_login={challenge_token}; Path=/login; HttpOnly; SameSite=Strict; Max-Age=1800')
        return self.page('Verificação em duas etapas', self.form('/login/mfa', None, fields), status=status, extra=[cookie_header])

    def _find_recovery_code(self, db, user_id, code):
        """Return the stored hash of a matching unused recovery code, else None."""
        normalized = totp.normalize_recovery_code(code)
        if not normalized:
            return None
        for stored in db.execute('SELECT code_hash FROM recovery_codes WHERE user_id=? AND used=0', (user_id,)).fetchall():
            salt = stored['code_hash'].split(':')[0]
            if hmac.compare_digest(password_hash(normalized, salt), stored['code_hash']):
                return stored['code_hash']
        return None

    def verify_mfa(self, db, fields):
        cookie = re.search(r'(?:^|;\s*)newtech_mfa=([a-f0-9]{64})(?:;|$)', self.headers.get('Cookie', ''))
        if not cookie:
            return self.redirect()
        token_hash = hashlib.sha256(cookie[1].encode()).hexdigest()
        challenge = db.execute('''
            SELECT c.*, u.email, u.mfa_secret, u.mfa_last_counter
            FROM mfa_challenges c JOIN users u ON u.id=c.user_id
            WHERE c.token=? AND c.expires>unixepoch()
        ''', (token_hash,)).fetchone()
        if not challenge or not challenge['mfa_secret']:
            return self.page('Verificação expirada', '<a href="/">Entrar novamente</a>', status=401)
        if not self.reserve_auth_attempt(challenge['email']):
            return self.page('Aguarde para tentar novamente', '<a href="/">Voltar</a>', status=429)
        code = (fields.get('code') or '').strip()
        db.execute('BEGIN IMMEDIATE')
        fresh = db.execute('''
            SELECT c.*, u.email, u.mfa_secret, u.mfa_last_counter
            FROM mfa_challenges c JOIN users u ON u.id=c.user_id
            WHERE c.token=? AND c.expires>unixepoch()
        ''', (token_hash,)).fetchone()
        if not fresh or not fresh['mfa_secret']:
            db.rollback()
            return self.page('Verificação expirada', '<a href="/">Entrar novamente</a>', status=401)
        matched = None
        recovery_hash = None
        if re.fullmatch(r'[0-9]{6}', code):
            matched = totp.verify(fresh['mfa_secret'], code)
            if matched is not None and fresh['mfa_last_counter'] is not None and matched <= fresh['mfa_last_counter']:
                matched = None
        if matched is None:
            recovery_hash = self._find_recovery_code(db, fresh['user_id'], code)
        if matched is None and recovery_hash is None:
            db.rollback()
            return self.page('Código inválido', '<p>Confira o código no aplicativo autenticador ou use um código de recuperação.</p><a href="/login/mfa">Tentar novamente</a>', status=401)
        if matched is not None:
            db.execute('UPDATE users SET mfa_last_counter=? WHERE id=?', (matched, fresh['user_id']))
        else:
            db.execute('UPDATE recovery_codes SET used=1 WHERE user_id=? AND code_hash=?', (fresh['user_id'], recovery_hash))
        db.execute('DELETE FROM mfa_challenges WHERE token=?', (token_hash,))
        self.clear_account_attempts(fresh['email'])
        token = create_session(db, fresh['user_id'], fresh['previous_token'])
        db.commit()
        return self.redirect(cookie=session_cookie(token))

    def mfa_setup_page(self, db, user, error='', status=200):
        row = db.execute('SELECT secret FROM mfa_pending WHERE user_id=? AND created_at>unixepoch()-?',
                         (user['id'], MFA_SETUP_SECONDS)).fetchone()
        if row:
            secret = row['secret']
        else:
            secret = totp.generate_secret()
            db.execute('INSERT INTO mfa_pending(user_id,secret,created_at) VALUES(?,?,unixepoch()) '
                       'ON CONFLICT(user_id) DO UPDATE SET secret=excluded.secret,created_at=excluded.created_at',
                       (user['id'], secret))
            db.commit()
        url = totp.otpauth_url(secret, user['email'])
        notice = f'<p class="notice" role="alert">{escape(error)}</p>' if error else ''
        fields = f'''{notice}<p>Ative a verificação em duas etapas para proteger a conta do financeiro. Abra o aplicativo autenticador e cadastre esta conta com o segredo abaixo (ou toque no link).</p>
<p><a href="{escape(url)}">Abrir no aplicativo autenticador</a></p>
<p>Segredo: <code>{escape(secret)}</code></p>
<label>Código de confirmação <small>6 dígitos do aplicativo</small>
<input type="text" name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" required></label>
<p>Depois de ativar, você verá 8 códigos de recuperação. Guarde-os — eles aparecem uma única vez.</p>
<button class="button">Ativar verificação em duas etapas</button>'''
        return self.page('Ativar verificação em duas etapas', self.form('/account/mfa/setup', user, fields), user, status)

    def confirm_mfa_setup(self, db, user, fields):
        if not self.reserve_auth_attempt(user['email']):
            return self.mfa_setup_page(db, user, 'Aguarde um minuto para tentar novamente.', 429)
        row = db.execute('SELECT secret FROM mfa_pending WHERE user_id=? AND created_at>unixepoch()-?',
                         (user['id'], MFA_SETUP_SECONDS)).fetchone()
        if not row:
            return self.mfa_setup_page(db, user, 'O cadastro expirou. Um novo segredo foi gerado — cadastre-o novamente no aplicativo.', 400)
        code = (fields.get('code') or '').strip()
        matched = totp.verify(row['secret'], code)
        if matched is None:
            return self.mfa_setup_page(db, user, 'Código inválido. Confira o código no aplicativo autenticador e tente novamente.', 400)
        codes = totp.generate_recovery_codes()
        db.execute('BEGIN IMMEDIATE')
        fresh = db.execute('SELECT secret FROM mfa_pending WHERE user_id=? AND created_at>unixepoch()-?',
                           (user['id'], MFA_SETUP_SECONDS)).fetchone()
        if not fresh or fresh['secret'] != row['secret']:
            db.rollback()
            return self.mfa_setup_page(db, user, 'O cadastro expirou. Um novo segredo foi gerado — cadastre-o novamente no aplicativo.', 400)
        db.execute('UPDATE users SET mfa_secret=?, mfa_enabled=1, mfa_last_counter=? WHERE id=?',
                   (row['secret'], matched, user['id']))
        db.execute('DELETE FROM mfa_pending WHERE user_id=?', (user['id'],))
        db.execute('DELETE FROM sessions WHERE user_id=? AND token<>?', (user['id'], user['token']))
        db.execute('DELETE FROM recovery_codes WHERE user_id=?', (user['id'],))
        for plain in codes:
            db.execute('INSERT INTO recovery_codes(user_id,code_hash) VALUES(?,?)',
                       (user['id'], password_hash(totp.normalize_recovery_code(plain))))
        db.commit()
        self.clear_account_attempts(user['email'])
        items = ''.join(f'<li><code>{escape(plain)}</code></li>' for plain in codes)
        content = f'''<p class="notice">Verificação em duas etapas ativada. Guarde estes códigos de recuperação — cada um só pode ser usado uma vez, e eles não serão exibidos novamente.</p>
<ul>{items}</ul>
<p>Se perder o acesso ao aplicativo e aos códigos, quem opera o servidor pode executar <code>python -m newtech reset-mfa {escape(user['email'])}</code>.</p>
<a href="/">Voltar à Visão geral</a>'''
        return self.page('Códigos de recuperação', content, user)

    def credit(self, db, user, fields):
        employee = int(fields['employee'])
        note = fields['note'].strip()
        if not 0 < len(note) <= 200 or not db.execute('SELECT 1 FROM users WHERE id=? AND admin=0', (employee,)).fetchone():
            raise FormError('Informe um colaborador e uma referência válida.', 'note')
        cents = amount(fields['amount'])
        key = request_key(user, fields)
        previous = db.execute('SELECT user_id,cents,note FROM ledger WHERE request_key=?', (key,)).fetchone()
        if previous:
            if tuple(previous) != (employee, cents, note):
                raise Conflict('Esse envio já foi usado para outro crédito. Revise o extrato antes de confirmar.')
            return
        db.execute('INSERT INTO ledger(user_id,actor,cents,note,request_key) VALUES(?,?,?,?,?)', (employee,user['id'],cents,note,key))

    def expense(self, db, user, fields, receipt, *, original_id=None):
        key = request_key(user, fields)
        cents = amount(fields['amount'])
        category = fields['category']
        try:
            day = dt.date.fromisoformat(fields['day']).isoformat()
        except ValueError as exc:
            raise FormError('Informe uma data válida.', 'day') from exc
        description = fields['description'].strip()
        if category not in CATEGORIES:
            raise FormError('Selecione uma categoria válida.', 'category')
        if not 0 < len(description) <= 300:
            raise FormError('Informe uma descrição de até 300 caracteres.', 'description')
        plate, odometer, site = validate_category_fields(category, fields)
        attachment, mime, checked = receipt
        digest = hashlib.sha256(fields['attachment']).hexdigest()
        previous = db.execute('''
            SELECT e.category,e.cents,e.day,e.description,e.digest,r.original_id,
                   COALESCE(m.plate,''),m.odometer,COALESCE(m.site,''),e.id
            FROM expenses e LEFT JOIN expense_resubmissions r ON r.replacement_id=e.id
            LEFT JOIN expense_fields m ON m.expense_id=e.id
            WHERE e.user_id=? AND e.request_key=?
        ''', (user['id'], key)).fetchone()
        if previous:
            expected = (category, cents, day, description, digest, original_id, plate, odometer, site)
            if tuple(previous)[:-1] != expected:
                raise Conflict('Esse envio já foi usado para outra despesa. Confira sua lista antes de enviar novamente.')
            return previous['id']
        if original_id:
            original = db.execute('''
                SELECT e.status,r.replacement_id,er.adjustment_id FROM expenses e
                LEFT JOIN expense_resubmissions r ON r.original_id=e.id
                LEFT JOIN expense_reversals er ON er.expense_id=e.id
                WHERE e.id=? AND e.user_id=?
            ''', (original_id, user['id'])).fetchone()
            if not original or expense_status(original) not in CORRECTABLE_STATES:
                raise FormError('A despesa original não está disponível para correção.')
            if original['replacement_id']:
                raise Conflict('A despesa original já tem uma correção enviada.')
        if cents > balances(db, user['id'])[1]:
            raise FormError('Saldo disponível insuficiente.', 'amount')
        cursor = db.execute('INSERT INTO expenses(user_id,category,cents,day,description,attachment,mime,digest,request_key) VALUES(?,?,?,?,?,?,?,?,?)', (user['id'],category,cents,day,description,attachment,mime,digest,key))
        expense_id = cursor.lastrowid
        if plate or site:
            db.execute('INSERT INTO expense_fields(expense_id,plate,odometer,site) VALUES(?,?,?,?)',
                       (expense_id, plate, odometer, site))
        if checked:
            db.execute('INSERT INTO receipt_checks(expense_id) VALUES(?)', (expense_id,))
        if original_id:
            db.execute('INSERT INTO expense_resubmissions(original_id,replacement_id) VALUES(?,?)', (original_id, expense_id))
        return expense_id

    def review(self, db, user, expense_id, decision, fields):
        expense = db.execute('SELECT id,user_id,category,cents,status,reason FROM expenses WHERE id=?', (expense_id,)).fetchone()
        if not expense:
            raise FormError('Despesa indisponível.')
        if db.execute('SELECT 1 FROM expense_reversals WHERE expense_id=?', (expense_id,)).fetchone():
            raise Conflict('A despesa já foi estornada.')
        status = 'Aprovada' if decision == 'approve' else 'Reprovada'
        reason = fields.get('reason', '').strip()
        if expense['status'] != 'Pendente':
            if expense['status'] != status or (decision == 'reject' and reason != expense['reason']):
                raise Conflict('A despesa já possui uma decisão registrada.')
            return 'approved' if decision == 'approve' else 'rejected'
        if decision == 'reject' and not 0 < len(reason) <= 300:
            raise FormError('Informe a justificativa da reprovação.', 'reason')
        if decision == 'approve' and not db.execute('SELECT 1 FROM receipt_checks WHERE expense_id=?', (expense_id,)).fetchone():
            raise Conflict('O comprovante deve ser verificado antes da aprovação.')
        if decision == 'approve' and record_first_approval(db, user, expense):
            return 'first_approval'
        db.execute('UPDATE expenses SET status=?,triaged=0,reviewer=?,reason=?,reviewed_at=CURRENT_TIMESTAMP WHERE id=?', (status,user['id'],reason if decision=='reject' else None, expense['id']))
        if decision=='approve':
            db.execute('INSERT INTO ledger(user_id,actor,cents,expense,note) VALUES(?,?,?,?,?)', (expense['user_id'],user['id'],-expense['cents'],expense['id'],f"Despesa #{expense['id']} · {expense['category']}"))
        if decision == 'reject':
            db.execute('DELETE FROM expense_approvals WHERE expense_id=?', (expense_id,))
        return 'approved' if decision == 'approve' else 'rejected'

    def triage_expense(self, db, user, expense_id, fields):
        # I2: marca a despesa como Em análise (ou devolve para Recebidas).
        # Não decide nada — a decisão continua no fluxo de aprovar/reprovar.
        expense = db.execute('SELECT id,status,triaged FROM expenses WHERE id=?', (expense_id,)).fetchone()
        if not expense:
            raise NotFoundError('Despesa indisponível.')
        target = fields.get('target', '')
        if target not in ('received', 'analysis'):
            raise FormError('Informe a coluna de destino (Recebidas ou Em análise).')
        if expense['status'] != 'Pendente':
            raise Conflict('Somente despesas pendentes podem ser movidas na revisão.')
        triaged = 1 if target == 'analysis' else 0
        if expense['triaged'] == triaged:
            return {'status': 'ok', 'expense_id': expense_id, 'triaged': bool(triaged),
                    'column': target, 'changed': False}
        db.execute('UPDATE expenses SET triaged=? WHERE id=?', (triaged, expense_id))
        log_access(db, user, 'expense_triage', 'expense', expense_id)
        return {'status': 'ok', 'expense_id': expense_id, 'triaged': bool(triaged),
                'column': target, 'changed': True}

    def edit_expense(self, db, user, expense_id, fields):
        # I3: edição inline de valor e categoria, só pelo financeiro e só para
        # despesas pendentes. A reserva da carteira é derivada (balances()), por
        # isso o novo valor já vale na próxima leitura — sem ajuste manual.
        row = expense_rows(db, user, item=expense_id, limit=1).fetchone()
        if not row:
            raise NotFoundError('Despesa indisponível.')
        if expense_status(row) != 'Pendente':
            raise Conflict('Somente despesas pendentes podem ser editadas.')
        if 'amount' not in fields and 'category' not in fields:
            raise FormError('Informe o valor ou a categoria para editar.')
        new_cents = row['cents']
        new_category = row['category']
        if fields.get('amount', '') != '':
            new_cents = amount(fields['amount'])
        if fields.get('category', '') != '':
            new_category = fields['category'].strip()
            if new_category not in CATEGORIES:
                raise FormError('Selecione uma categoria válida.', 'category')
        if new_cents == row['cents'] and new_category == row['category']:
            return {'status': 'ok', 'expense_id': expense_id, 'cents': row['cents'],
                    'value': money(row['cents']), 'category': row['category'], 'changed': False}
        plate, odometer, site = resolve_category_fields(row, new_category, fields)
        db.execute('UPDATE expenses SET cents=?, category=? WHERE id=?', (new_cents, new_category, expense_id))
        db.execute('''INSERT INTO expense_fields(expense_id,plate,odometer,site) VALUES(?,?,?,?)
                      ON CONFLICT(expense_id) DO UPDATE SET plate=excluded.plate,odometer=excluded.odometer,site=excluded.site''',
                   (expense_id, plate, odometer, site))
        db.execute('''INSERT INTO expense_edits(expense_id,actor,old_cents,new_cents,old_category,new_category)
                      VALUES(?,?,?,?,?,?)''', (expense_id, user['id'], row['cents'], new_cents, row['category'], new_category))
        log_access(db, user, 'expense_edit', 'expense', expense_id)
        return {'status': 'ok', 'expense_id': expense_id, 'cents': new_cents,
                'value': money(new_cents), 'category': new_category, 'changed': True}

    def reverse_expense(self, db, user, expense_id, fields):
        original = db.execute('''
            SELECT l.user_id,l.cents FROM ledger l JOIN expenses e ON e.id=l.expense
            WHERE e.id=? AND e.status='Aprovada' AND l.cents<0
        ''', (expense_id,)).fetchone()
        if not original:
            raise Conflict('Somente despesas aprovadas com débito registrado podem ser estornadas.')
        reason = fields.get('reason', '').strip()
        if not 0 < len(reason) <= 300:
            raise FormError('Informe o motivo do estorno.', 'reason')
        previous = db.execute('SELECT reason FROM expense_reversals WHERE expense_id=?', (expense_id,)).fetchone()
        if previous:
            if previous['reason'] != reason:
                raise Conflict('A despesa já foi estornada por outro motivo.')
            return
        cursor = db.execute('INSERT INTO ledger(user_id,actor,cents,note) VALUES(?,?,?,?)',
                            (original['user_id'], user['id'], -original['cents'], f'Estorno da despesa #{expense_id}: {reason}'))
        db.execute('INSERT INTO expense_reversals(expense_id,adjustment_id,reason) VALUES(?,?,?)',
                   (expense_id, cursor.lastrowid, reason))

    def reverse_credit(self, db, user, credit_id, fields):
        original = db.execute('''
            SELECT user_id,cents FROM ledger WHERE id=? AND cents>0 AND expense IS NULL
            AND NOT EXISTS (SELECT 1 FROM expense_reversals er WHERE er.adjustment_id=ledger.id)
        ''', (credit_id,)).fetchone()
        if not original:
            raise FormError('Crédito indisponível.')
        reason = fields.get('reason', '').strip()
        if not 0 < len(reason) <= 250:
            raise FormError('Informe o motivo do estorno.', 'reason')
        prefix = f'Estorno do crédito #{credit_id}: '
        previous = db.execute('SELECT l.note FROM credit_reversals r JOIN ledger l ON l.id=r.adjustment_id WHERE r.original_id=?', (credit_id,)).fetchone()
        if previous:
            if previous['note'] != prefix + reason:
                raise Conflict('O crédito já foi estornado com outro motivo.')
            return
        if original['cents'] > balances(db, original['user_id'])[1]:
            raise FormError('O saldo disponível não cobre o estorno integral deste crédito.')
        cursor = db.execute('INSERT INTO ledger(user_id,actor,cents,note) VALUES(?,?,?,?)',
                            (original['user_id'], user['id'], -original['cents'], prefix + reason))
        db.execute('INSERT INTO credit_reversals(original_id,adjustment_id) VALUES(?,?)',
                   (credit_id, cursor.lastrowid))

def request_field():
    return f'<input type="hidden" name="request_key" value="{secrets.token_hex(16)}">'

def request_key(user, fields):
    key = fields['request_key']
    if not re.fullmatch(r'[a-f0-9]{32}', key):
        raise ValueError('Identificador do envio inválido.')
    return f'{user["id"]}:{key}'


def verify_stored_receipt(expense_id):
    with database() as db:
        receipt = db.execute('''
            SELECT e.attachment,e.digest,c.expense_id IS NOT NULL AS checked
            FROM expenses e LEFT JOIN receipt_checks c ON c.expense_id=e.id WHERE e.id=?
        ''', (expense_id,)).fetchone()
    if not receipt:
        raise ValueError('Despesa indisponível.')
    if receipt['checked']:
        return
    attachment, mime, checked = prepare_receipt(receipt['attachment'])
    if mime == PDF_MIME and not checked:
        verify_pdf(attachment)
    with database() as db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT 1 FROM receipt_checks WHERE expense_id=?', (expense_id,)).fetchone():
            return
        saved = db.execute('UPDATE expenses SET attachment=?,mime=? WHERE id=? AND digest=?',
                           (attachment, mime, expense_id, receipt['digest']))
        if saved.rowcount != 1:
            raise ValueError('O comprovante foi alterado. Execute a verificação novamente.')
        db.execute('INSERT INTO receipt_checks(expense_id) VALUES(?)', (expense_id,))


def copy_database(source, destination):
    source, destination = source.resolve(strict=True), destination.resolve()
    if source == destination:
        raise ValueError('A origem e o destino do backup devem ser diferentes.')
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    file_descriptor, temporary = tempfile.mkstemp(prefix='.newtech-copy-', dir=destination.parent)
    os.close(file_descriptor)
    staging = Path(temporary)
    try:
        with contextlib.closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as current:
            with contextlib.closing(sqlite3.connect(staging)) as copy:
                current.backup(copy)
                if copy.execute('PRAGMA integrity_check').fetchall() != [('ok',)] or copy.execute('PRAGMA foreign_key_check').fetchone():
                    raise ValueError('A cópia do banco falhou na checagem de integridade.')
                tables = {row[0] for row in copy.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {'ledger', 'expenses', 'users', 'sessions'} <= tables:
                    raise ValueError('O arquivo de origem não é um banco do NewTech.')
                copy.execute('PRAGMA foreign_keys=ON')
                with copy:
                    copy.execute('DELETE FROM sessions')
        # Publish atomically after validation, without replacing an existing destination.
        if os.name == 'nt':
            try:
                staging.rename(destination)
            except OSError:
                if destination.exists():
                    raise FileExistsError(destination)
                raise
        else:
            os.link(staging, destination)
    finally:
        staging.unlink(missing_ok=True)


@contextlib.contextmanager
def reserve_legacy_port(port=DEFAULT_PORT):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as guard:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            guard.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            guard.bind(('127.0.0.1', port))
        except OSError as exc:
            if exc.errno in (errno.EADDRINUSE, errno.EACCES, 10013, 10048):
                raise ValueError(f'Não foi possível reservar a porta {port}. Pare o servidor local com Ctrl+C antes de migrar o banco.') from exc
            raise
        yield


def log_password_change(email, result):
    import getpass

    try:
        operator = getpass.getuser()
    except (KeyError, OSError):
        operator = 'desconhecido'
    log.warning('change-password operador=%s conta=%s resultado=%s', operator, email, result)


def confirm_account_action(parser, email, description):
    """Pede que o operador digite o e-mail da conta e registra cada desfecho no log.

    Mesmo padrão do `change-password` (lote 1): a confirmação digitada e o registro
    com operador do SO + conta + resultado são a única barreira do comando — quem
    tem o shell ainda consegue executar, mas fica registrado.
    """
    import getpass

    operator = getpass.getuser()
    try:
        typed = input(f'{description} da conta {email}. Digite o e-mail da conta para confirmar: ').strip().lower()
    except (KeyboardInterrupt, EOFError):
        log.warning('Operação cancelada: conta=%s operador=%s', email, operator)
        parser.exit(1, '\nOperação cancelada.\n')
    if typed != email:
        log.warning('Confirmação divergente: conta=%s operador=%s', email, operator)
        parser.error('A confirmação não confere com o e-mail da conta.')
    return operator


def read_new_password(parser, prompt, cancelled):
    import getpass

    try:
        password = getpass.getpass(f'{prompt} (mínimo {MIN_PASSWORD_LENGTH} caracteres): ')
        confirmation = getpass.getpass('Confirme a senha: ')
    except (KeyboardInterrupt, EOFError):
        parser.exit(1, f'\n{cancelled}\n')
    try:
        validate_password(password)
    except ValueError as exc:
        parser.error(str(exc))
    if password != confirmation:
        parser.error('A confirmação da senha está diferente.')
    return password


def local_addresses():
    """Endereços IPv4 da máquina para aceitar Host quando o servidor escuta em todas as interfaces.

    A descoberta é melhor esforço: se nenhum endereço for encontrado (ex.: rede
    restrita), a lista fica vazia e o acesso continua só em loopback.
    """
    addresses = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(('10.255.255.255', 1))
            addresses.add(probe.getsockname()[0])
    except OSError:
        pass
    try:
        addresses.add(socket.gethostbyname(socket.gethostname()))
    except OSError:
        pass
    try:
        for family, _, _, _, sockaddr in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if family == socket.AF_INET:
                addresses.add(sockaddr[0])
    except OSError:
        pass
    return sorted(address for address in addresses if not address.startswith('127.'))


def allowed_origins(host, port):
    """Origens HTTP aceitas para o endereço configurado em --host (e somente ele).

    O padrão é local (127.0.0.1/localhost). Com --host 0.0.0.0, aceita também os
    endereços de rede local da máquina; com um IP específico, aceita só ele.
    """
    if host in ('127.0.0.1', 'localhost'):
        addresses = ('127.0.0.1', 'localhost')
    elif host == ALL_INTERFACES:
        addresses = ('127.0.0.1', 'localhost', *local_addresses())
    else:
        addresses = (host,)
    return {f'{address}:{port}': f'http://{address}:{port}' for address in addresses}


def main():
    import threading
    load_dotenv()
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='command', required=True)
    serve = commands.add_parser('serve')
    serve.add_argument('--port', type=int, default=DEFAULT_PORT)
    serve.add_argument('--host', default='127.0.0.1',
                       help='endereço de escuta (padrão 127.0.0.1, só local; 0.0.0.0 libera a rede local)')
    add = commands.add_parser('add-user')
    add.add_argument('role', choices=['admin','employee'])
    add.add_argument('email')
    add.add_argument('name')
    password_command = commands.add_parser('change-password', help='trocar a senha e encerrar as sessões da conta')
    password_command.add_argument('email')
    reset_mfa = commands.add_parser('reset-mfa', help='desativar a verificação em duas etapas de uma conta')
    reset_mfa.add_argument('email')
    verify = commands.add_parser('verify-receipt', help='verificar e liberar um comprovante')
    verify.add_argument('expense_id', type=int)
    backup = commands.add_parser('backup', help='criar uma cópia verificada do banco atual')
    backup.add_argument('destination', type=Path)
    restore = commands.add_parser('restore', help='restaurar um backup em um arquivo novo')
    restore.add_argument('source', type=Path)
    restore.add_argument('destination', type=Path)
    commands.add_parser('migrate-local', help='copiar o banco do projeto para o perfil local')
    args = parser.parse_args()
    if args.command == 'serve' and args.host != 'localhost':
        try:
            ipaddress.ip_address(args.host)
        except ValueError:
            parser.error('Informe um endereço IP válido em --host (ex.: 127.0.0.1 ou 0.0.0.0).')
    if args.command in ('backup', 'restore', 'migrate-local'):
        if args.command == 'migrate-local' and 'NEWTECH_DATABASE' in os.environ:
            parser.error('Remova NEWTECH_DATABASE para migrar o banco padrão do projeto.')
        try:
            if args.command == 'migrate-local':
                source, destination = LEGACY_DB, PRIVATE_DB
                with reserve_legacy_port():
                    copy_database(source, destination)
            elif args.command == 'backup':
                source, destination = DB, args.destination
                copy_database(source, destination)
            else:
                source, destination = args.source, args.destination
                copy_database(source, destination)
        except FileExistsError:
            parser.error('O arquivo de destino já existe. Escolha um destino novo.')
        except (OSError, sqlite3.Error, ValueError) as exc:
            parser.error(str(exc))
        print(f'Cópia verificada em {destination.resolve()}')
        if args.command == 'migrate-local':
            print(f'O banco original permanece em {source.resolve()}. O próximo início usa a cópia do perfil local.')
        return
    DB.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with database() as db:
        db.executescript(SCHEMA)
        ensure_mfa_columns(db)
        if args.command == 'add-user':
            password = read_new_password(parser, 'Senha', 'Cadastro cancelado.')
            try:
                db.execute('INSERT INTO users(email,name,password,admin) VALUES(?,?,?,?)', (args.email.strip().lower(),args.name.strip(),password_hash(password),int(args.role=='admin')))
            except sqlite3.IntegrityError:
                parser.error('E-mail já cadastrado.')
            return
        if args.command == 'change-password':
            email = args.email.strip().lower()
            user = db.execute('SELECT id FROM users WHERE email=?', (email,)).fetchone()
            if not user:
                log_password_change(email, 'conta-inexistente')
                parser.error('Conta não cadastrada.')
            try:
                typed = input('Para confirmar a troca, digite o e-mail da conta: ').strip().lower()
            except (KeyboardInterrupt, EOFError, OSError):
                log_password_change(email, 'cancelada')
                parser.exit(1, '\nTroca de senha cancelada.\n')
            if typed != email:
                log_password_change(email, 'confirmacao-divergente')
                parser.error('A confirmação não confere com o e-mail da conta. Troca cancelada.')
            password = read_new_password(parser, 'Nova senha', 'Troca de senha cancelada.')
            new_hash = password_hash(password)
            with db:
                replace_password(db, user['id'], new_hash)
            log_password_change(email, 'concluida')
            print('Senha atualizada. Entre novamente com a nova senha.')
            return
        if args.command == 'reset-mfa':
            email = args.email.strip().lower()
            user = db.execute('SELECT id,admin,mfa_enabled FROM users WHERE email=?', (email,)).fetchone()
            if not user:
                import getpass
                log.warning('reset-mfa recusado: conta inexistente conta=%s operador=%s', email, getpass.getuser())
                parser.error('Conta não cadastrada.')
            operator = confirm_account_action(parser, email, 'Desativar a verificação em duas etapas')
            was_enabled = bool(user['mfa_enabled'])
            with db:
                db.execute('UPDATE users SET mfa_secret=NULL, mfa_enabled=0, mfa_last_counter=NULL WHERE id=?', (user['id'],))
                db.execute('DELETE FROM mfa_pending WHERE user_id=?', (user['id'],))
                db.execute('DELETE FROM mfa_challenges WHERE user_id=?', (user['id'],))
                db.execute('DELETE FROM recovery_codes WHERE user_id=?', (user['id'],))
                db.execute('DELETE FROM sessions WHERE user_id=?', (user['id'],))
            log.warning('reset-mfa concluído: conta=%s operador=%s mfa_ativo=%s', email, operator, was_enabled)
            if was_enabled:
                print('Verificação em duas etapas desativada. A conta precisará cadastrar novamente no próximo login.')
            else:
                print('A conta não tinha verificação em duas etapas ativa.')
            return
    if args.command == 'verify-receipt':
        if not 1 <= args.expense_id < 10**18:
            parser.error('Informe um número de despesa válido.')
        try:
            verify_stored_receipt(args.expense_id)
        except (ValueError, OSError, ImportError) as exc:
            parser.error(str(exc))
        print(f'Comprovante #{args.expense_id} liberado.')
        return
    bind = '127.0.0.1' if args.host == 'localhost' else args.host
    server = ThreadingHTTPServer((bind, args.port), App)  # noqa: S104 -- escuta em 0.0.0.0 só com --host explícito
    server.origins = allowed_origins(args.host, server.server_port)
    if args.host == ALL_INTERFACES and len(server.origins) == 2:
        print('Aviso: nenhum endereço de rede local detectado; o acesso continua só em 127.0.0.1.')
    server.login_lock = threading.Lock()
    server.login_attempts = {}
    server.write_lock = threading.Lock()
    server.write_attempts = {}
    if DB == LEGACY_DB:
        print('Banco na pasta do projeto. Para migrar, pare o servidor e execute python app.py migrate-local.')
    print(next(iter(server.origins.values())), flush=True)
    with server:
        server.serve_forever()

if __name__ == '__main__':
    main()
