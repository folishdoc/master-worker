# Contributing to opencode-fleet

## Development Setup
1. Clone repo
2. pip install httpx flask pytest pytest-mock
3. Set OPENCODE_FLEET_PASSWORD and OPENCODE_SERVER_PASSWORD

## Running Tests
pytest tests/ -v

## Project Structure
- dispatch.py -- Task dispatcher
- fleet.py -- Worker lifecycle manager
- dash.py -- Web dashboard
- manager_sidecar.py / worker_sidecar.py -- Heartbeat agents
- _sidecar_common.py -- Shared utilities
- templates/ -- HTML templates
- tests/ -- Test suite

## Code Style
- PEP 8, type hints, docstrings
- Keep functions focused
