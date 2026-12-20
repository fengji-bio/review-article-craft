#!/usr/bin/env python3
"""cite_audit.py — 提取书目标识，并对账正文中可识别的数字方括号引文。

综述交付前用：真伪核验须由作者或 agent 用文献工具逐条完成。

用法：
  python cite_audit.py references.md          # 人类可读报告
  python cite_audit.py references.md --json   # JSON 输出（供 agent 处理）
  python cite_audit.py references.md --strict # 有可疑条目时退出码 1
  cat refs.txt | python cite_audit.py -       # 从 stdin 读
  python cite_audit.py --selftest             # 内置自检

退出码：0 通过｜1 带 --strict 且存在可疑条目｜2 输入或参数错误（文件不存在/编码不认识）。

数字方括号差集仅提示，不改变 --strict 的书目条目退出规则。
可疑（--strict 判失败）的条目：
  * 无 DOI 且无 arXiv ID（人工核验负担大，易编造）
  * 同一 DOI 出现多条（重复）
  * 条目过短（<15 字符，疑似残缺行）
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys

# 跨平台护栏：Windows 管道/重定向默认 locale 编码（如 cp936），统一为 UTF-8，
# 避免中文报告与 ensure_ascii=False 的 JSON 输出在管道里炸掉。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")

DOI_RE = re.compile(
    r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", re.IGNORECASE
)
ARXIV_RE = re.compile(r"arXiv:\s*(\d{4}\.\d{4,5})(v\d+)?", re.IGNORECASE)
URL_DOI_RE = re.compile(r"doi\.org/(10\.\S+?)[\s)\]]", re.IGNORECASE)

# 显式编号参与对账。无标点的行号和无序列表标记仍可用于切分。
SPLIT_RE = re.compile(
    r"^\s*(?:\[(?P<bracket>[0-9]{1,9})\]\s*|"
    r"(?P<ordered>[0-9]{1,9})[.)]\s+|\d{1,3}\s+|-\s+)"
)
UNSUPPORTED_NUMBER_RE = re.compile(r"^\s*(?:\[[0-9]{4,}\]|[0-9]{4,}[.)]\s+)", re.MULTILINE)

MIN_ENTRY_LEN = 15


def clean_line(line: str) -> str:
    """去掉 markdown 链接语法，保留文本与 URL 里的 DOI 线索。"""
    line = re.sub(r"\[([^\]]*)\]\(([^)]+)\)", r"\1 \2", line)
    return line.strip()


_REF_KW = (r"(?:参考文献|引用文献|参考书目|参考来源|引用出处|"
           r"references?|bibliography|cited\s+literature|literature\s+cited)")

# v3.2.7 修：旧正则是「关键字后面必须什么都不剩」，而真实稿件的标题几乎都带章节号或后缀。
# 实测三个真实稿件**全部漏判**——`## 9 参考文献`、`## 7 参考文献（仅列已核实标识）` 都匹配不上，
# 于是退化为全文切分，把正文的有序列表（`1. **"调控形状"类合计 7 篇…**`）当成参考文献，
# 67 条里 45 条是正文小节，覆盖率分母虚高约 3 倍。这比不报更危险：分母错了，覆盖率就是假的。
#
# 现分两支：
#   * markdown 标题行（`## 9 参考文献（仅列已核实标识）`）——允许章节号前缀，
#     后缀**只允许非文字标记**（括号注释、冒号、标点），不跨过其他文字。
#     若允许任意后缀，`## 9.1 参考文献要点` 也会命中，那不是参考文献节，是讲参考文献的小节；
#   * 纯文本行（`参考文献` / `References:`）——整行只能是关键字，
#     否则会把正文里「9. 参考文献的写法…」这类列表项误判成标题，反而吞掉真条目。
HEADER_RE = re.compile(
    r"^\s*(?:"
    r"#{1,6}\s*(?:\d+(?:\.\d+)*\.?\s*)?" + _REF_KW
    + r"\s*(?:[:：]|[（(【\[].*|[、，,。.;；].*)?\s*"            # 后缀仅限标记
    r"|"
    + _REF_KW + r"\s*[:：]?\s*"                                # 纯文本行：整行只是标题
    r")$",
    re.IGNORECASE)


def entries_with_numbers(text: str) -> list[tuple[int | None, str]]:
    """把参考文献段落切成条目。两种排版都要能吃：

      * **编号列表**（`1.` / `[1]` / `- `）——每条以编号行起头，其余行一律视为续行。
        编号列表里"新条目必须带编号"，因此非编号行不可能是新条目，这条判据是硬的。
      * **无编号列表**（APA/Vancouver 等）——以缩进判续行：缩进行并入上一条，
        顶格行另起一条；空行强制分条。

    空行在编号列表里**不切条**（条目之间常有空行，且续行偶尔跟在空行后）。

    v3.2.1 修两处缺陷：① 旧版在无编号分支里即时 append 又保留 buf，
    导致**末条被重复计入**（3 条 → 报 4 条，直接虚增覆盖率分母）；
    ② 旧版把 APA 折行的续行当成独立条目（2 条 → 报 5 条）。
    """
    entries: list[tuple[int | None, str]] = []
    buf: list[str] = []
    numbered = detect_layout(text) == "numbered"
    number = None

    def flush():
        entry = " ".join(buf).strip()
        if entry:
            entries.append((number, entry))
        buf.clear()

    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            if not numbered:
                flush()
            continue
        if HEADER_RE.match(line):
            continue
        if numbered:
            marker = SPLIT_RE.match(line)
            if marker:
                flush()
                number = int(marker["bracket"] or marker["ordered"] or 0) or None
                buf.append(line[marker.end():].strip())
            else:
                buf.append(line.strip())   # 编号列表里非编号行只能是续行
            continue
        if raw[:1].isspace() and buf:
            buf.append(line.strip())       # 缩进 = 续行
        else:
            flush()
            buf.append(line.strip())
    flush()
    return entries


def split_entries(text: str) -> list[str]:
    return [entry for _, entry in entries_with_numbers(text)]


def detect_layout(text: str) -> str:
    """返回 'numbered' / 'unnumbered'。无编号列表的条数依赖缩进，须提醒用户复核。"""
    return "numbered" if any(SPLIT_RE.match(l) for l in text.splitlines() if l.strip()) else "unnumbered"


TYPE_MARK = re.compile(r"\[(?:J|M|C|D|R|P|S|N|Z|A|G|EB|DB|CP|DS)(?:/OL)?\]")


def title_candidate(entry: str) -> str:
    """保留旧 JSON 字段。能定位题名时给出候选，否则返回空串。"""
    m = re.search(r"\u201c(.+?)\u201d", entry)  # 弯引号
    if not (m and len(m.group(1)) >= 8):
        m = re.search(r'["]([^"]+?)["]', entry)  # ASCII 双引号
    if m and len(m.group(1)) >= 8:
        return m.group(1).strip()
    # ① GB/T 7714：作者. 题名[J]. 刊名, 年, 卷(期): 页.
    tm = TYPE_MARK.search(entry)
    if tm:
        head = entry[: tm.start()].strip(" ;,，；")
        segs = [s.strip(" ;,，；") for s in re.split(r"[.。](?=\s|$)", head) if s.strip()]
        # 第 1 段是作者列，第 2 段才是题名；题名含「E. coli」等缩写被多切时会被截短，
        # 但那仍落在题名上——绝不再退回作者列。
        if len(segs) >= 2 and len(segs[1]) >= 4:
            return segs[1][:80]
    # ② APA：作者. (2023). 题名. 刊名, 卷(期), 页.
    am = re.search(r"\(\d{4}[a-z]?\)\.\s*(.+)", entry)
    if am:
        seg = re.split(r"[.。](?=\s|$)", am.group(1))[0].strip(" ;,，；")
        if len(seg) >= 8:
            return seg[:80]
    return ""


def reference_span(lines: list[str]) -> tuple[int, int] | None:
    """返回书目标题行和书目结束行的索引。

    v3.2.1 新增：整篇稿件喂进来时（真实用法），参考文献段之后的**附录/补充清单**
    也有编号列表，旧版会把它们一并计入——实测一篇附录 A/B/C 齐全的稿件，
    28 条参考文献被算成 69 条，覆盖率分母直接虚高 2.5 倍。
    规则：找到「参考文献/References」标题后，截到**下一个同级或更高级标题**为止。
    找不到该标题则返回 None。
    """
    start = level = None
    for i, line in enumerate(lines):
        if not HEADER_RE.match(line.strip()):
            continue
        m = re.match(r"^(#{1,6})\s", line.strip())
        start, level = i + 1, (len(m.group(1)) if m else 6)
        break
    if start is None:
        return None
    for j in range(start, len(lines)):
        m = re.match(r"^(#{1,6})\s+\S", lines[j].strip())
        if m and len(m.group(1)) <= level:
            return start - 1, j
    return start - 1, len(lines)


def scope_references(text: str) -> tuple[str, bool]:
    lines = text.splitlines()
    span = reference_span(lines)
    if span is None:
        return text, False
    header, end = span
    return "\n".join(lines[header + 1:end]), True


_CITATION_TERM = r"[0-9]{1,3}(?:[^\S\n]*[-–—−][^\S\n]*[0-9]{1,3})?"
_CITATION_SPACE = r"[^\S\n]*"
_CITATION_RE = re.compile(
    rf"(?<![!\\\[])\[{_CITATION_SPACE}"
    rf"({_CITATION_TERM}(?:{_CITATION_SPACE}[,，、]{_CITATION_SPACE}{_CITATION_TERM})*)"
    rf"{_CITATION_SPACE}\](?!\])"
)
# 只转换完整配对的数字括号，保留年份、作者年份体和普通圆括号。
_NUMBER_TRANSLATION = str.maketrans("０１２３４５６７８９－", "0123456789-")
_NUMBER_TEXT = r"[0-9０-９ \t,，、–—−－-]+"
_WIDE_NUMBER = re.compile(
    rf"(?<![!\\【［\[])(?:【({_NUMBER_TEXT})】|［({_NUMBER_TEXT})］|\[({_NUMBER_TEXT})\])(?![】］\]])"
)
_REF_PREFIX = re.compile(r"(?m)^[ \t]*(?:【[0-9０-９]+】|［[0-9０-９]+］|\[[0-9０-９]+\]|[0-9０-９]+[.)](?=\s))")
_UNIT_AFTER = re.compile(
    r"[ \t]*(?:[pnumμµ]?M|[mμµn]?mol/L|[mμµn]?g/m?L|[μµmn]?L|°C|℃|cells?/[mμµ]?L)(?![A-Za-z0-9_])"
)


def normalize_numbers(text):
    def brackets(m):
        return "[" + (m[1] or m[2] or m[3]).translate(_NUMBER_TRANSLATION) + "]"
    return _WIDE_NUMBER.sub(brackets, text)


_LINK_DEFINITION = re.compile(r"^ {0,3}\[([^\[\]\n]+)\]:[^\n]*", re.MULTILINE)
_NEXT_LINK_LABEL = re.compile(r"[^\S\n]*\[([^\[\]\n]*)\]")
_MARKDOWN_LINK = re.compile(
    r"!?\[(?:[^\[\]\n]|\[[^\]\n]*\])*\]\((?:[^()\n]|\([^()\n]*\))*\)"
)
_NON_CITATION = re.compile(
    r"^ {0,3}(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:^ {0,3}\1[ `~]*$|\Z)"
    r"|`+[^\n]*?`+|(?:https?://|www\.)[^\s<>]+",
    re.MULTILINE | re.IGNORECASE,
)


def citation_crosscheck(body: str, reference_numbers: set[int], *, unit_candidates=None) -> dict | None:
    """比对明确的数字方括号引文。每个编号为 1–999，倒序范围和 0 无效。"""
    if not reference_numbers:
        return None
    body = _NON_CITATION.sub(" ", _MARKDOWN_LINK.sub(" ", body))
    link_labels = {m[1].strip().casefold() for m in _LINK_DEFINITION.finditer(body)}
    body = _LINK_DEFINITION.sub(" ", body)
    candidates = set()
    cited = set()
    body = normalize_numbers(body)
    for match in _CITATION_RE.finditer(body):
        next_label = _NEXT_LINK_LABEL.match(body, match.end())
        label = match[1] if next_label is None else next_label[1] or match[1]
        if label.strip().casefold() in link_labels:
            continue
        group = set()
        for term in re.split(r"[,，、]", match[1]):
            bounds = [int(n) for n in re.split(r"[-–—−]", term)]
            first, last = bounds[0], bounds[-1]
            if first == 0 or first > last:
                break
            group.update(range(first, last + 1))
        else:
            if match[1].isdigit() and _UNIT_AFTER.match(body, match.end()):
                candidates.update(group)
            else:
                cited.update(group)
    if unit_candidates is not None:
        unit_candidates.update(candidates)
    if not cited:
        return None
    return {
        "cited_numbers": sorted(cited),
        "reference_numbers": sorted(reference_numbers),
        "missing_references": sorted(cited - reference_numbers),
        "uncited_references": sorted(reference_numbers - cited - candidates),
    }


def audit(text: str) -> dict:
    lines = text.splitlines()
    span = reference_span(lines)
    reference_text = text if span is None else "\n".join(lines[span[0] + 1:span[1]])
    reference_text = _REF_PREFIX.sub(
        lambda m: normalize_numbers(m[0]).translate(_NUMBER_TRANSLATION), reference_text)
    entries = entries_with_numbers(reference_text)
    items: list[dict] = []
    seen_doi: dict[str, int] = {}
    for i, (number, raw) in enumerate(entries, 1):
        e = clean_line(raw)
        doi_m = DOI_RE.search(e)
        # URL 形态兜底（doi.org/10.xxx 结尾被标点截断的情形）
        if not doi_m:
            u = URL_DOI_RE.search(e)
            if u:
                doi_m = u
        doi = doi_m.group(0).rstrip(".,;") if doi_m else None
        ar = ARXIV_RE.search(e)
        arxiv = (ar.group(1) + (ar.group(2) or "")) if ar else None
        issues: list[str] = []
        if len(e) < MIN_ENTRY_LEN:
            issues.append("条目过短，疑似残缺")
        if doi:
            seen_doi[doi.lower()] = seen_doi.get(doi.lower(), 0) + 1
        status = "可核验" if (doi or arxiv) else "需人工核验"
        items.append(
            {
                "index": i,
                "reference_number": number,
                "doi": doi,
                "arxiv": arxiv,
                "title_candidate": title_candidate(e),
                "status": status,
                "issues": issues,
                "raw": e[:160],
            }
        )
    for it in items:
        if it["doi"] and seen_doi[it["doi"].lower()] > 1:
            it["issues"].append("DOI 重复出现")
    suspicious = sum(
        1 for it in items if it["issues"] or it["status"] == "需人工核验"
    )
    source_numbers = {number for number, _ in entries if number is not None}
    crosscheck = None
    candidates = set()
    if (
        span is not None
        and len(source_numbers) == len(entries)
        and not UNSUPPORTED_NUMBER_RE.search(reference_text)
    ):
        crosscheck = citation_crosscheck("\n".join(lines[:span[0]]), source_numbers, unit_candidates=candidates)
    return {
        "total": len(items),
        "with_doi": sum(1 for it in items if it["doi"]),
        "with_arxiv": sum(1 for it in items if it["arxiv"]),
        "need_manual": sum(1 for it in items if it["status"] == "需人工核验"),
        "suspicious": suspicious,
        "layout": detect_layout(reference_text),
        "scoped": span is not None,
        "citation_crosscheck": crosscheck,
        "unit_candidates": sorted(candidates),
        "items": items,
    }


def report(res: dict) -> str:
    lines = [
        f"条目总数：{res['total']}",
        f"  有 DOI：{res['with_doi']}　有 arXiv ID：{res['with_arxiv']}　需人工核验：{res['need_manual']}",
        f"  可疑条目（无标识/重复/残缺）：{res['suspicious']}",
        "",
        f"{'#':>3}  状态      标识                      条目预览",
    ]
    for it in res["items"]:
        ident = it["doi"] or it["arxiv"] or "—"
        flag = "⚠" if it["issues"] else " "
        raw = it["raw"]
        preview = raw if len(raw) <= 64 else raw[:64].rstrip() + "…"
        number = it["reference_number"] or it["index"]
        lines.append(
            f"{number:>3}  {it['status']:<6}{flag} {ident:<24} {preview}"
        )
        for iss in it["issues"]:
            lines.append(f"    └─ {iss}")
    if res.get("scoped"):
        lines.append("")
        lines.append("说明：已按「参考文献」标题截取，只统计该节内的条目"
                     "（其后的附录/补充清单不计入）。")
    elif res.get("total"):
        lines.append("")
        lines.append("说明：未找到「参考文献/References」标题，已按全文切分——"
                     "若文件含附录编号列表，请先只喂参考文献那一节。")
    if res.get("layout") == "unnumbered":
        lines.append("")
        lines.append("⚠ 本文件未见编号，按「顶格起新条、缩进算续行」切分。若你的条目是"
                     "「顶格续行」排版（部分中文期刊样式），条数会被高估——请改用编号列表，"
                     "或人工核对上面的条目数是否与实际条数一致。")
    lines.append("")
    check = res["citation_crosscheck"]
    if res.get("unit_candidates"):
        nums = ", ".join(map(str, res["unit_candidates"]))
        lines.append(f"  编号后接单位，需人工辨别量值与引文：{nums}。仅凭这些位置不报缺引或漏列。")
        if check:
            pending = (set(check["reference_numbers"]) & set(res["unit_candidates"])) - set(check["cited_numbers"])
            if pending:
                lines.append("  书目仅在疑似量值处出现，引用状态待核：" + ", ".join(map(str, sorted(pending))))
    if check is None:
        lines.append("数字方括号引文对账未运行。需要参考文献标题、每条书目唯一的显式编号（1–999）及标题前的数字方括号引文。")
    else:
        lines.append("数字方括号引文对账（参考文献标题之前，编号 1–999，含【】与［］候选，需排除步骤号）")
        missing = ", ".join(map(str, check["missing_references"])) or "无"
        uncited = ", ".join(map(str, check["uncited_references"])) or "无"
        lines.append(f"  正文引用但书目缺失：{missing}")
        lines.append(f"  书目存在但未见于已识别的数字方括号引文：{uncited}")
    lines.append("文献真伪、作者–年份引文和需要补引的论断仍须人工核验。")
    return "\n".join(lines)


def selftest() -> int:
    sample = """
