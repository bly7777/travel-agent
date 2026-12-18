"""城市特色美食库（data/city_foods.csv）：为早餐/午餐/晚餐补充本地特色推荐。"""
from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path
from typing import Any

from agent.config import get_settings
from tools.attractions import normalize_city

MEAL_TYPES = ("早餐", "午餐", "晚餐", "小吃")


@lru_cache(maxsize=4)
def _load(path_str: str, mtime: float) -> tuple[dict[str, Any], ...]:
    rows: list[dict[str, Any]] = []
    path = Path(path_str)
    if not path.exists():
        return tuple()
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            city = normalize_city(r.get("city"))
            meal_type = (r.get("meal_type") or "").strip()
            food = (r.get("food") or "").strip()
            if not city or not meal_type or not food:
                continue
            rows.append({"city": city, "meal_type": meal_type, "food": food, "note": (r.get("note") or "").strip()})
    return tuple(rows)


def load_foods() -> list[dict[str, Any]]:
    p = get_settings().data_dir / "city_foods.csv"
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return []
    return [dict(r) for r in _load(str(p), mtime)]


def city_foods(city: str | None) -> dict[str, list[str]]:
    """返回 {"早餐": [...], "午餐": [...], "晚餐": [...], "小吃": [...]}。"""
    c = normalize_city(city)
    out: dict[str, list[str]] = {mt: [] for mt in MEAL_TYPES}
    for r in load_foods():
        if r["city"] == c and r["meal_type"] in out:
            out[r["meal_type"]].append(r["food"])
    return out


def foods_prompt_line(city: str | None) -> str:
    """给任务卡用的紧凑美食参考行。"""
    cf = city_foods(city)
    parts = [f"{mt}：{'、'.join(cf[mt][:4])}" for mt in MEAL_TYPES if cf.get(mt)]
    return "；".join(parts)


def meal_type_for_slot(slot: str | None, name: str = "") -> str | None:
    """按用餐时段判定早餐/午餐/晚餐；景点时段（如"上午""下午"）返回 None。"""
    s = f"{slot or ''} {name or ''}"
    if any(k in s for k in ("早餐", "早饭", "早点", "早茶")):
        return "早餐"
    if any(k in s for k in ("午餐", "午饭", "中饭", "正餐")):
        return "午餐"
    if any(k in s for k in ("晚餐", "晚饭", "夜宵", "宵夜")):
        return "晚餐"
    if "餐" in s:
        return "午餐"
    return None


def meal_recommendation(city: str | None, slot: str | None, name: str = "", k: int = 3) -> str | None:
    """按用餐时段给出本地特色推荐文案，如 '本地特色推荐：羊肉泡馍、凉皮、biangbiang面'。"""
    mt = meal_type_for_slot(slot, name)
    if not mt:
        return None
    cf = city_foods(city)
    foods = cf.get(mt) or []
    if not foods:
        foods = cf.get("午餐") or cf.get("小吃") or []
    if not foods:
        return None
    return "本地特色推荐：" + "、".join(foods[:k])


def meal_food_names(city: str | None, slot: str | None, name: str = "") -> list[str]:
    mt = meal_type_for_slot(slot, name)
    return city_foods(city).get(mt or "", []) if mt else []
