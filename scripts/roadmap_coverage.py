"""Read local reports without launching tests or modifying Git-tracked state."""
from collections import Counter
from datetime import datetime
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import shutil


class CoverageTable(HTMLParser):
    """LLVM's HTML table may have additional function, region or branch columns."""
    def __init__(self):
        super().__init__()
        self.rows = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th") and self.rows:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.rows[-1].append(" ".join("".join(self.cell).split()))
            self.cell = None

    def lines(self):
        column = None
        for row in self.rows:
            for index, title in enumerate(row):
                if title.lower() == "line coverage":
                    column = index
            if column is not None and len(row) > column and row[0].lower() in ("totals", "total"):
                if re.search(r"\d+(?:\.\d+)?%", row[column]):
                    return row[column]
        return "未识别行覆盖率，请查看 HTML"


def local_reports():
    yield "本地报告（生成时间按本机时区，覆盖率和用例通过率分别统计，历史数据不作为本次验收）"
    root = Path(os.environ.get("SMROS_COVERAGE_DIR") or "target/coverage")
    for mode, label in (("ut", "UT"), ("it", "混合（--tests，含单测）"),
                        ("it-only", "仅集成（--test '*'）"), ("host", "Host（--lib）")):
        paths = [root / mode / suffix for suffix in ("html/index.html", "index.html")]
        report = next((p for p in paths if p.is_file()), None)
        if not report:
            if mode != "it-only":
                yield f"{label} 行覆盖率  暂无报告，make coverage-{mode}"
            continue
        table = CoverageTable()
        table.feed(report.read_text(encoding="utf-8", errors="replace"))
        yield f"{label} 行覆盖率  {table.lines()} · {stamp(report)}"
    if not (shutil.which("cargo-llvm-cov") or (Path.home() / ".cargo/bin/cargo-llvm-cov").is_file()):
        if Path(".tools/bin/cargo-llvm-cov").is_file() and Path(".tools/env.sh").is_file():
            yield "生成新报告前执行 source .tools/env.sh 加载仓库工具"
        else:
            yield "未检测到 cargo-llvm-cov，生成宿主机报告前须安装该工具"
    report = Path(os.environ.get("ST_COVERAGE_DIR") or "target/coverage/st") / "index.html"
    if report.is_file():
        match = re.search(r"([\d.]+% milestone coverage \(\d+/\d+\))",
                          report.read_text(encoding="utf-8", errors="replace"))
        yield f"SKT 串口里程碑  {match[1] if match else '请查看 HTML'} · {stamp(report)}"
    else:
        yield "SKT 串口里程碑  暂无报告，make coverage-st"
    yield "QEMU 裸机内核行覆盖率  未接入插桩与计数导出"
    inventory = Path("docs/VERUS_COVERAGE.md")
    if inventory.is_file():
        classified = inventory.read_text(encoding="utf-8").partition("## Classified Source Files")[2]
        by_path = dict(re.findall(r"^- `(src/[^`]+\.(?:rs|S))`\n  - ([^\n]+)$", classified, re.M))
        sources = {str(p) for p in Path("src").rglob("*") if p.suffix in (".rs", ".S") and p.is_file()}
        labels = Counter(by_path.get(name, "未登记") for name in sources)
        if labels:
            yield f"Verus 源文件分类（共 {sum(labels.values())} 个文件，非证明通过率）  " + " · ".join(
                f"{name} {n}" for name, n in labels.items())


def stamp(path):
    date = datetime.fromtimestamp(path.stat().st_mtime)
    return f"{date:%Y-%m-%d %H:%M} · {path}"
