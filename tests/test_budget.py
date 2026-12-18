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
