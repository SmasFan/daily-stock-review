"""回测专用的只读本地日线读取。"""
import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=None)
def load_cached_kline(code, directory, end=None):
    """选取历史最长的完整 OHLCV 缓存；同样长时取末端日期最新的。

    排序必须以历史长度优先：每日刷新写出的 kline_{code}.json 只有约 320 根，
    若按末端日期优先，会顶掉 kline_long_{code}_*（数千根），把回测窗口悄悄截短。
    """
    root = Path(directory)
    patterns = (f"kline_long_{code}_*.json", f"long_{code}_*.json",
                f"kline_idx_{code}_*.json", f"kline_{code}*.json",
                f"bk_{code}_*.json", f"sina_kline_{code}.json")
    required = ("dates", "opens", "closes", "highs", "lows", "volumes")
    best = None
    best_rank = ()
    for pattern in patterns:
        for file in sorted(root.glob(pattern)):
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
                dates = data["dates"]
                if not dates or dates != sorted(set(dates)):
                    continue
                if any(len(data.get(key, ())) != len(dates) for key in required):
                    continue
            except (OSError, ValueError, TypeError, KeyError):
                continue
            rank = (len(dates), min(dates[-1], end) if end else dates[-1])
            if rank > best_rank:
                best, best_rank = data, rank
    return best
