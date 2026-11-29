# SPDX-FileCopyrightText: Copyright (c) 2026 Yukihiko Shinoda
# SPDX-License-Identifier: MIT
"""Tasks for maintaining the project.

Execute 'uv run inv --list' for guidance on using Invoke.
"""

from invoke import Collection
from invokelint import dist
from invokelint import lint
from invokelint import path
from invokelint import style
from invokelint import test

ns = Collection()
ns.add_collection(dist)
ns.add_collection(lint)
ns.add_collection(path)
ns.add_collection(style)
ns.add_collection(test)
