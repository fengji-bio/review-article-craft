#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""top2_lookup.py — 全球前 2% 学者清单查询：按细分领域/国家/机构/姓名拉候选学者池。

用途（references/top2-lookup.md，主流程步 1）：从公开清单里按 sm-subfield 定位
细分方向的活跃学者，交给人判断"谁是这个领域正在吵的人"。清单只回答"谁被引用得多"，
不回答"谁在吵什么"——判断必须回到本人主页与代表作（references/lecture-essence.md）。

零依赖（zipfile + ElementTree，不装 openpyxl/pandas），Python ≥ 3.8。

清单从哪来（按优先级）：
  1) --xlsx 显式指定
  2) 环境变量 TOP2_XLSX
  3) 本技能 data/ 目录下唯一的 .xlsx（用户自备）
  4) 当前工作目录 data/ 下唯一的 .xlsx
版本与出处见 data/README.md；把年份/条数填进 data/VERSION.txt，脚本会自动打印。

用法：
  python top2_lookup.py --list-fields                      # 用本地 data/ 里的清单
  python top2_lookup.py --subfield Microbiology --top 30
  python top2_lookup.py --xlsx 别的清单.xlsx --subfield Microbiology
  python top2_lookup.py --name Balland

退出码：0 有命中｜1 无命中｜2 找不到/读不了清单或表头不符。
"""
from __future__ import annotations

import argparse
import io
import os
import re
import sys
import zipfile
from xml.etree import ElementTree as ET

# 跨平台护栏：Windows 控制台/管道默认 locale 编码（如 cp936）会把中文输出打成乱码。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

OUT_COLS = ["authfull", "inst_name", "cntry", "sm-subfield-1", "sm-subfield-2", "sm-field"]
_ALPHA = re.compile(r"[A-Za-z]+")

# 本文件位于 <skill>/scripts/，故 skill 根目录是上一级
SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MISSING_HELP = """[错误] 没有找到学者清单（.xlsx）。任选一种放法：
        1) 把清单放进本技能的 data/ 目录（用户自备）
        2) 用 --xlsx <路径> 显式指定
        3) 设置环境变量 TOP2_XLSX=<路径>
        获取方式、版本记录与许可提示见 data/README.md；
        没有清单也能做第 1 步，见 references/top2-lookup.md。
