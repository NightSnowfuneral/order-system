"""测试路径修正：保证可 import 本服务 app 包（无论从服务目录还是项目根运行 pytest）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
