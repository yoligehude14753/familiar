import subprocess
import sys
from pathlib import Path

import pam.cli


def test_cli_reruns_as_mp_main_like_anyio_worker():
    code = "import runpy,sys; runpy.run_path(sys.argv[1], run_name='__mp_main__')"
    r = subprocess.run([sys.executable, "-c", code, str(Path(pam.cli.__file__))], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]
