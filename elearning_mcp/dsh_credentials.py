"""DSH owns credentials; this process keeps only a transient login session."""
import json
import os
from copy import deepcopy
from threading import RLock

from .store import DEFAULTS, ElearningStore, account_id


def take_environment():
    primary = os.environ.pop('ALCOR_ELEARNING_CREDENTIAL', None)
    legacy = os.environ.pop('STELLA_ELEARNING_CREDENTIAL', None)
    if primary is not None and legacy is not None and primary != legacy:
        raise ValueError('凭据环境配置冲突。')
    return primary if primary is not None else legacy


class DshCredentialStore(ElearningStore):
    def __init__(self, root, account):
        super().__init__(root)
        if (not isinstance(account, dict) or set(account) != {'username', 'password'}
                or not isinstance(account['username'], str) or not 0 < len(account['username'].strip()) <= 160
                or not isinstance(account['password'], str) or not 0 < len(account['password']) <= 4096):
            raise ValueError('DSH eLearning 凭据无效，请在 DSH 中重新输入。')
        self.account = {**account, 'username': account['username'].strip()}
        self.session = None
        self.lock = RLock()

    @classmethod
    def from_environment(cls, root):
        # Remove before launching a browser; the password is never inherited by its children.
        return cls.from_raw(root, take_environment())

    @classmethod
    def from_raw(cls, root, raw):
        try:
            account = json.loads(raw)
        except (ValueError, TypeError):
            raise ValueError('请通过 DSH 原生凭据连接启动 eLearning。') from None
        return cls(root, account)

    def load_settings(self):
        old = super().load_settings()
        # Never use the old password, token or session file, including Keychain references.
        settings = {**DEFAULTS, 'enabled': True, **self.account,
                    'courses': old.get('courses', []) if old.get('username') == self.account['username'] else [],
                    'request_interval': old.get('request_interval', 0.4)}
        try:
            scope = json.loads((self.root / f'{account_id(settings)}-course-scope.json').read_text(encoding='utf-8'))
        except FileNotFoundError:
            return settings
        if scope is not None and (not isinstance(scope, list) or not scope
                or any(not isinstance(value, str) or not value.isascii() or not value.isdecimal() for value in scope)):
            raise ValueError('课程访问范围无效，请在 eLearning 设置中重新保存。')
        settings['model_course_ids'] = scope
        return settings

    def has_credentials(self, cfg):
        return bool(self.account['password'])

    def load_session(self, config):
        with self.lock:
            if self.session is None:
                raise FileNotFoundError('DSH 连接尚未登录')
            return deepcopy(self.session)

    def save_session(self, config, data):
        with self.lock:
            self.session = deepcopy(data)

    def save_settings(self, payload):
        raise PermissionError('请在 DSH 中管理 eLearning 凭据。')
