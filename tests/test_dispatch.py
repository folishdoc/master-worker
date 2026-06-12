import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from dispatch import (
    extract_final_text,
    extract_tool_calls,
    extract_files_changed,
    extract_session_error,
    _truncate,
    _tool_call_str,
)


# ── extract_final_text ──────────────────────────────────────────────────────────

def test_extract_final_text(sample_messages):
    result = extract_final_text(sample_messages)
    assert '最终回复' in result
    assert '用户消息' not in result


def test_extract_final_text_empty():
    assert extract_final_text([]) == ''


def test_extract_final_text_no_assistant():
    msgs = [{'info': {'role': 'user'}, 'parts': [{'type': 'text', 'text': 'hi'}]}]
    assert extract_final_text(msgs) == ''


def test_extract_final_text_multiple_assistant():
    msgs = [
        {'info': {'role': 'assistant'}, 'parts': [{'type': 'text', 'text': 'first'}]},
        {'info': {'role': 'assistant'}, 'parts': [{'type': 'text', 'text': 'second'}]},
    ]
    assert extract_final_text(msgs) == 'second'


def test_extract_final_text_no_text_parts():
    msgs = [
        {'info': {'role': 'assistant'}, 'parts': [{'type': 'tool', 'tool': 'read'}]},
    ]
    assert extract_final_text(msgs) == ''


def test_extract_final_text_multiline():
    msgs = [
        {'info': {'role': 'assistant'}, 'parts': [
            {'type': 'text', 'text': 'line1'},
            {'type': 'text', 'text': 'line2'},
        ]},
    ]
    assert extract_final_text(msgs) == 'line1\nline2'


def test_extract_final_text_skips_empty_text():
    msgs = [
        {'info': {'role': 'assistant'}, 'parts': [
            {'type': 'text', 'text': ''},
            {'type': 'text', 'text': 'real'},
        ]},
    ]
    assert extract_final_text(msgs) == 'real'


def test_extract_final_text_non_dict_msg():
    msgs = [None, 'string', 42]
    assert extract_final_text(msgs) == ''


# ── extract_tool_calls ──────────────────────────────────────────────────────────

def test_extract_tool_calls(sample_messages):
    calls = extract_tool_calls(sample_messages)
    assert len(calls) == 1
    assert calls[0]['tool'] == 'read'
    assert calls[0]['status'] == 'completed'


def test_extract_tool_calls_empty():
    assert extract_tool_calls([]) == []


def test_extract_tool_calls_no_tools():
    msgs = [{'info': {'role': 'user'}, 'parts': [{'type': 'text', 'text': 'hello'}]}]
    assert extract_tool_calls(msgs) == []


def test_extract_tool_calls_multiple():
    msgs = [
        {'parts': [{'type': 'tool', 'tool': 'bash', 'state': {'status': 'running', 'input': {'command': 'ls'}}}]},
        {'parts': [{'type': 'tool', 'tool': 'read', 'state': {'status': 'completed', 'input': {'filePath': 'x.py'}}}]},
    ]
    calls = extract_tool_calls(msgs)
    assert len(calls) == 2
    assert calls[0]['tool'] == 'bash'
    assert calls[1]['tool'] == 'read'


def test_extract_tool_calls_missing_state():
    msgs = [{'parts': [{'type': 'tool', 'tool': 'bash'}]}]
    calls = extract_tool_calls(msgs)
    assert len(calls) == 1
    assert calls[0]['status'] == '?'
    assert calls[0]['summary'] is not None


# ── extract_files_changed ───────────────────────────────────────────────────────

def test_extract_files_changed(sample_diff):
    files = extract_files_changed(sample_diff)
    assert len(files) == 2
    assert files[0]['file'] == 'src/main.py'
    assert files[0]['additions'] == 10
    assert files[0]['deletions'] == 2
    assert files[0]['status'] == 'modified'


def test_extract_files_changed_empty():
    assert extract_files_changed([]) == []


def test_extract_files_changed_none():
    assert extract_files_changed([None]) == []


