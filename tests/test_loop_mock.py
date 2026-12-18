"""用脚本化 FakeLLM 验证 ReAct 主循环、参数校验、程序校验与重排回环（完全离线）。"""
import copy
import json
from datetime import date
from types import SimpleNamespace

from agent.loop import TravelAgent

BASE = date(2026, 12, 18)


def tc(call_id, name, args):
    return {"id": call_id, "name": name, "arguments": json.dumps(args, ensure_ascii=False)}


def llm_resp(tool_calls=None, content="", finish_reason=None):
    return {
        "content": content, "tool_calls": tool_calls or [],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30, "prompt_cache_hit_tokens": 60},
        "model": "fake-flash", "provider": "fake", "latency_ms": 3, "cost_cny": 0.001,
        "finish_reason": finish_reason or ("tool_calls" if tool_calls else "stop"),
    }


class FakeLLM:
    def __init__(self, json_script=None, chat_script=None):
        self._json = list(json_script or [])
        self._chat = list(chat_script or [])
        self.calls = 0
        self.usage_log = []
        self.settings = SimpleNamespace(llm_model="fake-flash")

    def chat(self, messages, **kwargs):
        self.calls += 1
        assert self._chat, "chat_script 已耗尽"
        self.last_messages = json.loads(json.dumps(messages, ensure_ascii=False))
        resp = self._chat.pop(0)
        assert messages and messages[0]["role"] == "system"
        assert messages[0]["content"].startswith("你是一位专业的旅行规划助手")
        self.usage_log.append({
            "calls": self.calls, "provider": "fake", "model": "fake-flash",
            "prompt_tokens": 120, "completion_tokens": 30, "cache_hit_tokens": 60,
            "cache_miss_tokens": 60, "cost_cny": 0.001, "latency_ms": 3,
        })
        return resp

    def chat_json(self, messages, **kwargs):
        self.calls += 1
        assert self._json, "json_script 已耗尽"
        return {"json": self._json.pop(0), "usage": {}, "model": "fake", "latency_ms": 1, "cost_cny": 0.0}


def item(slot, name, start, hours, ticket=0.0, indoor=False, frm="上一地点", minutes=20):
    return {
        "slot": slot, "name": name, "start_time": start, "duration_h": hours, "ticket": ticket,
        "indoor": indoor, "transport": {"mode": "地铁", "from": frm, "minutes": minutes},
    }


def meal(start="12:00"):
    return {"slot": "午餐", "name": "当地特色午餐", "start_time": start, "duration_h": 1.0, "ticket": 0.0}


def xian_3day_fixed():
    """2026-12-19（周六）至 12-21（周一），2 成人，预算 4250：总花费 4210 元，全部约束通过。"""
    return {
        "days_plan": [
            {"date": "2026-12-19", "rain_plan": "下午改为碑林博物馆（室内）", "items": [
                item("上午", "陕西历史博物馆", "09:00", 3.0, 0, True, "酒店", 25), meal(),
                item("下午", "西安城墙", "14:30", 2.0, 54, False, "陕西历史博物馆", 20),
                item("晚上", "永兴坊", "17:00", 1.5, 0, False, "西安城墙", 15),
            ]},
            {"date": "2026-12-20", "rain_plan": "上午西安博物院（室内），雨大时改碑林博物馆（室内）", "items": [
                item("上午", "西安博物院", "09:00", 2.0, 0, True, "酒店", 20), meal("11:30"),
                item("下午", "大雁塔", "13:30", 1.5, 40, False, "西安博物院", 25),
                item("晚上", "大唐不夜城", "19:00", 2.0, 0, False, "大雁塔", 10),
            ]},
            {"date": "2026-12-21", "rain_plan": "如遇雨，将下午华清宫换为陕西历史博物馆（室内）", "items": [
                item("上午", "秦始皇兵马俑博物馆", "09:00", 3.0, 120, False, "酒店", 70), meal("12:30"),
                item("下午", "华清宫", "13:30", 2.5, 120, False, "秦始皇兵马俑博物馆", 20),
                item("晚上", "钟鼓楼", "17:30", 1.0, 30, False, "华清宫", 50),
            ]},
        ],
    }


