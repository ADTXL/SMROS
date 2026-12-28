#!/usr/bin/env python3
"""Validate SMROS lessons. Only --fix can rewrite links and the status table."""
import argparse
import html
import os
from pathlib import Path
import re
import subprocess
import sys
from functools import lru_cache
from urllib.parse import unquote, urlsplit

try:
    import yaml
except ImportError:
    sys.exit("缺少 PyYAML，请安装 python3-yaml 或 PyYAML 6.x")

ROOT = Path(__file__).resolve().parents[1]
DOCS = Path("docs/learning")
INDEX = DOCS / "README.md"
CONFIG = DOCS / "dependencies.yml"
STATUS = {"draft": "草稿", "reviewed": "已审核", "verified": "已实测"}
START = "<!-- learning-status:start -->"
END = "<!-- learning-status:end -->"
LINK = re.compile(r'\]\((?P<url>[^\s)]+)(?:\s+"(?P<anchor>[^"]+)")?\)')
SNIPPET = re.compile(r'<!-- (source|excerpt): (\S+) -->')


def git(*args):
    return subprocess.run(["git", *args], check=True, text=True,
                          capture_output=True).stdout.strip()


def local(path):
    resolved = path.resolve()
    if not resolved.is_relative_to(ROOT) or not resolved.is_file():
        raise ValueError(f"文件不存在或超出仓库范围 {path}")
    return resolved.relative_to(ROOT)


@lru_cache(None)
def read(path):
    return path.read_text(encoding="utf-8")


def normalize(line):
    return " ".join(line.split())


@lru_cache(None)
def locate(path, anchor):
    kind, _, name = html.unescape(anchor).partition(":")
    if kind == "line" and name.strip():
        def matches(line):
            return normalize(line) == normalize(name)
    else:
        if not re.fullmatch(r"\w+", name):
            raise ValueError(f"定位标记无效 {anchor}")
        if kind == "asm":
            pattern = rf"^\s*{name}:\s*(?://.*)?$"
        elif kind in ("fn", "struct", "const", "enum"):
            pattern = (r'^\s*(?:pub(?:\([^)]*\))?\s+)?'
                       r'(?:(?:const|unsafe|async|extern\s+"[^"]+")\s+)*'
                       rf'{kind}\s+{name}\b')
        else:
            raise ValueError(f"不支持的定位标记 {anchor}")
        matches = re.compile(pattern).match
    hits = [i for i, line in enumerate(read(path).splitlines(), 1) if matches(line)]
    if len(hits) != 1:
        raise ValueError(f"{path} 中 {anchor} 匹配 {len(hits)} 行，请检查定义或消除歧义")
    return hits[0]


def check_snippet(kind, path, lines):
    if kind == "source":
        # Keep spaces within string literals. Only indentation may differ.
        code = "\n".join(line.strip() for line in lines)
        source = "\n".join(line.strip() for line in read(path).splitlines())
        ok = bool(code) and f"\n{code}\n" in f"\n{source}\n"
    else:
        # Teaching excerpts can omit instructions and add // comments.
        def instructions(rows):
            return [op for row in rows if (op := normalize(row.split("//", 1)[0]))]
        ops = instructions(lines)
        remaining = iter(instructions(read(path).splitlines()))
        ok = bool(ops) and all(op in remaining for op in ops)
    if not ok:
        raise ValueError(f"代码片段与 {path} 不一致，请人工核对")


def check_fragment(path, fragment):
    if path.suffix != ".md":
        raise ValueError(f"无法识别的文件锚点 {path}#{fragment}")
    text = read(path)
    if f'id="{fragment}"' in text:
        return
    for heading in re.findall(r"^#+\s+(.+)$", text, re.M):
        slug = re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-")
        if fragment == slug:
            return
    raise ValueError(f"找不到 Markdown 锚点 {path}#{fragment}")


