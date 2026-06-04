"""
Airtest + AI 回归执行器主包。

这个包里的模块大致可以按职责理解成 4 类：
1. `cli.py`：批量回归总入口，负责调度设备、用例和报告生成；
2. `poco_utils.py` / `device_utils.py`：负责设备连接、坐标换算、Poco 操作；
3. `log_utils.py` / `image_diff.py` / `excel_export.py`：负责结果清洗、图片比对和 Excel 落地；
4. `report.py` / `single_run_report.py`：负责把运行结果整理成给人看的报告。

新手阅读建议：
先从 `cli.py` 或单模块脚本入口读起，再顺着调用链进入这些工具模块。
"""
