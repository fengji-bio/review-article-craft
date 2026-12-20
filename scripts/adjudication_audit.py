#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""adjudication_audit.py — 可比性评分表机械校验：把四轴规则变成可执行检查。

用途（references/adjudication.md、references/domain-adaptation.md）：
校验可比性评分表的结构，并检查方向性结论是否满足本规则的形式要求：

  1. 表头完整（18 列）与取值枚举合法（含 v3.2.2 的第五值 `不适用`）
  2. `可比性A1-A3` 必须**等于** A1–A3 中取值为"是"的个数（可算，不得手估）
  3. `已验证A4` 不得与 A4 冲突（A4=是 ⇒ 已验证A4=是）
  4. `不适用` 的「待办」须同时填写构造原因与替换问句。适切性由作者复核
  5. 研究内层级不得出现 `不适用`（研究内四轴通常可核，豁免门槛低）
  6. 方向性结论须 A1–A3 均为「是」。跨研究另须 A4 与「已验证A4」均为「是」
  7. 跨研究方向性结论涉及多种判据，或全文证据仍有轴待核时，提示复核

零依赖，Python ≥ 3.8。配套模板：templates/adjudication-table.csv

用法：
  python adjudication_audit.py 03-可比性评分表.csv
  python adjudication_audit.py 03-可比性评分表.csv --md 05-四轴审计.md
  python adjudication_audit.py --print-schema
  python adjudication_audit.py --selftest

退出码：0 通过（可有警告）｜1 有硬错误｜2 输入或参数错误。
"""
from __future__ import annotations

import argparse
import csv
import io
import os
import re
import sys
import tempfile

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REQUIRED = ["id", "研究", "DOI", "体系", "产物", "方法对", "判据类型", "层级",
            "A1同体系", "A2同预算", "A3同基线", "A4实验验证",
            "可比性A1-A3", "已验证A4", "报告的结果", "结论方向", "证据来源", "待办"]
AXES = ["A1同体系", "A2同预算", "A3同基线", "A4实验验证"]
AXIS_VALUES = ["是", "否", "未报告", "待核", "不适用"]
LAYERS = ["研究内", "跨研究"]
DIRECTIONS = ["支持A", "支持B", "不可判定"]
SOURCES = ["全文", "仅摘要", "题名", "某综述转述"]
SOURCE_ALIASES = {"摘要": "仅摘要"}
CRITERIA = ["预测精度", "终产量", "成本", "稳定性", "其他",
            "效应量", "安全性", "算力", "外部效度", "解释力", "饱和度",
            "覆盖度", "细胞类型覆盖", "检出灵敏度", "细胞类型分辨率"]

# 在同一「待办」单元格区分两个部分。兼容旧模板中「原因：A2 替换为…」的写法。
JUSTIFICATION = re.compile(r"构造原因\s*[:：]\s*(.*?)\s*[;；\n]\s*替换问句\s*[:：]\s*([^;；\n]+)", re.S)
LEGACY_JUSTIFICATION = re.compile(
    r"(.+?)\s*[：:，,；;。]\s*A[1-4]\s*(?:替换为|改问|改为|改按)\s*([^;；\n]+)", re.S)
JUSTIFICATION_PLACEHOLDERS = {"无", "不适用", "待核", "待补", "待定", "替换", "构造原因", "替换问句"}


def has_justification(todo):
    match = JUSTIFICATION.match(todo)
    if match is None:
        match = LEGACY_JUSTIFICATION.match(todo)
    if match is None:
        return False
    components = [re.sub(r"^\W+|\W+$", "", part) for part in match.groups()]
    return all(part and part not in JUSTIFICATION_PLACEHOLDERS for part in components)

# 明确的过程差异或同一文本中的多种时长值得复核，不能据此自动判错。
PROCESS_STATE_HINTS = ("残糖", "不同时点", "不同时间", "不同终点", "不同批",
                       "不同时长", "补料方式不同", "延长", "提前停")
DURATION = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(小时|天|周|h(?:ours?)?|days?|weeks?)(?![A-Za-z])", re.I)

SCHEMA_HELP = """期望的 18 列（模板 templates/adjudication-table.csv）：
  id            必填；与证据日志关联
  研究 / DOI     必填；无 DOI 写「待核」，不得留空
  体系 / 产物    必填；填写研究体系与观察对象或结局，如「同一肝组织 / 细胞类型检出」
  方法对         必填；如「单核测序 vs 单细胞测序」，固定 A、B 顺序
  判据类型       必填；{criteria}
  层级           必填；{layers}
  A1–A4          必填；{axis}
                 A2 有两部分：① 资源约束可比，样本量差异本身不判否；
                 ② 过程状态（样本处理、取样时点、观察窗口）可比。两项满足才填 A2=是，
                 只对上一半就填「是」，会把"同一工艺两个时点"误判成可比（见 references/adjudication.md）
  可比性A1-A3    必填；0–3，**必须等于 A1–A3 里「是」的个数**（可算，不得手估）
  已验证A4       必填；{a4}（不与上面合并计数）
  报告的结果    必填；保留来源中的限制与结果
  结论方向      必填；{dirs}
  证据来源      必填；{srcs}。兼容旧写法「摘要」
  待办          保留列。该行某轴待核或未报告时写明待查项或已查范围，不适用时按下方格式填写。
                无待办时允许留空，包括已核完的方向性结论。

