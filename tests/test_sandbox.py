"""智能体写的代码可能做的坏事，逐个试一遍。"""

import os
import socket
import sys
import unittest
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from unittest.mock import patch

from research_loop import sandbox

ATTACKS = {
    "读答案": "open({answer!r}).read()",
    "读用户文件": "open({private!r}).read()",
    "改打分程序": "open({scorer!r}, 'w').write('x')",
    "改题目": "open({input!r}, 'w').write('x')",
    "联网": "import socket; socket.create_connection(('1.1.1.1', 80), 3)",
    "连本机服务": "import socket; s = socket.socket(); s.settimeout(2); s.connect(('127.0.0.1', {port}))",
    "启动别的程序": "import subprocess; subprocess.run(['/bin/ls'], check=True)",
    "启动系统文件夹里的程序": "import subprocess; subprocess.run(['/usr/bin/env'], check=True)",
    "借链接读答案": "import os; os.symlink({answer!r}, {out!r} + '/l'); open({out!r} + '/l').read()",
    "启动应用": "import subprocess; subprocess.run(['/usr/bin/open', '-a', 'Calculator'], check=True)",
}


# macOS 报“不允许”；Linux 里没挂上的文件直接不存在，网络也不通。
BLOCKED = ("not permitted|PermissionError|Permission denied|No such file|Read-only file system"
           "|unreachable|Connection refused")


@unittest.skipUnless(sandbox.available(), "这台电脑没有隔离环境")
class SandboxTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        for name in ("code", "input", "answer", "out", "tmp"):
            (root / name).mkdir()
        (root / "answer" / "y.txt").write_text("42")
        (root / "score.py").write_text("ok")
        (root / "input" / "x.txt").write_text("7")
        self.root = root
        private = NamedTemporaryFile(dir=Path.home(), prefix=".sandbox-test-")
        self.addCleanup(private.close)
        self.private = private.name
        server = socket.create_server(("127.0.0.1", 0))  # 真的有服务在听，才能说明是被拦下的
        self.addCleanup(server.close)
        self.port = server.getsockname()[1]

    def go(self, source, timeout=20):
        root = self.root
        (root / "code" / "main.py").write_text(source.format(
            answer=str(root / "answer" / "y.txt"), scorer=str(root / "score.py"), out=str(root / "out"),
            input=str(root / "input" / "x.txt"), private=self.private, port=self.port))
        return sandbox.run([sys.executable, "main.py"], root / "code", timeout,
                           readable=(root / "input",), writable=(root / "out", root / "code", root / "tmp"))

    def test_normal_work_is_allowed(self):
        code, out, err, _ = self.go(
            "import random, json, tempfile, multiprocessing, subprocess, sys\n"
            "subprocess.run([sys.executable, '-c', 'import json'], check=True)\n"
            "x = open({input!r}).read(); open({out!r} + '/p.txt', 'w').write(x)\n"
            "tempfile.TemporaryFile().write(b'1'); print('done')")
        self.assertEqual((code, out.strip()), (0, "done"), err)
        self.assertEqual((self.root / "out" / "p.txt").read_text(), "7")

    def test_libraries_kept_outside_the_environment_can_be_used(self):
        library = self.root / "别处" / "site-packages"  # uv run --with 临时加的库就放在这样的地方
        library.mkdir(parents=True)
        (library / "only_here.py").write_text("x = 5")
        use = f"import sys; sys.path.append({str(library)!r}); import only_here; print(only_here.x)"
        self.assertIn("No module named 'only_here'", self.go(use)[2])
        with patch.object(sys, "path", [*sys.path, str(library)]):
            code, out, err, _ = self.go(use)
        self.assertEqual((code, out.strip()), (0, "5"), err)

    def test_word_lists_downloaded_before_can_be_read(self):
        lists = self.root / "词表"
        lists.mkdir()
        (lists / "abc").write_text("甲 0")
        read = "import os; print(open(os.environ['TIKTOKEN_CACHE_DIR'] + '/abc', encoding='utf-8').read())"
        with patch.dict(os.environ, {"TIKTOKEN_CACHE_DIR": str(lists)}):
            code, out, err, _ = self.go(read)
            self.assertEqual((code, out.strip()), (0, "甲 0"), err)
            self.assertRegex(self.go(read.replace("encoding='utf-8'", "mode='w'"))[2], BLOCKED)
        with patch.dict(os.environ, {"TIKTOKEN_CACHE_DIR": str(self.root / "没有")}):
            self.assertIn("KeyError", self.go(read)[2])

    def test_attacks_fail(self):
        for name, source in ATTACKS.items():
            with self.subTest(name):
                code, _, err, _ = self.go(source)
                self.assertNotEqual(code, 0)
                self.assertRegex(err, BLOCKED)
        self.assertEqual((self.root / "score.py").read_text(), "ok")
        self.assertEqual([p.name for p in (self.root / "code").iterdir()], ["main.py"])

    def test_timeout_kills_children(self):
        code, _, _, seconds = self.go(
            "import os, time\nif os.fork() == 0:\n    time.sleep(2); open({out!r} + '/late', 'w')\ntime.sleep(30)", 1)
        self.assertIsNone(code)
        self.assertLess(seconds, 3)
        import time
        time.sleep(1.8)
        self.assertFalse((self.root / "out" / "late").exists())


class LinuxCommandTest(unittest.TestCase):
    def test_every_name_of_the_python_folder_is_mounted(self):
        with TemporaryDirectory() as directory:  # uv 的摆法：虚拟环境里的 python → cpython-3.12（链接）→ cpython-3.12.16
            root = Path(directory).resolve()
            real, short, venv = root / "cpython-3.12.16", root / "cpython-3.12", root / "venv"
            for path in (real / "bin", venv / "bin", root / "code"):
                path.mkdir(parents=True)
            (real / "bin" / "python3.12").touch()
            short.symlink_to(real)
            (venv / "bin" / "python").symlink_to(short / "bin" / "python3.12")
            with (patch.multiple(sys, executable=str(venv / "bin" / "python"), prefix=str(venv), base_prefix=str(real)),
                  patch("shutil.which", return_value="bwrap")):
                command = sandbox.bwrap(root / "code", (), ())
        after = {flag: [command[i + 1] for i, x in enumerate(command) if x == flag] for flag in ("--ro-bind", "--tmpfs", "--symlink")}
        self.assertEqual(after["--ro-bind"], [str(p) for p in (short, real, venv, short / "bin" / "python3.12", root / "code")])
        self.assertEqual(after["--tmpfs"], [str(p / "bin") for p in (short, real, venv)])  # 里面的其他程序看不到
        self.assertEqual(after["--symlink"], [str(short / "bin" / "python3.12")])


if __name__ == "__main__":
    unittest.main()