def xian_3day_failing():
    """在正确版本基础上第 2 天重复安排西安城墙：重复 + 超预算（4318 > 4250）。"""
    it = copy.deepcopy(xian_3day_fixed())
    it["days_plan"][1]["items"].append(item("下午", "西安城墙", "15:30", 2.0, 54, False, "大雁塔", 20))
    return it


SLOTS_FULL = {
    "origin": "北京", "destination": "西安", "date_hint": "明天", "days": 3,
    # 往返 2062 + 住宿 640 + 餐饮 600 + 市内交通 180 + 门票 728 = 4210；预算 4250 恰好不超
    "party": {"adults": 2, "children": 0, "elderly": 0}, "budget_limit": 4250,
    "budget_unlimited": False, "transport_roundtrip": None,
    "preferences": {"pace": "moderate", "tags": [], "must_include": [], "must_exclude": [], "notes": ""},
}


def make_agent(json_script, chat_script, **kw):
    llm = FakeLLM(json_script=json_script, chat_script=chat_script)
    events = []
    agent = TravelAgent(llm=llm, mode="mock", base_date=BASE, on_event=lambda k, p: events.append((k, p)), **kw)
    return agent, llm, events


def test_full_loop_with_validation_error_and_replan():
    dates = ["2026-12-19", "2026-12-20", "2026-12-21"]
    chat = [
        # 1) 参数不合法的 route 调用 → 应被 JSON 校验拦截并把错误回给模型
        llm_resp([tc("c1", "route", {"origin": "不是坐标", "destination": "108.94,34.25", "mode": "walking"})]),
        # 2) 正常收集信息：天气 + 本地景点库（一次并行两个工具调用）
        llm_resp([
            tc("c2", "get_weather", {"city": "西安", "dates": dates}),
            tc("c3", "find_attractions", {"city": "西安", "limit": 20}),
        ]),
        # 3) 提交有问题的行程（重复景点 + 超预算）
        llm_resp([tc("c4", "submit_itinerary", xian_3day_failing())]),
        # 4) 收到违规项后重排提交修复版本
        llm_resp([tc("c5", "submit_itinerary", xian_3day_fixed())]),
    ]
    agent, llm, events = make_agent([SLOTS_FULL], chat)
    r = agent.handle("明天从北京出发去西安玩3天，两个人，预算4250，不想太赶")

    assert r.status == "done", r.violations
    assert r.itinerary and r.budget and r.checks
    assert all(r.checks.values())
    assert r.budget["within_limit"] is True and r.budget["total"] == 4210.0
    assert r.budget["total"] == sum(r.budget["breakdown"].values())
    # 天气与引用来自由工具输出（程序回填）
    day2 = r.itinerary["days_plan"][1]
    assert "小雨" in day2["weather"] and "有降水" in day2["weather"]
    assert r.itinerary["days_plan"][0]["weather"].startswith("多云")
    cits = {c["name"]: c for c in r.itinerary["citations"]}
    assert "陕西历史博物馆" in cits and cits["陕西历史博物馆"]["source"] == "data/attractions.csv"
    assert cits["秦始皇兵马俑博物馆"]["ticket_price"] == 120.0
    # trace：参数校验失败 + 两次校验（一次失败一次通过）
    trace = r.trace
    route_entries = [t for t in trace if t["tool"] == "route"]
    assert route_entries and route_entries[0]["ok"] is False and "参数校验失败" in (route_entries[0]["error"] or "")
    verifies = [t for t in trace if t["tool"] == "submit_itinerary" and t["phase"] == "verify"]
    assert len(verifies) == 2 and verifies[0]["ok"] is False and verifies[1]["ok"] is True
    weather_entries = [t for t in trace if t["tool"] == "get_weather"]
    assert weather_entries and weather_entries[0]["ok"] is True
    assert any(t["phase"] == "replan" and t["tool"] == "LLM" for t in trace)
    # 脚本全部消费完
    assert llm._chat == [] and llm._json == []
    # 落盘与事件
    assert r.run_file and r.run_file.endswith(".json")
    assert any(k == "done" for k, _ in events)
    assert r.usage["tool_calls"] == 2 and r.usage["tool_ok"] == 2
    # 答案 Markdown 包含关键信息；展示文本不暴露内部文件路径，三餐附本地特色推荐
    assert "西安 3 天行程" in r.answer and "预算明细" in r.answer and "雨天备选" in r.answer
    assert "data/attractions.csv" not in r.answer and "本地景点库（人工整理）" in r.answer
    meals = [it for d in r.itinerary["days_plan"] for it in d["items"] if "餐" in it["slot"]]
    assert len(meals) == 3 and all("本地特色推荐" in (m.get("note") or "") for m in meals)
    assert any("羊肉泡馍" in (m.get("note") or "") for m in meals)


