"""在受限环境里运行智能体写的代码。

不能联网（计划里写了模型时，只开一个问模型的小窗口，见 gate.py），不能读用户的文件（只放行 Python 环境、代码副本和输入），只能写输出、代码副本和临时文件夹，
也用不了电脑上的其他程序。macOS 用自带的 sandbox-exec，Linux 用 bubblewrap（要先装好 bwrap）。
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

from research_loop.gate import RELAY

TOOL = "/usr/bin/sandbox-exec"
INSIDE = Path(__file__).with_name("inside")  # 隔离环境里的 Python 启动时要先运行的文件
# 用户文件和别的临时文件都在这些位置下面，先全部禁读，再逐个放行。
PRIVATE = ("/Users", "/Volumes", "/private/tmp", "/private/var/folders", "/private/var/tmp", "/private/etc/ssh")


@cache
def why_not():
    """隔离环境为什么用不了。能用时是空的。"""
    if sys.platform == "darwin":
        return "" if Path(TOOL).exists() else f"找不到 {TOOL}"
    if not shutil.which("bwrap"):
        return "请先安装 bubblewrap，比如 sudo apt-get install bubblewrap"
    with TemporaryDirectory() as place:  # 装了也不一定能用，照真正要用的命令跑一次才知道
        done = subprocess.run([*bwrap(place, (), ()), sys.executable, "-c", ""], capture_output=True, text=True)
    if done.returncode == 0:
        return ""
    return (f"bubblewrap 用不了：{done.stderr.strip()[-300:]}。Ubuntu 默认不让普通用户使用，"
            "要先运行 sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0")


def available():
    return not why_not()


def bwrap(cwd, readable, writable):
    """Linux：从空的文件系统开始，只挂上需要的文件夹。没挂上的东西，里面根本看不到。"""
    out = [shutil.which("bwrap"), "--unshare-all", "--die-with-parent", "--proc", "/proc", "--dev", "/dev"]
    for path in ("/usr/lib", "/usr/lib64", "/lib", "/lib64", "/etc/ld.so.cache"):  # 系统动态库，不含 /usr/bin
        out += ["--ro-bind-try", path, path]
    steps = [Path(sys.executable)]  # 从虚拟环境里的 python 开始，跟着链接走，最后一个是真正的程序
    while steps[-1].is_symlink():
        steps.append(Path(os.path.normpath(steps[-1].parent / os.readlink(steps[-1]))))
    python, base = {p for x in (sys.prefix, sys.base_prefix) for p in (x, str(Path(x).resolve()))}, Path(sys.base_prefix).resolve()
    # 同一个文件夹可能有几个名字：uv 装的 cpython-3.12 是个链接，指向 cpython-3.12.16。少挂一个，Python 就找不到自己的标准库
    python |= {str(step.parent.parent) for step in steps if step.parent.parent.resolve() == base}
    hidden = []
    for path in sorted(python):
        out += ["--ro-bind", path, path]
        for tools in ("bin", "sbin", "local/bin", "local/sbin"):  # 用系统自带的 Python 时，这里是整个 /usr，还有很多别的程序
            if Path(path, tools).is_dir():
                hidden.append(f"{path}/{tools}")
                out += ["--tmpfs", hidden[-1]]
    for link in steps[:-1]:  # 藏起来以后，只放回 Python 自己，连同一路经过的链接
        out += ["--symlink", os.readlink(link), str(link)]
    for path in map(str, (steps[-1], cwd, *readable)):
        out += ["--ro-bind", path, path]
    for path in map(str, writable):
        out += ["--bind", path, path]
    for path in (*hidden, "/"):
        out += ["--remount-ro", path]
    return [*out, "--chdir", str(cwd)]


def _quote(path):
    text = str(Path(path).resolve())
    if '"' in text or "\\" in text or "\n" in text:
        raise ValueError(f"路径里有不支持的字符：{text}")
    return f'(subpath "{text}")'


def profile(readable, writable, port=None):
    python = {sys.prefix, sys.base_prefix}
    return "\n".join((
        "(version 1)", "(allow default)", "(deny network*)",
        *([f'(allow network-outbound (remote ip "localhost:{port}"))'] if port else []),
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


def hide(command, paths):
    """外部智能体要联网、要用自己的配置，不能像它写的代码那样关起来；只把 paths 藏好，不让它看到题目和答案。"""
    if sys.platform == "darwin":
        return [TOOL, "-p", f"(version 1)(allow default)(deny file-read* file-write* {' '.join(map(_quote, paths))})", *command]
    # 换掉 /proc，免得从别的进程那里绕回原来的文件夹。
    out = [shutil.which("bwrap"), "--dev-bind", "/", "/", "--unshare-pid", "--proc", "/proc", "--die-with-parent"]
    for path in map(Path, paths):
        out += ["--tmpfs", str(path)] if path.is_dir() else ["--ro-bind", "/dev/null", str(path)]
    return [*out, *command]


def libraries():
    """不在 Python 环境自己文件夹里的第三方库，比如 uv run --with 临时加的。不放行，代码就会说没有装。"""
    homes = [Path(place).resolve() for place in (sys.prefix, sys.base_prefix)]
    return [place for place in map(Path, sys.path) if place.name in ("site-packages", "dist-packages") and place.is_dir()
            and not any(place.resolve().is_relative_to(home) for home in homes)]


def word_lists():
    """tiktoken 下载过的词表存在哪里，没有就是空的。隔离环境里下载不了，很多检索代码又靠它数 token，所以只读地带进去。"""
    found = os.environ.get("TIKTOKEN_CACHE_DIR") or os.environ.get("DATA_GYM_CACHE_DIR") or Path(gettempdir()) / "data-gym-cache"
    return Path(found).resolve() if Path(found).is_dir() else None


def run(command, cwd, timeout, readable=(), writable=(), isolated=True, gate=None):
    """返回 (退出码或 None, 标准输出, 标准错误, 秒数)。None 表示超时，整组进程都会被结束。"""
    env = {"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
           # 几次运行会同时进行，每次只用一个线程，避免互相抢，也让结果稳定。
           "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "VECLIB_MAXIMUM_THREADS": "1",
           "HF_HUB_OFFLINE": "1"}  # 反正连不上，早点报错，不然要重试将近一分钟
    if writable:
        env["TMPDIR"] = env["HOME"] = str(writable[-1])
    readable = (*readable, *libraries())
    if lists := word_lists():
        env["TIKTOKEN_CACHE_DIR"], readable = str(lists), (*readable, lists)
    if gate:
        env |= gate.env() | {"PYTHONPATH": str(INSIDE)}
        readable = (*readable, INSIDE)
        if gate.unix:  # 隔离环境有自己的网络，由里面的一小段程序转接
            command = [sys.executable, "-c", RELAY, str(gate.unix), *command]
            readable = (*readable, gate.unix)
    if isolated:
        if not available():
            raise RuntimeError(f"这台电脑没有可用的隔离环境。{why_not()}")
        wrapper = ([TOOL, "-p", profile((cwd, *readable), writable, gate and gate.port)] if sys.platform == "darwin"
                   else bwrap(cwd, readable, writable))
        command = [*wrapper, *command]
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
