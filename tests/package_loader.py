# Copyright 2026 InstaDeep Ltd. All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Import a repo module that uses package-relative imports, without wx.

`helpers/http_helpers.py` imports `..config`, so it needs a parent package. The
real parents run `__init__.py` files that import wx and pcbnew. This loader
registers empty stand-in packages in `sys.modules` instead, so the relative
imports resolve and no `__init__.py` runs.
"""

import importlib
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Stands in for the plugin folder, whose name KiCad's plugin manager picks.
ROOT_PACKAGE = "deeppcb_under_test"


def _register_package(name: str, path: Path) -> None:
    if name in sys.modules:
        return
    package = types.ModuleType(name)
    package.__path__ = [str(path)]
    sys.modules[name] = package


def load_package_module(dotted_name: str) -> types.ModuleType:
    """Import `dotted_name` (for example "helpers.http_helpers") from the repo.

    Every parent package is an empty stand-in, so `helpers/__init__.py` and the
    root `__init__.py` never run.
    """
    _register_package(ROOT_PACKAGE, REPO_ROOT)
    name = ROOT_PACKAGE
    path = REPO_ROOT
    for part in dotted_name.split(".")[:-1]:
        name = f"{name}.{part}"
        path = path / part
        _register_package(name, path)
    return importlib.import_module(f"{ROOT_PACKAGE}.{dotted_name}")