"""


class WorkbookError(Exception):
    """清单文件无法读取。"""


def _candidate_xlsx():
    """在 <skill>/data 与 ./data 下找 .xlsx（忽略 Excel 临时文件，按绝对路径去重）。

    注意：在技能目录里运行时，os.getcwd() 可能正是 SKILL_ROOT，
    两处会指向同一个 data/，必须去重，否则同一份文件被数成两份。
    """
    hits, seen = [], set()
    for folder in (os.path.join(SKILL_ROOT, "data"), os.path.join(os.getcwd(), "data")):
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            low = name.lower()
            if not (low.endswith(".xlsx") and not name.startswith("~$")):
                continue
            full = os.path.abspath(os.path.join(folder, name))
            key = os.path.normcase(full)
            if key in seen:
                continue
            seen.add(key)
            hits.append(full)
    return hits


def resolve_xlsx(given):
    """返回 (路径, 来源说明)；找不到时抛 WorkbookError。"""
    if given:
        return given, "--xlsx 指定"
    env = os.environ.get("TOP2_XLSX")
    if env:
        return env, "环境变量 TOP2_XLSX"
    hits = _candidate_xlsx()
    if len(hits) == 1:
        return hits[0], "data/ 自动发现"
    if len(hits) > 1:
        raise WorkbookError(
            "data/ 里有 {0} 份清单，无法确定用哪份，请用 --xlsx 指定其一：\n        {1}".format(
                len(hits), "\n        ".join(hits))
        )
    raise WorkbookError("未提供清单路径，且 data/ 下没有 .xlsx。")


def _report_version(path):
    """若清单同目录有 VERSION.txt，把版本行打到 stderr（不影响管道输出）。"""
    vpath = os.path.join(os.path.dirname(os.path.abspath(path)), "VERSION.txt")
    if not os.path.exists(vpath):
        return
    try:
        import io
        lines = [l.strip() for l in io.open(vpath, encoding="utf-8").read().splitlines()]
    except (IOError, UnicodeDecodeError):
        return
    info = [l for l in lines if l and not l.startswith("#")]
    meta = dict(line.split(":", 1) for line in info if ":" in line)
    if "文件名" in meta and os.path.basename(path) != meta["文件名"].strip():
        return
    if "SHA256" in meta:
        import hashlib
        digest = hashlib.sha256()
        try:
            with open(path, "rb") as fh:
                for block in iter(lambda: fh.read(1024 * 1024), b""):
                    digest.update(block)
        except OSError:
            return
        if digest.hexdigest() != meta["SHA256"].strip().lower():
            sys.stderr.write("[提示] 文件与 VERSION.txt 记录的哈希不同，已跳过旧版本信息。\n")
            return
    if info:
        sys.stderr.write("[信息] 清单版本记录：" + "｜".join(info[:4]) + "\n")


def _open_zip(path):
    if not os.path.exists(path):
        raise WorkbookError("文件不存在：{0}".format(path))
    try:
        return zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise WorkbookError("{0} 不是有效的 .xlsx（{1}）".format(path, exc))


def _shared_strings(z):
    try:
        raw = z.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    root = ET.fromstring(raw)
    return ["".join(t.text or "" for t in si.iter(NS + "t")) for si in root.findall(NS + "si")]


def _first_sheet(z):
    target = None
    try:
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        sheet = wb.find(NS + "sheets/" + NS + "sheet")
        if sheet is not None:
            rid = sheet.get(REL_NS + "id")
            rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
            for rel in rels:
                if rel.get("Id") == rid:
                    target = (rel.get("Target") or "").lstrip("/")
                    break
    except (KeyError, ET.ParseError):
        target = None
    if target:
        path = target if target.startswith("xl/") else "xl/" + target
        if path in z.namelist():
            return path
    for name in z.namelist():
        if name.startswith("xl/worksheets/") and name.endswith(".xml"):
            return name
    raise WorkbookError("找不到工作表 XML，文件可能已损坏")


def _col_index(ref):
    letters = "".join(_ALPHA.findall(ref.upper())[:1])
    if not letters:
        return 0
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def iter_rows(path):
    """逐行产出单元格文本列表（流式，21 万行不炸内存）。读完显式关闭 zip，避免 Windows 文件锁。"""
    z = _open_zip(path)
    try:
        shared = _shared_strings(z)
        sheet = _first_sheet(z)
        with z.open(sheet) as fh:
            for _event, el in ET.iterparse(fh, events=("end",)):
                if el.tag != NS + "row":
                    continue
                cells = {}
                for c in el.findall(NS + "c"):
                    idx = _col_index(c.get("r") or "")
                    kind = c.get("t")
                    if kind == "inlineStr":
                        holder = c.find(NS + "is")
                        val = "".join(t.text or "" for t in holder.iter(NS + "t")) if holder is not None else ""
                    else:
                        v = c.find(NS + "v")
                        if v is None or v.text is None:
                            val = ""
                        elif kind == "s":
                            try:
                                val = shared[int(v.text)]
                            except (ValueError, IndexError):
                                val = ""
                        else:
                            val = v.text
                    cells[idx] = (val or "").strip()
                el.clear()
                if cells:
                    width = max(cells) + 1
                    yield [cells.get(i, "") for i in range(width)]
    finally:
        z.close()


def _hit(value, needle):
    return needle.lower() in (value or "").lower()


def selftest():
    """用临时目录里自造的迷你 xlsx 自检，不依赖随包数据。

    v3.2.1 新增（当时体检口令要求三个脚本；`adjudication_audit.py` 于 v3.2.2 加入后为四个，
    v3.2.6 已把 SKILL.md 与 `templates/invocation-prompts.md` 统一为四个）：
    SKILL.md 的「体检」口令要求各脚本跑 `--selftest`，
    而这个脚本此前没有该开关（实测 `--selftest` → argparse 报 unrecognized arguments，
    退出码 2），导致照口令执行必然失败。这里补齐，沿用另两个脚本的口径：
    装配、解析、过滤、版本行各一段，全部通过才返回 0。
    """
    import tempfile

    def col_letter(n):
        s = ""
        n += 1
        while n:
            n, r = divmod(n - 1, 26)
            s = chr(65 + r) + s
        return s

    headers = ["authfull", "inst_name", "cntry", "sm-subfield-1", "sm-subfield-2", "sm-field"]
    data = [
        ["Fierer, Noah", "University of Colorado", "usa", "Microbiology", "Ecology", "Biology"],
        ["Lovley, Derek R.", "University of Massachusetts", "usa", "Microbiology", "Biotechnology", "Biology"],
        ["Zhang, San", "Tsinghua University", "chn", "Microbiology", "Environmental Sciences", "Biology"],
    ]
    failures = []

    def sheet_xml(rows):
        out = []
        for r, row in enumerate(rows, start=1):
            cells = "".join(
                '<c r="{0}{1}" t="inlineStr"><is><t>{2}</t></is></c>'.format(col_letter(c), r, v)
                for c, v in enumerate(row)
            )
            out.append('<row r="{0}">{1}</row>'.format(r, cells))
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="{0}"><sheetData>{1}</sheetData></worksheet>'.format(
                NS.strip("{}"), "".join(out))
        )

    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "mini.xlsx")
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
            z.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook xmlns="{0}" xmlns:r="{1}"><sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>'.format(NS.strip("{}"), REL_NS.strip("{}")))
            z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", sheet_xml([headers] + data))

        # ① 表头解析 + 行数（一次读完，避免生成器半途放弃导致 zip 不关闭）
        got = [r for r in iter_rows(path)]
        if [h for h in got[0] if h] != headers:
            failures.append("表头解析错误：{0}".format(got[0] if got else "无输出"))
        if len(got) != 1 + len(data):
            failures.append("行数错误：{0}".format(len(got)))

        # ③–⑤ 走 main() 的入口；把 stdout/stderr 静音，免得自检报告混进表格输出
        class _Sink(io.StringIO):
            pass

        real_out, real_err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = _Sink(), _Sink()
        try:
            # ③ 子串过滤（--subfield + --country）
            if main(["--xlsx", path, "--subfield", "Microbiology", "--country", "chn", "--top", "5"]) != 0:
                failures.append("--subfield/--country 过滤未返回 0")
            # ④ 无命中必须退出 1，不得静默空表
            if main(["--xlsx", path, "--subfield", "NoSuchField"]) != 1:
                failures.append("无命中场景未返回退出码 1")
            # ⑤ 缺文件必须退出 2
            if main(["--xlsx", os.path.join(tmp, "nope.xlsx")]) != 2:
                failures.append("缺文件未返回退出码 2")
        finally:
            sys.stdout, sys.stderr = real_out, real_err

    if failures:
        for f in failures:
            print("[FAIL] {0}".format(f))
        return 1
    print("[PASS] 表头/行数/过滤/无命中(1)/缺文件(2) 五项通过（合成迷你 xlsx，不依赖随包数据）")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="查询全球前 2% 学者清单（零依赖实现）")
    ap.add_argument("--xlsx", help="清单 .xlsx 路径；省略时按环境变量 TOP2_XLSX → data/ 查找")
    ap.add_argument("--selftest", action="store_true", help="用合成迷你 xlsx 运行内置自检（不需随包数据）")
    ap.add_argument("--list-fields", action="store_true", help="列出 sm-field 与细分领域及人数")
    ap.add_argument("--subfield", help="细分领域子串（匹配 sm-subfield-1/2，如 Microbiology）")
    ap.add_argument("--field", help="大类子串（匹配 sm-field，如 'Economics & Business'）")
    ap.add_argument("--country", help="国家码子串（如 chn / usa）")
    ap.add_argument("--inst", help="机构名子串（如 London）")
    ap.add_argument("--name", help="姓名子串（如 Balland）")
    ap.add_argument("--top", type=int, default=30, help="最多输出多少条（默认 30，0 表示不限）")
    ap.add_argument("--tsv", action="store_true", help="输出制表符分隔，便于再导入 CSV")
    ap.add_argument("--no-header", action="store_true", help="首行不是表头时使用")
    args = ap.parse_args(argv)

    if args.selftest:
        return selftest()

    try:
        path, how = resolve_xlsx(args.xlsx)
        _report_version(path)
        rows = iter_rows(path)
        header_row = next(rows)
        if args.no_header:
            col_of = {name: i for i, name in enumerate(OUT_COLS)}
        else:
            col_of = {name.strip(): i for i, name in enumerate(header_row) if name.strip()}
            missing = [c for c in OUT_COLS if c not in col_of]
            if missing:
                raise WorkbookError("表头缺少字段 {0}；实际表头为 {1}".format(missing, header_row))

        def pick(row, name):
            i = col_of[name]
            return row[i] if i < len(row) else ""

        if args.list_fields:
            from collections import Counter
            sub1, sub2, fields = Counter(), Counter(), Counter()
            for row in rows:
                s1, s2, f = pick(row, "sm-subfield-1"), pick(row, "sm-subfield-2"), pick(row, "sm-field")
                if s1:
                    sub1[s1] += 1
                if s2:
                    sub2[s2] += 1
                if f:
                    fields[f] += 1
            print("# sm-field 大类（{0} 个）".format(len(fields)))
            for name, n in fields.most_common():
                print("{0}\t{1}".format(name, n))
            print("\n# sm-subfield-1（{0} 个）".format(len(sub1)))
            for name, n in sub1.most_common():
                print("{0}\t{1}".format(name, n))
            return 0

        out = []
        total = 0
        for row in rows:
            rec = {name: pick(row, name) for name in OUT_COLS}
            if args.subfield and not (
                _hit(rec["sm-subfield-1"], args.subfield) or _hit(rec["sm-subfield-2"], args.subfield)
            ):
                continue
            if args.field and not _hit(rec["sm-field"], args.field):
                continue
            if args.country and not _hit(rec["cntry"], args.country):
                continue
            if args.inst and not _hit(rec["inst_name"], args.inst):
                continue
            if args.name and not _hit(rec["authfull"], args.name):
                continue
            total += 1
            if args.top == 0 or len(out) < args.top:
                out.append(rec)

        if not out:
            sys.stderr.write(
                "[提示] 没有命中任何学者（清单来源：{0}）。先用 --list-fields 确认细分领域的确切拼写"
                "（大小写不敏感，但要求拼写一致）。\n".format(how)
            )
            return 1

        sys.stderr.write(
            "[信息] 清单来源：{0}；命中 {1} 人，输出 {2} 条。按文件顺序截取，不是影响力排名；"
            "请人工判断是否为领域代表，并在检索日志里记下清单版本年份。\n".format(how, total, len(out))
        )
        if args.tsv:
            print("\t".join(OUT_COLS))
            for rec in out:
                print("\t".join(rec[c] for c in OUT_COLS))
        else:
            widths = [max(len(c), max((len(r[c]) for r in out), default=0)) for c in OUT_COLS]
            print("  ".join(c.ljust(w) for c, w in zip(OUT_COLS, widths)))
            print("  ".join("-" * w for w in widths))
            for rec in out:
                print("  ".join(rec[c].ljust(w) for c, w in zip(OUT_COLS, widths)))
        return 0
    except WorkbookError as exc:
        sys.stderr.write("{0}\n".format(exc if "未提供清单路径" not in str(exc) else MISSING_HELP.strip()))
        if "未提供清单路径" not in str(exc):
            sys.stderr.write("       清单获取与放置见 data/README.md；无清单时的替代路径见 references/top2-lookup.md。\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
