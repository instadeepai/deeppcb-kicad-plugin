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

"""Load one wx-free repo module by path, without importing its package.

Importing `helpers.contracts` the usual way runs `helpers/__init__.py`, and
the package root's `__init__.py` imports wx and pcbnew. The modules the tests
target use only the standard library, so loading the file alone is enough.
"""

import importlib.util
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def load(relative_path: str, name: str) -> types.ModuleType:
    """Load `relative_path` (from the repo root) as module `name`.

    The module goes into `sys.modules` before it runs: a dataclass with string
    annotations looks its module up there, and fails to load without it.
    """
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / relative_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
