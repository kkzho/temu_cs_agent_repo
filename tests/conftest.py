import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["ROLLOUT_FILE"] = ""          # 测试不读本机的灰度配置，免得演练时关了开关，测试跟着失败
