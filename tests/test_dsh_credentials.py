import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from elearning_mcp.dsh_credentials import DshCredentialStore
from elearning_mcp.server import create_server
from elearning_mcp.service import ElearningService
from elearning_mcp.store import account_id, write_json

ACCOUNT = {'username': 'synthetic', 'password': 'synthetic-password'}


class DshCredentialTest(unittest.TestCase):
    def test_course_scope_applies_to_briefing_and_direct_model_reads(self):
        with tempfile.TemporaryDirectory() as folder:
            store = DshCredentialStore(folder, ACCOUNT)
            cfg = store.load_settings()
            scope = Path(folder) / f'{account_id(cfg)}-course-scope.json'
            write_json(scope, ['42'])
            courses = [{'id': 42, 'name': 'Allowed'}, {'id': 43, 'name': 'Hidden'}]
            canvas = Mock()
            canvas.list.side_effect = lambda path, params=None: courses if path == '/api/v1/courses' else []
            canvas.get.return_value = ({'id': 42}, None)
            service = ElearningService(folder, store=store, client_factory=lambda _: canvas)
            self.assertEqual(service.list_courses(), [{'id': '42', 'name': 'Allowed'}])
            self.assertEqual(len(service.list_courses(catalog=True)), 2)
            with patch('elearning_mcp.service.ElearningSource') as source:
                source.return_value.fetch.return_value = Mock(items=[], errors=[], cursors={})
                service.fetch(since='2026-01-01T00:00:00Z', until='2026-01-02T00:00:00Z', cursors={})
                self.assertEqual(source.call_args.args[0]['courses'], ['42'])
            for call in (lambda: service.fetch(course_ids=['43']),
                         lambda: service.list_files(course_ids=['43']),
                         lambda: service.download_file('43', '10', 'ignored'),
                         lambda: service.get_assignment('43', '20'),
                         lambda: service.submit_assignment('43', '20', [], 0)):
                with self.assertRaises(PermissionError):
                    call()
            other = DshCredentialStore(folder, {**ACCOUNT, 'username': 'other-student'})
            self.assertNotIn('model_course_ids', other.load_settings())
            write_json(scope, None)
            self.assertEqual(len(service.list_courses()), 2)

    def test_no_legacy_secret_reads_or_secret_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_json(root / 'elearning.json', {'username': 'synthetic', 'password': 'stella-keychain:v1:unused',
                        'token': 'old-token', 'base_url': 'https://untrusted.invalid', 'courses': ['10']})
            store = DshCredentialStore(root, ACCOUNT)
            cfg = store.load_settings()
            self.assertEqual(cfg['password'], ACCOUNT['password'])
            self.assertEqual(cfg['token'], '')
            self.assertEqual(cfg['base_url'], 'https://elearning.fudan.edu.cn')
            self.assertEqual(cfg['courses'], ['10'])
            write_json(store.session_path(cfg), {'credential': 'stella-keychain:v1:unused'})
            before = {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}
            with self.assertRaises(FileNotFoundError):
                store.load_session(cfg)
            store.save_session(cfg, {'cookies': [{'value': 'synthetic-cookie'}]})
            self.assertEqual(store.load_session(cfg)['cookies'][0]['value'], 'synthetic-cookie')
            copy = store.load_session(cfg)
            copy['cookies'].clear()
            self.assertTrue(store.load_session(cfg)['cookies'])
            self.assertEqual(before, {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()})
            with self.assertRaises(PermissionError):
                store.save_settings({'password': 'forged'})
            other = DshCredentialStore(root, {**ACCOUNT, 'username': 'another'})
            self.assertEqual(other.load_settings()['courses'], [])
            with self.assertRaises(FileNotFoundError):
                other.load_session(other.load_settings())

    def test_only_explicit_dsh_credentials_are_accepted_and_removed_from_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {'STELLA_ELEARNING_CREDENTIAL': json.dumps(ACCOUNT)}):
                store = DshCredentialStore.from_environment(folder)
                self.assertNotIn('STELLA_ELEARNING_CREDENTIAL', os.environ)
                self.assertEqual(store.load_settings()['username'], 'synthetic')
            for value in ['', 'invalid', '{}', '{"username": "synthetic", "password": 42}']:
                with patch.dict(os.environ, {'STELLA_ELEARNING_CREDENTIAL': value}):
                    with self.assertRaises(ValueError):
                        DshCredentialStore.from_environment(folder)
                    self.assertNotIn('STELLA_ELEARNING_CREDENTIAL', os.environ)
            with self.assertRaises(ValueError):
                create_server(folder, legacy_dir=folder, dsh_credentials=True)
            with self.assertRaises(ValueError):
                create_server(folder, hosted_connector=True, dsh_credentials=True)


