"""本地景点库查询（data/attractions.csv）。"""
from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from agent.config import get_settings

CITY_ALIASES = {
    "北京市": "北京",
    "北京": "北京",
    "西安市": "西安",
    "西安": "西安",
    "呼和浩特市": "呼和浩特",
    "呼和浩特": "呼和浩特",
    "呼市": "呼和浩特",
    "青城": "呼和浩特",
}

_CN_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_RE_WEEKDAY = re.compile(r"周([一二三四五六日天])")
_RE_HHMM = re.compile(r"(\d{1,2})\s*[:：]\s*(\d{2})")


def normalize_city(city: str | None) -> str:
    c = (city or "").strip()
    if not c:
        return ""
    if c in CITY_ALIASES:
        return CITY_ALIASES[c]
    # 去掉"市"后缀再试一次
    c2 = c[:-1] if c.endswith("市") else c
    return CITY_ALIASES.get(c2, c2)


def supported_cities() -> list[str]:
    return list(dict.fromkeys(r["city"] for r in load_attractions()))


def parse_open_hours(text: str | None) -> dict[str, Any]:
    """解析 open_hours 字段。

    返回: {"open": "HH:MM"|None, "close": "HH:MM"|None,
           "closed_weekdays": [0..6], "all_day": bool, "raw": str}
    """
    raw = (text or "").strip()
    info: dict[str, Any] = {"open": None, "close": None, "closed_weekdays": [], "all_day": False, "raw": raw}
    if not raw:
        return info
    if "全天" in raw or "24小时" in raw:
        info["all_day"] = True
    for m in _RE_WEEKDAY.finditer(raw):
        wd = _CN_WEEKDAY[m.group(1)]
        if wd not in info["closed_weekdays"]:
            info["closed_weekdays"].append(wd)
    times = _RE_HHMM.findall(raw)
    if times:
        h1, m1 = int(times[0][0]), int(times[0][1])
        info["open"] = f"{h1:02d}:{m1:02d}"
        if len(times) >= 2:
            h2, m2 = int(times[1][0]), int(times[1][1])
            info["close"] = f"{h2:02d}:{m2:02d}"
            if info["close"] <= info["open"]:
                # 跨夜营业（如酒吧街），按 24:00 处理
                info["close"] = "24:00"
    return info


def is_closed_on(open_hours: str | None, weekday: int) -> bool:
    return weekday in parse_open_hours(open_hours)["closed_weekdays"]


def _to_float(v: Any, default: float = 0.0) -> float:
    try:
        if v in (None, ""):
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


@lru_cache(maxsize=4)
def _load(path_str: str, mtime: float) -> tuple[dict[str, Any], ...]:
    path = Path(path_str)
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if not r.get("name"):
                continue
            rec = {
                "city": normalize_city(r.get("city")),
                "name": (r.get("name") or "").strip(),
                "category": (r.get("category") or "").strip(),
                "lng": _to_float(r.get("lng")),
                "lat": _to_float(r.get("lat")),
                "ticket_price": _to_float(r.get("ticket_price")),
                "open_hours": (r.get("open_hours") or "").strip(),
                "suggested_hours": _to_float(r.get("suggested_hours"), 1.5),
                "indoor": (r.get("indoor") or "").strip(),
                "area": (r.get("area") or "").strip(),
                "booking_required": (r.get("booking_required") or "").strip() in ("是", "true", "True", "1", "部分"),
                "source": (r.get("source") or "").strip(),
                "updated_at": (r.get("updated_at") or "").strip(),
                "tags": [t for t in re.split(r"[|;；、,，]", r.get("tags") or "") if t.strip()],
                "note": (r.get("note") or "").strip(),
            }
            if rec["lng"] == 0 or rec["lat"] == 0:
                continue
            rows.append(rec)
    return tuple(rows)


def load_attractions() -> list[dict[str, Any]]:
    csv_path = get_settings().attractions_csv
    try:
        mtime = csv_path.stat().st_mtime
    except OSError:
        return []
    return [dict(r) for r in _load(str(csv_path), mtime)]


def find_attractions(
    city: str | None = None,
    keyword: str | None = None,
    category: str | None = None,
    max_price: float | None = None,
    tags: list[str] | None = None,
    indoor: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """按条件检索本地景点库。"""
    city_n = normalize_city(city)
    kw = (keyword or "").strip()
    kw_terms = [k for k in re.split(r"[\s,，、/]+", kw) if k]
    out: list[dict[str, Any]] = []
    for r in load_attractions():
        if city_n and r["city"] != city_n:
            continue
        if category and category not in r["category"]:
            continue
        if max_price is not None and r["ticket_price"] > float(max_price):
            continue
        if indoor and r["indoor"] != indoor:
            continue
        if tags:
            want = set(tags)
            if not want.issubset(set(r["tags"])):
                continue
        if kw_terms:
            hay = " ".join([r["name"], r["category"], r["area"], " ".join(r["tags"]), r["note"]])
            # 任一关键词命中即可（OR 语义，更宽松，适合"西湖/博物馆"这类偏好词）
            if not any(term in hay for term in kw_terms):
                continue
        out.append(r)
    return out[: max(1, int(limit))]


def get_attraction(city: str | None, name: str | None) -> dict[str, Any] | None:
    """按名称精确/包含匹配本地景点。"""
    if not name:
        return None
    city_n = normalize_city(city)
    nm = name.strip()
    rows = load_attractions()
    # 1) 精确匹配（优先同城）
    for r in rows:
        if r["name"] == nm and (not city_n or r["city"] == city_n):
            return r
    # 2) 同城包含匹配
    for r in rows:
        if (not city_n or r["city"] == city_n) and (nm in r["name"] or r["name"] in nm):
            return r
    # 3) 全库包含匹配（容忍模型省略城市）
    for r in rows:
        if nm in r["name"] or r["name"] in nm:
            return r
    return None


def library_record_to_place(rec: dict[str, Any]) -> dict[str, Any]:
    """转成 known_places 统一结构。"""
    return {
        "name": rec["name"],
        "city": rec["city"],
        "source": "data/attractions.csv",
        "lng": rec["lng"],
        "lat": rec["lat"],
        "category": rec["category"],
        "ticket_price": rec["ticket_price"],
        "open_hours": rec["open_hours"],
        "suggested_hours": rec["suggested_hours"],
        "indoor": rec["indoor"],
        "area": rec["area"],
        "tags": rec["tags"],
        "booking_required": rec["booking_required"],
        "note": rec["note"],
        "updated_at": rec["updated_at"],
    }


def known_places_for_city(city: str | None) -> dict[str, dict[str, Any]]:
    c = normalize_city(city)
    return {r["name"]: library_record_to_place(r) for r in load_attractions() if not c or r["city"] == c}
