"""共享工具：YAML 加载、glob 匹配、哈希、git 查询。"""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

import yaml


def load_yaml(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"YAML not found: {p}")
    with p.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def write_yaml(path: str | Path, data: dict) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with Path(path).open("w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def load_json(path: str | Path) -> dict:
    import json

    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"JSON not found: {p}")
    with p.open("r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: str | Path, data: dict) -> None:
    import json

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with Path(path).open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def write_text_atomic(path: str | Path, text: str) -> None:
    """原子写文本：同目录临时文件 + os.replace，进程崩溃不损坏既有文件。

    追加式数据（JSONL/队列）的 read-modify-write 必须先落临时文件再替换，
    避免 `open("w")` 先截断、写一半崩溃导致历史全丢（watchdog 重启路径是真实并发 actor）。
    """
    import os
    import tempfile

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=p.stem + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, p)
    except BaseException:
        os.unlink(tmp)
        raise


# --------------------------------------------------------------------------- #
# glob 匹配（segment-aware: * 不跨 /, ** 跨 /）
# --------------------------------------------------------------------------- #


def _glob_to_regex(pattern: str) -> re.Pattern:
    result: list[str] = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                if i + 2 < n and pattern[i + 2] == "/":
                    result.append("(?:.*/)?")
                    i += 3
                    continue
                result.append(".*")
                i += 2
                continue
            result.append("[^/]*")
            i += 1
        elif c == "?":
            result.append("[^/]")
            i += 1
        else:
            result.append(re.escape(c))
            i += 1
    return re.compile("^" + "".join(result) + "$")


def path_matches(pattern: str, path: str) -> bool:
    """repo 相对路径匹配（模式与路径均转 posix、去前导 ./）。"""
    p = path.replace("\\", "/").lstrip("./")
    pat = pattern.replace("\\", "/").lstrip("./")
    if pat.endswith("/"):
        pat += "**"
    return bool(_glob_to_regex(pat).match(p))


def any_path_matches(patterns: list[str], path: str) -> bool:
    return any(path_matches(p, path) for p in patterns)


# --------------------------------------------------------------------------- #
# 哈希
# --------------------------------------------------------------------------- #


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def hash_dict(obj: dict) -> str:
    import json

    return sha256_text(json.dumps(obj, sort_keys=True, default=str))


# --------------------------------------------------------------------------- #
# git 查询（domain repo）
# --------------------------------------------------------------------------- #


def git(repo: str | Path, *args: str) -> str:
    """在 repo 内执行 git 命令，返回 stdout。失败抛 CalledProcessError。"""
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
        errors="replace",
    ).stdout.strip()


def git_optional(repo: str | Path, *args: str) -> str | None:
    """git 命令失败返回 None（用于非关键查询）。"""
    try:
        return git(repo, *args)
    except Exception:
        return None


def _git_raw(repo: str | Path, *args: str) -> tuple[int, str]:
    """git 命令返回 (returncode, stdout) —— 不经 .strip()，保留原始字节语义。

    git()/git_optional() 对 stdout 做 .strip()，会剥掉首行前导空格（如 porcelain
    首行 `' M dev/..'` → `'M dev/..'`），固定列切片解析时把路径首字符吃掉。
    需要列对齐解析的调用方必须走这里拿原始输出。
    """
    r = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return r.returncode, r.stdout


def changed_files(repo: str | Path, base: str = "HEAD") -> list[str]:
    """相对 repo 的已改动文件列表（working tree + staged）。

    用 `git status --porcelain -z`（NUL 分隔）解析：每条记录 `XY <path>`，
    X=index 列、Y=worktree 列；未跟踪 `??`；忽略 `!!`。rename 的第二条记录
    （原路径，无状态码）与空记录跳过。返回的路径不做 strip（保路径完整）。
    """
    code, out = _git_raw(repo, "status", "--porcelain", "-z")
    if code != 0:
        return []
    files: list[str] = []
    for rec in out.split("\x00"):
        if len(rec) < 4 or rec[2] != " ":
            continue  # 空记录 / rename 原路径记录
        x, y = rec[0], rec[1]
        if x == "!" and y == "!":
            continue  # 忽略文件不进 changed_files
        if x != " " or y != " ":
            files.append(rec[3:])
    return files


def current_commit(repo: str | Path) -> str | None:
    return git_optional(repo, "rev-parse", "--short", "HEAD")