def test_extract_files_changed_uses_path_fallback():
    diff = [{'path': 'src/lib.rs', 'additions': 3, 'deletions': 1, 'status': 'added'}]
    files = extract_files_changed(diff)
    assert files[0]['file'] == 'src/lib.rs'


def test_extract_files_changed_missing_keys():
    diff = [{'additions': 5}]
    files = extract_files_changed(diff)
    assert files[0]['file'] == '?'
    assert files[0]['additions'] == 5
    assert files[0]['deletions'] == 0
    assert files[0]['status'] == ''


# ── extract_session_error ───────────────────────────────────────────────────────

def test_extract_session_error():
    msgs = [{'info': {'error': 'connection refused'}}]
    assert 'connection refused' in extract_session_error(msgs)


def test_extract_session_error_none():
    msgs = [{'info': {}}]
    assert extract_session_error(msgs) is None


def test_extract_session_error_empty_list():
    assert extract_session_error([]) is None


def test_extract_session_error_no_info():
    msgs = [{'parts': []}]
    assert extract_session_error(msgs) is None


def test_extract_session_error_dict_error():
    msgs = [{'info': {'error': {'code': 500, 'message': 'timeout'}}}]
    err = extract_session_error(msgs)
    assert err is not None
    assert '500' in err or 'timeout' in err


# ── _truncate ───────────────────────────────────────────────────────────────────

ELLIPSIS = '\u2026'


def test_truncate_short():
    assert _truncate('hello', 10) == 'hello'


def test_truncate_exact():
    assert _truncate('hello', 5) == 'hello'


def test_truncate_long():
    result = _truncate('hello world', 5)
    assert result == 'hell' + ELLIPSIS
    assert len(result) == 5


def test_truncate_empty():
    assert _truncate('', 5) == ''


def test_truncate_non_string():
    assert _truncate(12345, 3) == '12' + ELLIPSIS


# ── _tool_call_str ──────────────────────────────────────────────────────────────

def test_tool_call_str_read():
    result = _tool_call_str('read', {'filePath': 'test.py'})
    assert 'read' in result
    assert 'test.py' in result


def test_tool_call_str_bash():
    result = _tool_call_str('bash', {'command': 'npm test'})
    assert 'bash' in result
    assert 'npm test' in result


def test_tool_call_str_empty():
    result = _tool_call_str('unknown', {})
    assert result == 'unknown'


def test_tool_call_str_edit():
    result = _tool_call_str('edit', {'filePath': 'src/main.py'})
    assert 'edit' in result
    assert 'src/main.py' in result


def test_tool_call_str_write():
    result = _tool_call_str('write', {'filePath': 'output.txt'})
    assert 'write' in result
    assert 'output.txt' in result


def test_tool_call_str_glob():
    result = _tool_call_str('glob', {'pattern': '**/*.py', 'path': 'src'})
    assert 'glob' in result
    assert '**/*.py' in result
    assert 'src' in result


def test_tool_call_str_grep():
    result = _tool_call_str('grep', {'pattern': 'def hello'})
    assert 'grep' in result
    assert 'def hello' in result


def test_tool_call_str_list():
    result = _tool_call_str('list', {})
    assert result == 'list'


def test_tool_call_str_webfetch():
    result = _tool_call_str('webfetch', {'url': 'https://example.com'})
    assert 'web' in result
    assert 'example.com' in result


def test_tool_call_str_task():
    result = _tool_call_str('task', {'description': 'build the thing'})
    assert 'task' in result
    assert 'build the thing' in result


def test_tool_call_str_todowrite():
    result = _tool_call_str('todowrite', {'todos': [{'a': 1}, {'b': 2}]})
    assert 'todo' in result
    assert '2' in result


def test_tool_call_str_websearch():
    result = _tool_call_str('websearch', {'query': 'python testing'})
    assert 'websearch' in result
    assert 'python testing' in result


def test_tool_call_str_skill():
    result = _tool_call_str('skill', {'name': 'fixer'})
    assert 'skill' in result
    assert 'fixer' in result


def test_tool_call_str_none_input():
    result = _tool_call_str('bash', None)
    assert 'bash' in result


def test_tool_call_str_missing_key():
    result = _tool_call_str('read', {})
    assert 'read' in result
    assert '?' in result
