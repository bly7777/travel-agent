import copy

from agent.constraints import (
    apply_authoritative_prices,
    collect_ticket_lines,
    verify_itinerary,
)
from tools.attractions import known_places_for_city
from tools.budget import compute_budget, verify_budget_sum

PARTY = {"adults": 2, "children": 0, "elderly": 0}
DATES = ["2026-12-19", "2026-12-20", "2026-12-21"]


def item(slot, name, start, hours, ticket=0.0, indoor=False):
    return {
        "slot": slot, "name": name, "start_time": start, "duration_h": hours,
        "ticket": ticket, "indoor": indoor,
        "transport": {"mode": "地铁", "from": "上一地点", "minutes": 20},
    }


def meal(start="12:00"):
    return {"slot": "午餐", "name": "当地特色午餐", "start_time": start, "duration_h": 1.0, "ticket": 0.0}


def build_itinerary():
    return {
        "city": "西安", "origin": "北京", "start_date": "2026-12-19", "days": 3,
        "party": PARTY, "budget_limit": 5000,
        "days_plan": [
            {
                "date": "2026-12-19", "weather": "多云",
                "items": [
                    {"slot": "上午", "name": "陕西历史博物馆", "start_time": "09:00", "duration_h": 3.0, "ticket": 0, "indoor": True, "transport": {"mode": "地铁", "from": "酒店", "minutes": 25}},
                    meal(),
                    {"slot": "下午", "name": "西安城墙", "start_time": "14:30", "duration_h": 2.0, "ticket": 54, "indoor": False, "transport": {"mode": "地铁", "from": "陕西历史博物馆", "minutes": 20}},
                    {"slot": "晚上", "name": "永兴坊", "start_time": "17:00", "duration_h": 1.5, "ticket": 0, "indoor": False, "transport": {"mode": "步行", "from": "西安城墙", "minutes": 15}},
                ],
                "rain_plan": "下午改为碑林博物馆（室内）",
            },
            {
                "date": "2026-12-20", "weather": "小雨",
                "items": [
                    {"slot": "上午", "name": "西安博物院", "start_time": "09:00", "duration_h": 2.0, "ticket": 0, "indoor": True, "transport": {"mode": "地铁", "from": "酒店", "minutes": 20}},
                    meal("11:30"),
                    {"slot": "下午", "name": "大雁塔", "start_time": "13:30", "duration_h": 1.5, "ticket": 40, "indoor": False, "transport": {"mode": "地铁", "from": "西安博物院", "minutes": 25}},
                    {"slot": "晚上", "name": "大唐不夜城", "start_time": "19:00", "duration_h": 2.0, "ticket": 0, "indoor": False, "transport": {"mode": "步行", "from": "大雁塔", "minutes": 10}},
                ],
                "rain_plan": "上午西安博物院（室内），下午雨大时改去碑林博物馆（室内）",
            },
            {
                "date": "2026-12-21", "weather": "阴",
                "items": [
                    {"slot": "上午", "name": "秦始皇兵马俑博物馆", "start_time": "09:00", "duration_h": 3.0, "ticket": 120, "indoor": False, "transport": {"mode": "地铁", "from": "酒店", "minutes": 70}},
                    meal("12:30"),
                    {"slot": "下午", "name": "华清宫", "start_time": "13:30", "duration_h": 2.5, "ticket": 120, "indoor": False, "transport": {"mode": "打车", "from": "秦始皇兵马俑博物馆", "minutes": 20}},
                    {"slot": "晚上", "name": "钟鼓楼", "start_time": "17:30", "duration_h": 1.0, "ticket": 30, "indoor": False, "transport": {"mode": "地铁", "from": "华清宫", "minutes": 50}},
                ],
                "rain_plan": "如遇雨，将下午华清宫换为陕西历史博物馆（室内，需预约）",
            },
        ],
    }


def make_weather():
    return {
        "2026-12-19": {"is_rainy": False, "day_weather": "多云"},
        "2026-12-20": {"is_rainy": True, "day_weather": "小雨"},
        "2026-12-21": {"is_rainy": False, "day_weather": "阴"},
    }


def run_verify(itin=None, limit=5000, weather=None, prefs=None, daily_limit=9.0, budget=None, party=None):
    known = known_places_for_city("西安")
    itin = itin if itin is not None else build_itinerary()
    party = party or PARTY
    if budget is None:
        lines = collect_ticket_lines(itin, known)
        budget = compute_budget("西安", 3, party, limit=limit, origin="北京", ticket_lines=lines)
    ctx = {
        "days": 3, "start_date": "2026-12-19", "known_places": known,
        "weather": weather if weather is not None else make_weather(),
        "budget": budget, "daily_max_activity_h": daily_limit,
        "preferences": prefs or {}, "party": party, "city": "西安",
        "weather_unavailable_dates": [],
    }
    return verify_itinerary(itin, ctx), budget


def codes(r):
    return {v["code"] for v in r.violations}


def test_valid_itinerary_passes():
    r, budget = run_verify()
    assert r.passed is True, r.violations
    assert all(r.checks.values())
    assert budget["within_limit"] is True
    assert budget["total"] <= 5000
    assert verify_budget_sum(budget)


def test_budget_exceeded():
    r, budget = run_verify(limit=2500)
    assert "budget_exceeded" in codes(r)
    assert r.checks["budget_ok"] is False and r.passed is False


def test_budget_sum_tamper_detected():
    known = known_places_for_city("西安")
    itin = build_itinerary()
    budget = compute_budget("西安", 3, PARTY, limit=9000, origin="北京", ticket_lines=collect_ticket_lines(itin, known))
    bad = copy.deepcopy(budget)
    bad["total"] += 1
    r, _ = run_verify(itin, budget=bad)
    assert "budget_sum" in codes(r)


