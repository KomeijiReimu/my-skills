#!/usr/bin/env python3
"""Locate the active project's only context directory without writing to it."""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
from pathlib import Path


def working_root(expected: str | None = None) -> Path:
    cwd = Path.cwd().resolve(strict=True)
    if any(os.environ.get(key) for key in ("GIT_DIR", "GIT_WORK_TREE")):
        raise ValueError("请取消 GIT_DIR 和 GIT_WORK_TREE 覆盖后再确认工作项目")
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    if result.returncode == 0:
        root = Path(result.stdout.rstrip("\n")).resolve(strict=True)
        if cwd != root and root not in cwd.parents:
            raise ValueError(f"Git 工作树与当前目录不符: {root}")
    # Only a plain directory may fall back to cwd, never a broken or inaccessible worktree.
    elif result.stderr.startswith("fatal: not a git repository (or any") and not any(
        os.path.lexists(parent / ".git") for parent in (cwd, *cwd.parents)
    ):
        root = cwd
    else:
        raise ValueError(f"无法确认 Git 工作树: {result.stderr.strip()}")

    if root == root.parent or root == Path.home().resolve():
        raise ValueError(f"请先打开具体的工作项目: {root}")
    if expected is not None and Path(expected).resolve(strict=True) != root:
        raise ValueError(f"指定目录与当前工作项目根目录不符: {expected}，预期 {root}")
    return root


def check_tree(path: Path) -> None:
    """Inspect entries without following links, including dangling ones."""
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"上下文路径不能包含重解析点: {path}")
    if stat.S_ISDIR(info.st_mode):
        for child in path.iterdir():
            check_tree(child)
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"上下文路径不能包含链接或特殊文件: {path}")


def context_dir(root: Path) -> Path:
    path = root / ".agent-context"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"上下文入口必须是实际目录: {path}")
    check_tree(path)
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", required=True, help="已确认的工作项目根目录")
    args = parser.parse_args()
    try:
        print(context_dir(working_root(args.project_root)))
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"停止写入：{exc}\n")
