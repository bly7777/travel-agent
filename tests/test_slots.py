from agent.slots import (
    Slots,
    apply_defaults,
    build_clarify_question,
    finalize_slots,
    missing_slots,
    parse_cny,
    raw_to_slots,
    slots_to_context,
)


def test_parse_cny():
    assert parse_cny(3000) == 3000
    assert parse_cny("3000") == 3000
    assert parse_cny("¥2,500") == 2500
    assert parse_cny("3千") == 3000
    assert parse_cny("1.2万") == 12000
    assert parse_cny("三千") == 3000
    assert parse_cny("两千五") == 2500
    assert parse_cny("两千五百") == 2500
    assert parse_cny("五百元") == 500
    assert parse_cny(None) is None
    assert parse_cny("") is None


def test_raw_to_slots_and_finalize(base_date):
    raw = {
        "origin": "北京市", "destination": "西安市", "date_hint": "下周三", "days": 3,
        "party": {"adults": 2, "children": 0, "elderly": 0},
        "budget_limit": "两千五", "budget_unlimited": False, "transport_roundtrip": None,
        "preferences": {"pace": "relaxed", "tags": ["博物馆"], "must_include": ["陕西历史博物馆"], "must_exclude": [], "notes": "不想太赶"},
    }
    s = finalize_slots(raw_to_slots(raw), base_date)
    assert s.origin == "北京" and s.destination == "西安"
    assert s.start_date == "2026-12-23" and s.days == 3
    assert s.budget_limit == 2500
    assert s.preferences["pace"] == "relaxed" and s.preferences["must_include"] == ["陕西历史博物馆"]
    assert missing_slots(s) == []


def test_date_range_overrides_days(base_date):
    raw = {"origin": "北京", "destination": "西安", "date_hint": "这周五到周日", "days": 5, "budget_limit": 3000,
           "party": {"adults": 2, "children": 0, "elderly": 0}, "preferences": {}}
    s = finalize_slots(raw_to_slots(raw), base_date)
    assert s.start_date == "2026-12-18" and s.end_date == "2026-12-20" and s.days == 3


def test_missing_and_unsupported_city(base_date):
    raw = {"origin": None, "destination": "成都", "date_hint": "下周三", "days": None,
           "party": {"adults": 2, "children": 0, "elderly": 0}, "budget_limit": None, "preferences": {}}
    s = finalize_slots(raw_to_slots(raw), base_date)
    m = missing_slots(s)
    assert "destination" in m and "days" in m and "origin" in m and "budget" in m
    assert s.unsupported_city == "成都"
    q = build_clarify_question(s, m, 0)
    assert "成都" in q and "北京" in q
    assert "无法为「成都」排多约束行程" in q and "请换一个支持的目的地" in q
    # 目的地不支持时只提示换城市，不再带“还需要确认几项信息”及编号列表
    assert "还需要确认几项信息" not in q and "1." not in q and "预算" not in q


def test_unparseable_date_hint(base_date):
    raw = {"origin": "北京", "destination": "西安", "date_hint": "某个合适的日子", "days": 3,
           "party": {"adults": 1, "children": 0, "elderly": 0}, "budget_limit": 3000, "preferences": {}}
    s = finalize_slots(raw_to_slots(raw), base_date)
    # "合适" 中的 "日" 不应被误判；无法解析则为缺失
    assert s.start_date is None
    assert "start_date" in missing_slots(s)


def test_past_explicit_date_rejected(base_date):
    raw = {"origin": "北京", "destination": "西安", "date_hint": "2026-12-01", "days": 2,
           "party": {"adults": 1, "children": 0, "elderly": 0}, "budget_limit": 3000, "preferences": {}}
    s = finalize_slots(raw_to_slots(raw), base_date)
    assert s.start_date is None
    assert "start_date" in missing_slots(s)


def test_apply_defaults(base_date):
    raw = {"destination": "西安", "date_hint": None, "days": None, "party": None, "budget_limit": None, "preferences": {}}
    s = finalize_slots(raw_to_slots(raw), base_date)
    s = apply_defaults(s, base_date)
    assert s.start_date == "2026-12-19" and s.days == 3 and s.budget_limit == 3000
    assert any("默认明天" in d for d in s.declared_defaults)
    assert any("预算" in d for d in s.declared_defaults)
    assert any("出发地" in d for d in s.declared_defaults)
    ctx = slots_to_context(s, base_date, 9.0)
    assert ctx["dates"] == ["2026-12-19", "2026-12-20", "2026-12-21"]
    assert ctx["start_weekday"] == "周六" and ctx["end_date"] == "2026-12-21"
    assert ctx["_budget_defaulted"] is True


def test_budget_unlimited(base_date):
    raw = {"origin": "北京", "destination": "西安", "date_hint": "明天", "days": 2,
           "party": {"adults": 1, "children": 0, "elderly": 0}, "budget_limit": None, "budget_unlimited": True, "preferences": {}}
    s = finalize_slots(raw_to_slots(raw), base_date)
    assert missing_slots(s) == []
    ctx = slots_to_context(s, base_date, 9.0)
    assert ctx["budget_unlimited"] is True


def test_dot_date_hint_and_clarify_wording(base_date):
    raw = {"origin": None, "destination": "西安", "date_hint": "12.23出发", "days": 3,
           "party": {"adults": 2, "children": 0, "elderly": 0}, "budget_limit": 4500, "preferences": {}}
    s = finalize_slots(raw_to_slots(raw), base_date)
    assert s.start_date == "2026-12-23" and s.days == 3
    q1 = build_clarify_question(s, ["origin"], 1)
    assert "直接开始处理" in q1 and "按默认值处理" not in q1
    # 点号区间识别为 3 天
    raw2 = dict(raw, date_hint="12.23-12.25")
    s2 = finalize_slots(raw_to_slots(raw2), base_date)
    assert s2.start_date == "2026-12-23" and s2.end_date == "2026-12-25" and s2.days == 3


def test_infer_pace_from_text():
    from agent.slots import infer_pace_from_text

    assert infer_pace_from_text("行程排满一点，多安排几个景点") == "packed"
    assert infer_pace_from_text("怎么安排都行，就是想紧凑一点") == "packed"
    assert infer_pace_from_text("特种兵玩法") == "packed"
    assert infer_pace_from_text("行程少一点，别太赶") == "relaxed"
    assert infer_pace_from_text("悠闲一点，睡到自然醒") == "relaxed"
    assert infer_pace_from_text("别排太满，轻松点") == "relaxed"
    assert infer_pace_from_text("不要排满") == "relaxed"
    assert infer_pace_from_text("从北京出发去西安玩3天") is None
    assert infer_pace_from_text("") is None


def test_extract_slots_infers_pace_when_llm_returns_null(base_date):
    from agent.slots import extract_slots

    class L:
        def chat_json(self, messages, **kw):
            return {"json": {"origin": "北京", "destination": "西安", "date_hint": "12.23", "days": 3,
                             "party": {"adults": 2, "children": 0, "elderly": 0}, "budget_limit": 4500,
                             "preferences": {"pace": None, "tags": [], "must_include": [], "must_exclude": [], "notes": ""}}}

    s = extract_slots(L(), ["12.23从北京出发去西安玩3天，2个人，预算4500，行程少一点"], base_date)
    assert s.start_date == "2026-12-23" and s.preferences["pace"] == "relaxed"
    s2 = extract_slots(L(), ["12.23从北京出发去西安玩3天，2个人，预算4500，行程排满一点"], base_date)
    assert s2.preferences["pace"] == "packed"
