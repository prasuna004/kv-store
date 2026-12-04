"""Black-box tests: run ``main.py`` as a real process and talk to it over pipes."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        # Run from a temp directory so data.db doesn't land in the repo.
        shutil.copy(os.path.join(PROJECT_ROOT, "main.py"), self.tmp)
        shutil.copytree(os.path.join(PROJECT_ROOT, "kvstore"), os.path.join(self.tmp, "kvstore"))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def pipe(self, commands):
        """Pipe a batch of commands in and return the output lines."""
        result = subprocess.run(
            [sys.executable, "main.py"],
            input="\n".join(commands) + "\n",
            capture_output=True,
            text=True,
            cwd=self.tmp,
            timeout=10,
            check=True,
        )
        return result.stdout.splitlines()

    def test_piped_session(self):
        out = self.pipe(["SET name Ada", "GET name", "GET missing", "EXIT", "GET name"])
        self.assertEqual(out, ["OK", "Ada", ""])  # nothing runs after EXIT
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "data.db")))

    def test_persistence_across_processes(self):
        self.pipe(["SET k 1", "SET k 2"])
        self.assertEqual(self.pipe(["GET k"]), ["2"])

    def test_survives_kill(self):
        """Writes acknowledged before a SIGKILL must still be there afterwards."""
        proc = subprocess.Popen(
            [sys.executable, "main.py"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            cwd=self.tmp,
        )
        proc.stdin.write("SET durable yes\n")
        proc.stdin.flush()
        self.assertEqual(proc.stdout.readline().strip(), "OK")
        proc.kill()
        proc.wait()
        proc.stdin.close()
        proc.stdout.close()
        self.assertEqual(self.pipe(["GET durable"]), ["yes"])


if __name__ == "__main__":
    unittest.main()