def check_link(doc, match, sources):
    url, anchor = match.groups()
    target = urlsplit(url)
    if target.scheme in ("https", "http", "mailto"):
        return match[0]
    if target.scheme or target.netloc or target.path.startswith("/"):
        raise ValueError(f"请使用相对路径 {url}")
    path = local(doc.parent / unquote(target.path)) if target.path else doc
    fragment = unquote(target.fragment)
    if path.parts[0] in ("src", "linker", "Makefile", "host_shared") and path not in sources:
        raise ValueError(f"{path} 未登记到 {CONFIG}")
    if fragment.startswith("L") and path.suffix != ".md":
        if not re.fullmatch("L[0-9]+", fragment) or not anchor:
            raise ValueError(f"源码行链接须指定定位标记 {url}")
        line = locate(path, anchor)
        return match[0].replace("#" + fragment, f"#L{line}", 1)
    if anchor and path.suffix != ".md":
        raise ValueError(f"源码定位标记缺少 #L 行号 {url}")
    if fragment:
        check_fragment(path, fragment)
    return match[0]


def check_body(doc, text, sources):
    lines = text.splitlines(keepends=True)
    fence = None
    for i, line in enumerate(lines):
        if line.startswith("```"):
            if fence is None:
                fence = i
                continue
            language = lines[fence][3:].strip()
            tag = lines[fence - 1].strip() if fence else ""
            snippet = SNIPPET.fullmatch(tag)
            if snippet:
                path = local(Path(snippet[2]))
                if path not in sources:
                    raise ValueError(f"{path} 未登记到 {CONFIG}")
                check_snippet(snippet[1], path, lines[fence + 1:i])
            elif language in ("rust", "asm") and tag not in ("<!-- trace -->", "<!-- example -->"):
                raise ValueError(f"第 {fence + 1} 行缺少代码来源标记")
            fence = None
        elif fence is None:
            lines[i] = LINK.sub(lambda m: check_link(doc, m, sources), line)
    if fence is not None:
        raise ValueError("代码围栏未关闭")
    return "".join(lines)


