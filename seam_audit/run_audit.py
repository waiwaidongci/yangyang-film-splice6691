#!/usr/bin/env python
"""零安装入口，便于在 python -I 隔离模式下运行：

    python -I /path/to/seam_audit/run_audit.py status --run-dir <外部数据目录>

脚本模式会把本文件所在目录放到 sys.path[0]，因此 -I 下也能导入同目录包，
而外部数据目录永远通过参数传入，不会被当作代码目录。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from seam_audit.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
