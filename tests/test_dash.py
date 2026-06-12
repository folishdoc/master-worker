import sys
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import pytest

from dash import app, _terminals, _groups, _tasks, _data_lock, terminal_buffer, TERMINAL_BUFFER_LOCK


@pytest.fixture
def client(tmp_path, monkeypatch):
    terminals_json = tmp_path / 'terminals.json'
    groups_json = tmp_path / 'groups.json'
    tasks_json = tmp_path / 'tasks.json'

    monkeypatch.setattr('dash.TERMINALS_JSON', terminals_json)
    monkeypatch.setattr('dash.GROUPS_JSON', groups_json)
    monkeypatch.setattr('dash.TASKS_JSON', tasks_json)

    with _data_lock:
        _terminals.clear()
        _groups.clear()
        _tasks.clear()
    with TERMINAL_BUFFER_LOCK:
        terminal_buffer.clear()

    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


class TestDashRoutes:

    def test_index(self, client):
        rv = client.get('/')
        assert rv.status_code == 200
        assert b'opencode' in rv.data

    def test_api_terminals(self, client):
        rv = client.get('/api/terminals')
        assert rv.status_code == 200
        data = rv.get_json()
        assert 'terminals' in data

    def test_api_overview(self, client):
        rv = client.get('/api/overview')
        assert rv.status_code == 200
        data = rv.get_json()
        assert 'terminals' in data
        assert 'groups' in data
        assert 'tasks' in data

    def test_api_groups(self, client):
        rv = client.get('/api/groups')
        assert rv.status_code == 200
        data = rv.get_json()
        assert 'groups' in data

    def test_api_tasks(self, client):
        rv = client.get('/api/tasks')
        assert rv.status_code == 200
        data = rv.get_json()
        assert 'tasks' in data

    def test_terminal_view(self, client):
        rv = client.get('/terminal/test')
        assert rv.status_code == 200
        assert b'test' in rv.data

    def test_register_missing_name(self, client):
        rv = client.post('/api/terminals/register', json={})
        assert rv.status_code == 400
        data = rv.get_json()
        assert 'error' in data

    def test_lifecycle(self, client):
        rv = client.post('/api/terminals/register', json={
            'name': 'test-unit',
            'role': 'implementer',
        })
        assert rv.status_code == 200

        rv = client.get('/api/terminals')
        data = rv.get_json()
        assert 'test-unit' in data['terminals']

        rv = client.post('/api/terminals/test-unit/unregister')
        assert rv.status_code == 200

        rv = client.get('/api/terminals')
        data = rv.get_json()
        assert 'test-unit' not in data['terminals']

    def test_heartbeat_unknown(self, client):
        rv = client.post('/api/terminals/nonexistent/heartbeat', json={})
        assert rv.status_code == 200

    def test_output(self, client):
        rv = client.post('/api/terminals/nonexistent/output', json={
            'lines': [{'text': 'hello', 'kind': 'output'}],
        })
        assert rv.status_code == 200

    def test_summary_not_found(self, client):
        rv = client.get('/api/terminals/nonexistent/summary')
        assert rv.status_code == 404
