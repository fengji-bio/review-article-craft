#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pairing_audit.py — 配对表机械校验：把"配对必须给理由"变成可执行的检查。

用途（references/screening-evidence.md 第五、六节）：
检查 CSV 配对表的表头、子问题编号、证据角色、拟纳入条目的理由与定位、
重复的 DOI 与子问题组合、各子问题覆盖与角色配比，并输出辩论矩阵。只做形式校验，
**不判断理由写得对不对**——后者必须人判（templates/evidence-log.md G2 门控）。

零依赖（csv + 标准库），Python ≥ 3.8。配套模板：templates/screening-table.csv

每份配对表记录一个阶段。同一 DOI 可为不同子问题各写一行，同一子问题的多处证据合并在一行。
跨阶段记录保留在证据日志。报告以表中数据行为计数单位。

两条校验口径（与 references/screening-evidence.md 第五节一致）：
  * 「缺反例/边界」告警仅在拟纳入 ≥3 条时触发（样本更小则噪声大于信息）
  * 「未配比例 >40%」按数据行计，不含表头

用法：
  python pairing_audit.py 03-配对表.csv --subq Q1,Q2,Q3
  python pairing_audit.py 03-配对表.csv --subq Q1,Q2,Q3 --md 05-辩论矩阵.md
  python pairing_audit.py --selftest

退出码：0 通过（可有警告）；1 有硬错误（同 cite_audit.py --strict）；2 输入或参数错误。
"""
from __future__ import annotations

import argparse
import csv
import io
import os
import re
import sys
import tempfile

# 跨平台护栏：Windows 控制台/管道默认 locale 编码（如 cp936）会把中文报告打成乱码。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REQUIRED = ["doi", "title", "year", "subq", "role", "reason", "locator", "status"]
ROLES = ["奠基", "机制", "反例", "边界", "同题综述", "方法", "未配"]
STATUSES = ["拟纳入", "待核", "排除"]
# v3.2.1：文档各处（screening-evidence.md §一、evidence-log.md、project-charter.md）
# 用的三态是「拟纳入／拟排除／待核」，而脚本此前只认「排除」——同一份规程里两套值域，
# 照文档填的表会被判硬错误。这里双值都收，报告里统一归到标准值，并在 stderr 提示改写。
STATUS_ALIASES = {"拟排除": "排除", "排除": "排除", "拟纳入": "拟纳入", "待核": "待核"}
# 注：role 不设别名。references/screening-evidence.md §一（人读矩阵）曾用「支持／限定／
# 背景／暂未判定／不适用」，与 §五（CSV）的「奠基／机制／…」是**两套不同的概念**，
# 不是同义词（"支持"是站队，"奠基"是证据作用）。v3.2.1 改为统一文档口径到 CSV 七值，
# 而不是在脚本里做语义映射——映射会让「角色配比」这张诊断表失真。
PLACEHOLDERS = ["待定", "TBD", "tbd", "待补", "相关性强", "密切相关", "有一定参考价值", "较为相关"]
MIN_REASON = 12
DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")

# 常见中文/别名表头 → 标准列，用于在表头不匹配时给出可执行的迁移提示
ALIASES = {
    "doi": ("doi", "DOI", "标识", "稳定标识", "doi/标识"),
    "title": ("title", "题名", "标题", "文献题名", "文章标题", "篇名"),
    "year": ("year", "年份", "出版年", "发表年"),
    "subq": ("subq", "子问题", "对应子问题", "子问题编号", "衔接章节", "归属章节"),
    "role": ("role", "证据角色", "角色", "文献角色"),
    "reason": ("reason", "配对理由", "匹配理由", "选入理由", "纳入理由"),
    "locator": ("locator", "依据位置", "定位", "页码", "原文位置", "证据位置"),
    "status": ("status", "状态", "筛选决定", "核实状态", "取舍"),
}

SCHEMA_HELP = """期望的 8 列（模板 templates/screening-table.csv）：
  doi       可空，有则与 subq 组合去重。兼容裸 DOI、doi: 及 doi.org 链接
  title     必填；原文标题，不改写不翻译
  year      必填；四位年份（在线首发年与卷年不一致时记卷年）
  subq      必填；子问题编号 Q1/Q2/Q3…，配不上填 未配。拟纳入须填写已声明的子问题
  role      必填；{roles}
  reason    拟纳入必填；写「该文哪一句 → 子问题哪个环节」，≥12 字
  locator   拟纳入必填；页码/章节/图表；只有摘要写 仅摘要
  status    必填；{statuses}