def test_clarify_then_continue_with_far_dates():
    st1 = {
        "origin": None, "destination": "西安", "date_hint": None, "days": 2,
        "party": {"adults": 1, "children": 0, "elderly": 0}, "budget_limit": 2500,
        "budget_unlimited": False, "transport_roundtrip": None,
        "preferences": {"pace": None, "tags": [], "must_include": [], "must_exclude": [], "notes": ""},
    }
    st2 = dict(st1, origin="北京", date_hint="下周三")
    itin_2d = {
        "days_plan": [
            {"date": "2026-12-23", "rain_plan": "改去碑林博物馆（室内）", "items": [
                item("上午", "陕西历史博物馆", "09:00", 3.0, 0, True, "酒店", 25), meal(),
                item("下午", "西安城墙", "14:00", 2.0, 54, False, "陕西历史博物馆", 20),
                item("晚上", "永兴坊", "17:00", 1.5, 0, False, "西安城墙", 15),
            ]},
            {"date": "2026-12-24", "rain_plan": "如遇雨，将华清宫换为碑林博物馆（室内）", "items": [
                item("上午", "秦始皇兵马俑博物馆", "09:00", 3.0, 120, False, "酒店", 70), meal("12:30"),
                item("下午", "华清宫", "13:30", 2.5, 120, False, "秦始皇兵马俑博物馆", 20),
                item("晚上", "钟鼓楼", "17:00", 1.0, 30, False, "华清宫", 50),
            ]},
        ],
    }
    chat = [
        llm_resp([
            tc("a", "get_weather", {"city": "西安", "dates": ["2026-12-23", "2026-12-24"]}),
            tc("b", "find_attractions", {"city": "西安", "limit": 20}),
        ]),
        llm_resp([tc("c", "submit_itinerary", itin_2d)]),
    ]
    agent, llm, _ = make_agent([st1, st2], chat)
    r1 = agent.handle("我想去西安玩2天，预算2500，但还没想好哪天走，也没说从哪出发")
    assert r1.status == "clarify"
    assert "出发日期" in r1.question and "从哪个城市出发" in r1.question
    assert llm.calls == 1  # 澄清由程序模板生成，没有额外调用模型

    r2 = agent.handle("从北京出发，下周三走")
    assert r2.status == "done", r2.violations
    assert r2.itinerary["start_date"] == "2026-12-23" and r2.itinerary["days"] == 2
    # 12-23/12-24 超出 mock 天气 4 天预报范围：不编造，标注未获取预报 + 提示
    assert r2.itinerary["days_plan"][0]["weather"] == "未获取预报"
    assert any(w["code"] == "weather_unavailable" for w in r2.warnings)
    assert r2.budget["total"] <= 2500 and r2.budget["within_limit"] is True
    assert all(r2.checks.values())
    weather_trace = [t for t in r2.trace if t["tool"] == "get_weather"][0]
    assert weather_trace["ok"] is True


