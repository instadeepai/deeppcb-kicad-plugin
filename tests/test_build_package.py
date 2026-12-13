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

import unittest

from module_loader import REPO_ROOT, load

build_package = load("build_package.py", "build_package")


class ShouldExcludeTest(unittest.TestCase):
    def test_features_and_tests_folders(self):
        # F-9: local and eqx test builds never ship the spec folder.
        self.assertTrue(build_package.should_exclude(REPO_ROOT / "features"))
        self.assertTrue(build_package.should_exclude(REPO_ROOT / "tests"))

    def test_lint_config_stays_out(self):
        # F-9: repo tooling such as ruff.toml is not plugin code.
        self.assertTrue(build_package.should_exclude(REPO_ROOT / "ruff.toml"))

    def test_plugin_code_is_kept(self):
        # F-9: only the named folders go; the plugin's own code ships.
        for name in ("helpers", "panels", "dialogs", "assets", "config.py"):
            with self.subTest(name=name):
                self.assertFalse(build_package.should_exclude(REPO_ROOT / name))


if __name__ == "__main__":
    unittest.main()
