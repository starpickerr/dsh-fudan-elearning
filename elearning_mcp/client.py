"""Canvas API、网络请求与浏览器登录。"""
from contextlib import ExitStack, contextmanager
from functools import partial
import http.cookiejar
import http.client
import ipaddress
import json
import logging
import os
import re
import sys
import socket
import ssl
import mimetypes
import time
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from .errors import LoginRequired, SyncCancelled, SyncError
from .utils import next_link

LOGGER = logging.getLogger("stella.elearning")
_SCHOOL_HOST = "elearning.fudan.edu.cn"
_SSO_HOST = "id.fudan.edu.cn"
_FAKE_IP = (ipaddress.ip_network('198.18.0.0/15'), ipaddress.ip_network('2001:2::/48'))


def transfer_url(url, origin):
    _transfer_address(url, origin)
    return url


def _public_address(address):
    return address.is_global and not address.is_multicast


def _public_dns(host):
    # Send only the hostname, never a course URL or its signed query.
    opener = urllib.request.build_opener(NoWriteRedirect())
    for record_type in (1, 28):
        query = urllib.parse.urlencode({'name': host, 'type': record_type})
        request = urllib.request.Request(f'https://dns.alidns.com/resolve?{query}',
                                         headers={'Accept': 'application/dns-json'})
        with opener.open(request, timeout=5) as response:
            payload = json.loads(response.read(16384))
        if payload.get('Status') != 0:
            raise ValueError('Public DNS lookup failed')
        addresses = [ipaddress.ip_address(row['data']) for row in payload.get('Answer', [])
                     if row.get('type') == record_type]
        if addresses:
            if not all(_public_address(address) and address.version == (4 if record_type == 1 else 6)
                       for address in addresses):
                raise ValueError('Public DNS did not return only public addresses')
            return addresses[0]
    raise ValueError('No public file address')


def _transfer_address(url, origin, *, recover_download=False):
    parsed = urllib.parse.urlparse(url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.fragment or parsed.port not in (None, 443)):
        raise SyncError('文件传输地址无效。', code='invalid_file')
    if parsed.netloc == origin:
        return None
    host = parsed.hostname
    try:
        addresses = [ipaddress.ip_address(row[4][0]) for row in
                     socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    except OSError:
        raise SyncError('无法解析文件服务器地址。', code='network_dns_error') from None
    if addresses and all(_public_address(address) for address in addresses):
        return None
    fake = {address for address in addresses if any(address in network for network in _FAKE_IP)}
    private = {address for address in addresses if not _public_address(address)} - fake
    school = origin == _SCHOOL_HOST and host.rstrip('.').endswith('.fudan.edu.cn')
    safe_hostname = re.fullmatch(r'(?=.{1,253}\.?$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}\.?', host)
    if recover_download and safe_hostname and addresses and (school or (fake and not private)):
        try:
            return _public_dns(host)
        except (OSError, ValueError, AttributeError, KeyError, TypeError, RecursionError):
            pass
    if fake and not private:
        raise SyncError('下载域名被解析到代理 Fake-IP，未能确认可用的公网地址。', code='proxy_dns_fake_ip')
    raise SyncError('文件服务器未提供可用的公网地址。', code='file_server_blocked')


class NoWriteRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, *, check_address=True, api_origin=None):
        self.check_address = check_address
        self.api_origin = api_origin

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlparse(newurl)
        if target.scheme != "https":
            raise SyncError("服务器返回了非 HTTPS 跳转，已停止请求。")
        source = urllib.parse.urlparse(req.full_url)
        if self.api_origin == source.netloc == _SCHOOL_HOST and target.netloc == _SSO_HOST:
            # An expired Canvas API session goes through the browser login, not the file-address check.
            fp.close()
            raise LoginRequired("学校登录已失效，需要重新验证。")
        redirect = super().redirect_request(req, fp, code, msg, headers, newurl)
        # Never forward authentication headers to another host.
        if source.netloc != target.netloc:
            if self.check_address:
                transfer_url(newurl, source.netloc)
            for header, _ in redirect.header_items():
                if header.lower() in ('authorization', 'cookie', 'x-csrf-token'):
                    redirect.remove_header(header)
        return redirect


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, *, address, **kwargs):
        super().__init__(host, **kwargs)
        self._address = address

    def connect(self):
        if self._tunnel_host:
            super().connect()
            return
        self._create_connection = lambda endpoint, *args: socket.create_connection(
            (str(self._address), endpoint[1]), *args)
        super().connect()

    def _tunnel(self):
        # CONNECT must use the verified numeric address, while TLS still uses the original hostname.
        hostname, headers = self._tunnel_host, self._tunnel_headers
        authority = f'[{self._address}]' if self._address.version == 6 else str(self._address)
        self._tunnel_host = str(self._address)
        self._tunnel_headers = {key: value for key, value in headers.items() if key.lower() != 'host'}
        self._tunnel_headers['Host'] = f'{authority}:{self._tunnel_port}'
        try:
            super()._tunnel()
        finally:
            self._tunnel_host, self._tunnel_headers = hostname, headers


