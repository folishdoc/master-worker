import sys
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import json
import os
import tempfile
from datetime import datetime, timezone

import pytest

from fleet import (
    load_registry, save_registry,
    next_free_name, next_free_port,
    _pid_alive, _fmt_uptime, _rotate_log_if_needed,
    NAMES,
)


# ---------------------------------------------------------------------------
# load_registry / save_registry
# ---------------------------------------------------------------------------

def test_save_and_load_registry(monkeypatch, tmp_path):
    fake_reg = tmp_path / 'registry.json'
    monkeypatch.setattr('fleet.REGISTRY', fake_reg)

    data = {'version': 1, 'workers': {'test': {'name': 'test', 'port': 9999}}}
    save_registry(data)
    assert fake_reg.exists()

    loaded = load_registry()
    assert loaded['workers']['test']['port'] == 9999


def test_load_registry_nonexistent(monkeypatch, tmp_path):
    fake_reg = tmp_path / 'registry.json'
    monkeypatch.setattr('fleet.REGISTRY', fake_reg)

    loaded = load_registry()
    assert loaded == {"version": 1, "workers": {}}


def test_load_registry_malformed(monkeypatch, tmp_path):
    fake_reg = tmp_path / 'registry.json'
    monkeypatch.setattr('fleet.REGISTRY', fake_reg)
    fake_reg.write_text('{bad json')

    loaded = load_registry()
    assert loaded == {"version": 1, "workers": {}}


def test_save_then_load_empty(monkeypatch, tmp_path):
    fake_reg = tmp_path / 'registry.json'
    monkeypatch.setattr('fleet.REGISTRY', fake_reg)

    save_registry({"version": 1, "workers": {}})
    loaded = load_registry()
    assert loaded == {"version": 1, "workers": {}}


# ---------------------------------------------------------------------------
# next_free_name
# ---------------------------------------------------------------------------

def test_next_free_name_first():
    reg = {'workers': {}}
    assert next_free_name(reg) == 'alpha'


def test_next_free_name_sequential():
    reg = {'workers': {'alpha': {}, 'beta': {}}}
    assert next_free_name(reg) == 'gamma'


def test_next_free_name_skips_used():
    reg = {'workers': {'alpha': {}, 'gamma': {}}}
    assert next_free_name(reg) == 'beta'


def test_next_free_name_all_used():
    reg = {'workers': {n: {} for n in NAMES}}
    with pytest.raises(RuntimeError, match='no free worker names'):
        next_free_name(reg)


# ---------------------------------------------------------------------------
# _fmt_uptime
# ---------------------------------------------------------------------------

def test_fmt_uptime_recent():
    now = datetime.now(timezone.utc).isoformat()
    result = _fmt_uptime(now)
    assert result.endswith('s')


def test_fmt_uptime_one_minute():
    t = datetime.now(timezone.utc).timestamp() - 90
    started = datetime.fromtimestamp(t, tz=timezone.utc).isoformat()
    result = _fmt_uptime(started)
    assert result == '1m30s'


def test_fmt_uptime_one_hour():
    t = datetime.now(timezone.utc).timestamp() - 3660
    started = datetime.fromtimestamp(t, tz=timezone.utc).isoformat()
    result = _fmt_uptime(started)
    assert result == '1h1m'


def test_fmt_uptime_future():
    t = datetime.now(timezone.utc).timestamp() + 3600
    started = datetime.fromtimestamp(t, tz=timezone.utc).isoformat()
    assert _fmt_uptime(started) == '?'


def test_fmt_uptime_invalid():
    assert _fmt_uptime('invalid') == '?'


def test_fmt_uptime_empty():
    assert _fmt_uptime('') == '?'


# ---------------------------------------------------------------------------
# _rotate_log_if_needed
# ---------------------------------------------------------------------------

def test_rotate_log_small(tmp_path):
    log = tmp_path / 'test.log'
    log.write_text('x' * 100)
    _rotate_log_if_needed(log)
    assert log.exists()


def test_rotate_log_large(tmp_path):
    log = tmp_path / 'test.log'
    log.write_text('x' * (6 * 1024 * 1024))
    _rotate_log_if_needed(log)
    assert not log.exists()
    assert (tmp_path / 'test.log.0').exists()


def test_rotate_log_with_backups(tmp_path):
    log = tmp_path / 'test.log'
    log.write_text('x' * (6 * 1024 * 1024))
    (tmp_path / 'test.log.0').write_text('old')
    _rotate_log_if_needed(log)
    assert (tmp_path / 'test.log.1').exists()


def test_rotate_log_nonexistent(tmp_path):
    log = tmp_path / 'test.log'
    _rotate_log_if_needed(log)
    assert not log.exists()


def test_rotate_log_exact_threshold(tmp_path):
    log = tmp_path / 'test.log'
    log.write_text('x' * (5 * 1024 * 1024))
    _rotate_log_if_needed(log)
    assert log.exists()


# ---------------------------------------------------------------------------
# _pid_alive
# ---------------------------------------------------------------------------

def test_pid_alive_current():
    assert _pid_alive(os.getpid()) == True


def test_pid_alive_nonexistent():
    assert _pid_alive(999999999) == False
