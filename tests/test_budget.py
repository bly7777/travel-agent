from tools.budget import (
    compute_budget,
    format_budget_markdown,
    party_text,
    rooms_needed,
    ticket_multiplier,
    total_people,
    verify_budget_sum,
)


def test_budget_consistency_and_limit():
    b = compute_budget(
        "西安", 3, {"adults": 2, "children": 1, "elderly": 0}, limit=8000, origin="北京",
        ticket_lines=[{"name": "秦始皇兵马俑博物馆", "price": 120}, {"name": "陕西历史博物馆", "price": 0}],
    )
    assert verify_budget_sum(b)
    assert b["total"] == sum(b["breakdown"].values())
    assert b["within_limit"] is True and b["remaining"] == round(8000 - b["total"], 2)
    # 门票：120 × (2 + 0.5×1) = 300
    assert b["breakdown"]["tickets"] == 300.0
    # 住宿：2 晚 × ceil(3/2)=2 间 × 320 = 1280
    assert b["breakdown"]["hotel"] == 1280.0
    # 餐饮：3 人 × 3 天 × 100 = 900
    assert b["breakdown"]["food"] == 900.0
    # 往返：北京↔西安 1031 × 3 人 = 3093
    assert b["breakdown"]["transport_roundtrip"] == 3093.0
    assert b["breakdown"]["local_transport"] == 3 * 3 * 30.0


def test_budget_exceeded():
    b = compute_budget("西安", 3, {"adults": 2}, limit=2000, origin="北京", tickets_per_person=120)
    assert b["within_limit"] is False and b["remaining"] < 0
    assert verify_budget_sum(b)


def test_budget_overrides_and_unlimited():
    b = compute_budget(
        "西安", 1, {"adults": 1, "children": 0, "elderly": 0}, limit=None, origin="西安",
        overrides={"transport_roundtrip": 0, "hotel_per_night": 200, "food_per_person_day": 80},
    )
    assert b["breakdown"]["hotel"] == 0.0  # 1 天不过夜
    assert b["breakdown"]["transport_roundtrip"] == 0.0
    assert b["within_limit"] is None and b["limit"] is None
    assert b["breakdown"]["food"] == 80.0
    assert verify_budget_sum(b)


def test_helpers():
    assert rooms_needed({"adults": 2}) == 1
    assert rooms_needed({"adults": 2, "children": 1}) == 2
    assert total_people({"adults": 1, "children": 1, "elderly": 2}) == 4
    assert ticket_multiplier({"adults": 2, "children": 2}) == 3.0
    assert "2 成人" in party_text({"adults": 2})
    md = format_budget_markdown(compute_budget("西安", 2, {"adults": 1}, limit=1000, origin="西安"))
    assert "合计" in md and "预算上限" in md


def test_new_cities_budget_and_roundtrip():
    from tools.budget import estimate_roundtrip_per_person

    # 新增城市：大连、沈阳
    per, desc = estimate_roundtrip_per_person("北京", "大连")
    assert per == 840.0 and "大连" in desc
    per2, _ = estimate_roundtrip_per_person("大连", "沈阳")
    assert per2 == 250.0
    # 未在参考价目表中的城市对走直线距离估算，仍给正数
    per3, desc3 = estimate_roundtrip_per_person("北京", "大连")
    assert per3 > 0 and desc3
    b = compute_budget("大连", 2, {"adults": 2, "children": 0, "elderly": 0}, limit=3000, origin="沈阳", tickets_per_person=100)
    assert verify_budget_sum(b)
    assert b["breakdown"]["hotel"] == 380.0        # 1 晚 × 1 间 × 380
    assert b["breakdown"]["food"] == 480.0         # 2 人 × 2 天 × 120
    assert b["breakdown"]["transport_roundtrip"] == 500.0  # 250 × 2 人
