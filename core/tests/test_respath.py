from __future__ import annotations

import pam
from pam.base import respath, seeding


def test_anchors_exist():
    d = respath.pkg_dir()
    assert d.is_dir() and (d / "base/respath.py").is_file()
    assert respath.pkg_file("seeds", "skills").is_dir()
    assert respath.pkg_file("prompts", "REGISTRY.toml").is_file()
    assert respath.core_dir() == d.parents[1] and (respath.core_dir() / "pyproject.toml").is_file()
    assert respath.repo_root() == d.parents[2] and (respath.repo_root() / "core").is_dir()


def test_anchor_follows_package():
    assert respath.pkg_dir() == respath.module_file("pam").parent == respath.module_file("pam.base.respath").parent.parent
    assert str(respath.module_file("pam.browser.runtime")).endswith("pam/browser/runtime.py")


def test_resources_resolve_from_users():
    from pam.phone import app_knowledge
    from pam.conf import config_table
    from pam.base import design
    from pam.tools.mcp import mcp_catalog
    from pam.base import permission_index
    from pam.datalife import uninstall
    from pam.store import workspace
    from pam.browser import http

    for p in (app_knowledge.ROOT, config_table.DATA, config_table.DOC, design.PROMPTS_DIR, design.REPO_DIR / "core", mcp_catalog.BUNDLED,
              permission_index.DATA, uninstall.MANIFEST, workspace.TEMPLATES, http.NOVNC, http.PAGE):
        assert p.exists(), p
    assert pam.__file__ and seeding.respath is respath
