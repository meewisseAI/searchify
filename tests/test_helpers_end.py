"""Helpers end when the process that started them is gone, also when it was killed."""
import os
import signal
import subprocess
import sys
import time

import pytest

PARENT = """
import time
from searchify.extract import htmltext
if __name__ == "__main__":
    pool = htmltext._extract_pool()
    [f.result() for f in [pool.submit(htmltext._ready) for _ in range(4)]]
    large = htmltext._take_heavy_helper()
    large.submit(htmltext._ready).result()
    htmltext._HEAVY_NEXT.submit(htmltext._ready).result()
    pools = (pool, large, htmltext._HEAVY_NEXT)
    print(*[p.pid for q in pools for p in q._processes.values()], flush=True)
    time.sleep(120)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.skipif(os.name != "posix", reason="kills a process the hard way")
def test_helpers_end_after_their_parent_is_killed(tmp_path):
    script = tmp_path / "parent.py"
    script.write_text(PARENT)
    parent = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True)
    helpers = []
    try:
        helpers = [int(pid) for pid in parent.stdout.readline().split()]
        assert len(helpers) == 4  # two shared helpers, one for a large page, one waiting for the next
        assert all(_alive(pid) for pid in helpers)
        parent.kill()  # no chance to clean up, as after a crash
        parent.wait(5)
        end = time.monotonic() + 15
        while time.monotonic() < end and any(_alive(pid) for pid in helpers):
            time.sleep(0.2)
        assert [pid for pid in helpers if _alive(pid)] == []
    finally:
        parent.kill()
        for pid in helpers:
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)
