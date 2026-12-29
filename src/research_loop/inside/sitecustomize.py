"""隔离环境里的 Python 一启动就会先运行这个文件：让用 openai 库写的代码自动改走问模型的窗口。

真实项目的代码里常常写死了服务商的地址，比如 OpenAI(base_url="https://api.deepseek.com", api_key=...)。
隔离环境不能联网，历史上的提交又改不了，不改道就没法复验。这里只换地址和密钥，问的是哪个模型不管，由窗口检查。
"""

import functools
import importlib.util
import os
import sys


def redirect(kind):
    start = kind.__init__

    @functools.wraps(start)
    def init(self, *args, **more):
        start(self, *args, **more | {"base_url": os.environ["OPENAI_BASE_URL"], "api_key": os.environ["OPENAI_API_KEY"]})
    kind.__init__ = init


class Watch:
    """等代码真的用到 openai 库时才动手，用不到就不多花时间。"""

    def find_spec(self, name, path=None, target=None):
        if name != "openai":
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        if spec and spec.loader:
            load = spec.loader.exec_module

            def exec_module(module):
                load(module)
                for kind in ("OpenAI", "AsyncOpenAI"):
                    if hasattr(module, kind):
                        redirect(getattr(module, kind))
            spec.loader.exec_module = exec_module
        return spec


sys.meta_path.insert(0, Watch())