class _DownloadHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, origin):
        super().__init__()
        self.origin = origin

    def https_open(self, request):
        address = _transfer_address(request.full_url, self.origin, recover_download=True)
        if address is None:
            return super().https_open(request)
        return self.do_open(partial(_PinnedHTTPSConnection, address=address), request)


def cookie_matches_host(domain, host):
    domain, host = domain.lower(), host.lower()
    return domain.lstrip(".") == host or (domain.startswith(".") and host.endswith(domain))


class Canvas:
    def __init__(self, config, store, cookies=None, auto_login=True, cancel_event=None, progress_callback=None,
                 opener_factory=None, context_setup=None, login_config=None):
        self.config = config
        self.store = store
        self.base = config["base_url"].rstrip("/")
        self.origin = urllib.parse.urlparse(self.base).netloc
        self.interval = max(float(config.get("request_interval", 0.4)), 0)
        self.cancel_event = cancel_event
        self.progress_callback = progress_callback
        self.opener_factory, self.context_setup, self.login_config = opener_factory, context_setup, login_config
        # Verification during browser login must never trigger another browser login.
        self.auto_login = auto_login and cookies is None
        # Explicit browser cookies must be verified independently of any configured Token.
        self.token = "" if cookies is not None else config.get("token", "")
        try:
            self._load_cookies(cookies)
        except LoginRequired:
            if not self.auto_login or self.token:
                raise
            self._renew_login()

    def _load_cookies(self, cookies=None):
        from_browser = cookies is not None
        jar = http.cookiejar.CookieJar()
        if cookies is None and not self.token:
            try:
                cookies = self.store.load_session(self.config)["cookies"]
            except FileNotFoundError:
                raise LoginRequired("eLearning 尚无可用登录状态，请在 eLearning 设置中配置账号，或重新登录。") from None
            except (ValueError, KeyError, TypeError):
                raise LoginRequired("保存的登录状态无效，请重新登录。") from None
        if cookies is not None and not self.token:
            if not isinstance(cookies, list) or any(not isinstance(item, dict) for item in cookies):
                raise LoginRequired("保存的登录状态无效，请重新登录。")
            try:
                for item in cookies:
                    domain = item["domain"]
                    if not cookie_matches_host(domain, urllib.parse.urlparse(self.base).hostname):
                        continue
                    expiry = float(item.get("expires", -1))
                    jar.set_cookie(http.cookiejar.Cookie(
                        version=0, name=item["name"], value=item["value"], port=None,
                        port_specified=False, domain=domain, domain_specified=domain.startswith("."),
                        domain_initial_dot=domain.startswith("."), path=item.get("path", "/"),
                        path_specified=True, secure=item.get("secure", True),
                        expires=int(expiry) if expiry >= 0 else None, discard=expiry < 0,
                        comment=None, comment_url=None, rest={}, rfc2109=False))
            except (KeyError, ValueError, TypeError, AttributeError):
                raise LoginRequired("保存的登录状态无效，请重新登录。") from None
        jar.clear_expired_cookies()
        if not self.token and not list(jar):
            raise LoginRequired("登录状态中没有可用的 elearning Cookie，请重新登录。")
        self.cookie_jar = jar
        self.opener = (self.opener_factory(jar, from_browser=from_browser) if self.opener_factory is not None else
                       urllib.request.build_opener(SafeRedirect(api_origin=self.origin),
                                                   urllib.request.HTTPCookieProcessor(jar)))
        self.download_opener = (self.opener if self.opener_factory is not None else
                                urllib.request.build_opener(SafeRedirect(check_address=False),
                                                           urllib.request.HTTPCookieProcessor(jar),
                                                           _DownloadHTTPSHandler(self.origin)))

    def _renew_login(self):
        self.check_cancelled()
        LOGGER.info("尚未登录或 Cookie 已失效，正在连接 eLearning……")
        LOGGER.info("开始自动登录")
        try:
            config = self.login_config() if self.login_config is not None else self.config
            login(config, self.store, cancel_event=self.cancel_event, progress_callback=self.progress_callback,
                  opener_factory=self.opener_factory, context_setup=self.context_setup)
            self._load_cookies()
        except SyncCancelled:
            raise
        except (SyncError, OSError) as error:
            LOGGER.warning("自动登录失败（%s）", type(error).__name__)
            if isinstance(error, SyncError):
                raise
            raise SyncError("连接失败，请检查网络。", code="network_error") from None
        LOGGER.info("自动登录完成")

    def session_data(self):
        # Include cookies refreshed by the verification response, not just the browser snapshot.
        host = urllib.parse.urlparse(self.base).hostname
        return {"cookies": [{"name": item.name, "value": item.value, "domain": item.domain,
                             "path": item.path, "secure": item.secure,
                             "expires": item.expires if item.expires is not None else -1}
                            for item in self.cookie_jar if cookie_matches_host(item.domain, host)]}

    def open(self, url, api=True):
        self.check_cancelled()
        try:
            return self._open(url, api)
        except LoginRequired:
            if not self.auto_login or self.token:
                raise
            self._renew_login()
            # Retry this request once, preserving the current selection and download progress.
            # A second authentication failure propagates instead of reopening browsers in a loop.
            return self._open(url, api)

    def _open(self, url, api=True):
        self.check_cancelled()
        url = urllib.parse.urljoin(self.base + "/", url)
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https":
            raise SyncError("只允许 HTTPS 请求。")
        if api and parsed.netloc != self.origin:
            raise SyncError("接口分页地址不属于 elearning，已停止请求。")
        headers = {"User-Agent": "FudanCourseSync/1.0", "Accept": "application/json" if api else "*/*"}
        if self.token and parsed.netloc == self.origin:
            headers["Authorization"] = "Bearer " + self.token
        for attempt in range(4):
            self.wait(self.interval)
            try:
                # A cancelled agent must not hold its session behind a 60 s socket read.
                opener = self.opener if api else self.download_opener
                response = opener.open(urllib.request.Request(url, headers=headers),
                                       timeout=5 if self.cancel_event is not None else 60)
                if self.cancel_event is not None and self.cancel_event.is_set():
                    response.close()
                    raise SyncCancelled("eLearning 读取已取消")
                if api and (urllib.parse.urlparse(response.geturl()).netloc != self.origin or
                            "json" not in response.headers.get("Content-Type", "").lower()):
                    response.close()
                    raise LoginRequired("登录已失效，或站点未返回接口数据，请重新登录。")
                if not api and any(kind in response.headers.get("Content-Type", "").lower()
                                   for kind in ("text/html", "application/json")) and not response.headers.get(
                                       "Content-Disposition", "").lower().startswith("attachment"):
                    response.close()
                    raise LoginRequired("下载返回了登录或错误页面，未保存为课件。")
                return response
            except urllib.error.HTTPError as error:
                code, retry = error.code, error.headers.get("Retry-After", "")
                error.close()
                if code == 401:
                    raise LoginRequired("eLearning 登录已失效，请在 eLearning 设置中重新登录。") from None
                if code in (429, 500, 502, 503, 504) and attempt < 3:
                    self.wait(min(int(retry), 30) if retry.isdigit() else 2 ** attempt)
                    continue
                category = ('school_access_denied' if code == 403 else
                            'school_file_unavailable' if code == 404 else 'school_http_error')
                raise SyncError("网站返回 HTTP {}。".format(code), code=category) from None
            except PermissionError:
                raise SyncError("系统拒绝了学校网络连接。", code='network_permission_denied') from None
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                if attempt < 3:
                    self.wait(2 ** attempt)
                    continue
                reason = getattr(error, 'reason', error)
                category = ('network_dns_error' if isinstance(reason, socket.gaierror) else
                            'network_tls_error' if isinstance(reason, ssl.SSLError) else
                            'network_timeout' if isinstance(reason, TimeoutError) else 'network_error')
                raise SyncError("连接失败，请检查网络或校园网连接。", code=category) from None

    def get(self, path, params=None):
        self.check_cancelled()
        if params:
            path += ("&" if "?" in path else "?") + urllib.parse.urlencode(params, doseq=True)
        with self.open(path) as response:
            try:
                data = json.load(response)
            except (ValueError, UnicodeDecodeError):
                raise SyncError("接口数据格式不正确。") from None
            self.check_cancelled()
            return data, next_link(response.headers.get("Link"))

    def post(self, path, fields):
        """Authenticated writes are never retried, including after ambiguous failures."""
        self.check_cancelled()
        url = urllib.parse.urljoin(self.base + '/', path)
        if urllib.parse.urlparse(url).netloc != self.origin or urllib.parse.urlparse(url).scheme != 'https':
            raise SyncError('写入接口不属于 eLearning。', code='permission_denied')
        headers = {'Accept': 'application/json', 'Content-Type': 'application/x-www-form-urlencoded'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        else:
            csrf = next((cookie.value for cookie in self.cookie_jar
                         if cookie.name == '_csrf_token' and cookie_matches_host(cookie.domain, urllib.parse.urlparse(self.base).hostname)), None)
            if not csrf:
                raise LoginRequired('当前登录缺少 CSRF 状态，请重新登录。')
            headers['X-CSRF-Token'] = urllib.parse.unquote(csrf)
        opener = urllib.request.build_opener(NoWriteRedirect(), urllib.request.HTTPCookieProcessor(self.cookie_jar))
        request = urllib.request.Request(url, data=urllib.parse.urlencode(fields, doseq=True).encode(), headers=headers, method='POST')
        try:
            with opener.open(request, timeout=60) as response:
                if 'json' not in response.headers.get('Content-Type', '').lower():
                    raise ValueError('not json')
                return json.load(response)
        except urllib.error.HTTPError as error:
            code = error.code
            error.close()
            if code == 401:
                raise LoginRequired('学校登录已失效。') from None
            if 400 <= code < 500:
                raise SyncError('学校拒绝了写入请求。', code='submission_rejected') from None
            raise SyncError('写入结果尚不能确认，请查询状态。', code='submission_unknown') from None
        except (OSError, ValueError, http.client.HTTPException):
            raise SyncError('写入结果尚不能确认，请查询状态。', code='submission_unknown') from None

    def upload_file(self, path, stream, filename, size):
        content_type = mimetypes.guess_type(filename)[0] or 'application/octet-stream'
        initialized = self.post(path, {'name': filename, 'size': size, 'content_type': content_type, 'on_duplicate': 'rename'})
        if not isinstance(initialized, dict) or not isinstance(initialized.get('upload_params'), dict):
            raise SyncError('服务器未返回上传参数。', code='upload_failed')
        url = transfer_url(initialized.get('upload_url', ''), self.origin)
        boundary = 'alcor-' + os.urandom(16).hex()
        parts = []
        for name, value in initialized['upload_params'].items():
            if not isinstance(name, str) or not isinstance(value, (str, int, float)) or any(char in name for char in '\r\n"'):
                raise SyncError('上传参数无效。', code='upload_failed')
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        safe_name = filename.replace('"', '%22').replace('\r', '%0D').replace('\n', '%0A').replace('\\', '%5C')
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe_name}"\r\nContent-Type: {content_type}\r\n\r\n'.encode())
        prefix, suffix = b''.join(parts), f'\r\n--{boundary}--\r\n'.encode()

        def body():
            yield prefix
            remaining = size
            while remaining:
                self.check_cancelled()
                block = stream.read(min(128 * 1024, remaining))
                if not block:
                    raise SyncError('文件在上传期间发生变化。', code='invalid_file')
                remaining -= len(block)
                yield block
            yield suffix

        # Signed upload targets receive only their opaque parameters, never Canvas cookies or tokens.
        opener = urllib.request.build_opener(NoWriteRedirect())
        request = urllib.request.Request(url, data=body(), headers={
            'Content-Type': 'multipart/form-data; boundary=' + boundary,
            'Content-Length': str(len(prefix) + size + len(suffix))}, method='POST')
        self.check_cancelled()
        try:
            try:
                response = opener.open(request, timeout=60)
            except urllib.error.HTTPError as error:
                if error.code not in (301, 302, 303, 307, 308):
                    raise
                response = error
            with response:
                location = response.headers.get('Location')
                if location:
                    confirmation = urllib.parse.urljoin(url, location)
                    parsed = urllib.parse.urlparse(confirmation)
                    if parsed.netloc != self.origin or parsed.scheme != 'https' or not re.fullmatch(
                            r'/(?:api/v1/)?files/[1-9][0-9]*(?:/create_success)?', parsed.path):
                        raise SyncError('文件上传确认地址无效。', code='upload_failed')
                    return self.get(confirmation)[0]
                if response.status != 201 or 'json' not in response.headers.get('Content-Type', '').lower():
                    raise SyncError('未能确认文件上传成功。', code='upload_failed')
                return json.load(response)
        except (OSError, ValueError, http.client.HTTPException):
            raise SyncError('文件上传未完成或结果未知，未提交作业。', code='upload_failed') from None

    def list(self, path, params=None):
        params = dict(params or {}, per_page=100)
        output, seen = [], set()
        while path:
            self.check_cancelled()
            if path in seen:
                raise SyncError("接口分页循环，已停止以防重复请求。")
            seen.add(path)
            data, path = self.get(path, params)
            params = None
            if not isinstance(data, list):
                raise SyncError("接口未返回列表。")
            output.extend(data)
        return output

    def check_cancelled(self):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise SyncCancelled("eLearning 读取已取消")

    def wait(self, seconds):
        self.check_cancelled()
        if self.cancel_event is None:
            time.sleep(seconds)
        elif self.cancel_event.wait(seconds):
            raise SyncCancelled("eLearning 读取已取消")


