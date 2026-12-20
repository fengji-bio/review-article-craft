# 用学者清单发现线索

学者清单是可选的候选作者来源。不能据排名判定观点、纳入资格、证据强度或检索完整性。清单不可用时从相关综述、代表性原始研究和施引关系找到作者。

发行包不含工作簿。自备数据和记录方法见[数据说明](../data/README.md)。先查实际字段，再试一个细分方向。默认读取技能 data 目录的单份工作簿，也可用 --xlsx 显式指定。

## 字段表

| 字段 | 含义 | 用法 |
|---|---|---|
| `authfull` | 学者全名（姓, 名） | 检索个人主页、Google Scholar、机构页 |
| `inst_name` | 机构 | 筛选机构，需复核当前单位 |
| `cntry` | 三字母国家码 | 只看 `chn` 仅筛机构所在国家或地区 |
| `sm-subfield-1` | 主细分领域 | **主筛选键** |
| `sm-subfield-2` | 次细分领域 | 找跨领域组合——辩论常发生在两个 subfield 的交界 |
| `sm-field` | 学科大类 | 跨 subfield 汇总时用 |

## 命令速查

```bash
# 0 先看清单里有哪些领域（两个大类的名字可能与你的直觉不同）
python scripts/top2_lookup.py --list-fields

# 1 锁定细分方向的前 N 位
python scripts/top2_lookup.py --subfield Microbiology --top 30

# 2 只看中国机构（判断本土学派或找可对话的同行）
python scripts/top2_lookup.py --subfield Microbiology --country chn

# 3 按机构查候选
python scripts/top2_lookup.py --field "Economics & Business" --inst London

# 4 反查一个人（读某篇文献时想知道他在不在榜上、属于哪个 subfield）
python scripts/top2_lookup.py --name Balland

# 5 要喂给 AI 做四块总结时用 TSV，便于再导入表格
python scripts/top2_lookup.py --subfield Microbiology --top 50 --tsv > 候选池.tsv
```


## 使用边界

用 --top 截取的是文件顺序。关注有代表性的近期论文，也补查奠基作品、新团队、跨学科反例和其他语言文献。用原文核实观点和条件，按[提示卡 A](prompt-cards.md)记录。日志保存清单版本或哈希、筛选字段、日期、候选人数和选择理由。