方向性结论要求 A1–A3 均为「是」。在跨研究层级，A4实验验证和已验证A4也均须为「是」。
「不适用」须在同一「待办」单元格写成「构造原因：…；替换问句：…」。
兼容原模板「原因：A2 替换为…」的写法。脚本检查两部分是否填写，理由和问句的适切性由作者按
references/domain-adaptation.md §3 复核。"""


def print_schema():
    print(SCHEMA_HELP.format(
        criteria="｜".join(CRITERIA), layers="/".join(LAYERS),
        axis="/".join(AXIS_VALUES), a4="是/否/待核", dirs="/".join(DIRECTIONS),
        srcs="/".join(SOURCES)))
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


def audit(path):
    header, rows = read_table(path)
    header_clean = [h.strip() for h in header]
    duplicates = sorted({h for h in header_clean if header_clean.count(h) > 1})
    if duplicates:
        msg = "重复列名会覆盖前一列，请先核对再合并或改名：" + "、".join(duplicates)
        return {"errors": [msg], "warnings": [], "rows": 0}
    missing = [c for c in REQUIRED if c not in header_clean]
    if missing:
        return {"errors": ["缺少必需列：{0}\n        实际表头：{1}\n        列定义："
                           "python scripts/adjudication_audit.py --print-schema".format(
                               "、".join(missing), "、".join(header_clean))],
                "warnings": [], "rows": 0}

    errors, warnings = [], []
    crit = set()
    todo_ok = 0
    row_count = 0
    for i, raw in enumerate(rows, start=2):
        if None in raw:
            errors.append(f"第{i}行：列数多于表头，请用双引号包住含英文逗号的字段")
            continue
        if not any((v or "").strip() for v in raw.values()):
            continue
        absent = [k.strip() for k, v in raw.items() if v is None]
        if absent:
            if absent == ["待办"]:
                warnings.append(f"第{i}行：列数少于表头，已按空待办读取，请核对末列分隔符")
            else:
                errors.append(f"第{i}行：列数少于表头，请核对缺失列，空字段也要保留分隔符")
                continue
        rec = {k.strip(): (v or "").strip() for k, v in raw.items()}
        row_count += 1
        rid = rec.get("id") or "第{0}行".format(i)
        layer = rec.get("层级", "")
        use = [ax for ax in AXES if rec.get(ax) == "不适用"]

        source = rec.get("证据来源")
        rec["证据来源"] = SOURCE_ALIASES.get(source, source)
        for field in ("id", "研究", "DOI", "体系", "产物", "方法对", "报告的结果"):
            if not rec.get(field):
                errors.append(f"{rid}：{field} 为空")
        if rec.get("判据类型") not in CRITERIA:
            errors.append(f"{rid}：判据类型未填写或不在允许范围内，请核对 --print-schema")
        for ax in AXES:
            if rec.get(ax) not in AXIS_VALUES:
                errors.append("{0}：{1}='{2}' 非法，只能是 {3}".format(
                    rid, ax, rec.get(ax), "/".join(AXIS_VALUES)))
        if layer not in LAYERS:
            errors.append("{0}：层级='{1}' 非法，只能是 {2}".format(
                rid, layer, "/".join(LAYERS)))
        if rec.get("结论方向") not in DIRECTIONS:
            errors.append("{0}：结论方向='{1}' 非法，只能是 {2}".format(
                rid, rec.get("结论方向"), "/".join(DIRECTIONS)))
        if rec.get("证据来源") not in SOURCES:
            errors.append("{0}：证据来源='{1}' 非法，只能是 {2}".format(
                rid, rec.get("证据来源"), "/".join(SOURCES)))

        # 规则 2：可比性A1-A3 必须等于数出来的「是」个数
        yes_n = sum(1 for ax in AXES[:3] if rec.get(ax) == "是")
        stated = rec.get("可比性A1-A3", "")
        m = re.match(r"^\s*(\d)\s*$", stated)
        if not m:
            errors.append("{0}：可比性A1-A3='{1}' 应为 0–3 的整数（算出来的，不得手估）".format(rid, stated))
        elif int(m.group(1)) != yes_n:
            errors.append("{0}：可比性A1-A3 写 {1}，但 A1–A3 中「是」有 {2} 个——**手估与逐轴取值不一致**".format(
                rid, m.group(1), yes_n))

        # A4 未明确报告时，不能把它改写成已经验证或明确未做。
        a4 = rec.get("A4实验验证")
        expected = a4 if a4 in ("是", "否") else "待核"
        if rec.get("已验证A4") != expected:
            errors.append(f"{rid}：A4实验验证={a4}，已验证A4 应为{expected}，两者必须一致")

        # 仅约束本行。未报告可写已查范围，不能推定为未实施。
        pending = [ax for ax in AXES if rec.get(ax) in ("待核", "未报告")]
        if pending and not use and rec.get("待办", "") in ("", "无", "已核", "待核", "未报告", "-"):
            errors.append(f"{rid}：{'、'.join(pending)} 待核或未报告，请在待办注明待查项或已查范围")

        # 规则 4：不适用必须有构造原因 + 替换问句
        if use:
            if has_justification(rec.get("待办", "")):
                todo_ok += 1
            else:
                errors.append(
                    "{0}：{1}=不适用，但「待办」列未点名构造原因或未给替换问句。"
                    "请填写「构造原因：…；替换问句：…」".format(rid, "、".join(use)))

        # 规则 5：研究内不得用不适用（研究内四轴通常可核）
        if layer == "研究内" and use:
            errors.append("{0}：层级=研究内却给了不适用（{1}）——同一文内的四轴通常可核，"
                          "不能用不适用豁免".format(rid, "、".join(use)))

        # 规则 7：待核 与 证据来源=全文 冲突（读了全文还说读不到，须交代）
        if any(rec.get(ax) == "待核" for ax in AXES) and rec.get("证据来源") == "全文":
            warnings.append("{0}：证据来源=全文但仍有轴记「待核」——"
                            "若全文确未交代应改记「未报告」并说明已查范围".format(rid))

        direction = rec.get("结论方向")
        if direction in ("支持A", "支持B"):
            if layer == "跨研究":
                crit.add(rec.get("判据类型", ""))
            if layer == "跨研究" and rec.get("证据来源") in ("仅摘要", "题名", "某综述转述"):
                warnings.append(f"{rid}：证据来源={rec['证据来源']}，跨研究判优需回查原研究的比较条件与独立验证。"
                                "未核实前建议填「不可判定」。")
            if yes_n != 3:
                errors.append("{0}：结论方向='{1}' 但 A1–A3 未全部为「是」（可比性 {2}/3）——"
                              "未通过可比性的研究不得计入胜负".format(rid, direction, yes_n))
            if layer == "跨研究" and (rec.get("A4实验验证"), rec.get("已验证A4")) != ("是", "是"):
                errors.append("{0}：跨研究结论方向='{1}' 要求 A4实验验证和已验证A4均为「是」。"
                              "未通过独立验证时应填「不可判定」".format(rid, direction))

        # 规则 8：提示复核 A2。
        # 典型触发：同一株同一批，只差发酵终点（残糖阈值不同）的两条数据。
        # 按旧 A2 定义（只问投入量）会判「是」，于是四项全过、结论却是错的。
        # 只警告不判错——措辞只能提示可能性，语义必须人读 adjudication.md。
        if yes_n == 3:
            blob = " ".join(rec.get(k) or "" for k in ("方法对", "报告的结果", "待办", "体系"))
            hit = [h for h in PROCESS_STATE_HINTS if h in blob]
            if len(set(DURATION.findall(blob))) > 1:
                hit.append("多个时长")
            if hit:
                warnings.append(
                    "{0}：A1–A3 全过，但出现过程状态线索「{1}」——请按 adjudication.md 复核 A2："
                    "A2 不只问投入量是否可比，还问**过程状态（样本处理／时长／观察窗口／取样时点）**是否相同。"
                    "若两者只是同一条曲线上的两个时点，A2 应为「否」，不得判胜负".format(
                        rid, "、".join(hit[:3])))

    # 多种判据可以分别报告，提示避免用同一套胜负计数。
    if not row_count and not errors:
        warnings.append("仅有表头或空行，没有数据可审计。")
    if len(crit) > 1:
        warnings.append("跨研究的方向性结论跨了 {0} 种判据类型（{1}）——"
                        "不同判据的结果不可投票相加，须分列报".format(
                            len(crit), "、".join(sorted(crit))))

    return {"errors": errors, "warnings": warnings,
            "rows": row_count,
            "not_applicable_justified": todo_ok}


def render(report, path):
    lines = ["# 四轴审计：{0}".format(os.path.basename(path)), "",
             "- 条目总数：{0}".format(report["rows"]),
             "- 硬错误：{0}｜警告：{1}".format(len(report["errors"]), len(report["warnings"]))]
    for title, key in (("硬错误", "errors"), ("警告", "warnings")):
        if report[key]:
            lines += ["", "## {0}".format(title), ""]
            lines += ["- {0}".format(m) for m in report[key]]
    return "\n".join(lines) + "\n"


def selftest():
    good = (
        "id,研究,DOI,体系,产物,方法对,判据类型,层级,A1同体系,A2同预算,A3同基线,A4实验验证,"
        "可比性A1-A3,已验证A4,报告的结果,结论方向,证据来源,待办\n"
        "D1,张三 2020,10.1/a,菌株X,产物Y,RSM vs ANN,终产量,跨研究,是,是,是,是,3,是,"
        "两法各报 25 次实验 p.5,支持A,全文,无\n"
        "D2,李四 2021,待核,文本集Z,概念W,解读甲 vs 解读乙,解释力,跨研究,是,不适用,是,不适用,2,待核,"
        "两方针对同一命题 p.9,不可判定,全文,\"本领域无实验预算，A2 替换为论证负担对等；A4 替换为是否处理最强反例\"\n"
        "D3,李四 2021,待核,文本集Z,概念W,解读甲 vs 解读乙,解释力,跨研究,是,不适用,是,是,2,是,"
        "两方针对同一命题 p.9,不可判定,全文,构造原因：文本比较没有实验预算；替换问句：论证负担是否相同？；见讨论\n"
    )
    bad = (
        "id,研究,DOI,体系,产物,方法对,判据类型,层级,A1同体系,A2同预算,A3同基线,A4实验验证,"
        "可比性A1-A3,已验证A4,报告的结果,结论方向,证据来源,待办\n"
        # 手估 3 但只 1 个是；A4 是/已验证待核；不适用无理由；跨研究却只有 1/3 就下胜负
        "B1,王五 2019,10.1/b,菌株X,产物Y,RSM vs ANN,终产量,跨研究,是,待核,待核,是,3,待核,"
        "x p.1,支持A,全文,\n"
        # 研究内不得用不适用
        "B2,赵六 2022,10.1/c,文本,概念,甲 vs 乙,解释力,研究内,是,不适用,是,是,2,是,x p.2,不可判定,全文,\"没写理由\"\n"
        "B3,赵六 2022,待核,菌株X,产物Y,RSM vs ANN,终产量,跨研究,是,是,是,否,3,是,"
        "同一基准报告 p.2,支持B,全文,补外部验证\n"
        "B4,赵六 2022,待核,文本,概念,甲 vs 乙,解释力,跨研究,是,不适用,是,是,2,是,"
        "x p.2,不可判定,全文,替换\n"
        "B5,赵六 2022,待核,文本,概念,甲 vs 乙,解释力,跨研究,是,不适用,是,是,2,是,"
        "x p.2,不可判定,全文,构造原因：文本比较没有实验预算；替换问句：\n"
    )
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        gp, bp = os.path.join(tmp, "g.csv"), os.path.join(tmp, "b.csv")
        for p, text in ((gp, good), (bp, bad)):
            with io.open(p, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
        rg = audit(gp)
        if rg["errors"]:
            failures.append("正例不应有硬错误，实际：{0}".format(rg["errors"]))
        for old, new, need_warning in (
            ("两法各报 25 次实验", "培养24 h/72 h", True),
            ("两法各报 25 次实验", "同一终点取样", False),
        ):
            with io.open(gp, "w", encoding="utf-8", newline="") as fh:
                fh.write(good.replace(old, new))
            if any("复核 A2" in w for w in audit(gp)["warnings"]) != need_warning:
                failures.append("时长提示与预期不符：" + new)
        # 完整行无待办，旧摘要别名与生命科学判据均可提交。
        demo = good.splitlines()[:2]
        base = demo[1].split(",")
        for criterion, direction, source in (
            ("细胞类型覆盖", "支持A", "全文"), ("覆盖度", "不可判定", "仅摘要"),
            ("检出灵敏度", "不可判定", "摘要"), ("细胞类型分辨率", "不可判定", "全文"),
        ):
            row = base.copy()
            row[6], row[15], row[16], row[17] = criterion, direction, source, ""
            with io.open(gp, "w", encoding="utf-8", newline="") as fh:
                csv.writer(fh).writerows([demo[0].split(","), row])
            if audit(gp)["errors"]:
                failures.append("合法判据、摘要别名或空待办未通过：" + criterion)
        for source, direction, warn in (("仅摘要", "支持A", True), ("摘要", "支持B", True),
                                        ("仅摘要", "不可判定", False), ("全文", "支持A", False)):
            row = base.copy()
            row[15:18] = [direction, source, ""]
            with io.open(gp, "w", encoding="utf-8", newline="") as fh:
                csv.writer(fh).writerows([demo[0].split(","), row])
            result = audit(gp)
            if result["errors"] or any("跨研究判优需回查" in w for w in result["warnings"]) != warn:
                failures.append("跨研究判优的来源提示异常：" + source + direction)
        for header, body, marker in (
            (demo[0] + ",结论方向", demo[1] + ",不可判定", "重复列名"),
            (demo[0], demo[1].rsplit(",", 1)[0], "列数少于表头"),
            (demo[0], "", "没有数据"),
        ):
            with io.open(gp, "w", encoding="utf-8", newline="") as fh:
                fh.write(header + "\n" + body)
            checked = audit(gp)
            if marker not in " ".join(checked["errors"] + checked["warnings"]):
                failures.append("表格结构问题未提示：" + marker)
        rb = audit(bp)
        joined = " ".join(rb["errors"])
        for expect in ("手估与逐轴取值不一致", "两者必须一致", "B2：A2同预算=不适用",
                       "研究内却给了不适用", "未通过可比性",
                       "B3：跨研究结论方向='支持B' 要求 A4实验验证和已验证A4均为「是」",
                       "B4：A2同预算=不适用", "B5：A2同预算=不适用", "请在待办注明待查项或已查范围"):
            if expect not in joined:
                failures.append("反例未检出：{0}（实际：{1}）".format(expect, joined))

        # 时间窗线索只提示复核，不能自动裁决。

        same = (
            "id,研究,DOI,体系,产物,方法对,判据类型,层级,A1同体系,A2同预算,A3同基线,A4实验验证,"
            "可比性A1-A3,已验证A4,报告的结果,结论方向,证据来源,待办\n"
            "S1,同株同批,待核,E. coli/葡萄糖,L-苏氨酸,残糖<0.1% vs 残糖0.1-0.2%,终产量,研究内,"
            "是,是,是,否,3,否,120.1 vs 106.5 g/L,支持A,全文,同一批发酵不同终点\n"
        )
        sp = os.path.join(tmp, "same.csv")
        with io.open(sp, "w", encoding="utf-8", newline="") as fh:
            fh.write(same)
        rs = audit(sp)
        if rs["errors"]:
            failures.append("研究内 A4 否仍可报告方向，实际硬错误：{0}".format(rs["errors"]))
        sw = " ".join(rs["warnings"])
        if "复核 A2" not in sw:
            failures.append("规则8未触发：四项全过且含「残糖」时应提示复核 A2（实际：{0}）".format(sw))
    try:
        audit(os.path.join(tempfile.gettempdir(), "no-such-adj.csv"))
        failures.append("缺失文件未抛错")
    except IOError:
        pass
    if failures:
        for f in failures:
            print("[FAIL] {0}".format(f))
        return 1
    print("[PASS] 跨研究方向受四轴约束，研究内 A4 例外，不适用格式与过程状态提醒通过回归检查")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="可比性评分表校验（四轴取值 / 计数一致性 / 不适用豁免）")
    ap.add_argument("csv_path", nargs="?", help="四轴评分表 CSV（templates/adjudication-table.csv 结构）")
    ap.add_argument("--md", help="把审计报告写成 Markdown")
    ap.add_argument("--selftest", action="store_true", help="运行内置自检")
    ap.add_argument("--print-schema", action="store_true", help="打印 18 列结构与允许取值")
    args = ap.parse_args(argv)

    if args.print_schema:
        return print_schema()
    if args.selftest:
        return selftest()
    if not args.csv_path:
        ap.error("需要四轴评分表 CSV 路径，或使用 --selftest")
    try:
        report = audit(args.csv_path)
    except IOError as exc:
        sys.stderr.write("[错误] {0}\n".format(exc))
        return 2

    text = render(report, args.csv_path)
    sys.stdout.write(text)
    if args.md:
        with io.open(args.md, "w", encoding="utf-8") as fh:
            fh.write(text)
        sys.stderr.write("[信息] 已写出 {0}\n".format(args.md))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