为什么卡这三列：本工具校验的是「配对理由、子问题归属、依据位置」三元组——
没有 role/reason/locator，就无法判断一条文献是"真的配上了"还是"只是主题相近"。"""


def print_schema():
    print(SCHEMA_HELP.format(roles="/".join(ROLES), statuses="/".join(STATUSES)))
    return 0



def read_table(path):
    if not os.path.exists(path):
        raise IOError("文件不存在：{0}".format(path))
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            with io.open(path, "r", encoding=enc, newline="") as fh:
                reader = csv.DictReader(fh, strict=True)
                return reader.fieldnames or [], list(reader)
        except csv.Error as exc:
            raise IOError(f"CSV 第 {reader.line_num} 行附近解析失败，请检查引号与分隔符（{exc}）") from exc
        except UnicodeDecodeError:
            continue
    raise IOError("无法识别 {0} 的编码（尝试过 UTF-8 / GB18030）".format(path))


def audit(path, subqs):
    header, rows = read_table(path)
    errors, warnings = [], []
    header_clean = [h.strip() for h in header]
    duplicates = sorted({h for h in header_clean if header_clean.count(h) > 1})
    if duplicates:
        msg = "重复列名会覆盖前一列，请先核对再合并或改名：" + "、".join(duplicates)
        return {"errors": [msg], "warnings": [], "coverage": {}, "unpaired": [], "rows": []}
    missing = [c for c in REQUIRED if c not in header_clean]
    if missing:
        ren, hard = [], []
        for std in missing:
            near = [h for h in header_clean if h in ALIASES.get(std, ())]
            if near:
                ren.append("{0}←{1}".format(std, "／".join(near)))
            else:
                hard.append(std)
        msg = []
        if hard:
            msg.append("缺少必需列且无对应列：{0}".format("、".join(hard)))
        if ren:
            msg.append("有等价列、改名即可：{0}".format("；".join(ren)))
        msg.append("实际表头：{0}".format("、".join(header_clean)))
        msg.append("本工具校验的是「配对理由、子问题归属、依据位置」三元组——没有 role（证据角色）、"
                   "reason（配对理由）、locator（依据位置），就无法判断一条文献是「真的配上了」还是「主题相近」。")
        msg.append("请按 templates/screening-table.csv 的 8 列表头补齐或改名，移除示例行后再跑。")
        msg.append("列定义与取值：python scripts/pairing_audit.py --print-schema")
        errors.append("\n        ".join(msg))
        return {"errors": errors, "warnings": warnings, "rows": [], "coverage": {}, "unpaired": []}

    seen_doi, seen_title = {}, {}
    records = []
    coverage = {q: {"拟纳入": 0, "待核": 0, "排除": 0, "roles": {}, "roles_all": {}, "pending_check": 0}
                for q in subqs}
    unpaired = []

    for i, raw in enumerate(rows, start=2):
        if None in raw:
            errors.append(f"第{i}行：列数多于表头，请用双引号包住含英文逗号的字段")
            continue
        if not any((v or "").strip() for v in raw.values()):
            continue
        if any(v is None for v in raw.values()):
            errors.append(f"第{i}行：列数少于表头，请核对缺失列，空字段也要保留分隔符")
            continue
        rec = {k.strip(): v.strip() for k, v in raw.items()}
        records.append(raw)
        title = rec.get("title", "")
        status = rec.get("status", "")
        if status in STATUS_ALIASES:
            if status == "拟排除":
                warnings.append("第{0}行：status='拟排除' 已按 '排除' 计入（标准取值见 --print-schema）".format(i))
            status = STATUS_ALIASES[status]
        role = rec.get("role", "")
        subq = rec.get("subq", "")
        reason = rec.get("reason", "")
        locator = rec.get("locator", "")
        doi = re.sub(r"^(?:doi\s*[:：]\s*|(?:https?://)?(?:dx\.)?doi\.org/)", "",
                     rec.get("doi", ""), flags=re.I).strip()
        year = rec.get("year", "")

        if not title:
            errors.append("第{0}行：title 为空".format(i))
        if status not in STATUSES:
            errors.append("第{0}行：status='{1}' 非法，只能是 {2}".format(i, status, "/".join(STATUSES)))
        if role not in ROLES:
            errors.append("第{0}行：role='{1}' 非法，只能是 {2}".format(i, role, "/".join(ROLES)))
        if not subq:
            errors.append("第{0}行：subq 为空".format(i))
        elif subq != "未配" and subqs and subq not in subqs:
            errors.append("第{0}行：subq='{1}' 未在 --subq 中声明（{2}）".format(i, subq, ",".join(subqs)))
        if role == "未配" and subq != "未配":
            warnings.append("第{0}行：role=未配 但 subq={1}，建议 subq 也填 未配".format(i, subq))
        if status == "拟纳入":
            if subq == "未配":
                errors.append("第{0}行：subq=未配 不能是 拟纳入".format(i))
            if role == "未配":
                errors.append("第{0}行：role=未配 不能是 拟纳入".format(i))
            if len(reason) < MIN_REASON:
                errors.append(
                    "第{0}行：拟纳入条目理由过短（{1} 字 < {2}），写不出配对理由就是配不上".format(
                        i, len(reason), MIN_REASON))
            if locator == "":
                errors.append("第{0}行：拟纳入条目缺 locator（页码/章节/图表；仅摘要则写『仅摘要』）".format(i))
            if any(p in reason for p in PLACEHOLDERS):
                errors.append("第{0}行：理由含占位措辞（{1}），请写成『该文哪一句 → 子问题哪个环节』".format(i, reason))
        if not year:
            errors.append("第{0}行：year 为空".format(i))
        elif not re.fullmatch(r"\d{4}", year):
            warnings.append("第{0}行：year='{1}' 不是四位年份".format(i, year))
        if doi:
            if not DOI_RE.match(doi):
                warnings.append("第{0}行：doi='{1}' 形式可疑（应形如 10.xxxx/...）".format(i, doi))
            key = (doi.lower(), subq)
            if key in seen_doi:
                errors.append("第{0}行：DOI 和子问题均与第{1}行相同（{2}，{3}）".format(
                    i, seen_doi[key], doi, subq))
            else:
                seen_doi[key] = i
        else:
            key = (title.lower(), subq)
            if key in seen_title:
                warnings.append("第{0}行：无 DOI，标题与子问题均和第{1}行相同，疑似重复".format(i, seen_title[key]))
            else:
                seen_title[key] = i

        if status in STATUSES and subq in coverage:
            coverage[subq][status] += 1
            # v3.2.7 修：角色配比此前把**所有状态**（含「待核」「排除」）都计入，
            # 于是「待核的反例」会顶替「已纳入的反例」，让下面那条"缺反例/边界"告警
            # 被静默吞掉——而那条告警正是本工具存在的主要理由（防止综述替一方站台）。
            # 实测：3 条拟纳入全为「机制」+ 1 条待核「反例」时不告警，与规则相反。
            # 现分两套计数：`roles` 只统计拟纳入（用于告警），`roles_all` 保留全量（用于展示）。
            coverage[subq]["roles_all"][role] = coverage[subq]["roles_all"].get(role, 0) + 1
            if status == "拟纳入":
                coverage[subq]["roles"][role] = coverage[subq]["roles"].get(role, 0) + 1
            elif status == "待核" and role in ("反例", "边界"):
                coverage[subq]["pending_check"] = coverage[subq].get("pending_check", 0) + 1
        if subq == "未配" or role == "未配":
            unpaired.append({"row": i, "title": title, "reason": reason, "status": status})

    if not records and not errors:
        warnings.append("仅有表头或空行，没有数据可审计。")
    for q in (subqs if records else ()):
        cov = coverage[q]
        if cov["拟纳入"] == 0:
            warnings.append("子问题 {0}：没有任何拟纳入条目（覆盖缺口，回检索或重拆问题）".format(q))
        elif cov["拟纳入"] >= 3 and cov["roles"].get("反例", 0) == 0 and cov["roles"].get("边界", 0) == 0:
            warnings.append("子问题 {0}：有 {1} 条拟纳入但无反例/边界条目，若要判优或解释分歧，请核对反例检索与适用边界".format(q, cov["拟纳入"]))
            # v3.2.7：若反例/边界存在但仍是「待核」，点名说清——否则作者会以为已经覆盖了
            if cov.get("pending_check"):
                warnings.append(
                    "子问题 {0}：另有 {1} 条反例/边界仍为「待核」，未确认前不计入覆盖——"
                    "请回查相关材料".format(q, cov["pending_check"]))
    if records:
        ratio = len(unpaired) / float(len(records))
        if ratio > 0.40:
            warnings.append(
                "未配行占 {0:.0%}（{1}/{2}），请区分按标准排除、材料不足与问题范围不合，避免强行配对".format(
                    ratio, len(unpaired), len(records)))

    return {"errors": errors, "warnings": warnings, "rows": records,
            "coverage": coverage, "unpaired": unpaired, "header": header_clean}


def render(report, subqs, path):
    lines = []
    lines.append("# 配对表审计：{0}".format(os.path.basename(path)))
    lines.append("")
    lines.append("- 列数完整的非空数据行（含未配）：{0}".format(len(report["rows"])))
    lines.append("- 硬错误：{0}｜警告：{1}".format(len(report["errors"]), len(report["warnings"])))
    lines.append("")
    lines.append("## 子问题覆盖")
    lines.append("")
    lines.append("| 子问题 | 拟纳入 | 待核 | 排除 | 角色配比（仅拟纳入） |")
    lines.append("|---|---|---|---|---|")
    for q in subqs:
        cov = report["coverage"].get(q)
        if not cov:
            continue
        # v3.2.7：列名点明「仅拟纳入」。角色配比只统计已验证纳入的条目——
        # 待核的反例不算覆盖，否则会替作者制造"已有反例"的错觉。
        roles = "、".join("{0}×{1}".format(k, v) for k, v in sorted(cov["roles"].items())) or "—"
        lines.append("| {0} | {1} | {2} | {3} | {4} |".format(q, cov["拟纳入"], cov["待核"], cov["排除"], roles))
    if report["unpaired"]:
        lines.append("")
        lines.append("## 未配清单（检索范围说明用，不要藏）")
        lines.append("")
        for item in report["unpaired"]:
            lines.append("- 第{0}行｜{1}｜{2}".format(item["row"], item["title"][:70], item["reason"][:60]))
    for title, key in (("硬错误", "errors"), ("警告", "warnings")):
        if report[key]:
            lines.append("")
            lines.append("## {0}".format(title))
            lines.append("")
            for msg in report[key]:
                lines.append("- {0}".format(msg))
    return "\n".join(lines) + "\n"


def selftest():
    good = (
        "doi,title,year,subq,role,reason,locator,status\n"
        "10.1234/a,Paper A,2015,Q1,奠基,\"首次定义该现象，Q1 所需口径由此而来\",p.3,拟纳入\n"
        "10.1234/b,Paper B,2019,Q2,反例,\"高温下方向反转，限定 Q2 机制适用条件\",仅摘要,拟纳入\n"
        "10.1234/c,Paper C,2020,Q3,同题综述,\"已综述至 2019 年，本文需说明多判清了什么\",p.1,拟纳入\n"
        "10.1234/a,Paper A,2015,Q2,边界,\"另一组对照说明低温条件下的测量边界\",p.4,拟纳入\n"
    )
    bad = (
        "doi,title,year,subq,role,reason,locator,status\n"
        "10.1234/a,Paper A,2015,Q1,奠基,\"相关性强\",,拟纳入\n"
        "10.1234/A,Paper A,2015,Q1,边界,\"另一组对照说明低温条件下的测量边界\",p.2,拟纳入\n"
        "10.1234/d,Paper D,19,Q2,机制,\"报告了机制\",p.5,草稿\n"
        "10.1234/e,Paper E,2020,Q9,未知角色,,p.1,待核\n"
        "10.1234/f,Paper F,2021,未配,机制,\"报告温度变化下关键酶活的测量值\",p.3,拟纳入\n"
        "10.1234/g,Paper G,,Q3,机制,,p.5,待核\n"
    )
    failures = []
    # v3.2.7 回归：3 条拟纳入全为「机制」+ 1 条待核「反例」，必须告警缺反例。
    # 旧版把待核行的角色也计入配比，于是"反例×1"成立、告警被静默吞掉（实测复现）。
    masked = (
        "doi,title,year,subq,role,reason,locator,status\n"
        "10.1234/m1,Paper M1,2020,Q1,机制,\"报告了关键酶活与产量的正相关关系\",p.1,拟纳入\n"
        "10.1234/m2,Paper M2,2021,Q1,机制,\"在另一菌株中确认该机制可复现成立\",p.2,拟纳入\n"
        "10.1234/m3,Paper M3,2022,Q1,机制,\"给出通量分布证据支撑该机制作用\",p.3,拟纳入\n"
        "10.1234/m4,Paper M4,2023,Q1,反例,\"提示高温下方向可能反转但尚未取全文\",p.4,待核\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        gp = os.path.join(tmp, "good.csv")
        bp = os.path.join(tmp, "bad.csv")
        mp = os.path.join(tmp, "masked.csv")
        for p, text in ((gp, good), (bp, bad), (mp, masked)):
            with io.open(p, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
        rm = audit(mp, ["Q1"])
        mw = " ".join(rm["warnings"])
        if "无反例/边界条目" not in mw:
            failures.append("待核反例顶替已纳入反例：缺反例告警未触发（实际警告：{0}）".format(mw))
        if "仍为「待核」" not in mw:
            failures.append("未点名「待核反例未计入覆盖」")
        if rm["coverage"]["Q1"]["roles"].get("反例", 0) != 0:
            failures.append("角色配比不应计入待核行，实际反例={0}".format(
                rm["coverage"]["Q1"]["roles"].get("反例", 0)))
        with io.open(mp, "w", encoding="utf-8", newline="") as fh:
            fh.write(masked.replace("待核", "排除"))
        if audit(mp, ["Q1"])["coverage"]["Q1"]["pending_check"]:
            failures.append("把排除的反例误计为待核")
        header, first = good.splitlines()[:2]
        for data, marker in (
            (header + "\n" + first + ",extra", "列数多于表头"),
            (header + ", status \n" + first + ",拟纳入", "重复列名"),
            (good + first.replace("10.1234/a", "https://doi.org/10.1234/A"), "DOI 和子问题"),
        ):
            with io.open(mp, "w", encoding="utf-8", newline="") as fh:
                fh.write(data)
            if marker not in " ".join(audit(mp, ["Q1", "Q2", "Q3"])["errors"]):
                failures.append("未检出：" + marker)
        rg = audit(gp, ["Q1", "Q2", "Q3"])
        if rg["errors"]:
            failures.append("正例不应有硬错误，实际：{0}".format(rg["errors"]))
        if (rg["coverage"]["Q1"]["拟纳入"], rg["coverage"]["Q2"]["拟纳入"]) != (1, 2):
            failures.append("分别回答 Q1 和 Q2 的论文应计入两问的覆盖")
        rb = audit(bp, ["Q1", "Q2", "Q3"])
        joined = " ".join(rb["errors"])
        for expect in ("理由过短", "DOI 和子问题均与第2行相同", "subq='Q9'", "status='草稿'",
                       "role='未知角色'", "缺 locator", "subq=未配 不能是 拟纳入", "year 为空"):
            if expect not in joined:
                failures.append("反例未检出：{0}（实际错误：{1}）".format(expect, joined))
    try:
        audit(os.path.join(tempfile.gettempdir(), "no-such-pairing.csv"), ["Q1"])
        failures.append("缺失文件未抛错")
    except IOError:
        pass
    if failures:
        for f in failures:
            print("[FAIL] {0}".format(f))
        return 1
    print("[PASS] 同 DOI 多问、同问重复、拟纳入未配、缺年份及覆盖统计通过回归检查")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="配对表校验（配对理由 / 子问题 / 角色 / 覆盖率）")
    ap.add_argument("csv_path", nargs="?", help="配对表 CSV（templates/screening-table.csv 结构）")
    ap.add_argument("--subq", default="", help="逗号分隔的子问题编号，如 Q1,Q2,Q3")
    ap.add_argument("--md", help="把审计报告写成 Markdown（辩论矩阵）")
    ap.add_argument("--selftest", action="store_true", help="运行内置自检")
    ap.add_argument("--print-schema", action="store_true", help="打印期望的 8 列结构与允许取值")
    args = ap.parse_args(argv)

    if args.print_schema:
        return print_schema()
    if args.selftest:
        return selftest()
    if not args.csv_path:
        ap.error("需要配对表 CSV 路径，或使用 --selftest")
    subqs = [s.strip() for s in args.subq.split(",") if s.strip()]
    if not subqs:
        sys.stderr.write("[错误] 请用 --subq Q1,Q2,Q3 声明子问题编号（与立项卡一致）\n")
        return 2
    try:
        report = audit(args.csv_path, subqs)
    except IOError as exc:
        sys.stderr.write("[错误] {0}\n".format(exc))
        return 2

    text = render(report, subqs, args.csv_path)
    sys.stdout.write(text)
    if args.md:
        with io.open(args.md, "w", encoding="utf-8") as fh:
            fh.write(text)
        sys.stderr.write("[信息] 已写出 {0}\n".format(args.md))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
