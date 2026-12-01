"""留样漏判抽检：剪枝树叶子等概率不放回抽样与 Horvitz-Thompson 估计。

模块只依赖 Python 标准库，建议以 ``python -I -m seam_audit`` 运行，
所有外部数据路径均通过参数传入，避免从数据目录加载任何代码。
"""

__version__ = "1.0.0"

SCHEMA_VERSION = 1
METHOD_SRS_WOR = "srs_wor_equal_probability"