def read_login_credentials(config):
    values = config
    username = (values.get("username") or "").strip()
    password = values.get("password") or ""
    if not username or not password:
        raise SyncError("请在 eLearning 设置中填写学工号和密码。")
    return username, password


def ensure_login(config, store, cancel_event=None, progress_callback=None):
    canvas = Canvas(config, store, cancel_event=cancel_event, progress_callback=progress_callback)
    profile, _ = canvas.get("/api/v1/users/self/profile")
    if not isinstance(profile, dict) or not profile.get("id"):
        raise LoginRequired("未能验证登录状态，请检查登录配置。")
    return canvas


@contextmanager
def bundled_browser_environment():
    """Configure the frozen MCP's own browser before any RPC worker starts."""
    if not getattr(sys, "frozen", False):
        yield
        return
    browsers = os.path.join(os.path.dirname(sys.executable), "browsers")
    previous = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    with ExitStack() as resources:
        # Reserve 100 UTF-16 units for the versioned shell and ICU files under the browser root.
        if sys.platform == "win32" and len(browsers.encode("utf-16-le")) // 2 >= 160 and os.path.isdir(browsers):
            import _winapi

            # CreateJunction adds its own NT namespace prefix and cannot target a network share.
            target = browsers.removeprefix("\\\\?\\")
            if not target.startswith(("\\\\", "UNC\\")):
                try:
                    # A sibling of _MEIPASS: the one-file bootloader follows junctions inside its extraction tree.
                    folder = resources.enter_context(tempfile.TemporaryDirectory(prefix="el-", dir=os.path.dirname(sys._MEIPASS)))
                    link = os.path.join(folder, "b")
                    _winapi.CreateJunction(target, link)
                    resources.callback(os.rmdir, link)
                    browsers = link
                except OSError:
                    # The original path can still work on short layouts; never select a different browser.
                    pass
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = browsers
        try:
            yield
        finally:
            if previous is None:
                os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)
            else:
                os.environ["PLAYWRIGHT_BROWSERS_PATH"] = previous


