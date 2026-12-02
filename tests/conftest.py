# 测试
# 运行：pytest tests/ -v

# 让 Scripts 包可 import（从 tests/ 往上两级是项目根）
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
