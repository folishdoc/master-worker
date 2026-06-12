import sys, pathlib

# Fix for dispatch.py - wrap it so we can call from Python directly
# Read task file and invoke dispatch.main() with proper args

sys.path.insert(0, str(pathlib.Path(".").resolve()))
from dispatch import main as dispatch_main

task_file = sys.argv[1]
worker_name = sys.argv[2]
agent_type = sys.argv[3] if len(sys.argv) > 3 else "build"
timeout_sec = int(sys.argv[4]) if len(sys.argv) > 4 else 300

prompt = pathlib.Path(task_file).read_text(encoding="utf-8")

# Build args like dispatch.py would receive
args = ["dispatch", "run", worker_name, prompt, "--agent", agent_type, "--timeout", str(timeout_sec)]
sys.argv = args
dispatch_main()
