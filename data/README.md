# 可选数据　学者清单

标准发行包不含第三方工作簿。提出问题、检索筛选、证据提取和写作都可在没有清单的情况下完成。自检使用临时模拟数据。

如需按学者找线索，可从 [Elsevier 数据仓库的版本页](https://elsevier.digitalcommonsdata.com/datasets/btchxktzyw/7) 进入该系列，按研究需要选择适用版本和表格并核对使用条件。链接以发布方第 7 版为例，不表示课程附件对应此版。区分生涯与单年统计、数据截止年和发布年。

脚本使用的工作表需有 authfull、inst_name、cntry、sm-subfield-1、sm-subfield-2 和 sm-field 等字段。核对所选文件实际表头，必要时导出相应列到单独的 .xlsx，保留原件。

```powershell
python scripts/top2_lookup.py --xlsx "D:\资料\自备清单.xlsx" --list-fields
```

也可使用环境变量 TOP2_XLSX，或在技能或工作目录的 data 中只放一份 .xlsx。显式路径优先，多份清单请指定具体文件。缺清单时报退出码 2，其他脚本不依赖清单。

在项目日志记录下载页、版本、数据年份、实际使用的表、下载日期与 SHA-256。可在工作簿旁放置 VERSION.txt，用半角冒号写文件名、数据年份、记录条数、细分领域数和 SHA256。记录与文件名或哈希不符时，脚本跳过该记录。来源不明的附件保留未知状态，不能根据课程日期、文件时间或记录数断定年份。
