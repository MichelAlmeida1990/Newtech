import concurrent.futures
from contextlib import closing
from contextlib import redirect_stderr
from contextlib import redirect_stdout
import csv
import datetime as dt
import http.client
import io
import json
from pathlib import Path
import re
import socket
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import NameObject, TextStringObject

from newtech import app, totp
from newtech.receipts import check_pdf_structure
from newtech.reporting import closing_period, closing_rows, operational_date

MFA_TEST_SECRET = 'JBSWY3DPEHPK3PXP'  # noqa: S105 — segredo de teste (base32 de "Hello!"), não é senha


class MigrationGuardTest(unittest.TestCase):
    def test_reserves_an_available_port_and_reports_an_occupied_one(self):
        with socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            server.listen()
            port = server.getsockname()[1]
            with self.assertRaisesRegex(ValueError, 'Pare o servidor'):
                with app.reserve_legacy_port(port):
                    self.fail('Porta ocupada foi aceita')
        with app.reserve_legacy_port(port):
            with socket.socket() as next_server, self.assertRaises(OSError):
                next_server.bind(('127.0.0.1', port))

class Client:
    def __init__(self, server):
        self.server = server
        self.cookies = {}
        self.csrf = ''

    def request(self, path, fields=None, attachment=None, origin=None, accept=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        headers = {'Cookie': '; '.join(f'{key}={value}' for key, value in self.cookies.items())}
        if accept is not None:
            headers['Accept'] = accept
        data = None
        if fields is not None:
            headers['Origin'] = origin or f'http://127.0.0.1:{self.server.server_port}'
            if attachment is None:
                headers['Content-Type'] = 'application/x-www-form-urlencoded'
                data = urlencode(fields).encode()
            else:
                boundary = 'newtech-test-boundary'
                headers['Content-Type'] = f'multipart/form-data; boundary={boundary}'
                data = b''.join(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
                                for key, value in fields.items())
                data += (f'--{boundary}\r\nContent-Disposition: form-data; name="attachment"; filename="receipt"\r\n\r\n'.encode()
                         + attachment + f'\r\n--{boundary}--\r\n'.encode())
        try:
            connection.request('GET' if fields is None else 'POST', path, data, headers)
            response = connection.getresponse()
            body = response.read()
            cookie = response.getheader('Set-Cookie')
            if cookie:
                name, value = cookie.split(';')[0].split('=', 1)
                self.cookies[name] = value
            return response.status, body, response.getheader('Location')
        finally:
            connection.close()

    def login_status(self, email, password):
        _, body, _ = self.request('/')
        challenge = re.search(rb'name="login_csrf" value="([a-f0-9]+)"', body)[1].decode()
        status, _, _ = self.request('/login', {'email': email, 'password': password, 'login_csrf': challenge})
        return status

    def login(self, email, mfa_secret=None):
        status = self.login_status(email, 'test-password')
        if status != 303:
            raise AssertionError(f'Login failed: {status}')
        status, body, location = self.request('/login/mfa')
        if status == 200:
            if mfa_secret is None:
                raise AssertionError('Second factor required but no secret given')
            challenge = re.search(rb'name="login_csrf" value="([a-f0-9]+)"', body)[1].decode()
            for step in (totp.counter(), totp.counter() + 1):
                code = totp.code_at(mfa_secret, step)
                status, _, _ = self.request('/login/mfa', {'code': code, 'login_csrf': challenge})
                if status == 303:
                    break
            if status != 303:
                raise AssertionError(f'MFA failed: {status}')
            _, body, _ = self.request('/')
        elif status == 303 and location == '/account/mfa/setup':
            _, body, _ = self.request('/account/mfa/setup')
        elif status == 303:
            _, body, _ = self.request('/')
        else:
            raise AssertionError(f'Unexpected login step: {status}')
        self.csrf = re.search(rb'name="csrf" value="([a-f0-9]+)"', body)[1].decode()

class AppTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        previous = app.DB
        self.addCleanup(setattr, app, 'DB', previous)
        app.DB = Path(self.folder.name) / 'test.sqlite3'
        with app.database() as db:
            db.executescript(app.SCHEMA)
            password = app.password_hash('test-password')
            db.executemany('INSERT INTO users(email,name,password,admin) VALUES(?,?,?,?)', [
                ('fin@test.local', 'Financeiro', password, 1),
                ('field@test.local', 'Colaborador', password, 0),
                ('other@test.local', '=Nome de teste', password, 0),
            ])
            db.execute("UPDATE users SET mfa_secret=?, mfa_enabled=1 WHERE email='fin@test.local'", (MFA_TEST_SECRET,))
        self.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.App)
        self.addCleanup(self.server.server_close)
        host = f'127.0.0.1:{self.server.server_port}'
        self.server.origins = {host: 'http://' + host}
        self.server.login_lock = threading.Lock()
        self.server.login_attempts = {}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.admin, self.employee = Client(self.server), Client(self.server)
        self.admin.login('fin@test.local', MFA_TEST_SECRET)
        self.employee.login('field@test.local')
    def credit(self, cents='500', key='a'):
        fields = dict(csrf=self.admin.csrf, employee=2, amount=cents, note='Visita técnica', request_key=key*32)
        status, page, _ = self.admin.request('/credit/confirm', fields)
        self.assertEqual(status, 200)
        self.assertIn(b'Confirmar cr', page)
        with app.database() as db:
            self.assertIsNone(db.execute('SELECT id FROM ledger WHERE request_key=?', (f'1:{key*32}',)).fetchone())
        status, _, location = self.admin.request('/credit', fields)
        self.assertEqual(status, 303)
        self.assertIn(b'Adiantamento registrado', self.admin.request(location.split('#')[0])[1])
        return fields

    @staticmethod
    def image():
        png = io.BytesIO()
        Image.new('RGB', (20, 20), 'white').save(png, 'PNG')
        return png.getvalue()
    def submit(self, value='120', key='b', attachment=None, *, original=None, client=None, **extra):
        client = client or self.employee
        fields = dict(csrf=client.csrf, request_key=key*32, amount=value,
                      category='Pedágio', day='2026-11-26', description='Visita técnica')
        if original is not None:
            fields['original'] = original
        return client.request('/expense', {**fields, **extra}, self.image() if attachment is None else attachment)
    def balances(self):
        with app.database() as db:
            return app.balances(db, 2)
    def test_credit_confirmation_is_idempotent_by_request_key(self):
        fields = self.credit()
        self.assertEqual(self.admin.request('/credit', fields)[0], 303)
        self.assertEqual(self.admin.request('/credit', dict(fields, amount='550'))[0], 409)
    def test_expense_submission_is_idempotent_by_request_key(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.submit('121')[0], 409)
        self.assertEqual(self.balances(), (50000, 38000))
    def test_review_pages_enforce_role_and_reject_requires_reason(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.employee.request('/review/1/approve')[0], 403)
        approval = self.admin.request('/review/1/approve')[1]
        rejection = self.admin.request('/review/1/reject')[1]
        self.assertNotIn(b'name="reason"', approval)
        self.assertIn(b'action="/review/1/reject"', rejection)
        self.assertNotIn(b'action="/review/1/approve"', rejection)
        self.assertEqual(self.admin.request('/review/1/reject', dict(csrf=self.admin.csrf, reason=''))[0], 400)
        self.assertEqual(self.admin.request('/review/1/reject', dict(csrf=self.admin.csrf, reason='Revisar'))[0], 303)
        self.assertEqual(self.balances(), (50000, 50000))
    def test_rejected_expense_cannot_be_approved_and_approval_is_idempotent(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.admin.request('/review/1/reject', {'csrf': self.admin.csrf, 'reason': 'Revisar'})[0], 303)
        status, body, _ = self.admin.request('/review/1/approve', dict(csrf=self.admin.csrf))
        self.assertEqual(status, 409)
        self.assertIn(b'Reprovada', body)
        self.assertEqual(self.submit(key='c')[0], 303)
        for _ in range(2):
            self.assertEqual(self.admin.request('/review/2/approve', dict(csrf=self.admin.csrf))[0], 303)
        self.assertEqual(self.balances(), (38000, 38000))
    def test_parallel_reservations_and_preserved_fields(self):
        self.credit()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda key: self.submit('380', key=key), ['b', 'c']))
        self.assertEqual(sorted(reply[0] for reply in replies), [303, 400])
        error = next(reply[1] for reply in replies if reply[0] == 400)
        self.assertIn(b'aria-invalid="true"', error)
        self.assertIn(b'value="380"', error)
        self.assertIn('Visita técnica'.encode(), error)
        self.assertEqual(self.balances(), (50000, 12000))
    def test_parallel_conflicting_reviews_record_one_outcome(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        second = Client(self.server)
        second.login('fin@test.local', MFA_TEST_SECRET)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            approve = pool.submit(self.admin.request, '/review/1/approve', {'csrf': self.admin.csrf})
            reject = pool.submit(second.request, '/review/1/reject', {'csrf': second.csrf, 'reason': 'Conferência'})
            approval, rejection = approve.result(), reject.result()
        self.assertEqual(sorted([approval[0], rejection[0]]), [303, 409])
        expected = (38000, 38000) if approval[0] == 303 else (50000, 50000)
        self.assertEqual(self.balances(), expected)
    def test_quarantine_and_permissions(self):
        self.credit()
        self.assertEqual(self.submit(attachment=b'not a receipt')[0], 400)
        self.assertEqual(self.submit(attachment=b'%PDF-1.4\n%%EOF')[0], 303)
        self.assertEqual(self.admin.request('/attachment/1')[0], 404)
        self.assertEqual(self.employee.request('/attachment/1')[0], 404)
        self.assertEqual(self.admin.request('/review/1/approve', dict(csrf=self.admin.csrf))[0], 409)
        self.assertEqual(self.submit(key='c')[0], 303)
        status, data, _ = self.employee.request('/attachment/2')
        self.assertEqual(status, 200)
        with Image.open(io.BytesIO(data)) as processed:
            self.assertEqual(processed.size, (20, 20))
        outsider = Client(self.server)
        outsider.login('other@test.local')
        self.assertEqual(outsider.request('/attachment/2')[0], 404)
    def test_close_reversal_and_verified_backup(self):
        self.credit()
        self.assertEqual(self.admin.request('/reversal/1')[0], 200)
        fields = dict(csrf=self.admin.csrf, reason='Crédito de teste')
        self.assertEqual(self.admin.request('/reversal/1', fields)[0], 303)
        self.assertEqual(self.admin.request('/reversal/1', fields)[0], 303)
        self.assertEqual(self.admin.request('/reversal/1', dict(fields, reason='Outro motivo'))[0], 409)
        self.assertEqual(self.balances(), (0, 0))
        url = '/closing.csv?start=2020-01-01&end=2020-01-02'
        self.assertEqual(self.employee.request(url)[0], 403)
        status, data, _ = self.admin.request(url)
        self.assertEqual(status, 200)
        rows = list(csv.reader(io.StringIO(data.decode('utf-8-sig')), delimiter=';'))
        self.assertIn(['3', "'=Nome de teste"], [row[:2] for row in rows])
        with app.database() as db:
            when = db.execute('SELECT created_at FROM ledger WHERE id=1').fetchone()[0]
            day = operational_date(when).isoformat()
            _, _, start, end = closing_period(day, day)
            row = next(row for row in closing_rows(db, start, end) if row['id'] == 2)
            self.assertEqual((row['credited'], row['adjustments'], row['closing']), (50000, -50000, 0))
        backup = Path(self.folder.name) / 'backup.sqlite3'
        restored = Path(self.folder.name) / 'restored.sqlite3'
        app.copy_database(app.DB, backup)
        app.copy_database(backup, restored)
        with closing(sqlite3.connect(restored)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ledger').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 0)
        with self.assertRaises(FileExistsError):
            app.copy_database(backup, restored)
        invalid = Path(self.folder.name) / 'invalid.sqlite3'
        invalid.write_bytes(b'not a database')
        unpublished = Path(self.folder.name) / 'unpublished.sqlite3'
        with self.assertRaises(sqlite3.DatabaseError):
            app.copy_database(invalid, unpublished)
        self.assertFalse(unpublished.exists())
    def test_timezone_cutoff_and_ledger_opening(self):
        with app.database() as db:
            for cents, timestamp in [(10000, '2026-11-26 02:59:59'), (20000, '2026-11-26 03:00:00'),
                                      (30000, '2026-11-27 02:59:59'), (40000, '2026-11-27 03:00:00')]:
                db.execute("INSERT INTO ledger(user_id,actor,cents,note,created_at) VALUES(2,1,?,'teste',?)", (cents, timestamp))
            _, _, start, end = closing_period('2026-11-26', '2026-11-26')
            row = next(row for row in closing_rows(db, start, end) if row['id'] == 2)
            self.assertEqual((row['opening'], row['credited'], row['closing']), (10000, 50000, 60000))
        self.assertEqual(operational_date('2026-11-27 02:59:59').isoformat(), '2026-11-26')
    def test_change_password_revokes_only_the_selected_account(self):
        with (
            patch.object(sys, 'argv', ['app.py', 'change-password', 'fin@test.local']),
            patch('getpass.getpass', side_effect=['nova-senha-teste', 'nova-senha-teste']),
            patch('builtins.input', return_value='fin@test.local'),
            redirect_stdout(io.StringIO())
        ):
            app.main()
        self.assertEqual(self.admin.request('/closing')[0], 403)
        self.assertIn('Minha carteira'.encode(), self.employee.request('/')[1])
        client = Client(self.server)
        self.assertEqual(client.login_status('fin@test.local', 'test-password'), 401)
        self.assertEqual(client.login_status('fin@test.local', 'nova-senha-teste'), 303)
    def test_web_password_change_requires_session_csrf_and_current_password(self):
        path = '/account/password'
        new_password = 'senha-nova-de-teste'
        fields = dict(csrf=self.admin.csrf, current_password='test-password',
                      new_password=new_password, confirmation=new_password)
        self.assertEqual(Client(self.server).request(path, fields)[0], 401)
        self.assertIn('Salvar nova senha'.encode(), self.admin.request(path)[1])
        self.assertEqual(self.admin.request(path, dict(fields, csrf=''))[0], 403)
        self.assertEqual(self.admin.request(path, dict(fields, confirmation='diferente'))[0], 400)
        wrong = self.admin.request(path, dict(fields, current_password='incorreta'))
        self.assertEqual(wrong[0], 400)
        self.assertNotIn(new_password.encode(), wrong[1])
        old_tab = Client(self.server)
        old_tab.cookies = self.admin.cookies.copy()
        status, body, _ = self.admin.request(path, fields)
        self.assertEqual(status, 200)
        self.assertIn(b'Senha atualizada', body)
        self.assertEqual(old_tab.request('/closing')[0], 403)
        self.assertIn(b'Minha carteira', self.employee.request('/')[1])
        client = Client(self.server)
        self.assertEqual(client.login_status('fin@test.local', 'test-password'), 401)
        self.assertEqual(client.login_status('fin@test.local', new_password), 303)
    def test_wallet_navigation_and_access_by_role(self):
        self.credit()
        self.assertIn(b'href="/wallets"', self.employee.request('/')[1])
        code, wallet, _ = self.employee.request('/wallets')
        self.assertEqual(code, 200)
        self.assertIn(b'href="/wallets" aria-current="page"', wallet)
        self.assertIn(b'<h1>Minha carteira</h1>', wallet)
        self.assertIn('Visita técnica'.encode(), wallet)
        self.assertEqual(self.employee.request('/wallets/3')[0], 404)
        code, directory, _ = self.admin.request('/wallets?q=Colaborador')
        self.assertEqual(code, 200)
        self.assertIn(b'href="/wallets/2"', directory)
        self.assertNotIn(b'href="/wallets/3"', directory)
        self.assertIn(b'Revisar adiantamento', self.admin.request('/wallets/2')[1])
        self.assertEqual(self.admin.request('/assets/newtech-identidade.jpeg')[0], 200)
    def test_closed_command_dialog_is_hidden(self):
        # Regressão: o CSS do diálogo de comando usava `display: grid` sem
        # restringir a `[open]`, o que sobrepõe o `display: none` do navegador
        # para <dialog> fechado — a paleta (Ctrl K) ficava aberta sobre todas
        # as páginas. O drawer já tratava isso com `:not([open])`.
        code, css, _ = self.admin.request('/workspace.css')
        self.assertEqual(code, 200)
        self.assertIn(b'.command-dialog:not([open])', css)
    def test_filters_detail_and_export_use_the_same_scope(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.submit(key='c', attachment=b'%PDF-1.4\n%%EOF')[0], 303)
        search = 'status=Pendente&receipt=verified&person=2&start=2026-11-26&end=2026-11-26'
        listing = self.admin.request('/expenses?' + search)[1]
        self.assertIn(b'href="/expenses/1?return_to=', listing)
        self.assertNotIn(b'href="/expenses/2', listing)
        code, exported, _ = self.admin.request('/expenses.csv?' + search)
        self.assertEqual(code, 200)
        records = list(csv.DictReader(io.StringIO(exported.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual([row['ID'] for row in records], ['1'])
        self.assertEqual(self.employee.request('/expenses.csv?' + search)[0], 403)
        self.assertEqual(self.employee.request('/expenses/1')[0], 200)
        outsider = Client(self.server)
        outsider.login('other@test.local')
        self.assertEqual(outsider.request('/expenses/1')[0], 404)
        self.assertNotIn(b'href="/expenses/1', outsider.request('/expenses?person=2')[1])
    def test_review_preserves_queue_and_serves_verified_image(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        review_path = '/review/1/approve'
        queue = '/expenses?status=Pendente&person=2'
        query = urlencode({'return_to': queue})
        status, details, _ = self.admin.request('/expenses/1?' + query)
        self.assertEqual(status, 200)
        self.assertIn(b'href="/expenses?status=Pendente&amp;person=2"', details)
        status, review, _ = self.admin.request(review_path + '?' + query)
        self.assertEqual(status, 200)
        self.assertIn(b'src="/attachment/1/view"', review)
        code, image, _ = self.admin.request('/attachment/1/view')
        self.assertEqual(code, 200)
        self.assertTrue(image.startswith(b'\x89PNG'))
        self.assertEqual(Client(self.server).request('/attachment/1/view')[0], 404)
        code, _, location = self.admin.request(review_path, {'csrf': self.admin.csrf, 'return_to': queue})
        self.assertEqual(code, 303)
        self.assertTrue(location.startswith(queue + '&notice='))
    def test_expense_preview_keeps_permissions_and_review_context(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        query = urlencode({'return_to': '/expenses?status=Pendente&person=2'})
        path = '/expenses/1/preview?' + query
        status, body, _ = self.admin.request(path)
        self.assertEqual(status, 200)
        record = json.loads(body)
        self.assertEqual(record['image'], '/attachment/1/view')
        self.assertEqual(record['review'], '/review/1/approve?' + query)
        self.assertEqual(record['value'], 'R$ 120,00')
        status, body, _ = self.employee.request(path)
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)['review'])
        outsider = Client(self.server)
        outsider.login('other@test.local')
        self.assertEqual(outsider.request(path)[0], 404)
    def test_dashboard_spend_periods_follow_role_scope(self):
        # Data/hora fixa: o teste usava a hora real e podia virar o período perto
        # da meia-noite (virada de mês). 15/11/2026, 12h, fica longe de qualquer corte.
        frozen = dt.datetime(2026, 11, 15, 12, 0, tzinfo=app.SAO_PAULO)

        class FrozenDatetime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return frozen if tz is None else frozen.astimezone(tz)

        with patch.object(app.dt, 'datetime', FrozenDatetime):
            self.credit()
            today = app.dt.datetime.now(app.SAO_PAULO).date().isoformat()
            self.assertEqual(self.submit(day=today)[0], 303)
            self.assertEqual(self.admin.request('/review/1/approve', {'csrf': self.admin.csrf})[0], 303)
            weekly = self.admin.request('/?period=7')[1]
            month = self.employee.request('/')[1]
            self.assertEqual(weekly.count(b'class="trend-column"'), 7)
            self.assertEqual(month.count(b'class="trend-column"'), 4)
            self.assertIn(b'class="trend-total">R$ 120,00', month)
            outsider = Client(self.server)
            outsider.login('other@test.local')
            self.assertIn(b'class="trend-total">R$ 0,00', outsider.request('/')[1])
    def test_expense_reversal_reconciles_ledger_and_allows_a_linked_correction(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        path = '/review/1/reverse'
        self.assertEqual(self.admin.request(path)[0], 409)
        self.assertEqual(self.admin.request('/review/1/approve', {'csrf': self.admin.csrf})[0], 303)
        self.assertEqual(self.employee.request(path)[0], 403)
        self.assertEqual(self.admin.request(path, {'csrf': self.admin.csrf})[0], 400)
        fields = {'csrf': self.admin.csrf, 'reason': 'Valor incorreto'}
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(lambda _: self.admin.request(path, fields), range(2)))
        self.assertEqual([response[0] for response in responses], [303, 303])
        self.assertEqual(self.balances(), (50000, 50000))
        self.assertEqual(self.admin.request(path, {**fields, 'reason': 'Outro motivo'})[0], 409)
        with app.database() as db:
            row = db.execute('SELECT adjustment_id FROM expense_reversals').fetchone()
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ledger').fetchone()[0], 3)
            self.assertEqual(self.admin.request(f'/reversal/{row[0]}')[0], 404)
            day = operational_date(db.execute('SELECT created_at FROM ledger WHERE id=?', (row[0],)).fetchone()[0]).isoformat()
            _, _, start, end = closing_period(day, day)
            close = next(row for row in closing_rows(db, start, end) if row['id'] == 2)
            self.assertEqual((close['credited'], close['approved'], close['adjustments'], close['closing']),
                             (50000, 12000, 12000, 50000))
        self.assertIn(b'Estornada', self.employee.request('/expenses?status=Estornada')[1])
        self.assertIn(b'Valor incorreto', self.employee.request('/expenses/1/resubmit')[1])
        self.assertEqual(self.submit('105', key='c', original=1)[0], 303)
        self.assertEqual(self.balances(), (50000, 39500))
    def test_category_fields_are_validated_and_saved(self):
        self.credit()
        response = self.submit(category='Combustível')
        self.assertEqual(response[0], 400)
        self.assertIn(b'Informe a placa', response[1])
        fields = {'category': 'Combustível', 'plate': 'abc-1D23', 'odometer': '32500'}
        self.assertEqual(self.submit(**fields)[0], 303)
        self.assertEqual(self.submit(**fields)[0], 303)
        self.assertEqual(self.submit(**{**fields, 'odometer': '32501'})[0], 409)
        detail = self.admin.request('/expenses/1')[1]
        self.assertIn(b'ABC1D23', detail)
        self.assertIn(b'32500', detail)
        self.assertEqual(self.submit(key='c', category='Compra de material')[0], 400)
        self.assertEqual(self.submit(key='c', category='Compra de material', site='Obra Norte')[0], 303)
        self.assertIn(b'Obra Norte', self.admin.request('/expenses/2')[1])
    def test_resubmit_is_only_available_after_rejection(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        url = '/expenses/1/resubmit'
        self.assertEqual(self.employee.request(url)[0], 303)
        self.assertEqual(self.submit(key='c', original=1)[0], 404)
        self.assertEqual(self.admin.request('/review/1/reject', {
            'csrf': self.admin.csrf, 'reason': 'Anexar foto legível'
        })[0], 303)
        self.assertEqual(self.balances(), (50000, 50000))
    def test_resubmit_form_shows_reason_and_preserves_values(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.admin.request('/review/1/reject', {
            'csrf': self.admin.csrf, 'reason': 'Anexar foto legível'
        })[0], 303)
        code, page, _ = self.employee.request('/expenses/1/resubmit')
        self.assertEqual(code, 200)
        self.assertIn('Anexar foto legível'.encode(), page)
        self.assertIn(b'value="120,00"', page)
        self.assertIn(b'name="original" value="1"', page)
        invalid, preserved, _ = self.submit(key='c', original=1, attachment=b'invalid')
        self.assertEqual(invalid, 400)
        self.assertIn(b'name="original" value="1"', preserved)
    def test_resubmit_is_forbidden_for_other_employees(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.admin.request('/review/1/reject', {
            'csrf': self.admin.csrf, 'reason': 'Anexar foto legível'
        })[0], 303)
        outsider = Client(self.server)
        outsider.login('other@test.local')
        self.assertEqual(outsider.request('/expenses/1/resubmit')[0], 404)
        self.assertEqual(self.submit(key='c', original=1, client=outsider)[0], 404)
    def test_parallel_corrections_record_one_and_keep_history(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.admin.request('/review/1/reject', {
            'csrf': self.admin.csrf, 'reason': 'Anexar foto legível'
        })[0], 303)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            corrections = list(pool.map(lambda key: self.submit('105', key, original=1), ['c', 'd']))
        self.assertEqual(sorted(reply[0] for reply in corrections), [303, 409])
        index = 0 if corrections[0][0] == 303 else 1
        new_path = corrections[index][2].split('#')[0]
        self.assertTrue(new_path.startswith('/expenses/2?notice='))
        new_page = self.employee.request(new_path)[1]
        self.assertIn('Correção enviada para uma nova conferência'.encode(), new_page)
        self.assertIn(b'Despesa original #1', new_page)
        self.assertIn('Correção enviada #2'.encode(), self.admin.request('/expenses/1')[1])
        self.assertEqual(self.submit('105', ['c', 'd'][index], original=1)[0], 303)
        self.assertEqual(self.balances(), (50000, 39500))

        code, exported, _ = self.admin.request('/expenses.csv?status=Pendente')
        self.assertEqual(code, 200)
        rows = list(csv.DictReader(io.StringIO(exported.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual([row['ID da despesa original'] for row in rows], ['1'])
        self.assertEqual(self.admin.request('/review/2/approve', {'csrf': self.admin.csrf})[0], 303)
        self.assertEqual(self.balances(), (39500, 39500))
    def test_closing_html_endpoint_admin_only(self):
        self.credit()
        status, body, _ = self.admin.request('/closing')
        self.assertEqual(status, 200)
        self.assertIn(b'Fechamento', body)
        self.assertEqual(self.employee.request('/closing')[0], 403)
    def test_review_board_kanban_columns_and_triage(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        status, board, _ = self.admin.request('/review')
        self.assertEqual(status, 200)
        self.assertIn(b'data-kanban', board)
        self.assertIn(b'Recebidas', board)
        self.assertIn(b'Em an\xc3\xa1lise', board)
        self.assertIn(b'Decididas no m\xc3\xaas', board)
        self.assertIn(b'data-expense-id="1" data-column="received"', board)
        self.assertIn(b'Mover para', board)
        self.assertEqual(self.employee.request('/review')[0], 403)
        status, body, _ = self.admin.request('/review/1/triage',
                                             {'csrf': self.admin.csrf, 'target': 'analysis'},
                                             accept='application/json')
        self.assertEqual(status, 200)
        record = json.loads(body)
        self.assertTrue(record['changed'])
        self.assertTrue(record['triaged'])
        self.assertEqual(record['column'], 'analysis')
        with app.database() as db:
            self.assertEqual(db.execute('SELECT triaged FROM expenses WHERE id=1').fetchone()[0], 1)
            self.assertIsNotNone(db.execute("SELECT id FROM access_log WHERE action='expense_triage' AND target_id=1").fetchone())
        status, board, _ = self.admin.request('/review')
        self.assertIn(b'data-expense-id="1" data-column="analysis"', board)
        status, body, _ = self.admin.request('/review/1/triage',
                                             {'csrf': self.admin.csrf, 'target': 'analysis'},
                                             accept='application/json')
        self.assertFalse(json.loads(body)['changed'])
        status, _, location = self.admin.request('/review/1/triage',
                                                 {'csrf': self.admin.csrf, 'target': 'received'})
        self.assertEqual(status, 303)
        self.assertTrue(location.startswith('/review?notice='))
        status, board, _ = self.admin.request(location.split('#')[0])
        self.assertIn('movida para Recebidas', board.decode())
        self.assertEqual(self.admin.request('/review/1/approve', {'csrf': self.admin.csrf})[0], 303)
        with app.database() as db:
            self.assertEqual(db.execute('SELECT triaged FROM expenses WHERE id=1').fetchone()[0], 0)
        status, board, _ = self.admin.request('/review')
        self.assertIn(b'data-expense-id="1" data-column="decided"', board)

    def test_triage_endpoint_rejects_bad_requests(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        base = {'csrf': self.admin.csrf}
        status, _, _ = self.admin.request('/review/1/triage', {**base, 'target': 'decided'},
                                          accept='application/json')
        self.assertEqual(status, 400)
        status, _, _ = self.admin.request('/review/1/triage', {'target': 'analysis'},
                                          accept='application/json')
        self.assertEqual(status, 403)
        status, _, _ = self.employee.request('/review/1/triage',
                                             {'csrf': self.employee.csrf, 'target': 'analysis'},
                                             accept='application/json')
        self.assertEqual(status, 403)
        status, _, _ = self.admin.request('/review/999/triage', {**base, 'target': 'analysis'},
                                          accept='application/json')
        self.assertEqual(status, 404)
        self.assertEqual(self.admin.request('/review/1/approve', {'csrf': self.admin.csrf})[0], 303)
        status, _, _ = self.admin.request('/review/1/triage', {**base, 'target': 'analysis'},
                                          accept='application/json')
        self.assertEqual(status, 409)

    def test_inline_edit_endpoint_updates_value_and_category(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        base = {'csrf': self.admin.csrf}
        status, body, _ = self.admin.request('/expenses/1/edit', {**base, 'amount': '150,00'},
                                             accept='application/json')
        self.assertEqual(status, 200)
        record = json.loads(body)
        self.assertTrue(record['changed'])
        self.assertEqual(record['cents'], 15000)
        self.assertEqual(record['value'], 'R$ 150,00')
        with app.database() as db:
            self.assertEqual(db.execute('SELECT cents FROM expenses WHERE id=1').fetchone()[0], 15000)
            edit = db.execute('SELECT old_cents, new_cents, old_category, new_category FROM expense_edits WHERE expense_id=1').fetchone()
            self.assertEqual(tuple(edit), (12000, 15000, 'Pedágio', 'Pedágio'))
            self.assertIsNotNone(db.execute("SELECT id FROM access_log WHERE action='expense_edit' AND target_id=1").fetchone())
        self.assertEqual(self.balances(), (50000, 50000 - 15000))
        status, body, _ = self.admin.request('/expenses/1/edit', {**base, 'category': 'Refeição'},
                                             accept='application/json')
        self.assertEqual(json.loads(body)['category'], 'Refeição')
        status, body, _ = self.admin.request('/expenses/1/edit', {**base, 'category': 'Refeição'},
                                             accept='application/json')
        self.assertFalse(json.loads(body)['changed'])
        status, detail, _ = self.admin.request('/expenses/1')
        self.assertIn('Última edição por Financeiro', detail.decode())

    def test_inline_edit_endpoint_rejects_bad_requests(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        base = {'csrf': self.admin.csrf}
        status, _, _ = self.admin.request('/expenses/1/edit', {**base, 'amount': '0'},
                                          accept='application/json')
        self.assertEqual(status, 400)
        status, _, _ = self.admin.request('/expenses/1/edit', {**base, 'amount': 'abc'},
                                          accept='application/json')
        self.assertEqual(status, 400)
        status, _, _ = self.admin.request('/expenses/1/edit', {**base, 'category': 'Viagem'},
                                          accept='application/json')
        self.assertEqual(status, 400)
        status, _, _ = self.admin.request('/expenses/1/edit', {**base},
                                          accept='application/json')
        self.assertEqual(status, 400)
        status, _, _ = self.admin.request('/expenses/1/edit', {'amount': '150'},
                                          accept='application/json')
        self.assertEqual(status, 403)
        status, _, _ = self.employee.request('/expenses/1/edit',
                                             {'csrf': self.employee.csrf, 'amount': '150'},
                                             accept='application/json')
        self.assertEqual(status, 403)
        status, _, _ = self.admin.request('/expenses/999/edit', {**base, 'amount': '150'},
                                          accept='application/json')
        self.assertEqual(status, 404)
        self.assertEqual(self.admin.request('/review/1/approve', {'csrf': self.admin.csrf})[0], 303)
        status, _, _ = self.admin.request('/expenses/1/edit', {**base, 'amount': '150'},
                                          accept='application/json')
        self.assertEqual(status, 409)

    def test_inline_edit_markup_only_for_pending_admin_rows(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        status, detail, _ = self.admin.request('/expenses/1')
        self.assertIn(b'data-inline-edit="amount" data-expense-id="1"', detail)
        status, listing, _ = self.employee.request('/expenses')
        self.assertNotIn(b'data-inline-edit=', listing)
        status, listing, _ = self.admin.request('/expenses')
        self.assertIn(b'data-inline-edit="amount" data-expense-id="1"', listing)
        self.assertIn(b'data-inline-edit="category" data-expense-id="1"', listing)
        self.assertEqual(self.admin.request('/review/1/approve', {'csrf': self.admin.csrf})[0], 303)
        status, listing, _ = self.admin.request('/expenses')
        self.assertNotIn(b'data-inline-edit="amount" data-expense-id="1"', listing)

    def test_legacy_database_gains_triage_column_on_first_connection(self):
        with app.database() as db:
            db.execute('ALTER TABLE expenses DROP COLUMN triaged')
        with app.database() as db:
            columns = {row[1] for row in db.execute('PRAGMA table_info(expenses)')}
        self.assertIn('triaged', columns)
    def test_closing_csv_export(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        url = '/closing.csv?start=2026-01-01&end=2026-12-31'
        status, data, _ = self.admin.request(url)
        self.assertEqual(status, 200)
        self.assertEqual(data[:3], b'\xef\xbb\xbf')
        rows = list(csv.reader(io.StringIO(data.decode('utf-8-sig')), delimiter=';'))
        self.assertEqual(rows[0][0], 'ID do colaborador')
        self.assertEqual(rows[0][1], 'Colaborador')
        ids = {row[0] for row in rows[1:]}
        self.assertIn('2', ids)
    def test_change_password_cli_requires_typed_confirmation_and_logs(self):
        with (
            patch.object(sys, 'argv', ['app.py', 'change-password', 'fin@test.local']),
            patch('getpass.getpass', side_effect=['nova-senha-teste', 'nova-senha-teste']),
            patch('builtins.input', return_value='outro@test.local'),
            patch.object(app, 'log'),
            redirect_stdout(io.StringIO())
        ):
            with self.assertRaises(SystemExit):
                app.main()
        client = Client(self.server)
        self.assertEqual(client.login_status('fin@test.local', 'nova-senha-teste'), 401)
        self.assertEqual(client.login_status('fin@test.local', 'test-password'), 303)
    def test_change_password_cli_logs_operator_and_result(self):
        with (
            patch.object(sys, 'argv', ['app.py', 'change-password', 'fin@test.local']),
            patch('getpass.getpass', side_effect=['nova-senha-teste', 'nova-senha-teste']),
            patch('builtins.input', return_value='fin@test.local'),
            patch.object(app, 'log') as mock_log,
            redirect_stdout(io.StringIO())
        ):
            app.main()
        calls = [str(call) for call in mock_log.warning.call_args_list]
        self.assertTrue(any('fin@test.local' in call and 'concluida' in call for call in calls),
                        f'log de auditoria ausente: {calls}')
    def test_duplicate_receipt_warning_on_review_page(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.submit(key='c')[0], 303)
        status, review, _ = self.admin.request('/review/2/approve')
        self.assertEqual(status, 200)
        self.assertIn('Comprovante idêntico em outra despesa'.encode(), review)
        black = io.BytesIO()
        Image.new('RGB', (20, 20), 'black').save(black, 'PNG')
        self.assertEqual(self.submit(key='d', attachment=black.getvalue())[0], 303)
        status, review, _ = self.admin.request('/review/3/approve')
        self.assertEqual(status, 200)
        self.assertNotIn('Comprovante idêntico em outra despesa'.encode(), review)
    def test_expired_session_is_rejected(self):
        with app.database() as db:
            db.execute('UPDATE sessions SET expires=unixepoch()-1')
        status, body, _ = self.admin.request('/')
        self.assertEqual(status, 200)
        self.assertIn(b'Entre com a sua conta NewTech.', body)
        self.assertEqual(self.admin.request('/review/1/approve', {'csrf': self.admin.csrf})[0], 401)
    def test_post_with_foreign_origin_and_missing_csrf_is_rejected(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        fields = {'csrf': self.admin.csrf}
        status, _, _ = self.admin.request('/review/1/approve', fields, origin='https://evil.example')
        self.assertEqual(status, 403)
        self.assertEqual(self.admin.request('/review/1/approve', {'csrf': ''})[0], 403)
        self.assertEqual(self.admin.request('/review/1/approve', fields)[0], 303)
    def test_login_rate_limit_blocks_repeated_failures(self):
        client = Client(self.server)
        for _ in range(8):
            self.assertEqual(client.login_status('fin@test.local', 'senha-errada'), 401)
        self.assertEqual(client.login_status('fin@test.local', 'senha-errada'), 429)
        self.assertEqual(client.login_status('fin@test.local', 'test-password'), 429)
    def test_asset_and_attachment_traversal(self):
        self.assertEqual(self.admin.request('/assets/../app.py')[0], 404)
        self.assertEqual(self.admin.request('/assets/%2e%2e/app.py')[0], 404)
        self.assertEqual(self.admin.request('/attachment/abc')[0], 404)
        self.assertEqual(self.admin.request('/attachment/9999999999999999999')[0], 404)
        self.assertEqual(self.admin.request('/assets/newtech-identidade.jpeg')[0], 200)
    def test_corrupted_receipts_and_hostile_input(self):
        self.credit()
        valid = self.image()
        self.assertEqual(self.submit(attachment=valid[:len(valid)//2])[0], 400)
        self.assertEqual(self.submit(key='c', attachment=b'%PDF-1.4\nconteudo incompleto')[0], 400)
        self.assertEqual(self.submit(key='d', attachment=b'x' * 5_000_001)[0], 400)
        self.assertEqual(self.submit(key='e', description="' OR 1=1 --")[0], 303)
        detail = self.employee.request('/expenses/1')[1]
        self.assertIn(b'OR 1=1', detail)
        query = urlencode({'q': "' OR '1'='1"})
        status, listing, _ = self.employee.request('/expenses?' + query)
        self.assertEqual(status, 200)
        self.assertNotIn(b'/expenses/1?', listing)
    def test_database_uses_wal(self):
        with app.database() as db:
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
    def test_second_approver_required_above_limit(self):
        self.credit(cents='2000')
        self.assertEqual(self.submit('1200')[0], 303)
        self.assertEqual(self.admin.request('/review/1/approve', {'csrf': self.admin.csrf})[0], 303)
        with app.database() as db:
            self.assertEqual(db.execute("SELECT status FROM expenses WHERE id=1").fetchone()[0], 'Pendente')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM expense_approvals').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ledger').fetchone()[0], 1)
        self.assertEqual(self.balances(), (200000, 80000))
        self.assertEqual(self.admin.request('/review/1/approve', {'csrf': self.admin.csrf})[0], 409)
        status, body, _ = self.admin.request('/review/1/approve')
        self.assertEqual(status, 409)
        self.assertIn(b'segundo aprovador', body)
        with app.database() as db:
            db.execute("INSERT INTO users(id,email,name,password,admin) VALUES(4,'fin2@test.local','Financeiro 2',?,1)",
                       (app.password_hash('test-password'),))
            db.execute("UPDATE users SET mfa_secret=?, mfa_enabled=1 WHERE email='fin2@test.local'", (MFA_TEST_SECRET,))
        second = Client(self.server)
        second.login('fin2@test.local', MFA_TEST_SECRET)
        self.assertEqual(second.request('/review/1/approve', {'csrf': second.csrf})[0], 303)
        with app.database() as db:
            self.assertEqual(db.execute("SELECT status FROM expenses WHERE id=1").fetchone()[0], 'Aprovada')
        self.assertEqual(self.balances(), (80000, 80000))
    def test_rejection_after_first_approval_releases_reserve(self):
        self.credit(cents='2000')
        self.assertEqual(self.submit('1200')[0], 303)
        self.assertEqual(self.admin.request('/review/1/approve', {'csrf': self.admin.csrf})[0], 303)
        fields = {'csrf': self.admin.csrf, 'reason': 'Valor acima do previsto'}
        self.assertEqual(self.admin.request('/review/1/reject', fields)[0], 303)
        with app.database() as db:
            self.assertEqual(db.execute("SELECT status FROM expenses WHERE id=1").fetchone()[0], 'Reprovada')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM expense_approvals').fetchone()[0], 0)
        self.assertEqual(self.balances(), (200000, 200000))
    def test_access_log_records_receipt_wallet_and_csv(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.admin.request('/attachment/1')[0], 200)
        self.assertEqual(self.admin.request('/wallets/2')[0], 200)
        self.assertEqual(self.admin.request('/expenses.csv')[0], 200)
        self.assertEqual(self.admin.request('/closing.csv?start=2026-01-01&end=2026-12-31')[0], 200)
        self.assertEqual(self.employee.request('/attachment/1/view')[0], 200)
        with app.database() as db:
            rows = db.execute('SELECT actor,action,target_type,target_id FROM access_log ORDER BY id').fetchall()
        self.assertEqual([(row[0], row[1], row[2], row[3]) for row in rows], [
            (1, 'wallet_view', 'wallet', 2),
            (1, 'receipt_download', 'expense', 1),
            (1, 'wallet_view', 'wallet', 2),
            (1, 'csv_export', 'expenses_csv', None),
            (1, 'csv_export', 'closing_csv', None),
            (2, 'receipt_view', 'expense', 1),
        ])
    def test_stronger_password_policy(self):
        path = '/account/password'
        base = {'csrf': self.admin.csrf, 'current_password': 'test-password'}
        short = {**base, 'new_password': 'curta123', 'confirmation': 'curta123'}
        self.assertEqual(self.admin.request(path, short)[0], 400)
        common = {**base, 'new_password': 'senha12345678', 'confirmation': 'senha12345678'}
        self.assertEqual(self.admin.request(path, common)[0], 400)
        strong = {**base, 'new_password': 'Senha-Forte-2026!', 'confirmation': 'Senha-Forte-2026!'}
        self.assertEqual(self.admin.request(path, strong)[0], 200)
        client = Client(self.server)
        self.assertEqual(client.login_status('fin@test.local', 'Senha-Forte-2026!'), 303)
    def test_cli_password_validation_rejects_weak_passwords(self):
        with (
            patch.object(sys, 'argv', ['app.py', 'change-password', 'fin@test.local']),
            patch('getpass.getpass', side_effect=['curta123', 'curta123']),
            redirect_stdout(io.StringIO())
        ):
            with self.assertRaises(SystemExit):
                app.main()
        self.assertEqual(Client(self.server).login_status('fin@test.local', 'test-password'), 303)
    def test_multipart_accepts_extra_fields_up_to_new_limit(self):
        self.credit()
        extra = {f'extra{i}': 'x' for i in range(6)}
        self.assertEqual(self.submit(**extra)[0], 303)
    def test_unexpected_database_error_returns_500_page(self):
        with app.database() as db:
            db.execute('PRAGMA foreign_keys=OFF')
            db.execute('DROP TABLE users')
        status, body, _ = self.admin.request('/login', {'login_csrf': 'x', 'email': 'a@b.c', 'password': 'x'})
        self.assertEqual(status, 500)
        self.assertIn(b'Erro interno', body)
    def test_foreign_host_is_rejected(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        try:
            connection.request('GET', '/', headers={'Host': 'exemplo.com'})
            self.assertEqual(connection.getresponse().status, 421)
        finally:
            connection.close()
    def test_allowed_origins_accept_only_the_configured_host(self):
        self.assertEqual(app.allowed_origins('127.0.0.1', 8765), {
            '127.0.0.1:8765': 'http://127.0.0.1:8765',
            'localhost:8765': 'http://localhost:8765',
        })
        self.assertEqual(app.allowed_origins('192.168.0.10', 8765), {
            '192.168.0.10:8765': 'http://192.168.0.10:8765',
        })
        origins = app.allowed_origins(app.ALL_INTERFACES, 8765)
        self.assertIn('127.0.0.1:8765', origins)
        self.assertIn('localhost:8765', origins)
        self.assertNotIn('0.0.0.0:8765', origins)
    def test_local_addresses_returns_only_non_loopback(self):
        for address in app.local_addresses():
            self.assertFalse(address.startswith('127.'))
            socket.inet_aton(address)
    def test_serve_rejects_invalid_host(self):
        with (patch.object(sys, 'argv', ['app.py', 'serve', '--host', 'invalido']),
              redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
              self.assertRaises(SystemExit)):
            app.main()
    def test_health_endpoint_was_removed(self):
        self.assertEqual(self.admin.request('/health')[0], 404)
    def test_access_log_page_is_admin_only_and_records_access(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.employee.request('/attachment/1')[0], 200)
        self.assertEqual(self.employee.request('/admin/access-log')[0], 403)
        status, body, _ = self.admin.request('/admin/access-log')
        self.assertEqual(status, 200)
        self.assertIn(b'Download de comprovante', body)
        self.assertIn(b'Colaborador', body)
        self.assertEqual(self.admin.request('/wallets/2')[0], 200)
        _, body, _ = self.admin.request('/admin/access-log')
        self.assertIn(b'Abertura de carteira', body)
        self.assertEqual(self.admin.request('/expenses.csv')[0], 200)
        _, body, _ = self.admin.request('/admin/access-log')
        self.assertIn('Exportação de CSV'.encode(), body)

    def test_review_kanban_columns_by_receipt_and_decision(self):
        # Kanban da Revisão (I2): as colunas são por triagem — Recebidas
        # (pendente, sem triagem), Em análise (pendente, triada) e Decididas
        # no mês. O comprovante em verificação aparece na coluna Recebidas.
        self.credit()
        self.assertEqual(self.submit(key='b', attachment=b'%PDF-1.4\r\n%%EOF')[0], 303)
        self.assertEqual(self.submit(key='c')[0], 303)
        status, before, _ = self.admin.request('/review')
        self.assertEqual(status, 200)
        self.assertEqual(self.admin.request('/review/2/triage',
                                            {'csrf': self.admin.csrf, 'target': 'analysis'})[0], 303)
        status, before, _ = self.admin.request('/review')
        self.assertEqual(status, 200)
        analysis = re.search(rb'data-column="analysis".*?</section>', before, re.S)[0]
        self.assertIn(b'#2', analysis)
        self.assertIn('Decidir (abrir detalhe)'.encode(), analysis)
        self.assertEqual(self.admin.request('/review/2/approve', dict(csrf=self.admin.csrf))[0], 303)
        status, body, _ = self.admin.request('/review')
        self.assertEqual(status, 200)
        self.assertEqual(self.employee.request('/review')[0], 403)
        for column in (b'data-column="received"', b'data-column="analysis"', b'data-column="decided"'):
            self.assertIn(column, body)
        received = re.search(rb'data-column="received".*?</section>', body, re.S)[0]
        decided = re.search(rb'data-column="decided".*?</section>', body, re.S)[0]
        self.assertIn(b'#1', received)
        self.assertNotIn(b'#2', received)
        self.assertIn(b'#2', decided)
        self.assertIn('Comprovante em verificação'.encode(), received)

    def test_layout_v2_instant_search_kpis_toasts_and_cascade(self):
        fields = self.credit()
        self.assertEqual(self.submit()[0], 303)
        status, dashboard, _ = self.employee.request('/')
        self.assertEqual(status, 200)
        self.assertIn(b'data-count-up', dashboard)
        self.assertIn(b'data-value="38000"', dashboard)
        self.assertIn(b'data-format="money"', dashboard)
        self.assertIn('Fluxo do mês'.encode(), dashboard)
        status, wallet, _ = self.employee.request('/wallets/2')
        self.assertEqual(status, 200)
        self.assertIn(b'data-value="50000"', wallet)
        status, expenses, _ = self.admin.request('/expenses')
        self.assertEqual(status, 200)
        self.assertIn(b'data-instant-search', expenses)
        self.assertIn(b'data-filter-list="expenses"', expenses)
        self.assertIn(b'data-filter-count="expenses"', expenses)
        self.assertIn(b'data-filter-empty="expenses"', expenses)
        self.assertIn(b'data-status-filter="Pendente"', expenses)
        status, review, _ = self.admin.request('/review')
        self.assertEqual(status, 200)
        self.assertIn(b'data-filter-list="review"', review)
        self.assertIn(b'data-instant-search', review)
        _, closing, _ = self.admin.request('/closing')
        self.assertIn(b'cascade-card', closing)
        self.assertIn(b'Saldo inicial', closing)
        self.assertIn(b'Saldo final', closing)
        status, _, location = self.admin.request('/credit', fields)
        self.assertEqual(status, 303)
        _, noticed, _ = self.admin.request(location.split('#')[0])
        self.assertIn(b'data-toast="success"', noticed)

    def test_layout_v2_fonts_embedded_with_font_src(self):
        status, stylesheet, _ = self.admin.request('/style.css')
        self.assertEqual(status, 200)
        self.assertIn(b'data:font/woff2;base64,', stylesheet)
        self.assertIn(b'font-weight: 100 1000', stylesheet)
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        try:
            connection.request('GET', '/')
            response = connection.getresponse()
            response.read()
            self.assertIn("font-src 'self' data:", response.getheader('Content-Security-Policy'))
        finally:
            connection.close()

    def test_live_summary_and_drop_zone_on_new_expense(self):
        self.credit()
        status, page, _ = self.employee.request('/expenses/new')
        self.assertEqual(status, 200)
        self.assertIn(b'data-live-summary', page)
        self.assertIn(b'data-available-cents="50000"', page)
        self.assertIn(b'data-reserved-cents="0"', page)
        self.assertIn(b'data-summary-amount', page)
        self.assertIn(b'data-summary-after', page)
        self.assertIn(b'data-summary-reserved', page)
        self.assertIn(b'Vai para a fila de Revis', page)
        self.assertIn(b'data-drop-zone', page)
        self.assertIn(b'data-drop-hint', page)
        self.assertEqual(self.submit()[0], 303)
        _, page, _ = self.employee.request('/expenses/new')
        self.assertIn(b'data-available-cents="38000"', page)
        self.assertIn(b'data-reserved-cents="12000"', page)
        self.assertIn(b'R$ 380,00', page)
        self.assertIn(b'R$ 120,00', page)

    def test_shortcuts_dialog_lists_role_shortcuts(self):
        admin_page = self.admin.request('/')[1]
        self.assertIn(b'data-shortcuts-dialog', admin_page)
        self.assertIn(b'data-shortcuts-trigger', admin_page)
        self.assertIn(b'G, depois F', admin_page)
        self.assertNotIn(b'G, depois N', admin_page)
        employee_page = self.employee.request('/')[1]
        self.assertIn(b'data-shortcuts-dialog', employee_page)
        self.assertIn(b'G, depois N', employee_page)
        self.assertNotIn(b'G, depois F', employee_page)

    def test_skeleton_template_is_present_for_navigation(self):
        page = self.employee.request('/')[1]
        self.assertIn(b'data-skeleton-template', page)
        self.assertIn(b'class="skeleton-page"', page)
        self.assertIn(b'Carregando', page)


class PasswordPolicyTest(unittest.TestCase):
    def test_common_password_list_has_entries(self):
        self.assertGreaterEqual(len(app.COMMON_PASSWORDS), 50)
        self.assertIn('senha12345678', app.COMMON_PASSWORDS)

    def test_validate_password(self):
        with self.assertRaises(ValueError):
            app.validate_password('curta')
        with self.assertRaises(ValueError):
            app.validate_password('senha12345678')
        app.validate_password('Senha-Forte-2026!')

class ReceiptPrefixTest(unittest.TestCase):
    def test_pdf_with_leading_whitespace_and_bom(self):
        from newtech.receipts import prepare_receipt

        data, mime, checked = prepare_receipt(b'  \n\xef\xbb\xbf%PDF-1.4\n%%EOF')
        self.assertEqual(mime, 'application/pdf')
        self.assertFalse(checked)
        self.assertTrue(data.startswith(b'%PDF-'))

    def test_pdf_without_eof_still_rejected(self):
        from newtech.receipts import prepare_receipt

        with self.assertRaises(ValueError):
            prepare_receipt(b'%PDF-1.4\nsem fim')

class ReportingValidationTest(unittest.TestCase):
    def test_closing_rows_accepts_iso_variants(self):
        from newtech.reporting import closing_rows

        connection = sqlite3.connect(':memory:')
        connection.row_factory = sqlite3.Row
        connection.executescript(app.SCHEMA)
        connection.execute("INSERT INTO users(id,email,name,password,admin) VALUES(1,'a@test.local','A',?,0)", (app.password_hash('x' * 12),))
        connection.execute("INSERT INTO ledger(user_id,actor,cents,note,created_at) VALUES(1,1,10000,'teste','2026-11-26 05:00:00')")
        plain = closing_rows(connection, '2026-11-26 03:00:00', '2026-11-27 03:00:00')
        variant = closing_rows(connection, '2026-11-26T03:00:00', '2026-11-27T03:00:00.000')
        self.assertEqual([dict(row) for row in plain], [dict(row) for row in variant])
        with self.assertRaises(ValueError):
            closing_rows(connection, 'ontem', '2026-11-27 03:00:00')
        connection.close()

    def test_operational_date_rejects_invalid(self):
        from newtech.reporting import operational_date

        with self.assertRaises(ValueError):
            operational_date('não é data')

class MfaTest(unittest.TestCase):
    """Fluxo de verificação em duas etapas (TOTP) para administradores."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        previous = app.DB
        self.addCleanup(setattr, app, 'DB', previous)
        app.DB = Path(self.folder.name) / 'test.sqlite3'
        with app.database() as db:
            db.executescript(app.SCHEMA)
            password = app.password_hash('test-password')
            db.executemany('INSERT INTO users(email,name,password,admin) VALUES(?,?,?,?)', [
                ('fin@test.local', 'Financeiro', password, 1),
                ('field@test.local', 'Colaborador', password, 0),
            ])
        self.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.App)
        self.addCleanup(self.server.server_close)
        host = f'127.0.0.1:{self.server.server_port}'
        self.server.origins = {host: 'http://' + host}
        self.server.login_lock = threading.Lock()
        self.server.login_attempts = {}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.admin, self.employee = Client(self.server), Client(self.server)

    def enroll_admin(self, client=None):
        """Completa o cadastro obrigatório de MFA do admin; devolve (segredo, códigos)."""
        client = client or self.admin
        status, body, _ = client.request('/account/mfa/setup')
        if status != 200:
            client.login('fin@test.local')
            status, body, _ = client.request('/account/mfa/setup')
        self.assertEqual(status, 200)
        secret = re.search(rb'Segredo: <code>([A-Z2-7]+)</code>', body)[1].decode()
        code = totp.code_at(secret, totp.counter())
        status, body, _ = client.request('/account/mfa/setup', {'csrf': client.csrf, 'code': code})
        self.assertEqual(status, 200)
        self.assertIn('Códigos de recuperação'.encode(), body)
        codes = [match.decode() for match in re.findall(rb'<li><code>([0-9]{4}-[0-9]{4})</code></li>', body)]
        self.assertEqual(len(codes), 8)
        return secret, codes

    def mfa_step(self, client, code):
        status, body, _ = client.request('/login/mfa')
        self.assertEqual(status, 200)
        challenge = re.search(rb'name="login_csrf" value="([a-f0-9]+)"', body)[1].decode()
        return client.request('/login/mfa', {'code': code, 'login_csrf': challenge})

    def test_admin_without_mfa_is_forced_to_enroll(self):
        self.admin.login('fin@test.local')
        for path in ('/', '/expenses', '/closing', '/wallets'):
            status, _, location = self.admin.request(path)
            self.assertEqual(status, 303)
            self.assertEqual(location, '/account/mfa/setup')
        status, body, _ = self.admin.request('/account/mfa/setup')
        self.assertEqual(status, 200)
        secret = re.search(rb'Segredo: <code>([A-Z2-7]+)</code>', body)[1].decode()
        self.assertIn(b'otpauth://totp/', body)
        status, body, _ = self.admin.request('/account/mfa/setup', {'csrf': self.admin.csrf, 'code': '000000'})
        self.assertEqual(status, 400)
        self.assertIn('Código inválido'.encode(), body)
        secret, codes = self.enroll_admin()
        status, body, _ = self.admin.request('/')
        self.assertEqual(status, 200)
        self.assertIn(b'Vis\xc3\xa3o geral', body)
        with app.database() as db:
            row = db.execute('SELECT mfa_secret, mfa_enabled, mfa_last_counter FROM users WHERE id=1').fetchone()
            self.assertEqual(row['mfa_enabled'], 1)
            self.assertEqual(row['mfa_secret'], secret)
            self.assertIsNotNone(row['mfa_last_counter'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM recovery_codes WHERE user_id=1 AND used=0').fetchone()[0], 8)

    def test_second_factor_and_replay_rejected(self):
        secret, _ = self.enroll_admin()
        client = Client(self.server)
        self.assertEqual(client.login_status('fin@test.local', 'test-password'), 303)
        code = totp.code_at(secret, totp.counter() + 1)
        status, _, location = self.mfa_step(client, code)
        self.assertEqual(status, 303)
        self.assertEqual(location, '/')
        self.assertIn(b'Vis\xc3\xa3o geral', client.request('/')[1])
        other = Client(self.server)
        self.assertEqual(other.login_status('fin@test.local', 'test-password'), 303)
        status, body, _ = self.mfa_step(other, code)
        self.assertEqual(status, 401)
        self.assertIn('Código inválido'.encode(), body)

    def test_wrong_code_is_rejected(self):
        secret, _ = self.enroll_admin()
        client = Client(self.server)
        self.assertEqual(client.login_status('fin@test.local', 'test-password'), 303)
        status, body, _ = self.mfa_step(client, '000000')
        self.assertEqual(status, 401)
        self.assertIn('Código inválido'.encode(), body)
        code = totp.code_at(secret, totp.counter() + 1)
        status, _, location = self.mfa_step(client, code)
        self.assertEqual(status, 303)
        self.assertEqual(location, '/')

    def test_recovery_code_works_once(self):
        _, codes = self.enroll_admin()
        client = Client(self.server)
        self.assertEqual(client.login_status('fin@test.local', 'test-password'), 303)
        status, _, location = self.mfa_step(client, codes[0])
        self.assertEqual(status, 303)
        self.assertEqual(location, '/')
        with app.database() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM recovery_codes WHERE user_id=1 AND used=1').fetchone()[0], 1)
        other = Client(self.server)
        self.assertEqual(other.login_status('fin@test.local', 'test-password'), 303)
        status, body, _ = self.mfa_step(other, codes[0])
        self.assertEqual(status, 401)
        self.assertIn('Código inválido'.encode(), body)

    def test_mfa_code_rate_limit(self):
        self.enroll_admin()
        client = Client(self.server)
        self.assertEqual(client.login_status('fin@test.local', 'test-password'), 303)
        status, body, _ = client.request('/login/mfa')
        self.assertEqual(status, 200)
        challenge = re.search(rb'name="login_csrf" value="([a-f0-9]+)"', body)[1].decode()
        for _ in range(7):
            status, _, _ = client.request('/login/mfa', {'code': '000000', 'login_csrf': challenge})
            self.assertEqual(status, 401)
        status, _, _ = client.request('/login/mfa', {'code': '000000', 'login_csrf': challenge})
        self.assertEqual(status, 429)

    def test_mfa_page_without_challenge_redirects(self):
        client = Client(self.server)
        status, _, location = client.request('/login/mfa')
        self.assertEqual((status, location), (303, '/'))

    def test_expired_challenge_is_rejected(self):
        self.enroll_admin()
        client = Client(self.server)
        self.assertEqual(client.login_status('fin@test.local', 'test-password'), 303)
        with app.database() as db:
            db.execute('UPDATE mfa_challenges SET expires=unixepoch()-1')
        status, _, location = client.request('/login/mfa')
        self.assertEqual((status, location), (303, '/'))
        _, body, _ = client.request('/')
        challenge = re.search(rb'name="login_csrf" value="([a-f0-9]+)"', body)[1].decode()
        status, body, _ = client.request('/login/mfa', {'code': '123456', 'login_csrf': challenge})
        self.assertEqual(status, 401)
        self.assertIn('Verificação expirada'.encode(), body)

    def test_employee_cannot_enroll(self):
        self.employee.login('field@test.local')
        self.assertEqual(self.employee.request('/account/mfa/setup')[0], 403)
        status, _, _ = self.employee.request('/account/mfa/setup', {'csrf': self.employee.csrf, 'code': '123456'})
        self.assertEqual(status, 403)

    def test_password_change_keeps_mfa(self):
        secret, _ = self.enroll_admin()
        fields = {'csrf': self.admin.csrf, 'current_password': 'test-password',
                  'new_password': 'senha-nova-de-teste', 'confirmation': 'senha-nova-de-teste'}
        self.assertEqual(self.admin.request('/account/password', fields)[0], 200)
        with app.database() as db:
            row = db.execute('SELECT mfa_secret, mfa_enabled FROM users WHERE id=1').fetchone()
            self.assertEqual(row['mfa_enabled'], 1)
            self.assertEqual(row['mfa_secret'], secret)
        client = Client(self.server)
        self.assertEqual(client.login_status('fin@test.local', 'senha-nova-de-teste'), 303)
        self.assertEqual(client.request('/login/mfa')[0], 200)

    def test_reset_mfa_cli(self):
        self.enroll_admin()
        with (
            patch.object(sys, 'argv', ['app.py', 'reset-mfa', 'fin@test.local']),
            patch('builtins.input', return_value='fin@test.local'),
            redirect_stdout(io.StringIO())
        ):
            app.main()
        with app.database() as db:
            row = db.execute('SELECT mfa_secret, mfa_enabled, mfa_last_counter FROM users WHERE id=1').fetchone()
            self.assertEqual(tuple(row), (None, 0, None))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM recovery_codes WHERE user_id=1').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM sessions WHERE user_id=1').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM mfa_challenges WHERE user_id=1').fetchone()[0], 0)
        client = Client(self.server)
        self.assertEqual(client.login_status('fin@test.local', 'test-password'), 303)
        status, _, location = client.request('/')
        self.assertEqual((status, location), (303, '/account/mfa/setup'))

    def test_reset_mfa_cli_requires_confirmation(self):
        self.enroll_admin()
        with (
            patch.object(sys, 'argv', ['app.py', 'reset-mfa', 'fin@test.local']),
            patch('builtins.input', return_value='outro@test.local'),
            redirect_stdout(io.StringIO())
        ):
            with self.assertRaises(SystemExit):
                app.main()
        with app.database() as db:
            self.assertEqual(db.execute('SELECT mfa_enabled FROM users WHERE id=1').fetchone()[0], 1)
        with (
            patch.object(sys, 'argv', ['app.py', 'reset-mfa', 'nao-existe@test.local']),
            patch('builtins.input', return_value='nao-existe@test.local'),
            redirect_stdout(io.StringIO())
        ):
            with self.assertRaises(SystemExit):
                app.main()


if __name__ == '__main__':
    unittest.main()

class PdfStructureTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def write_pdf(self, name, with_js=False):
        writer = PdfWriter()
        writer.add_blank_page(612, 792)
        if with_js:
            writer._root_object[NameObject('/JS')] = TextStringObject('(app.alert(1))')
        path = Path(self.folder.name) / name
        with path.open('wb') as handle:
            writer.write(handle)
        return path

    def test_pdf_with_orphan_js_is_rejected(self):
        self.assertFalse(check_pdf_structure(self.write_pdf('js.pdf', with_js=True)))

    def test_pdf_without_js_is_accepted(self):
        self.assertTrue(check_pdf_structure(self.write_pdf('clean.pdf')))


if __name__ == '__main__':
    unittest.main()
