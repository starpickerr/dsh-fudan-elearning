import http.cookiejar
import io
import ipaddress
import json
import socket
import ssl
import unittest
from email.message import Message
from unittest.mock import Mock, patch
import urllib.error
import urllib.request
from urllib.response import addinfourl

from elearning_mcp.client import Canvas, SafeRedirect, _DownloadHTTPSHandler, _PinnedHTTPSConnection, _public_dns, transfer_url
from elearning_mcp.errors import SyncError

BASE = 'https://elearning.fudan.edu.cn'


class Response(io.BytesIO):
    def __init__(self, value=None, status=200, headers=None):
        super().__init__(json.dumps(value).encode())
        self.status = status
        self.headers = {'Content-Type': 'application/json', **(headers or {})}


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.client = Canvas({'base_url': BASE, 'token': 'synthetic-token', 'request_interval': 0}, Mock(), auto_login=False)

    def test_post_sends_csrf_with_cookies_or_token_without_retry(self):
        opener = Mock()
        opener.open.return_value = Response({'id': 1})
        with patch('urllib.request.build_opener', return_value=opener):
            self.assertEqual(self.client.post('/api/v1/example', {'values[]': ['1', '2']}), {'id': 1})
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header('Authorization'), 'Bearer synthetic-token')
        self.assertEqual(request.data, b'values%5B%5D=1&values%5B%5D=2')
        self.client.token = ''
        self.client.cookie_jar.set_cookie(http.cookiejar.Cookie(
            0, '_csrf_token', 'synthetic%2Bcsrf', None, False, 'elearning.fudan.edu.cn', False, False,
            '/', True, True, None, True, None, None, {}, False))
        opener.open.return_value = Response({'id': 2})
        with patch('urllib.request.build_opener', return_value=opener):
            self.client.post('/api/v1/example', {})
        self.assertEqual(opener.open.call_args.args[0].get_header('X-csrf-token'), 'synthetic+csrf')
        for error, code in [(TimeoutError(), 'submission_unknown'),
                            (urllib.error.HTTPError(BASE, 503, 'service error', {}, None), 'submission_unknown'),
                            (urllib.error.HTTPError(BASE, 403, 'denied', {}, None), 'submission_rejected')]:
            opener.reset_mock()
            opener.open.side_effect = error
            with patch('urllib.request.build_opener', return_value=opener), self.assertRaises(SyncError) as caught:
                self.client.post('/api/v1/example', {})
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(opener.open.call_count, 1)

    def test_streamed_multipart_file_last_no_canvas_credentials_and_redirect_confirmed(self):
        seen = []
        target = 'https://files.example.com/upload'
        confirmation = BASE + '/api/v1/files/101/create_success?uuid=synthetic'

        def upload(request, timeout):
            seen.append(request)
            content = b''.join(request.data)
            self.assertIn(b'name="policy"\r\n\r\nopaque', content)
            self.assertIn('filename="答案.pdf"'.encode(), content)
            self.assertIn(b'\x00binary\xff', content)
            self.assertLess(content.index(b'name="policy"'), content.index(b'name="file"'))
            self.assertEqual(int(request.get_header('Content-length')), len(content))
            self.assertIsNone(request.get_header('Cookie'))
            self.assertIsNone(request.get_header('Authorization'))
            self.assertIsNone(request.get_header('X-csrf-token'))
            raise urllib.error.HTTPError(target, 303, 'see other', {'Location': confirmation}, io.BytesIO())

        opener = Mock()
        opener.open.side_effect = upload
        with patch.object(self.client, 'post', return_value={'upload_url': target, 'upload_params': {'policy': 'opaque'}}), \
             patch.object(self.client, 'get', return_value=({'id': 101}, None)) as get, \
             patch('urllib.request.build_opener', return_value=opener), \
             patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 443))]):
            self.assertEqual(self.client.upload_file('/prepare', io.BytesIO(b'\x00binary\xff'), '答案.pdf', 8), {'id': 101})
        get.assert_called_once_with(confirmation)
        self.assertEqual(len(seen), 1)

    def test_upload_accepts_201_json_and_rejects_untrusted_confirmation(self):
        opener = Mock()
        params = {'upload_url': BASE + '/upload', 'upload_params': {}}
        with patch.object(self.client, 'post', return_value=params), patch('urllib.request.build_opener', return_value=opener):
            opener.open.return_value = Response({'id': 101}, 201)
            self.assertEqual(self.client.upload_file('/prepare', io.BytesIO(b'file'), 'a.pdf', 4), {'id': 101})
            for location in ['http://elearning.fudan.edu.cn/api/v1/files/101', 'https://evil.invalid/api/v1/files/101', BASE + '/login']:
                opener.open.return_value = Response(None, 201, {'Location': location})
                with self.assertRaises(SyncError):
                    self.client.upload_file('/prepare', io.BytesIO(b'file'), 'a.pdf', 4)

    def test_transfer_targets_reject_private_network_and_redirects_strip_secrets(self):
        for url in ['http://files.example.com/x', 'https://user:secret@files.example.com/x', 'https://127.0.0.1/x']:
            with self.subTest(url=url), patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('127.0.0.1', 443))]), self.assertRaises(SyncError):
                transfer_url(url, self.client.origin)
        request = urllib.request.Request(BASE + '/files/1/download', headers={
            'Authorization': 'secret', 'Cookie': 'secret', 'X-CSRF-Token': 'secret'})
        with patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 443))]):
            redirected = SafeRedirect().redirect_request(request, None, 302, '', {}, 'https://files.example.com/file')
        self.assertFalse(any(key.lower() in ('authorization', 'cookie', 'x-csrf-token') for key, _ in redirected.header_items()))
        with patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('10.0.0.1', 443))]), self.assertRaises(SyncError):
            SafeRedirect().redirect_request(request, None, 302, '', {}, 'https://private.example.com/file')

    def test_transfer_dns_distinguishes_proxy_fake_ip_from_private_targets(self):
        for address, code in [('198.18.0.25', 'proxy_dns_fake_ip'),
                              ('198.19.255.254', 'proxy_dns_fake_ip'),
                              ('2001:2::69', 'proxy_dns_fake_ip'),
                              ('127.0.0.1', 'file_server_blocked'),
                              ('10.0.0.1', 'file_server_blocked')]:
            with self.subTest(address=address), patch('socket.getaddrinfo',
                    return_value=[(2, 1, 6, '', (address, 443))]):
                with self.assertRaises(SyncError) as error:
                    transfer_url('https://files.example.com/file?token=secret', self.client.origin)
                self.assertEqual(error.exception.code, code)
        with patch('socket.getaddrinfo', side_effect=socket.gaierror()):
            with self.assertRaises(SyncError) as error:
                transfer_url('https://files.example.com/file', self.client.origin)
            self.assertEqual(error.exception.code, 'network_dns_error')

    def test_only_downloads_recover_fake_ip_or_school_split_dns(self):
        handler = _DownloadHTTPSHandler(self.client.origin)
        address = ipaddress.ip_address('93.184.216.34')
        for host, fake in [('files.example.com', '198.18.0.25'),
                           ('files.example.com', '2001:2::69'),
                           ('files.fudan.edu.cn', '10.108.70.66')]:
            request = urllib.request.Request(f'https://{host}/file?signature=private')
            rows = [(0, 0, 0, '', (fake, 443))]
            with self.subTest(host=host, answer=fake), patch('socket.getaddrinfo', return_value=rows), \
                    patch('elearning_mcp.client._public_dns', return_value=address) as public_dns, \
                    patch.object(handler, 'do_open') as connect:
                handler.https_open(request)
                self.assertEqual(connect.call_args.args[0].keywords, {'address': address})
                public_dns.assert_called_once_with(host)
        for addresses in [('10.0.0.1',), ('198.18.0.25', '127.0.0.1')]:
            with patch('socket.getaddrinfo', return_value=[(0, 0, 0, '', (ip, 443)) for ip in addresses]), \
                    patch('elearning_mcp.client._public_dns') as public_dns, self.assertRaises(SyncError) as caught:
                handler.https_open(urllib.request.Request('https://files.example.com/file'))
            self.assertEqual(caught.exception.code, 'file_server_blocked')
            public_dns.assert_not_called()

    def test_public_dns_uses_only_hostname_and_rejects_non_public_answers(self):
        opener = Mock()
        with patch('urllib.request.build_opener', return_value=opener):
            opener.open.return_value = Response({'Status': 0, 'Answer': [{'type': 1, 'data': '93.184.216.34'}]})
            self.assertEqual(str(_public_dns('files.example.com')), '93.184.216.34')
            request = opener.open.call_args.args[0]
            self.assertEqual(request.full_url, 'https://dns.alidns.com/resolve?name=files.example.com&type=1')
            opener.open.return_value = Response({'Status': 0, 'Answer': [{'type': 1, 'data': '10.0.0.1'}]})
            with self.assertRaises(ValueError):
                _public_dns('files.example.com')

    def test_download_redirect_recovers_without_forwarding_canvas_authentication(self):
        handler = next(handler for handler in self.client.download_opener.handlers
                       if isinstance(handler, _DownloadHTTPSHandler))
        cdn = 'https://files.example.com/course?signature=fixture'
        address = ipaddress.ip_address('93.184.216.34')

        def reply(connection, request, **kwargs):
            headers = Message()
            if request.full_url == cdn:
                self.assertEqual(connection.keywords['address'], address)
                self.assertIsNone(request.get_header('Authorization'))
                self.assertIsNone(request.get_header('Cookie'))
                headers['Content-Type'] = 'application/pdf'
                result = addinfourl(io.BytesIO(b'%PDF-fixture'), headers, cdn, 200)
                result.msg = 'OK'
                return result
            self.assertEqual(request.get_header('Authorization'), 'Bearer synthetic-token')
            headers['Location'] = cdn
            result = addinfourl(io.BytesIO(), headers, request.full_url, 302)
            result.msg = 'Found'
            return result

        with patch('socket.getaddrinfo', return_value=[(0, 0, 0, '', ('198.18.0.25', 443))]), \
                patch('elearning_mcp.client._public_dns', return_value=address), \
                patch.object(handler, 'do_open', side_effect=reply):
            with self.client.open('/files/101/download', api=False) as response:
                self.assertEqual(response.read(), b'%PDF-fixture')

    def test_recovered_connections_pin_direct_or_proxy_but_keep_tls_hostname(self):
        address = ipaddress.ip_address('93.184.216.34')
        for proxy in (False, True):
            context, connection = Mock(), Mock()
            target = 'files.example.com'
            actual = 'proxy.example.com' if proxy else target
            client = _PinnedHTTPSConnection(actual, address=address, context=context)
            if proxy:
                client.set_tunnel(target, 443, {'Proxy-Authorization': 'synthetic'})
            with patch('socket.create_connection', return_value=connection) as direct, \
                    patch('http.client.HTTPSConnection._tunnel') as tunnel:
                client._create_connection = direct
                def connect_tunnel():
                    self.assertEqual(client._tunnel_host, str(address))
                    self.assertEqual(client._tunnel_headers['Host'], '93.184.216.34:443')
                    self.assertEqual(client._tunnel_headers['Proxy-Authorization'], 'synthetic')
                tunnel.side_effect = connect_tunnel
                client.connect()
            self.assertEqual(direct.call_args.args[0][0], actual if proxy else str(address))
            self.assertEqual(tunnel.call_count, int(proxy))
            context.wrap_socket.assert_called_once_with(connection, server_hostname=target)

    def test_read_failures_report_network_or_school_category(self):
        failures = [(urllib.error.URLError(socket.gaierror()), 'network_dns_error'),
                    (urllib.error.URLError(ssl.SSLError()), 'network_tls_error'),
                    (urllib.error.URLError(TimeoutError()), 'network_timeout'),
                    (PermissionError(), 'network_permission_denied'),
                    (urllib.error.HTTPError(BASE, 403, 'secret', {}, None), 'school_access_denied'),
                    (urllib.error.HTTPError(BASE, 404, 'secret', {}, None), 'school_file_unavailable')]
        for failure, code in failures:
            with self.subTest(code=code), patch.object(self.client.opener, 'open', side_effect=failure), \
                    patch.object(self.client, 'wait'):
                with self.assertRaises(SyncError) as error:
                    self.client.open('/api/v1/files/10')
                self.assertEqual(error.exception.code, code)


if __name__ == '__main__':
    unittest.main()
