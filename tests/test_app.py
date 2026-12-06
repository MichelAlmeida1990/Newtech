import concurrent.futures
from contextlib import closing
from contextlib import redirect_stdout
import csv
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

from newtech import app, totp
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

    def request(self, path, fields=None, attachment=None, origin=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        headers = {'Cookie': '; '.join(f'{key}={value}' for key, value in self.cookies.items())}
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

    def test_confirm_reject_approve_and_retry(self):
        fields = self.credit()
        self.assertEqual(self.admin.request('/credit', fields)[0], 303)
        self.assertEqual(self.admin.request('/credit', dict(fields, amount='550'))[0], 409)
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.submit()[0], 303)
        self.assertEqual(self.submit('121')[0], 409)
        self.assertEqual(self.balances(), (50000, 38000))
        self.assertEqual(self.employee.request('/review/1/approve')[0], 403)
        approval = self.admin.request('/review/1/approve')[1]
        rejection = self.admin.request('/review/1/reject')[1]
        self.assertNotIn(b'name="reason"', approval)
        self.assertIn(b'action="/review/1/reject"', rejection)
        self.assertNotIn(b'action="/review/1/approve"', rejection)
        self.assertEqual(self.admin.request('/review/1/reject', dict(csrf=self.admin.csrf, reason=''))[0], 400)
        self.assertEqual(self.admin.request('/review/1/reject', dict(csrf=self.admin.csrf, reason='Revisar'))[0], 303)
        self.assertEqual(self.balances(), (50000, 50000))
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
        self.credit()
        today = app.dt.datetime.now(app.SAO_PAULO).date().isoformat()
        self.assertEqual(self.submit(day=today)[0], 303)
        self.assertEqual(self.admin.request('/review/1/approve', {'csrf': self.admin.csrf})[0], 303)
        weekly = self.admin.request('/')[1]
        month = self.employee.request('/?period=28')[1]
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

    def test_employee_resubmits_rejected_expense_once_with_auditable_history(self):
        self.credit()
        self.assertEqual(self.submit()[0], 303)
        url = '/expenses/1/resubmit'
        self.assertEqual(self.employee.request(url)[0], 303)
        self.assertEqual(self.submit(key='c', original=1)[0], 404)
        self.assertEqual(self.admin.request('/review/1/reject', {
            'csrf': self.admin.csrf, 'reason': 'Anexar foto legível'
        })[0], 303)
        self.assertEqual(self.balances(), (50000, 50000))

        code, page, _ = self.employee.request(url)
        self.assertEqual(code, 200)
        self.assertIn('Anexar foto legível'.encode(), page)
        self.assertIn(b'value="120,00"', page)
        self.assertIn(b'name="original" value="1"', page)
        invalid, preserved, _ = self.submit(key='c', original=1, attachment=b'invalid')
        self.assertEqual(invalid, 400)
        self.assertIn(b'name="original" value="1"', preserved)

        outsider = Client(self.server)
        outsider.login('other@test.local')
        self.assertEqual(outsider.request(url)[0], 404)
        self.assertEqual(self.submit(key='c', original=1, client=outsider)[0], 404)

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
