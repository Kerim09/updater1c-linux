"""Start a new GTK process for each edit and verify after the last restart."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(os.environ.get("DISPLAY"), "GTK requires a display or xvfb-run")
class GtkRestart(unittest.TestCase):
    def test_ten_save_exchange_restart_cycles(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home / "run").mkdir(mode=0o700)
            env = dict(os.environ, HOME=temp, XDG_CONFIG_HOME=temp+"/.config",
                       XDG_RUNTIME_DIR=temp+"/run", XDG_CACHE_HOME=temp+"/.cache",
                       XDG_STATE_HOME=temp+"/.local/state", XDG_DATA_HOME=temp+"/.local/share",
                       DBUS_SESSION_BUS_ADDRESS="disabled:", GSETTINGS_BACKEND="memory",
                       PYTHONDONTWRITEBYTECODE="1", NO_AT_BRIDGE="1", GDK_BACKEND="x11",
                       PYTHONPATH=os.pathsep.join((str(root/"gtk_port"), str(root))))
            for iteration in range(11):
                result = subprocess.run(
                    [sys.executable, str(root/"tests"/"gtk_cycle_driver.py"), temp, str(iteration)],
                    env=env, cwd=home, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr[-1500:])
                self.assertIn("CYCLE_OK " + str(iteration) + " ", result.stdout)
