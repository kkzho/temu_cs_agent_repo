"""从 data/seed 与 data/policies 重建 SQLite 业务库：python scripts/init_db.py"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.data.db import connect, load_seed  # noqa: E402

if __name__ == "__main__":
    s = get_settings()
    counts = load_seed(connect(s.db_path), s)
    print(f"已写入 {s.db_path}")
    print(json.dumps(counts, ensure_ascii=False, indent=2))
