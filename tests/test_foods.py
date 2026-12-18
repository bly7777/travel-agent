from tools.foods import city_foods, foods_prompt_line, load_foods, meal_recommendation


def test_foods_dataset_complete():
    rows = load_foods()
    assert len(rows) >= 30
    for city in ("北京", "西安", "呼和浩特", "大连", "沈阳"):
        cf = city_foods(city)
        for mt in ("早餐", "午餐", "晚餐", "小吃"):
            assert len(cf[mt]) >= 3, f"{city} {mt} 不足 3 种"
        line = foods_prompt_line(city)
        assert "早餐：" in line and "午餐：" in line and "晚餐：" in line


def test_meal_recommendation_by_slot():
    rec = meal_recommendation("西安", "午餐")
    assert rec and rec.startswith("本地特色推荐：")
    assert any(f in rec for f in ("羊肉泡馍", "凉皮", "biangbiang面"))
    assert "肉夹馍" in (meal_recommendation("西安", "早餐") or "")
    assert "烧麦" in (meal_recommendation("呼和浩特", "早餐") or "")
    assert "涮羊肉" in (meal_recommendation("北京", "晚餐") or "")
    # 非用餐项不给推荐
    assert meal_recommendation("西安", "上午") is None
    assert meal_recommendation("不存在城市", "午餐") is None
    # 凌晨/夜宵归到晚餐
    assert "烤肉" in (meal_recommendation("西安", "夜宵") or "")
