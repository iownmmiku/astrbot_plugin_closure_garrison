"""打插件安装包：dist/astrbot_plugin_closure_garrison-<版本>.zip 和 dist/SHA256SUMS.txt。

    python tools/build_release.py            # 用 HEAD 提交里的文件
    python tools/build_release.py v0.1.10    # 用某个标签或提交
    python tools/build_release.py --worktree # 用工作区现在的文件（还没提交时先打包测试用）

从提交打包是可复现的：同一个提交、同一个 Python（zlib）打出来的 zip 一字不差。
文件按路径排序，时间戳统一用那个提交的时间，权限统一 644，换行按仓库里存的（LF）。
不同版本的时间戳不同，AstrBot 那边不会把旧的 __pycache__ 当成新代码的缓存。
--worktree 用当前时间，只用来自测，不发布。

包里不放：tests/、tools/、dist/、.qa/、.gitignore、.gitattributes。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import re
import subprocess
import sys
import tarfile
import time
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "astrbot_plugin_closure_garrison"
EXCLUDE_DIRS = ("tests/", "tools/", "dist/", ".qa/")
EXCLUDE_FILES = {".gitignore", ".gitattributes"}


def git(*args: str) -> bytes:
    return subprocess.run(
        ["git", "-c", "core.autocrlf=false", *args], cwd=ROOT, check=True, capture_output=True
    ).stdout


def included(path: str) -> bool:
    return not path.startswith(EXCLUDE_DIRS) and path not in EXCLUDE_FILES and "__pycache__" not in path


def from_ref(ref: str) -> tuple[dict[str, bytes], int]:
    """提交里的文件（按仓库里存的字节，不做换行转换）和提交时间。"""
    stamp = int(git("log", "-1", "--format=%ct", ref).strip())
    files = {}
    with tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", ref)), mode="r:") as tar:
        for member in tar.getmembers():
            if member.isfile() and included(member.name):
                files[member.name] = tar.extractfile(member).read()
    return files, stamp


def from_worktree() -> tuple[dict[str, bytes], int]:
    """工作区里被跟踪和新加、没被忽略的文件。"""
    listed = git("ls-files", "--cached", "--others", "--exclude-standard", "-z").decode().split("\0")
    files = {p: (ROOT / p).read_bytes() for p in sorted(set(listed)) if p and included(p) and (ROOT / p).is_file()}
    return files, int(time.time())


def version_of(files: dict[str, bytes]) -> str:
    match = re.search(rb"^version:\s*(\S+)", files.get("metadata.yaml", b""), re.M)
    if not match:
        sys.exit("metadata.yaml 里没有 version")
    return match[1].decode()


def build(files: dict[str, bytes], stamp: int, out: Path) -> None:
    when = time.gmtime(max(stamp, 315532800))[:6]  # zip 的时间最早 1980 年
    with zipfile.ZipFile(out, "w") as archive:
        for path in sorted(files):
            info = zipfile.ZipInfo(f"{NAME}/{path}", date_time=when)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3  # unix，权限位才生效
            info.external_attr = 0o100644 << 16
            archive.writestr(info, files[path], compresslevel=9)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ref", nargs="?", default="HEAD", help="标签或提交，默认 HEAD")
    parser.add_argument("--worktree", action="store_true", help="用工作区现在的文件")
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="输出目录，默认 dist/")
    args = parser.parse_args()

    if args.worktree:
        files, stamp = from_worktree()
        source = "工作区"
    else:
        files, stamp = from_ref(args.ref)
        source = f"{args.ref}（{git('rev-parse', '--short', args.ref + '^{commit}').decode().strip()}）"
        if git("status", "--porcelain", "--untracked-files=no").strip():
            print("注意：工作区有没提交的改动，包里用的是提交里的版本。")
    version = version_of(files)
    tag = re.fullmatch(r"v(\d+\.\d+\.\d+)", args.ref)
    if not args.worktree and tag and tag[1] != version:
        sys.exit(f"标签 {args.ref} 和 metadata.yaml 的版本 {version} 对不上")
    for required in ("main.py", "metadata.yaml", "fonts/NotoSansSC.ttf"):
        if required not in files:
            sys.exit(f"包里缺少 {required}")

    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / f"{NAME}-{version}.zip"
    build(files, stamp, out)
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    (args.out / "SHA256SUMS.txt").write_text(f"{digest}  {out.name}\n", encoding="utf-8", newline="\n")
    print(f"{out.name} · 来自 {source} · {len(files)} 个文件 · {out.stat().st_size / 1048576:.2f} MB")
    print(f"SHA-256 {digest}")
    print(f"Python {sys.version.split()[0]} · zlib {zlib.ZLIB_VERSION}（换了 zlib 版本，压缩出来的字节可能不同）")


if __name__ == "__main__":
    main()
