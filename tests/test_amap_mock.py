from tools import amap


def test_mock_geocode():
    r = amap.geocode("西安", mode="mock")
    assert r["ok"] and r["best"]["city"] == "西安" and r["source"] == "mock"
    r2 = amap.geocode("秦始皇兵马俑博物馆", mode="mock")
    assert r2["ok"] and abs(r2["best"]["lng"] - 109.2785) < 1e-6
    assert amap.geocode("", mode="mock")["ok"] is False
    assert amap.geocode("完全不存在的火星基地", mode="mock")["ok"] is False


def test_mock_search_pois():
    r = amap.search_pois("西安", "博物馆", mode="mock")
    assert r["ok"] and r["count"] >= 1
    assert all("博物馆" in p["name"] or "博物院" in p["name"] for p in r["pois"])
    empty = amap.search_pois("西安", "量子对撞机", mode="mock")
    assert empty["ok"] and empty["count"] == 0


def test_mock_route_and_estimate_fallback():
    r = amap.route("108.9500,34.2220", "108.9430,34.2530", "transit", city="西安", mode_override="mock")
    assert r["ok"] and r["source"] == "estimate" and r["distance_m"] > 0 and r["duration_min"] > 0
    w = amap.route("108.9500,34.2220", "108.9450,34.2250", "步行", mode_override="mock")
    assert w["ok"] and w["mode"] == "walking"
    bad = amap.route("not-a-coord", "108.9,34.2", "walking", mode_override="mock")
    assert bad["ok"] is False
    # live 模式下参数错误也不会发起网络请求
    bad2 = amap.route("oops", "108.9,34.2", "walking", mode_override="live")
    assert bad2["ok"] is False


def test_weather_in_and_out_of_range():
    w = amap.get_weather("西安", ["2026-12-19", "2026-12-20", "2026-12-25"], mode="mock")
    assert w["ok"] and w["available"] is True
    assert "2026-12-19" in w["forecasts"] and "2026-12-20" in w["forecasts"]
    assert "2026-12-25" in w["unavailable_dates"]
    assert w["unavailable_dates"] == ["2026-12-25"]
    # 基准日 offset=2 为小雨
    assert w["forecasts"]["2026-12-20"]["is_rainy"] is True
    assert w["forecasts"]["2026-12-19"]["is_rainy"] is False
    # 全部超出预报范围 → available False，不编造
    far = amap.get_weather("西安", "2027-01-05,2027-01-06", mode="mock")
    assert far["ok"] and far["available"] is False
    assert far["forecasts"] == {}
    assert set(far["unavailable_dates"]) == {"2027-01-05", "2027-01-06"}
    assert "未获取预报" in amap.summarize_weather(far)
    assert amap.get_weather("", ["2026-12-19"], mode="mock")["ok"] is False
