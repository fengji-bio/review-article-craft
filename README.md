# review-article-craft v3.6.4

生命科学综述写作与证据核查。方法源于孙宇凡 2025 年 11 月综述讲义。

## 使用

解压后保留完整的 `review-article-craft` 目录，确保 [SKILL.md](SKILL.md) 位于目录根部。按当前任务选读，示例见[调用提示](templates/invocation-prompts.md)。

- 从[选题与范围](references/topic-and-scope.md)提出问题，按需参考[讲义案例](references/lecture-essence.md)。
- 按[统计核查](references/biostatistics.md)和[比较表说明](references/adjudication.md)判断证据能支持哪些结论。
- 写作时参考[段落综合与范文反审](references/synthesis-writing.md)。交稿前按需检查[图件规格](references/figure-preparation.md)与[主张和引文](references/pre-submission-audit.md)。

使用 CSV 模板时复制一份，保留表头并删除演示行。学者清单为可选自备数据，见[数据说明](data/README.md)。

## 检查

在技能根目录运行 `python scripts/preflight.py`，入口校验需要 PyYAML。保留 `_test` 中的四份自检样例，不将示例内容用于稿件。检查范围见[验证说明](VALIDATION.md)。
