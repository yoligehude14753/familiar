from __future__ import annotations

import importlib.util
from importlib import resources
from pathlib import Path


def pkg_dir() -> Path:
    return Path(str(resources.files("pam"))).resolve()


def pkg_file(*parts: str) -> Path:
    return pkg_dir().joinpath(*parts)


def core_dir() -> Path:
    return pkg_dir().parents[1]


def repo_root() -> Path:
    return pkg_dir().parents[2]


def module_file(name: str) -> Path:
    spec = importlib.util.find_spec(name)
    if spec is None or not spec.origin:
        raise ModuleNotFoundError(name)
    return Path(spec.origin).resolve()