def test_defaults_after_two_clarify_rounds():
    partial = {
        "origin": None, "destination": "西安", "date_hint": None, "days": 2,
        "party": {"adults": 1, "children": 0, "elderly": 0}, "budget_limit": None,
        "budget_unlimited": False, "preferences": {},
    }
    # 规划阶段模型两次只回文本不提交 → 以 error 结束，用于观察已进入规划（不再是 clarify）
    chat = [llm_resp([], "好的，我来看看"), llm_resp([], "稍等")]
    agent, llm, _ = make_agent([partial, partial, partial], chat)
    r1 = agent.handle("想去西安玩两天")
    r2 = agent.handle("就这些")
    assert r1.status == "clarify" and r2.status == "clarify"
    r3 = agent.handle("真的就这些了")
    assert r3.status == "error"
    assert r3.context and r3.context["start_date"] == "2026-12-19" and r3.context["budget_limit"] == 3000
    declared = "；".join(r3.context["declared_defaults"])
    assert "默认明天" in declared and "默认按 3000 元" in declared and "出发地" in declared
    # 已发出工具提示（nudge）：第二次空回复前有一次提醒
    assert "连续两次仅返回文本" in r3.answer


def test_truncated_response_gets_targeted_retry():
    """模型回复被输出长度截断（finish_reason=length）时应给出针对性的精简提示并继续，而不是直接失败。"""
    dates = ["2026-12-19", "2026-12-20", "2026-12-21"]
    chat = [
        llm_resp([], content="", finish_reason="length"),
        llm_resp([
            tc("t1", "get_weather", {"city": "西安", "dates": dates}),
            tc("t2", "find_attractions", {"city": "西安", "limit": 20}),
        ]),
        llm_resp([tc("t3", "submit_itinerary", xian_3day_fixed())]),
    ]
    agent, llm, _ = make_agent([SLOTS_FULL], chat)
    r = agent.handle("明天从北京出发去西安玩3天，两个人，预算4250，不想太赶")
    assert r.status == "done", r.violations
    llm_traces = [t for t in r.trace if t["tool"] == "LLM"]
    assert llm_traces[0]["ok"] is True and "截断" in llm_traces[0]["result"]
    # 第二次请求里应带上针对截断的精简提示（而不是笼统提示）
    nudge = [m for m in llm.last_messages if m["role"] == "user" and "输出长度限制被截断" in (m.get("content") or "")]
    assert nudge, "未发送截断后的针对性提示"
    assert llm._chat == []


def cheap_infeasible_itinerary():
    """2026-12-19 至 12-21，2 成人，预算 3000：全部约束仅预算一项违规，且属结构性超预算（基础花费 3482 > 3000）。"""
    return {
        "days_plan": [
            {"date": "2026-12-19", "rain_plan": "改去碑林博物馆（室内）", "items": [
                item("上午", "陕西历史博物馆", "09:00", 3.0, 0, True, "酒店", 25), meal(),
                item("晚上", "永兴坊", "17:00", 1.5, 0, False, "酒店", 20),
            ]},
            {"date": "2026-12-20", "rain_plan": "上午西安博物院（室内），雨大时改碑林博物馆（室内）", "items": [
                item("上午", "西安博物院", "09:00", 2.0, 0, True, "酒店", 20), meal("11:30"),
                item("下午", "大雁塔", "14:00", 1.5, 40, False, "西安博物院", 25),
                item("晚上", "大唐不夜城", "19:00", 2.0, 0, False, "大雁塔", 10),
            ]},
            {"date": "2026-12-21", "rain_plan": "如遇雨，改去碑林博物馆（室内）", "items": [
                item("上午", "大明宫国家遗址公园", "09:00", 2.5, 60, False, "酒店", 20), meal("12:00"),
                item("下午", "回民街", "14:00", 1.5, 0, False, "大明宫国家遗址公园", 25),
                item("晚上", "钟鼓楼", "17:00", 1.0, 30, False, "回民街", 10),
            ]},
        ],
    }


