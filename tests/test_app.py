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

from newtech import app
from newtech.reporting import closing_period, closing_rows, operational_date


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

    def login(self, email):
        status = self.login_status(email, 'test-password')
        if status != 303:
            raise AssertionError(f'Login failed: {status}')
        _, body, _ = self.request('/')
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
            db.executemany('INSERT INTO users VALUES(?,?,?,?,?)', [
                (1, 'fin@test.local', 'Financeiro', password, 1),
                (2, 'field@test.local', 'Colaborador', password, 0),
                (3, 'other@test.local', '=Nome de teste', password, 0),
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
        self.admin.login('fin@test.local')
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
        second.login('fin@test.local')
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


if __name__ == '__main__':
    unittest.main()
