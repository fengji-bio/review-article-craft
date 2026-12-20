#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""preflight.py — 发版前检查聚合器：一条命令跑完全部验收项，逐项报 OK/FAIL。

检查脚本、表格夹具与技能入口元数据。
用法：
  python scripts/preflight.py            # 人类可读
  python scripts/preflight.py --json     # 机器可读（供 CI）
  python scripts/preflight.py --list     # 只列出会跑什么，不执行

退出码：0 全部通过｜1 有项失败｜2 环境错误（脚本或夹具缺失）。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def skill_path(name):
    """为预检及子进程统一生成绝对路径，兼容 Windows 本地盘和 UNC。"""
    path = os.path.normpath(os.path.join(SKILL_ROOT, name))
    if (os.name != "nt" or path.startswith(("\\\\?\\", "\\\\.\\"))
            or len(path.encode("utf-16-le", "surrogatepass")) < 520):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


# (标签, 命令参数, 期望退出码)
# 期望退出码的来历：0 = 正常通过；1 = 反例夹具必须被判失败。
# 注意 `_test/adjud-negative.csv` 期望 1——它是**故意做错**的表，
# 校验器放它过反而是缺陷。这条不能改成 0。
CHECKS = [
    ("top2_lookup --selftest",
     ["scripts/top2_lookup.py", "--selftest"], 0),
    ("pairing_audit --selftest",
     ["scripts/pairing_audit.py", "--selftest"], 0),
    ("cite_audit --selftest",
     ["scripts/cite_audit.py", "--selftest"], 0),
    ("adjudication_audit --selftest",
     ["scripts/adjudication_audit.py", "--selftest"], 0),
    ("模板 adjudication-table（期望 0 硬错误）",
     ["scripts/adjudication_audit.py", "templates/adjudication-table.csv"], 0),
    ("模板 screening-table（期望 0 硬错误）",
     ["scripts/pairing_audit.py", "templates/screening-table.csv", "--subq", "Q1,Q2,Q3"], 0),
    ("反例夹具 adjud-negative（期望 1，放它过才是缺陷）",
     ["scripts/adjudication_audit.py", "_test/adjud-negative.csv"], 1),
    ("夹具 refs-topflush（顶格续行，期望 0）",
     ["scripts/cite_audit.py", "_test/refs-topflush.md"], 0),
    ("夹具 refs-topflush2（顶格续行，期望 0）",
     ["scripts/cite_audit.py", "_test/refs-topflush2.md"], 0),
    ("夹具 nohdr（无标题退化，期望 0）",
     ["scripts/cite_audit.py", "_test/nohdr.md"], 0),
]


def check_yaml():
    """frontmatter 必须是合法 YAML，且三个关键字段可取值。

    单独一项，因为 v3.2.6 记过一次：changelog 写成裸续行导致 `yaml.safe_load` 报
    `could not find expected ':'`——脚本全绿但技能加载器会崩。
    """
    try:
        import yaml
    except ImportError:
        return ("SKILL.md 元数据", False,
                "未安装 PyYAML，无法检查入口元数据")
    path = skill_path("SKILL.md")
    try:
        text = io.open(path, encoding="utf-8").read()
    except (IOError, UnicodeError) as exc:
        return ("SKILL.md 元数据", False, str(exc))
    m = re.match(r"^---\n(.*?)\n---", text, re.S)
    if not m:
        return ("SKILL.md 元数据", False, "未找到 frontmatter 块")
    try:
        data = yaml.safe_load(m.group(1))
    except Exception as exc:                                   # noqa: BLE001
        return ("SKILL.md 元数据", False, str(exc))
    if not isinstance(data, dict) or not isinstance(data.get("metadata"), dict):
        return ("SKILL.md 元数据", False, "缺少 metadata 映射")
    # 兼容宿主写入的显示名。原版入口仍使用最小字段集。
    allowed = {"name", "description", "metadata", "license", "allowed-tools", "display_name"}
    if "display_name" in data:
        display = data["display_name"]
        if not isinstance(display, str) or not display.strip():
            return ("SKILL.md 元数据", False, "display_name 应为非空文本")
    extra = set(data) - allowed
    if extra:
        return ("SKILL.md 元数据", False, "不支持的顶层字段：" + ", ".join(map(str, extra)))
    if not isinstance(data.get("description"), str) or not data["description"].strip():
        return ("SKILL.md 元数据", False, "description 缺失")
    meta = data["metadata"]
    ver = meta.get("version")
    if not ver:
        return ("SKILL.md 元数据", False, "metadata.version 缺失")
    if data.get("name") != "review-article-craft":
        return ("SKILL.md 元数据", False, "技能名称与预期不符")
    # 仅核对当前标题。保留历史版本，并允许宿主省略发行说明。
    for name in ("README.md", "VALIDATION.md"):
        try:
            with io.open(skill_path(name), encoding="utf-8-sig") as fh:
                title = fh.readline().strip()
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError) as exc:
            return ("SKILL.md 元数据", False, str(exc))
        if "v" + str(ver) not in title.split():
            return ("SKILL.md 元数据", False, f"{name} 首行版本与 metadata.version={ver} 不一致")
    desc = data.get("description") or ""
    note = "version={0}，description {1} 字".format(ver, len(desc))
    if "display_name" in data:
        note += "，已兼容宿主字段 display_name"
    return ("SKILL.md 元数据", True, note)


