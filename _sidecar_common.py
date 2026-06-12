'''
_sidecar_common.py — 共享的 sidecar 工具函数
两个 sidecar 都通过 from _sidecar_common import ... 使用
'''
import ctypes
import os
import sys
import httpx

def force_utf8():
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding='utf-8')
        except (AttributeError, OSError):
            pass

def url(dashboard, path):
    return f'{dashboard.rstrip("/")}{path}'

def post(url, data, timeout=3):
    try:
        return httpx.post(url, json=data, timeout=timeout)
    except Exception:
        return None

def parent_alive(pid):
    if pid is None:
        return True
    try:
        PROCESS_QUERY_INFORMATION = 0x0400
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return ctypes.windll.kernel32.GetLastError() != 87
    except Exception:
        return True

def register(name, dashboard, role='implementer', parent=None):
    data = {'name': name, 'role': role, 'pid': os.getpid(), 'cwd': os.getcwd()}
    if parent:
        data['parent'] = parent
    r = post(url(dashboard, '/api/terminals/register'), data)
    return r is not None and r.is_success

def unregister(name, dashboard):
    post(url(dashboard, f'/api/terminals/{name}/unregister'), {})

def heartbeat(name, dashboard):
    post(url(dashboard, f'/api/terminals/{name}/heartbeat'), {})

def report_output(name, dashboard, lines):
    post(url(dashboard, f'/api/terminals/{name}/output'), {'lines': lines})
