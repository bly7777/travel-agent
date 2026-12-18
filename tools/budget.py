"""预算计算器：程序算账，不让 LLM 心算。

口径（结果中均会标注来源）：
- 往返大交通：用户给定则用用户值；否则按 城市对参考价 × 人数 估算，未知城市对按直线距离 × 0.45元/km × 2 估算；
- 住宿：晚数 = 天数 - 1；房间数 = ceil(总人数 / 2)；单价按城市参考价（淡旺季以实际为准）；
- 餐饮：总人数 × 天数 × 城市参考价；
- 市内交通：总人数 × 天数 × 30 元；
- 门票：成人/老人全价，儿童按 5 折（估算口径），单价取本地景点库权威票价。
"""
from __future__ import annotations

import math
from typing import Any

CITY_CENTERS: dict[str, tuple[float, float]] = {
    "北京": (116.4074, 39.9042),
    "西安": (108.9398, 34.3416),
    "呼和浩特": (111.7492, 40.8424),
    "大连": (121.6147, 38.9140),
    "沈阳": (123.4315, 41.8057),
}

HOTEL_PER_NIGHT: dict[str, float] = {"北京": 450.0, "西安": 320.0, "呼和浩特": 260.0, "大连": 380.0, "沈阳": 300.0}
FOOD_PER_PERSON_DAY: dict[str, float] = {"北京": 130.0, "西安": 100.0, "呼和浩特": 90.0, "大连": 120.0, "沈阳": 100.0}
LOCAL_TRANSPORT_PER_PERSON_DAY: dict[str, float] = {"default": 30.0}
DEFAULT_HOTEL = 300.0
DEFAULT_FOOD = 110.0

# 已知城市对往返大交通参考价（每人，元，往返合计，高铁二等座量级）
ROUNDTRIP_PAIRS: dict[frozenset[str], tuple[float, str]] = {
    frozenset({"北京", "西安"}): (1031.0, "高铁二等座约 515.5 元/人/程 × 2 程"),
    frozenset({"北京", "呼和浩特"}): (400.0, "高铁二等座约 200 元/人/程 × 2 程"),
    frozenset({"西安", "呼和浩特"}): (710.0, "直达动车/高铁约 355 元/人/程 × 2 程"),
    frozenset({"北京", "大连"}): (840.0, "高铁二等座约 420 元/人/程 × 2 程"),
    frozenset({"北京", "沈阳"}): (600.0, "高铁二等座约 300 元/人/程 × 2 程"),
    frozenset({"西安", "大连"}): (1300.0, "高铁/中转约 650 元/人/程 × 2 程"),
    frozenset({"西安", "沈阳"}): (1300.0, "高铁/中转约 650 元/人/程 × 2 程"),
    frozenset({"呼和浩特", "大连"}): (1200.0, "高铁/中转约 600 元/人/程 × 2 程"),
    frozenset({"呼和浩特", "沈阳"}): (900.0, "高铁/中转约 450 元/人/程 × 2 程"),
    frozenset({"大连", "沈阳"}): (250.0, "高铁二等座约 125 元/人/程 × 2 程"),
}


def normalize_party(party: dict[str, Any] | None) -> dict[str, int]:
    p = party or {}
    adults = int(p.get("adults") or 0)
    children = int(p.get("children") or 0)
    elderly = int(p.get("elderly") or 0)
    if adults + children + elderly <= 0:
        adults = 1
    return {"adults": adults, "children": children, "elderly": elderly}


def total_people(party: dict[str, Any] | None) -> int:
    p = normalize_party(party)
    return p["adults"] + p["children"] + p["elderly"]


def party_text(party: dict[str, Any] | None) -> str:
    p = normalize_party(party)
    parts = []
    if p["adults"]:
        parts.append(f"{p['adults']} 成人")
    if p["children"]:
        parts.append(f"{p['children']} 儿童")
    if p["elderly"]:
        parts.append(f"{p['elderly']} 老人")
    return "、".join(parts) or "1 成人"


def rooms_needed(party: dict[str, Any] | None) -> int:
    return max(1, math.ceil(total_people(party) / 2))


def nights_of(days: int) -> int:
    return max(0, int(days) - 1)


def ticket_multiplier(party: dict[str, Any] | None) -> float:
    p = normalize_party(party)
    return p["adults"] + p["elderly"] + 0.5 * p["children"]


