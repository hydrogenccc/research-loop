"""在受限环境里运行智能体写的代码。

不能联网，不能读用户的文件（只放行 Python 环境、代码副本和输入），只能写输出和临时文件夹，
也不能启动 Python 以外的程序。目前只支持 macOS 自带的 sandbox-exec。
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

TOOL = "/usr/bin/sandbox-exec"
# 用户文件和别的临时文件都在这些位置下面，先全部禁读，再逐个放行。
PRIVATE = ("/Users", "/Volumes", "/private/tmp", "/private/var/folders", "/private/var/tmp", "/private/etc/ssh")


def available():
    return sys.platform == "darwin" and Path(TOOL).exists()


def _quote(path):
    text = str(Path(path).resolve())
    if '"' in text or "\\" in text or "\n" in text:
        raise ValueError(f"路径里有不支持的字符：{text}")
    return f'(subpath "{text}")'


def profile(readable, writable):
    python = {sys.prefix, sys.base_prefix}
    return "\n".join((
        "(version 1)", "(allow default)", "(deny network*)",
        "(deny file-read* " + " ".join(_quote(p) for p in PRIVATE) + ")",
        "(allow file-read-metadata)",
        "(allow file-read* " + " ".join(sorted(_quote(p) for p in (*python, *readable, *writable))) + ")",
        "(deny file-write*)",
        "(allow file-write* (literal \"/dev/null\") " + " ".join(_quote(p) for p in writable) + ")",
        "(deny process-exec*)",
        "(allow process-exec* " + " ".join(sorted(_quote(p) for p in python)) + ")",
        "(deny signal (target others))",
        # 防止借系统服务在外面启动程序。
        '(deny mach-lookup (global-name "com.apple.coreservices.launchservicesd") '
        '(global-name "com.apple.coreservices.appleevents") (global-name "com.apple.lsd.open"))',
        "(deny appleevent-send)", "(deny job-creation)"))


def run(command, cwd, timeout, readable=(), writable=(), isolated=True):
    """返回 (退出码或 None, 标准输出, 标准错误, 秒数)。None 表示超时，整组进程都会被结束。"""
    env = {"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
           # 几次运行会同时进行，每次只用一个线程，避免互相抢，也让结果稳定。
           "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "VECLIB_MAXIMUM_THREADS": "1"}
    if writable:
        env["TMPDIR"] = env["HOME"] = str(writable[-1])
    if isolated:
        if not available():
            raise RuntimeError("这台电脑没有可用的隔离环境")
        command = [TOOL, "-p", profile((cwd, *readable), writable), *command]
    started = time.monotonic()
    process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True)
    try:
        out, err = process.communicate(timeout=timeout)
        code = process.returncode
    except subprocess.TimeoutExpired:
        code = None
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)  # 主进程退出后也清掉它留下的子进程
        except (ProcessLookupError, PermissionError):
            pass
    if code is None:
        out, err = process.communicate()
    return code, out, err, round(time.monotonic() - started, 3)


def copy_files(source, target, names):
    for name in names:
        path = Path(target) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(source) / name, path)