def test_structurally_infeasible_budget_returns_best_effort_without_replan():
    """预算上限低于基础花费时：不再做无意义重排，直接输出带违规标注的最佳版本并给出可行性预警。"""
    slots = dict(SLOTS_FULL, budget_limit=3000)
    dates = ["2026-12-19", "2026-12-20", "2026-12-21"]
    chat = [
        llm_resp([
            tc("u1", "get_weather", {"city": "西安", "dates": dates}),
            tc("u2", "find_attractions", {"city": "西安", "limit": 20}),
        ]),
        llm_resp([tc("u3", "submit_itinerary", cheap_infeasible_itinerary())]),
    ]
    agent, llm, _ = make_agent([slots], chat)
    r = agent.handle("明天从北京出发去西安玩3天，两个人，预算3000")
    assert r.status == "done_with_issues"
    assert r.checks and r.checks["budget_ok"] is False
    assert all(v for k, v in r.checks.items() if k != "budget_ok")
    assert len(r.violations) == 1 and r.violations[0]["code"] == "budget_exceeded"
    assert "基础花费" in r.violations[0]["message"] and "即使全部选免费景点也无法满足" in r.violations[0]["message"]
    assert r.budget["total"] == 3742.0 and r.budget["limit"] == 3000.0
    # 任务卡的可行性预警 + 只调用了一次 submit（没有进入额外重排）
    assert r.context and "基础花费" in (r.context.get("feasibility_warning") or "")
    verifies = [t for t in r.trace if t["phase"] == "verify"]
    assert len(verifies) == 1 and verifies[0]["ok"] is False
    assert llm._chat == [] and llm.calls == 3  # slot 1 次 + chat 2 次
    # 提示词里带上了可行性预警
    task_msg = [m for m in llm.last_messages if m["role"] == "user"][0]["content"]
    assert "可行性预警" in task_msg and "基础花费" in task_msg
    assert "未通过的违规项" in r.answer and "超出预算" in r.answer


def test_use_defaults_button_flow_skips_reextraction():
    """追问后用户点“也可以直接开始处理”：沿用已识别槽位 + 默认值（明天/无出发地），不再重新抽槽位。"""
    partial = {
        "origin": None, "destination": "西安", "date_hint": None, "days": 3,
        "party": {"adults": 2, "children": 0, "elderly": 0}, "budget_limit": 4250,
        "budget_unlimited": False, "transport_roundtrip": None,
        "preferences": {"pace": "moderate", "tags": [], "must_include": [], "must_exclude": [], "notes": ""},
    }
    dates = ["2026-12-19", "2026-12-20", "2026-12-21"]
    chat = [
        llm_resp([
            tc("v1", "get_weather", {"city": "西安", "dates": dates}),
            tc("v2", "find_attractions", {"city": "西安", "limit": 20}),
        ]),
        llm_resp([tc("v3", "submit_itinerary", xian_3day_fixed())]),
    ]
    agent, llm, _ = make_agent([partial], chat)
    r1 = agent.handle("想去西安玩3天，2个人，预算4250")
    assert r1.status == "clarify" and "出发日期" in r1.question
    assert llm._json == []  # 槽位只抽取一次

    r2 = agent.handle("直接开始处理")
    assert r2.status == "done", r2.violations
    assert r2.itinerary["start_date"] == "2026-12-19" and r2.itinerary["days"] == 3
    declared = "；".join(r2.context["declared_defaults"])
    assert "默认明天" in declared and ("出发地" in declared or "未提供出发地" in declared)
    assert r2.budget["breakdown"]["transport_roundtrip"] == 0.0
    assert all(r2.checks.values())
    # 默认声明也在展示文本里可见
    assert "默认假设声明" in r2.answer
    # trace 记录了“直接处理”这一步，且槽位只抽取了一次（1 次抽槽位 + 2 次规划模型调用）
    assert any(t["tool"] == "use_defaults" for t in r2.trace)
    assert llm.calls == 3 and llm._json == []