def login(config, store, manual=False, cancel_event=None, progress_callback=None, *,
          opener_factory=None, context_setup=None):
    def check_cancelled():
        if cancel_event is not None and cancel_event.is_set():
            raise SyncCancelled("eLearning 登录已取消")

    check_cancelled()
    username, password = (None, None) if manual else read_login_credentials(config)
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError:
        if getattr(sys, "frozen", False):
            raise SyncError("插件缺少内置登录组件，请重新安装 eLearning 插件。", code="browser_missing") from None
        raise SyncError("缺少 Playwright 登录组件，请在当前运行后端的 Python 环境执行 python -m pip install -r requirements.txt 后重启。") from None
    base = config["base_url"].rstrip("/")
    host = urllib.parse.urlparse(base).hostname
    LOGGER.info("即将打开浏览器，请在窗口中登录。" if manual else
          "正在使用本地 eLearning 设置登录。")
    with sync_playwright() as p:
        stage = "打开登录页面"
        launch_options = {"timeout": 5000} if cancel_event is not None else {}
        proxy = urllib.request.getproxies().get("https")
        if proxy and not urllib.request.proxy_bypass(host):
            launch_options["proxy"] = {"server": proxy}
        try:
            browser = p.chromium.launch(headless=not manual, chromium_sandbox=True, **launch_options)
        except Exception as error:
            check_cancelled()
            if "Executable doesn't exist at " in str(error):
                message = ("插件缺少内置登录浏览器，请重新安装 eLearning 插件。" if getattr(sys, "frozen", False)
                           else "缺少登录浏览器，请在当前 Python 环境执行 python -m playwright install chromium。")
                raise SyncError(message, code="browser_missing") from None
            raise SyncError("无法启动登录浏览器，请检查系统的浏览器运行权限后重试。", code="browser_unavailable") from None
        try:
            check_cancelled()
            context = browser.new_context()
            if context_setup is not None:
                context_setup(context)
            page = context.new_page()
            page.goto(base + "/login", timeout=60000)
            check_cancelled()
            if not manual:
                # Form selectors verified on Fudan's public SSO page.
                try:
                    stage = "提交登录表单"
                    page.locator('#login-username').wait_for(state="visible", timeout=5000 if cancel_event is not None else 20000)
                    check_cancelled()
                    if urllib.parse.urlparse(page.url).hostname != _SSO_HOST:
                        raise SyncError("登录页面不属于复旦统一身份认证。")
                    form_timeout = 5000 if cancel_event is not None else 20000
                    page.locator('#login-username').fill(username, timeout=form_timeout)
                    check_cancelled()
                    page.locator('#login-password').fill(password, timeout=form_timeout)
                    check_cancelled()
                    page.get_by_role('button', name=re.compile(r'^\s*(登录|Sign in|Log in|Login)\s*$', re.I)).click(timeout=form_timeout)
                    check_cancelled()
                except SyncCancelled:
                    raise
                except PlaywrightError as error:
                    codes = re.findall(r"net::ERR_[A-Z_]+|ENOTFOUND|ECONNREFUSED|ETIMEDOUT", str(error))
                    raise SyncError("登录表单未能提交，请检查网络或学校认证页面。",
                                    code="network_error" if codes else "login_form_error") from None
                except SyncError:
                    raise
                except Exception:
                    if not manual:
                        raise SyncError("登录表单未能提交，请检查学校认证页面。", code="login_form_error") from None
                finally:
                    username = password = None
            # The university SSO redirect can finish near the former 90 s
            # deadline. Keep the browser cancellable while allowing that delay.
            deadline = time.monotonic() + (600 if manual else 150)
            stage = "等待登录跳转"
            next_progress = time.monotonic() + 15
            verification_error = None
            while time.monotonic() < deadline:
                check_cancelled()
                if progress_callback is not None and time.monotonic() >= next_progress:
                    progress_callback("正在等待 eLearning 登录跳转和状态验证…")
                    next_progress = time.monotonic() + 15
                if page.is_closed():
                    raise SyncError("登录窗口已关闭，未保存登录状态。")
                if urllib.parse.urlparse(page.url).hostname == host:
                    # Use the same network/proxy handling as all subsequent API operations.
                    cookies = [c for c in context.cookies() if cookie_matches_host(c["domain"], host)]
                    stage = "验证登录状态"
                    try:
                        canvas = Canvas(config, store, cookies=cookies, cancel_event=cancel_event,
                                        opener_factory=opener_factory, context_setup=context_setup)
                        profile, _ = canvas.get("/api/v1/users/self/profile")
                        if isinstance(profile, dict) and profile.get("id"):
                            store.save_session(config, canvas.session_data())
                            LOGGER.info("登录成功，已验证并保存 elearning 登录状态。浏览器将关闭。")
                            return
                    except SyncCancelled:
                        raise
                    except LoginRequired:
                        # The success redirect may arrive before Canvas has finished establishing its session.
                        pass
                    except SyncError as error:
                        # Agent requests use short, cancellable socket timeouts;
                        # a slow verification must not fail the whole login.
                        verification_error = error
                    stage = "等待登录跳转"
                if cancel_event is None:
                    page.wait_for_timeout(1500)
                else:
                    # Playwright's sync API processes navigation events while
                    # its own wait runs. Blocking on threading.Event.wait here
                    # leaves page.url stuck on the SSO page for agent calls.
                    for _ in range(6):
                        page.wait_for_timeout(250)
                        check_cancelled()
            if verification_error:
                raise SyncError("等待登录状态验证超时（{}），未保存 Cookie。请检查账号密码和网络后重试。".format(
                    verification_error), code=verification_error.code)
            raise SyncError("等待登录跳转超时，可能需要完成学校额外认证。", code="login_timeout")
        except SyncError:
            raise
        except PlaywrightError as error:
            check_cancelled()
            # Report useful categories without exposing SSO tickets or credentials in raw browser errors.
            codes = re.findall(r"net::ERR_[A-Z_]+|ENOTFOUND|ECONNREFUSED|ETIMEDOUT", str(error))
            detail = "（{}）".format(codes[0]) if codes else ""
            raise SyncError("{}失败{}，登录状态尚未保存，请检查网络后重试。".format(stage, detail),
                            code="network_error" if codes else "query_failed") from None
        except Exception:
            check_cancelled()
            raise SyncError("{}失败，登录状态尚未保存，请重试。".format(stage)) from None
        finally:
            browser.close()