def test_closed_day():
    it = build_itinerary()
    # 第 1 天换一个开放中的景点；第 3 天（周一）安排周一闭馆的陕历博
    d1_items = it["days_plan"][0]["items"]
    d1_items[0] = item("上午", "大明宫国家遗址公园", "09:00", 2.5, 60)
    d3_items = it["days_plan"][2]["items"]
    d3_items[-1] = item("晚上", "陕西历史博物馆", "09:00", 3.0, 0, indoor=True)
    # 时长：d3 = 3 + 2.5 + 3 = 8.5 ≤ 9
    r, _ = run_verify(it)
    assert "closed_day" in codes(r)
    assert r.checks["open_hours_ok"] is False


def test_open_hours_too_early_and_too_late():
    it = build_itinerary()
    it["days_plan"][2]["items"][0]["start_time"] = "07:30"  # 兵马俑 08:30 开门
    r, _ = run_verify(it)
    assert "open_hours" in codes(r)
    assert any("早于开门" in v["message"] for v in r.violations if v["code"] == "open_hours")

    it2 = build_itinerary()
    it2["days_plan"][0]["items"][0]["start_time"] = "16:00"  # 陕历博 18:00 闭馆，3h 到 19:00
    r2, _ = run_verify(it2)
    assert "open_hours" in codes(r2)
    assert any("晚于闭馆" in v["message"] for v in r2.violations if v["code"] == "open_hours")


def test_daily_hours_exceeded():
    it = build_itinerary()
    it["days_plan"][0]["items"][3]["duration_h"] = 4.5  # 3 + 2 + 4.5 = 9.5 > 9
    r, _ = run_verify(it)
    assert "daily_hours" in codes(r)
    assert r.checks["daily_hours_ok"] is False


def test_rain_rule_violation_and_rain_plan_missing():
    it = build_itinerary()
    weather = make_weather()
    weather["2026-12-20"]["is_rainy"] = False
    weather["2026-12-21"]["is_rainy"] = True  # 第 3 天全是室外/半室外
    r, _ = run_verify(it, weather=weather)
    assert "rain_rule" in codes(r)
    assert r.checks["weather_ok"] is False

    it2 = build_itinerary()
    it2["days_plan"][0]["rain_plan"] = ""
    r2, _ = run_verify(it2)
    assert "rain_plan_missing" in codes(r2)


def test_source_illegal_and_duplicate():
    it = build_itinerary()
    it["days_plan"][0]["items"].append({"slot": "晚上", "name": "凭空捏造的景点", "start_time": "20:00", "duration_h": 1.0, "ticket": 0})
    r, _ = run_verify(it)
    assert "source_illegal" in codes(r) and r.checks["source_ok"] is False

    it2 = build_itinerary()
    it2["days_plan"][1]["items"].append(item("下午", "西安城墙", "15:30", 1.0, 54))
    # 第 2 天 act = 2 + 1.5 + 2 + 1 = 6.5 ≤ 9
    r2, _ = run_verify(it2)
    assert "duplicate" in codes(r2) and r2.checks["no_duplicate_ok"] is False


def test_days_and_dates():
    it = build_itinerary()
    it["days_plan"].pop()
    r, _ = run_verify(it)
    assert "days_count" in codes(r) and r.checks["days_ok"] is False

    it2 = build_itinerary()
    it2["days_plan"][1]["date"] = "2026-12-22"
    r2, _ = run_verify(it2)
    assert "date_mismatch" in codes(r2)


def test_must_include_and_exclude():
    r, _ = run_verify(prefs={"must_include": ["大唐不夜城"]})
    assert r.passed is True
    r2, _ = run_verify(prefs={"must_include": ["华山"]})
    assert "must_include_missing" in codes(r2) and r2.checks["must_include_ok"] is False
    r3, _ = run_verify(prefs={"must_exclude": ["永兴坊"]})
    assert "must_exclude_violation" in codes(r3)
    # 本地库中不存在的关键词只给提示，不判违规
    r4, _ = run_verify(prefs={"must_include": ["海底捞"]})
    assert r4.passed is True and any(w["code"] == "must_include_unsupported" for w in r4.warnings)


def test_authoritative_prices():
    known = known_places_for_city("西安")
    it = {
        "days_plan": [{
            "date": "2026-12-19",
            "items": [
                {"slot": "上午", "name": "兵马俑", "duration_h": 3.0, "ticket": 999, "indoor": True},
                {"slot": "午餐", "name": "当地特色午餐", "duration_h": 1.0, "ticket": 50},
            ],
        }]
    }
    notes = apply_authoritative_prices(it, known)
    first = it["days_plan"][0]["items"][0]
    assert first["name"] == "秦始皇兵马俑博物馆"
    assert first["ticket"] == 120.0
    assert first["indoor"] is False
    assert notes
    lines = collect_ticket_lines(it, known)
    assert lines == [{"name": "秦始皇兵马俑博物馆", "price": 120.0}]


def test_soft_warnings_elderly():
    party = {"adults": 2, "children": 0, "elderly": 2}
    it = build_itinerary()
    it["days_plan"][2]["items"][3] = item("晚上", "华山", "09:00", 6.0, 160)
    # 仅构造软提示场景：华山下 tags 含"体力"、第 3 天 4 个景点（>3）→ elderly warnings
    r, _ = run_verify(it, limit=9000, party=party)
    # 华山 09:00 起 6h → 15:00，全天开放；第 3 天 3 + 2.5 + 6 = 11.5h > 9 会触发 daily_hours，这里只验证软提示存在
    assert any(w["code"] == "elderly_intensity" for w in r.warnings)
