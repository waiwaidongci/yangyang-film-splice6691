"""测试引导：-I 模式下显式把包根加入 sys.path（不依赖 PYTHONPATH/cwd）。"""
import os
import sys

_PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PACKAGE_ROOT not in sys.path:
    sys.path.insert(0, _PACKAGE_ROOT)
