import socket
import sys

import pytest

from app.config import Settings


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    original = socket.socket.connect
    def blocked(*args, **kwargs):
        caller = sys._getframe(1)
        if caller.f_code.co_name == '_fallback_socketpair' and caller.f_code.co_filename == socket.__file__:
            return original(*args, **kwargs)
        raise AssertionError('Offline tests must not make network connections')
    monkeypatch.setattr(socket.socket, 'connect', blocked)


@pytest.fixture
def settings(tmp_path):
    return Settings(tmp_path)
