from tools.attractions import (
    find_attractions,
    get_attraction,
    is_closed_on,
    known_places_for_city,
    load_attractions,
    normalize_city,
    parse_open_hours,
    supported_cities,
)

REQUIRED_FIELDS = [
    "city", "name", "category", "lng", "lat", "ticket_price", "open_hours", "suggested_hours",
    "indoor", "area", "booking_required", "source", "updated_at",
]


def test_dataset_shape():
    rows = load_attractions()
    cities = supported_cities()
    assert cities == ["北京", "西安", "呼和浩特", "大连", "沈阳"]
    for c in cities:
        n = len([r for r in rows if r["city"] == c])
        assert 10 <= n <= 15, f"{c} 景点数 {n} 不在 10–15"
    for r in rows:
        for f in REQUIRED_FIELDS:
            assert r.get(f) not in (None, ""), f"{r['name']} 缺字段 {f}"
        assert r["indoor"] in ("室内", "室外", "半室外")
        assert r["suggested_hours"] > 0
        assert r["ticket_price"] >= 0
        assert 70 < r["lng"] < 140 and 18 < r["lat"] < 54
        assert r["updated_at"] == "2026-12-18"
        assert r["source"]


def test_parse_open_hours():
    info = parse_open_hours("08:30-17:00，周一闭馆")
    assert info["open"] == "08:30" and info["close"] == "17:00"
    assert info["closed_weekdays"] == [0]
    assert info["all_day"] is False
    info = parse_open_hours("全天开放")
    assert info["all_day"] is True and info["closed_weekdays"] == []
    info = parse_open_hours("09:00-18:00，周二闭馆")
    assert info["closed_weekdays"] == [1]
    assert is_closed_on("08:30-17:00，周一闭馆", 0) is True
    assert is_closed_on("08:30-17:00，周一闭馆", 1) is False


def test_find_filters():
    assert len(find_attractions("西安", limit=30)) == len([r for r in load_attractions() if r["city"] == "西安"])
    indoor = find_attractions("西安", indoor="室内")
    assert indoor and all(r["indoor"] == "室内" for r in indoor)
    free = find_attractions("北京", max_price=0)
    assert free and all(r["ticket_price"] == 0 for r in free)
    kw = find_attractions("北京", keyword="博物馆")
    assert any("博物馆" in r["name"] for r in kw)
    assert find_attractions("西安", category="博物馆")
    assert find_attractions("西安", tags=["亲子"])
    assert find_attractions("西安", keyword="不存在的地方xyz") == []


def test_get_attraction_and_alias():
    assert normalize_city("西安市") == "西安"
    assert normalize_city("呼和浩特市") == "呼和浩特"
    assert normalize_city("呼市") == "呼和浩特"
    rec = get_attraction("西安", "兵马俑")
    assert rec is not None and rec["name"] == "秦始皇兵马俑博物馆"
    assert get_attraction("北京", "故宫博物院")["ticket_price"] == 60
    assert get_attraction("北京", "完全不存在") is None


def test_known_places():
    kp = known_places_for_city("西安")
    assert "陕西历史博物馆" in kp and kp["陕西历史博物馆"]["ticket_price"] == 0
    assert kp["陕西历史博物馆"]["indoor"] == "室内"