@lru_cache(None)
def revision(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{7,40}", value):
        raise ValueError(f"无效的版本号 {value}")
    return git("rev-parse", "--verify", f"{value}^{{commit}}")


def warning(doc, msg):
    if os.getenv("GITHUB_ACTIONS"):
        print(f"::warning file={doc}::{msg}")
    else:
        print(f"WARN {doc} {msg}")


def describe(doc, sources):
    front = re.match(r"---\n(.*?)\n---\n", read(doc), re.S)
    if not front:
        raise ValueError("缺少 YAML 章节信息")
    meta = yaml.safe_load(front[1])
    required = {"chapter", "title", "architecture", "last_reviewed_commit",
                "last_verified_commit", "verified_platform", "status"}
    if not isinstance(meta, dict) or set(meta) != required:
        raise ValueError("章节信息字段与 TEMPLATE.md 不一致")
    chapter, title, arch = (meta[k] for k in ("chapter", "title", "architecture"))
    status = meta["status"]
    reviewed, verified = meta["last_reviewed_commit"], meta["last_verified_commit"]
    if not all(isinstance(v, str) and v.strip() and "\n" not in v and "|" not in v
               for v in (chapter, title, arch, status)):
        raise ValueError("章节编号、标题、架构和状态必须为非空单行字符串")
    if chapter != doc.name.split("-")[0] or status not in STATUS:
        raise ValueError("章节编号或状态无效")
    if f"# 第 {chapter} 课　{title}" != read(doc)[front.end():].strip().split("\n")[0]:
        raise ValueError("请使用模板标题格式并保持章节编号和标题一致")
    if reviewed is None:
        if status != "draft":
            raise ValueError("已审核章节缺少 last_reviewed_commit")
    else:
        changed = git("diff", "--no-renames", "--name-only", revision(reviewed), "--", *sources)
        if changed:
            warning(doc, f"待复核，自 {reviewed} 起变更了 " + ", ".join(changed.splitlines()))
    platform = meta["verified_platform"]
    if verified is not None:
        if not isinstance(platform, str) or not platform.strip():
            raise ValueError("实测记录缺少 verified_platform")
        tested = revision(verified)
        if reviewed and git("diff", "--name-only", tested, revision(reviewed), "--", *sources):
            warning(doc, "上次审核的依赖与实测版本不同，实验结果仅适用于历史版本")
    elif platform is not None or status == "verified":
        raise ValueError("请同时提供实测版本与平台，未实测时均填 null")
    return (f"| [{chapter} {title}]({doc.name}) | {arch} | {reviewed or '—'} "
            f"| {verified or '—'} | {STATUS[status]} |")


def load_sources():
    config = yaml.safe_load(read(CONFIG))
    if not isinstance(config, dict) or not isinstance(config.get("chapters"), list):
        raise ValueError("需要 chapters 列表")
    chapters = {}
    for item in config["chapters"]:
        if not isinstance(item, dict) or set(item) != {"document", "sources"}:
            raise ValueError("每章需要 document 和 sources")
        name, paths = item["document"], item["sources"]
        if not isinstance(name, str) or not re.fullmatch(r"\d{2,}-[\w-]+\.md", name):
            raise ValueError(f"无效的章节文件名 {name}")
        doc = local(DOCS / name)
        if any(p.name.split("-")[0] == name.split("-")[0] for p in chapters):
            raise ValueError(f"重复章节 {name}")
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
            raise ValueError(f"{name} 缺少 sources 文件列表")
        chapters[doc] = sorted({local(Path(p)) for p in paths})
    lessons = set(DOCS.glob("*.md")) - {INDEX, DOCS / "TEMPLATE.md"}
    if not chapters or lessons != set(chapters):
        raise ValueError(f"章节与 dependencies.yml 不一致 {lessons ^ set(chapters)}")
    return chapters


def run(fix):
    chapters = load_sources()
    rows = ["| 章节 | 架构 | 最近审核 | 最近实测 | 记录状态 |", "| --- | --- | --- | --- | --- |"]
    updates = {}
    errors = []
    for doc, sources in sorted(chapters.items()):
        try:
            rows.append(describe(doc, sources))
            updates[doc] = check_body(doc, read(doc), sources)
        except (ValueError, yaml.YAMLError) as error:
            errors.append(f"{doc} {error}")
    if errors:
        raise ValueError("\n".join(errors))

    text = read(INDEX)
    if text.count(START) != 1 or text.count(END) != 1 or text.index(START) > text.index(END):
        raise ValueError("学习首页缺少唯一的状态表边界")
    text = text[:text.index(START)] + "\n".join([START, *rows, ""]) + text[text.index(END):]
    updates[INDEX] = check_body(INDEX, text, set().union(*chapters.values()))
    edits = {doc: body for doc, body in updates.items() if body != read(doc)}
    if edits and not fix:
        for doc, body in edits.items():
            for i, (before, after) in enumerate(zip(read(doc).splitlines(), body.splitlines()), 1):
                if before != after:
                    print(f"{doc}:{i} 预期 {after}")
                    break
        raise ValueError("源码行号或章节状态表已过期，请运行 make learning-fix")
    for doc, body in edits.items():
        doc.write_text(body, encoding="utf-8")
        print(f"已更新 {doc}")
    print(f"学习文档检查通过，共 {len(chapters)} 章。静态检查不代表已重新实测。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fix", action="store_true", help="更新可唯一定位的行号和首页状态表")
    os.chdir(ROOT)
    try:
        run(parser.parse_args().fix)
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Git 检查失败，请确认版本存在并已拉取完整历史。{exc.stderr.strip()}")
    except (OSError, ValueError, yaml.YAMLError) as exc:
        sys.exit(f"ERROR {exc}")