class DshWireTest(unittest.IsolatedAsyncioTestCase):
    async def test_briefing_recovers_when_expired_canvas_session_redirects_to_fudan_sso(self):
        root = Path(__file__).resolve().parents[1]
        bootstrap = '''
import asyncio
from email.message import Message
import io
import json
import urllib.parse
from urllib.response import addinfourl
from unittest.mock import patch

from elearning_mcp.dsh_credentials import DshCredentialStore
from elearning_mcp.server import main

original = DshCredentialStore.from_raw

def cookie(value):
    return {'cookies': [{'name': 'canvas_session', 'value': value, 'domain': 'elearning.fudan.edu.cn'}]}

def expired_store(root, raw):
    store = original(root, raw)
    store.save_session(store.load_settings(), cookie('expired'))
    return store

def https_open(handler, request):
    assert request.host == 'elearning.fudan.edu.cn', 'API cookies must not reach SSO'
    path = urllib.parse.urlsplit(request.full_url).path
    headers = Message()
    if request.get_header('Cookie') == 'canvas_session=expired':
        headers['Location'] = 'https://id.fudan.edu.cn/ac/?synthetic-ticket'
        reply = addinfourl(io.BytesIO(), headers, request.full_url, 302)
        reply.msg = 'Found'
        return reply
    assert request.get_header('Cookie') == 'canvas_session=renewed'
    assert path in ('/api/v1/users/self/profile', '/api/v1/courses'), path
    headers['Content-Type'] = 'application/json'
    reply = addinfourl(io.BytesIO(json.dumps({'id': 42} if path.endswith('/profile') else []).encode()),
                       headers, request.full_url, 200)
    reply.msg = 'OK'
    return reply

def renew(config, store, **kwargs):
    assert store.load_session(config) == cookie('expired')
    store.save_session(config, cookie('renewed'))

with patch.object(DshCredentialStore, 'from_raw', side_effect=expired_store), \\
     patch('urllib.request.getproxies', return_value={}), \\
     patch('urllib.request.HTTPSHandler.https_open', new=https_open), \\
     patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('198.18.0.15', 443))]), \\
     patch('elearning_mcp.client.login', new=renew):
    asyncio.run(main())
'''
        with tempfile.TemporaryDirectory() as folder:
            parameters = StdioServerParameters(command=sys.executable,
                args=['-c', bootstrap, '--data-dir', folder, '--dsh-credentials'], cwd=str(root),
                env={'ALCOR_ELEARNING_CREDENTIAL': json.dumps(ACCOUNT), 'PYTHONDONTWRITEBYTECODE': '1'})
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), timeout=10)
                    result = await session.call_tool('fetch', {'since': '2026-01-01T00:00:00Z',
                        'until': '2026-01-02T00:00:00Z', 'cursors': {}})
                    self.assertFalse(result.isError, result.content)
                    self.assertEqual(result.structuredContent['value']['status'], 'completed')

    async def test_query_transfer_tools_and_forged_admin_write_refusal(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            parameters = StdioServerParameters(command=sys.executable,
                args=[str(root / 'mcp_server.py'), '--data-dir', folder, '--dsh-credentials'],
                env={'HOME': folder, 'STELLA_ELEARNING_CREDENTIAL': json.dumps(ACCOUNT), 'PYTHONDONTWRITEBYTECODE': '1'})
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), timeout=10)
                    inventory = await session.list_tools()
                    self.assertEqual({tool.name for tool in inventory.tools}, {'list_courses', 'fetch', 'list_files', 'download_file', 'get_assignment', 'submit_assignment'})
                    for tool in inventory.tools:
                        self.assertEqual(tool.annotations.readOnlyHint, tool.name not in {'download_file', 'submit_assignment'})
                    self.assertFalse(next(tool for tool in inventory.tools if tool.name == 'download_file').annotations.destructiveHint)
                    self.assertNotIn('synthetic-password', inventory.model_dump_json())
                    rejected = await session.call_tool('save_settings', {'payload': {'password': 'never-persist'}})
                    self.assertTrue(rejected.isError)
            self.assertFalse((Path(folder) / 'elearning.json').exists())

    async def test_failures_keep_categories_and_hide_secrets_on_wire(self):
        root = Path(__file__).resolve().parents[1]
        bootstrap = '''
import asyncio
import sqlite3
from unittest.mock import patch
from elearning_mcp.errors import DownloadSizeMismatch, SyncError
from elearning_mcp.server import main
failures = iter([SyncError('synthetic-secret', code=code) for code in
            ['browser_unavailable', 'browser_missing', 'network_error', 'login_form_error', 'login_timeout',
             'network_dns_error', 'network_tls_error', 'network_timeout', 'network_permission_denied',
             'proxy_dns_fake_ip', 'file_server_blocked', 'local_file_error',
             'school_access_denied', 'school_file_unavailable', 'school_http_error']] + [sqlite3.OperationalError('synthetic-secret'),
              DownloadSizeMismatch(100, 13), SyncError('synthetic-secret', code='download_incomplete'),
              SyncError('synthetic-secret', code='download_integrity_error')])
def courses(self):
    raise next(failures)
with patch('elearning_mcp.server.ElearningService.list_courses', new=courses):
    asyncio.run(main())
'''
        with tempfile.TemporaryDirectory() as folder:
            parameters = StdioServerParameters(command=sys.executable,
                args=['-c', bootstrap, '--data-dir', folder, '--dsh-credentials'], cwd=str(root),
                env={'HOME': folder, 'STELLA_ELEARNING_CREDENTIAL': json.dumps(ACCOUNT), 'PYTHONDONTWRITEBYTECODE': '1'})
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), timeout=10)
                    for code in ['browser_unavailable', 'browser_missing', 'network_error', 'login_form_error', 'login_timeout',
                                 'network_dns_error', 'network_tls_error', 'network_timeout', 'network_permission_denied',
                                 'proxy_dns_fake_ip', 'file_server_blocked', 'local_file_error',
                                 'school_access_denied', 'school_file_unavailable', 'school_http_error', 'storage_error',
                                 'download_size_mismatch', 'download_incomplete', 'download_integrity_error']:
                        result = await session.call_tool('list_courses', {})
                        self.assertTrue(result.isError)
                        self.assertTrue(result.content[0].text.startswith('{'), result.content[0].text)
                        self.assertEqual(json.loads(result.content[0].text)['error_code'], code)
                        self.assertNotIn('synthetic-secret', result.model_dump_json())
                        if code == 'download_size_mismatch':
                            self.assertIn('学校标注 100 字节，实际接收 13 字节', result.content[0].text)

    async def test_download_and_submit_over_real_mcp_transport_with_synthetic_canvas(self):
        root = Path(__file__).resolve().parents[1]
        bootstrap = '''
import asyncio
from unittest.mock import patch
from tests.test_assignment_transfers import Canvas
from elearning_mcp.server import main
canvas = Canvas()
with patch('elearning_mcp.service.ensure_login', return_value=canvas):
    asyncio.run(main())
'''
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder).resolve()
            homework = directory / 'answer.pdf'
            homework.write_bytes(b'%PDF-homework')
            destination = directory / 'lecture.pdf'
            parameters = StdioServerParameters(command=sys.executable,
                args=['-c', bootstrap, '--data-dir', str(directory / 'data'), '--dsh-credentials'], cwd=str(root),
                env={'HOME': str(directory), 'ALCOR_ELEARNING_CREDENTIAL': json.dumps(ACCOUNT), 'PYTHONDONTWRITEBYTECODE': '1'})
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), timeout=10)
                    downloaded = await session.call_tool('download_file', {'course_id': '42', 'file_id': '10', 'destination': str(destination)})
                    self.assertFalse(downloaded.isError, downloaded)
                    self.assertEqual(destination.read_bytes(), b'%PDF-homework')
                    duplicate = await session.call_tool('download_file', {'course_id': '42', 'file_id': '10', 'destination': str(destination)})
                    self.assertTrue(duplicate.isError)
                    self.assertEqual(json.loads(duplicate.content[0].text)['error_code'], 'destination_exists')
                    details = await session.call_tool('get_assignment', {'course_id': '42', 'assignment_id': '20'})
                    self.assertEqual(details.structuredContent['value']['submission']['attempt'], 0)
                    submitted = await session.call_tool('submit_assignment', {'course_id': '42', 'assignment_id': '20',
                        'file_paths': [str(homework)], 'expected_attempt': 0})
                    self.assertFalse(submitted.isError, submitted)
                    self.assertEqual(submitted.structuredContent['value']['status'], 'submitted')
                    invalid = await session.call_tool('submit_assignment', {'course_id': '42', 'assignment_id': '20',
                        'file_paths': [str(homework)], 'expected_attempt': -1})
                    self.assertTrue(invalid.isError)
            self.assertFalse(any(b'synthetic-password' in path.read_bytes() for path in directory.rglob('*') if path.is_file()))
