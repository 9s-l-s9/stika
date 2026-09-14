import os
import sys
from pathlib import Path

# The generated harness profiles call console scripts (stika-harness-*); make the
# interpreter's script directory visible to subprocesses started by the tests.
_scripts = str(Path(sys.executable).parent)
if _scripts not in os.environ.get("PATH", "").split(os.pathsep):
    os.environ["PATH"] = _scripts + os.pathsep + os.environ.get("PATH", "")