def run_one(label, argv, expected):
    cmd = [sys.executable] + [skill_path(a) if a.endswith((".py", ".md", ".csv")) else a
                              for a in argv]
    try:
        proc = subprocess.run(cmd, cwd=SKILL_ROOT, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        return {"label": label, "ok": False, "code": None,
                "expected": expected, "detail": "超时（>300s）"}
    except OSError as exc:
        return {"label": label, "ok": False, "code": None,
                "expected": expected, "detail": str(exc)}
    code = proc.returncode
    ok = code == expected and (expected != 1 or "硬错误" in proc.stdout.decode("utf-8", "replace"))
    detail = ""
    if not ok:
        out = (proc.stdout or b"").decode("utf-8", "replace")
        err = (proc.stderr or b"").decode("utf-8", "replace")
        head = (err.strip() or out.strip()).splitlines()[:3]
        detail = " | ".join(head)
    return {"label": label, "ok": ok, "code": code,
            "expected": expected, "detail": detail}


def main(argv=None):
    ap = argparse.ArgumentParser(description="发版前检查聚合器（脚本、夹具及元数据）")
    ap.add_argument("--json", action="store_true", help="JSON 输出")
    ap.add_argument("--list", action="store_true", help="只列出会跑什么，不执行")
    args = ap.parse_args(argv)

    if args.list:
        for i, (label, _, exp) in enumerate(CHECKS, 1):
            print("{0:>2}. {1}  → 期望 exit {2}".format(i, label, exp))
        print("{0:>2}. SKILL.md 元数据  → 期望通过".format(len(CHECKS) + 1))
        return 0

    missing = []
    for _, argv_, _ in CHECKS:
        for a in argv_:
            if a.startswith("-") or "," in a:
                continue
            if not os.path.isfile(skill_path(a)):
                missing.append(a)
    if missing:
        sys.stderr.write("[错误] 缺少验收所需的文件：{0}\n".format("、".join(sorted(set(missing))))
                         + "       本脚本只聚合，不造夹具；请先补回这些文件。\n")
        return 2

    results = [run_one(*c) for c in CHECKS]
    ylabel, yok, ydetail = check_yaml()
    results.append({"label": ylabel, "ok": (yok is not False),
                    "code": None, "expected": "通过", "detail": ydetail})

    if args.json:
        print(json.dumps({"root": SKILL_ROOT,
                          "passed": sum(1 for r in results if r["ok"]),
                          "total": len(results),
                          "results": results}, ensure_ascii=False, indent=2))
    else:
        print("发版前检查：{0}".format(SKILL_ROOT))
        print("")
        for r in results:
            mark = "OK  " if r["ok"] else "FAIL"
            code = "" if r["code"] is None else " (exit {0}，期望 {1})".format(r["code"], r["expected"])
            print("  [{0}] {1}{2}".format(mark, r["label"], code))
            if r["detail"]:
                print("         └─ {0}".format(r["detail"]))
        bad = [r for r in results if not r["ok"]]
        print("")
        print("结果：{0}/{1} 通过".format(len(results) - len(bad), len(results)))
        if bad:
            print("失败项：{0}".format("；".join(r["label"] for r in bad)))

    return 1 if any(not r["ok"] for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
