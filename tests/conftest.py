import pytest
import json
import tempfile
import pathlib


@pytest.fixture
def sample_messages():
    '''提供示例会话消息用于测试'''
    return [
        {
            'info': {'role': 'assistant'},
            'parts': [
                {'type': 'text', 'text': '这是最终回复'},
                {'type': 'tool', 'tool': 'read', 'state': {'status': 'completed', 'input': {'filePath': 'test.py'}}}
            ]
        },
        {
            'info': {'role': 'user'},
            'parts': [{'type': 'text', 'text': '用户消息'}]
        }
    ]


@pytest.fixture
def sample_diff():
    '''提供示例 diff 数据用于测试'''
    return [
        {'file': 'src/main.py', 'additions': 10, 'deletions': 2, 'status': 'modified'},
        {'file': 'src/utils.py', 'additions': 5, 'deletions': 0, 'status': 'added'}
    ]


@pytest.fixture
def temp_registry():
    '''创建临时 registry 文件，测试后清理'''
    data = {'version': 1, 'workers': {}}
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False, encoding='utf-8') as f:
        json.dump(data, f)
        tmp_path = pathlib.Path(f.name)
    yield tmp_path
    if tmp_path.exists():
        tmp_path.unlink()
