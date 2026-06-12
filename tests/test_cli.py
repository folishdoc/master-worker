import sys
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import os
import pytest

from fleet import main as fleet_main
from dispatch import main as dispatch_main

PASSWORD_ENV = 'OPENCODE_FLEET_PASSWORD'


def _save_env():
    return os.environ.get(PASSWORD_ENV)


def _restore_env(saved):
    if saved is not None:
        os.environ[PASSWORD_ENV] = saved
    else:
        os.environ.pop(PASSWORD_ENV, None)


class TestFleetMain:

    def test_version(self):
        with pytest.raises(SystemExit) as exc:
            fleet_main(['--version'])
        assert exc.value.code == 0

    def test_help(self):
        with pytest.raises(SystemExit) as exc:
            fleet_main(['--help'])
        assert exc.value.code == 0

    def test_list_no_env(self):
        saved = _save_env()
        os.environ.pop(PASSWORD_ENV, None)
        try:
            with pytest.raises(SystemExit) as exc:
                fleet_main(['list'])
            assert exc.value.code == 0
        finally:
            _restore_env(saved)

    def test_invalid(self):
        with pytest.raises(SystemExit) as exc:
            fleet_main(['invalid'])
        assert exc.value.code != 0

    def test_start_no_env(self):
        saved = _save_env()
        os.environ.pop(PASSWORD_ENV, None)
        try:
            with pytest.raises(SystemExit) as exc:
                fleet_main(['start'])
            assert exc.value.code != 0
        finally:
            _restore_env(saved)


class TestDispatchMain:

    def test_version(self):
        with pytest.raises(SystemExit) as exc:
            dispatch_main(['--version'])
        assert exc.value.code == 0

    def test_help(self):
        with pytest.raises(SystemExit) as exc:
            dispatch_main(['--help'])
        assert exc.value.code == 0

    def test_run_no_args(self):
        with pytest.raises(SystemExit) as exc:
            dispatch_main(['run'])
        assert exc.value.code != 0

    def test_run_no_password(self):
        saved = _save_env()
        os.environ.pop(PASSWORD_ENV, None)
        try:
            with pytest.raises(SystemExit) as exc:
                dispatch_main(['run', 'test', 'prompt'])
            assert exc.value.code != 0
        finally:
            _restore_env(saved)

    def test_invalid(self):
        with pytest.raises(SystemExit) as exc:
            dispatch_main(['invalid'])
        assert exc.value.code != 0

    def test_list_no_password(self):
        saved = _save_env()
        os.environ.pop(PASSWORD_ENV, None)
        try:
            with pytest.raises(SystemExit) as exc:
                dispatch_main(['list', 'test'])
            assert exc.value.code != 0
        finally:
            _restore_env(saved)

    def test_follow(self):
        with pytest.raises(SystemExit) as exc:
            dispatch_main(['follow', 'test'])
        assert exc.value.code != 0

    def test_status(self):
        with pytest.raises(SystemExit) as exc:
            dispatch_main(['status', 'test'])
        assert exc.value.code != 0

    def test_abort(self):
        with pytest.raises(SystemExit) as exc:
            dispatch_main(['abort', 'test'])
        assert exc.value.code != 0