## 参考文献

1. Smith J. Deep learning for media optimization. Nature Methods, 2023. https://doi.org/10.1038/s41592-023-01800-0
2. 王五, 李四. 发酵培养基的机器学习优化综述. 生物工程学报, 2022.
3. [3] Chen et al. "Multi-cycle high-throughput media optimization" (2021). arXiv:2103.01234v2
4. 重复条目 DOI 测试: 10.1038/s41592-023-01800-0
5. 残行
"""
    res = audit(sample)
    assert res["total"] == 5, res["total"]
    assert res["with_doi"] == 2, res["with_doi"]
    assert res["with_arxiv"] == 1, res["with_arxiv"]
    by_idx = {it["index"]: it for it in res["items"]}
    assert by_idx[1]["doi"] == "10.1038/s41592-023-01800-0"
    assert by_idx[2]["status"] == "需人工核验"
    assert by_idx[3]["arxiv"].startswith("2103.01234")
    assert any("DOI 重复出现" in i for i in by_idx[4]["issues"])
    assert any("条目过短" in i for i in by_idx[5]["issues"])
    assert res["suspicious"] >= 3
    assert res["layout"] == "numbered", res["layout"]

    # v3.2.1 回归：编号列表的条目切分
    # ① 编号 + 空行分隔（常见）条数必须与编号数一致
    n1 = "1. A one.\n\n2. B two.\n\n3. C three.\n"
    assert len(split_entries(n1)) == 3, split_entries(n1)
    # ② 编号列表的续行不得另起一条
    n2 = "1. A one.\n   continued here.\n2. B two.\n"
    assert len(split_entries(n2)) == 2, split_entries(n2)
    assert "continued here" in split_entries(n2)[0], split_entries(n2)
    # ③ 无编号列表：末条不得被重复计入（旧版 3 行报 4 条）
    n3 = "A one.\nB two.\nC three."
    assert len(split_entries(n3)) == 3, split_entries(n3)
    # ④ 无编号 + APA 折行：2 条不得被拆成 5 条
    n4 = "Smith, J. (2023). Title here.\n    continuation line. Nature, 20(3), 1-2.\nWang, W. (2022). Other title."
    assert len(split_entries(n4)) == 2, split_entries(n4)

    # ⑤ 整篇稿件（参考文献 + 附录）只统计参考文献节，附录编号列表不得混入
    full = (
        "# Title\n\n## 1 Intro\n\n1. 这不是文献，是正文小节列表\n\n"
        "## 参考文献\n\n[1] A one. DOI: 10.1234/x1\n[2] B two.\n\n"
        "## 附录A\n\n[1] 附录里的清单条目\n[2] 附录里的第二条\n"
    )
    rf = audit(full)
    assert rf["scoped"] is True, "未识别参考文献标题"
    assert rf["total"] == 2, rf["total"]

    # ⑥ v3.2.6 回归：题名启发式不得把 GB/T 7714 的作者列当题名
    assert title_candidate(
        "张三, 李四, 王五, 赵六, 孙七, 周八. 大肠杆菌代谢工程改造提高 L-苏氨酸产量的研究[J]. 生物工程学报, 2020, 36(5): 101-112."
    ) == "大肠杆菌代谢工程改造提高 L-苏氨酸产量的研究", title_candidate(
        "张三, 李四, 王五, 赵六, 孙七, 周八. 大肠杆菌代谢工程改造提高 L-苏氨酸产量的研究[J]. 生物工程学报, 2020, 36(5): 101-112."
    )
    assert title_candidate(
        "Smith J, Doe A. Threonine overproduction in Escherichia coli[J]. Metabolic Engineering, 2018, 45: 12-20."
    ) == "Threonine overproduction in Escherichia coli"
    assert title_candidate("Smith, J. (2023). Title here. Nature, 20(3), 1-2.") == "Title here"
    assert title_candidate("Doe J, Roe R. Root single-cell atlas. Plant Cell. 2021.") == ""

    # ⑦ v3.2.7 回归：参考文献标题必须容忍章节号与括号后缀（真实稿件几乎都这样写）
    # 实测：`## 9 参考文献` / `## 7 参考文献（仅列已核实标识）` 旧版全部漏判，
    # 退化为全文切分后把正文有序列表当文献——真实稿件 9 条被报成 24 条。
    hdr_yes = ["## 参考文献", "## 9 参考文献", "## 7 参考文献（仅列已核实标识）",
               "## References", "## 9 References", "# 参考文献", "## 10. References",
               "参考文献", "References:"]
    hdr_no = ["## 文献综述", "## 9.1 参考文献要点", "9. 参考文献的写法",
              "## 附录 A 定量指标可得性", "## 参考文献综述", "## Reference check"]
    for h in hdr_yes:
        assert HEADER_RE.match(h), "应识别为参考文献标题：{0}".format(h)
    for h in hdr_no:
        assert not HEADER_RE.match(h), "不应识别为参考文献标题：{0}".format(h)

    # ⑧ v3.2.7 端到端：带章节号的标题 + 正文有序列表 + 附录，只应统计参考文献节
    real_like = (
        "# 稿\n\n## 1 引言\n\n## 4 讨论\n\n1. **调控形状类合计 7 篇。** 传感器 3 篇。\n2. **解反馈抑制不再是卖点。**\n\n"
        "## 9 参考文献（仅列已核实标识）\n\n"
        "1. Zhao Z. Multi-module engineering. *Bioresour Technol*. 2025. DOI: 10.1016/j.biortech.2024.131802\n"
        "2. Zhao Z. Multidimensional optimization. *J Agric Food Chem*. 2024. DOI: 10.1021/acs.jafc.4c07607\n"
        "3. Nie Y. Microbial production of L-threonine. *J Agric Food Chem*. 2025. DOI: 10.1021/acs.jafc.5c01453\n\n"
        "## 附录 A 交付前自检\n\n[1] 附录条目一\n[2] 附录条目二\n[3] 附录条目三\n"
    )
    rr = audit(real_like)
    assert rr["scoped"] is True, "带章节号的参考文献标题未识别"
    assert rr["total"] == 3, "应只统计参考文献节 3 条，实得 {0}（正文有序列表/附录混入）".format(rr["total"])
    assert rr["with_doi"] == 3, rr["with_doi"]

    sample = "\n## References\n【1】 First.\n［2］ Second."
    wide = audit("【1】【2】 [4] mM 【2021】 (3)" + sample)
    assert wide["unit_candidates"] == [4] and wide["citation_crosscheck"]["missing_references"] == []
    assert wide["citation_crosscheck"]["cited_numbers"] == [1, 2]
    assert audit("【1–3】 [4] μM [4]。［5］" + sample)["citation_crosscheck"]["missing_references"] == [3, 4, 5]
    assert audit("浓度 [4] mM" + sample)["citation_crosscheck"] is None
    mixed = audit("［１－２］【３】 [４] [5] ℃ [6] cells/mL 【２０２１】\n## References\n"
                  "【１】 First.\n［２］ Second.\n３. Third.\n[４] Fourth.\n[5] Fifth.")
    assert mixed["citation_crosscheck"]["cited_numbers"] == [1, 2, 3, 4]
    assert mixed["unit_candidates"] == [5, 6] and "引用状态待核：5" in report(mixed)
    assert not audit("【２０２１】 [2] mM （３）" + sample)["citation_crosscheck"]
    assert audit("Text [1].\n## References\n1. First.\n1. Duplicate.")["citation_crosscheck"] is None
    preview = report(audit("Doe J, Roe R. Root single-cell atlas. " + "Long entry. " * 7))
    assert "条目预览" in preview and "Doe J, Roe R. Root single-cell atlas." in preview
    assert "…" in preview and "题名候选" not in preview

    body = (
        "已有研究[2–4]，见[6, 8]。[0, 20] [19–10] [1–999999999] [2020] "
        "[10](https://example.org) [11][source] https://example.org/[12] `[13]`。\n"
        "[source]: https://example.org\n"
    )
    bibliography = "\n[2] A first entry.\n4. A second entry.\n[6] A third entry.\n10) Another entry.\n"
    checked = audit(body + "\n## References\n" + bibliography + "\n## Appendix\n[10] is outside.\n")
    assert checked["citation_crosscheck"] == {
        "cited_numbers": [2, 3, 4, 6, 8],
        "reference_numbers": [2, 4, 6, 10],
        "missing_references": [3, 8],
        "uncited_references": [10],
    }, checked["citation_crosscheck"]
    assert [it["reference_number"] for it in checked["items"]] == [2, 4, 6, 10]
    assert " 10  需人工核验" in report(checked)
    assert audit(body + bibliography)["citation_crosscheck"] is None
    assert audit(body + "\n## References\n- Unnumbered entry.")["citation_crosscheck"] is None
    assert audit(body + "\n## References\n" + bibliography + "- Mixed entry.")["citation_crosscheck"] is None
    high_number = audit(body + "\n## References\n" + bibliography + "[1000] High number.")
    assert high_number["citation_crosscheck"] is None and high_number["items"][-1]["reference_number"] == 1000
    assert "1000  需人工核验" in report(high_number)
    assert audit("Smith et al. (2020)\n## References\n" + bibliography)["citation_crosscheck"] is None

    print("selftest OK:", res["total"], "entries,", res["with_doi"], "doi,", res["with_arxiv"], "arxiv,", res["suspicious"], "suspicious",
          "| 切分、题名候选、标题识别、条目预览和数字引文对账回归通过")
    return 0


def read_text(path: str) -> str:
    """读取参考文献文件：UTF-8 → GB18030 回退（与 pairing_audit.read_table 同口径）。

    GBK/GB18030 导出的中文文献表若直接按 UTF-8 读会抛 UnicodeDecodeError；
    读不到就抛 IOError，由 main() 转成 [错误] 提示 + 退出码 2。
    """
    if not os.path.exists(path):
        raise IOError("文件不存在：{0}".format(path))
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            with io.open(path, "r", encoding=enc) as fh:
                return fh.read()
        except UnicodeDecodeError:
            continue
    raise IOError("无法识别 {0} 的编码（尝试过 UTF-8 / GB18030）".format(path))


def main() -> int:
    ap = argparse.ArgumentParser(description="参考文献清单审计（提取 DOI/arXiv，核对数字方括号引文）")
    ap.add_argument("file", nargs="?", help="参考文献文件（markdown/纯文本）；'-' 读 stdin")
    ap.add_argument("--json", action="store_true", help="JSON 输出")
    ap.add_argument("--strict", action="store_true", help="存在可疑条目时退出码 1")
    ap.add_argument("--selftest", action="store_true", help="运行内置自检")
    args = ap.parse_args()

    if args.selftest:
        return selftest()
    if not args.file:
        ap.error("需要文件参数或 --selftest")
    if args.file == "-":
        text = sys.stdin.read()
    else:
        try:
            text = read_text(args.file)
        except IOError as exc:
            sys.stderr.write("[错误] {0}\n".format(exc))
            sys.stderr.write("       下一步：确认路径；若是 GBK 导出的文献表，本脚本已支持自动回退，"
                             "仍报错请另存为 UTF-8。\n")
            return 2
    res = audit(text)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(report(res))
    return 1 if (args.strict and res["suspicious"] > 0) else 0


if __name__ == "__main__":
    sys.exit(main())