def haversine_km(lng1: float, lat1: float, lng2: float, lat2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def estimate_roundtrip_per_person(origin: str | None, city: str | None) -> tuple[float, str]:
    """返回 (每人往返参考价, 说明)。"""
    o, c = (origin or "").strip(), (city or "").strip()
    if not o or not c or o == c:
        return 0.0, "未提供出发地或为同城出行，往返大交通暂按 0 计（不含）"
    key = frozenset({o, c})
    if key in ROUNDTRIP_PAIRS:
        price, desc = ROUNDTRIP_PAIRS[key]
        return price, f"{o}↔{c} {desc}（估算，以 12306 / 航司实际票价为准）"
    if o in CITY_CENTERS and c in CITY_CENTERS:
        (lng1, lat1), (lng2, lat2) = CITY_CENTERS[o], CITY_CENTERS[c]
        dist = haversine_km(lng1, lat1, lng2, lat2)
        price = round(max(120.0, dist * 0.45 * 2), 2)
        return price, f"{o}↔{c} 直线约 {dist:.0f} km，按高铁二等座 0.45 元/km × 往返估算（估算）"
    return 0.0, "出发地/目的地不在参考价目表内，往返大交通暂按 0 计，请在预算中自行补充"


def compute_budget(
    city: str | None,
    days: int,
    party: dict[str, Any] | None = None,
    tickets_per_person: float = 0.0,
    limit: float | None = None,
    origin: str | None = None,
    overrides: dict[str, float] | None = None,
    ticket_lines: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """计算预算明细。分项之和恒等于 total（由构造保证，并提供复核函数）。

    ticket_lines: [{"name": "故宫博物院", "price": 60}]（每人票价）；
                  给出时忽略 tickets_per_person，按其求和计算。
    overrides: 可覆盖 transport_roundtrip(总价)、hotel_per_night(每间每晚)、
               food_per_person_day、local_transport_per_person_day。
    """
    ov = {k: float(v) for k, v in (overrides or {}).items() if v is not None}
    city_n = (city or "").strip()
    days = max(1, int(days or 1))
    p = normalize_party(party)
    people = p["adults"] + p["children"] + p["elderly"]
    nights = nights_of(days)
    rooms = rooms_needed(p)
    mult = ticket_multiplier(p)
    details: list[dict[str, Any]] = []
    assumptions: list[str] = []

    # 1) 往返大交通
    if "transport_roundtrip" in ov:
        transport = round(ov["transport_roundtrip"], 2)
        transport_method = "用户给定往返大交通总价"
        transport_source = "user"
    else:
        per, desc = estimate_roundtrip_per_person(origin, city_n)
        transport = round(per * people, 2)
        transport_method = f"每人往返 {per:.2f} 元 × {people} 人；{desc}"
        transport_source = "estimate"
        assumptions.append(desc)
    details.append({"category": "transport_roundtrip", "item": "往返大交通", "amount": transport, "method": transport_method, "source": transport_source})

    # 2) 住宿
    if "hotel_per_night" in ov:
        nightly = ov["hotel_per_night"]
        hotel_source = "user"
        hotel_note = "用户给定每间每晚价格"
    else:
        nightly = HOTEL_PER_NIGHT.get(city_n, DEFAULT_HOTEL)
        hotel_source = "estimate"
        hotel_note = f"{city_n or '目的地'}经济型/舒适型酒店参考价（估算）"
    hotel = round(nights * rooms * nightly, 2)
    details.append({
        "category": "hotel", "item": "住宿", "amount": hotel,
        "method": f"{nights} 晚 × {rooms} 间 × {nightly:.0f} 元/间/晚（{hotel_note}；{party_text(p)}，按每间 2 人估算）",
        "source": hotel_source,
    })
    if nights == 0:
        assumptions.append("行程 1 天不过夜，住宿费按 0 计")

    # 3) 餐饮
    if "food_per_person_day" in ov:
        food_pp = ov["food_per_person_day"]
        food_source = "user"
        food_note = "用户给定餐标"
    else:
        food_pp = FOOD_PER_PERSON_DAY.get(city_n, DEFAULT_FOOD)
        food_source = "estimate"
        food_note = "普通游客日常餐标（估算）"
    food = round(people * days * food_pp, 2)
    details.append({
        "category": "food", "item": "餐饮", "amount": food,
        "method": f"{people} 人 × {days} 天 × {food_pp:.0f} 元/人/天（{food_note}）",
        "source": food_source,
    })

    # 4) 市内交通
    local_pp = ov.get("local_transport_per_person_day", LOCAL_TRANSPORT_PER_PERSON_DAY["default"])
    local_source = "user" if "local_transport_per_person_day" in ov else "estimate"
    local = round(people * days * float(local_pp), 2)
    details.append({
        "category": "local_transport", "item": "市内交通", "amount": local,
        "method": f"{people} 人 × {days} 天 × {float(local_pp):.0f} 元/人/天（地铁/公交为主估算）",
        "source": local_source,
    })

    # 5) 门票
    if ticket_lines is not None:
        clean = []
        per_person_sum = 0.0
        for ln in ticket_lines:
            name = str(ln.get("name") or "").strip()
            try:
                price = max(0.0, float(ln.get("price") or 0))
            except (TypeError, ValueError):
                price = 0.0
            if not name:
                continue
            clean.append({"name": name, "price": price})
            per_person_sum += price
        tickets = round(per_person_sum * p["adults"] + per_person_sum * p["elderly"] + per_person_sum * 0.5 * p["children"], 2)
        # 逐项列出（仅列出收费项目，免费项目在 detail 中注明）
        paid = [c for c in clean if c["price"] > 0]
        free = [c["name"] for c in clean if c["price"] <= 0]
        parts = [f"{c['name']} {c['price']:.0f}元×{p['adults'] + p['elderly'] + 0.5 * p['children']:g}人" for c in paid]
        ticket_method = "；".join(parts) if parts else "所选景点均免费"
        if free:
            ticket_method += f"；免费景点：{'、'.join(free)}"
        ticket_source = "computed"
        if clean:
            assumptions.append("门票：成人/老人按全价，儿童按 5 折估算；单价取本地景点库")
    else:
        per_person_sum = max(0.0, float(tickets_per_person or 0))
        tickets = round(per_person_sum * mult, 2)
        ticket_method = f"单人门票合计 {per_person_sum:.2f} 元 ×（成人 {p['adults']} + 老人 {p['elderly']} + 儿童 {p['children']}×0.5）"
        ticket_source = "computed"
    details.append({"category": "tickets", "item": "门票", "amount": tickets, "method": ticket_method, "source": ticket_source})

    breakdown = {
        "transport_roundtrip": details[0]["amount"],
        "hotel": details[1]["amount"],
        "food": details[2]["amount"],
        "local_transport": details[3]["amount"],
        "tickets": details[4]["amount"],
    }
    total = round(sum(breakdown.values()), 2)
    limit_v = round(float(limit), 2) if limit is not None else None
    within = (total <= limit_v + 1e-6) if limit_v is not None else None
    remaining = round(limit_v - total, 2) if limit_v is not None else None
    return {
        "breakdown": breakdown,
        "details": details,
        "total": total,
        "limit": limit_v,
        "within_limit": within,
        "remaining": remaining,
        "assumptions": assumptions,
    }


def verify_budget_sum(budget: dict[str, Any]) -> bool:
    """校验器复核：分项之和 == 合计。"""
    try:
        s = sum(float(v) for v in budget.get("breakdown", {}).values())
        return abs(s - float(budget.get("total", 0.0))) < 0.01
    except (TypeError, ValueError):
        return False


def format_budget_markdown(budget: dict[str, Any]) -> str:
    lines = ["| 类别 | 金额（元） | 说明 | 来源 |", "|---|---:|---|---|"]
    for d in budget.get("details", []):
        lines.append(f"| {d['item']} | {d['amount']:.0f} | {d['method']} | {'用户给定' if d['source'] == 'user' else '估算/计算'} |")
    total = budget.get("total", 0.0)
    lines.append(f"| **合计** | **{total:.0f}** | 分项之和 | — |")
    if budget.get("limit") is not None:
        status = "未超预算" if budget.get("within_limit") else "超出预算"
        rem = budget.get("remaining", 0.0)
        lines.append(f"| 预算上限 | {budget['limit']:.0f} | {status}，{'结余' if rem >= 0 else '超支'} {abs(rem):.0f} 元 | 用户给定 |")
    return "\n".join(lines)
