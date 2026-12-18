"""提示词：system（固定不变，利于前缀缓存）、槽位抽取、任务卡、重排提示。"""
from __future__ import annotations

import json
from typing import Any

from tools.budget import party_text
from tools.foods import foods_prompt_line

SYSTEM_PROMPT = """你是一位专业的旅行规划助手，采用「思考 → 调用工具 → 观察结果 → 再决策」的方式工作。你不能凭记忆编造景点、坐标、票价、开放时间或天气，所有事实必须来自工具返回结果。

## 可用工具
- geocode(address, city)：地名/地址 → 坐标（lng,lat）。
- search_pois(city, keyword, ...)：高德 POI 搜索，用于补充本地景点库之外的地点。
- route(origin, destination, mode)：计算两点间距离 distance_m 与耗时 duration_min；mode=walking / transit / driving。
- get_weather(city, dates)：查询天气实况与预报，返回 forecasts、is_rainy 与 unavailable_dates。
- find_attractions(city, ...)：本地景点库，返回权威门票 ticket_price、开放时间 open_hours、建议游玩时长 suggested_hours、室内外 indoor、片区 area、标签 tags、坐标 lng/lat、是否需预约 booking_required。
- calc_budget(...)：程序计算预算明细、合计与是否超支。
- submit_itinerary(...)：提交最终行程（终止工具）。

## 工作流程（按顺序执行）
1. 视需要调用 geocode 获取目的地城市中心坐标。
2. 调用 get_weather(city, dates=[行程每一天])，一次传入全部日期。
3. 调用 find_attractions(city, limit=20) 获取候选景点池（含票价、开放时间、建议时长、室内外、片区、标签）；再按偏好用 keyword / tags / max_price / indoor 等条件补充筛选；本地库不足或需要周边地点时用 search_pois 补充。
4. 用 calc_budget 检查预算：tickets_per_person 填计划中收费景点门票之和；若超预算，调整后再算。
5. 为相邻景点调用 route 获取交通耗时（默认 transit；直线很近、约 1.5 km 内可用 walking）。行程较长时可只调用关键的相邻段，其余按片区就近与合理经验估计。
6. 调用 submit_itinerary 提交结构化行程。

## 行程硬约束（程序会校验，违反会被退回重排）
1. 景点来源合法：每一天的每个景点/地点名称必须与 find_attractions 或 search_pois 返回的名称完全一致，不得写工具未返回的景点，不得凭记忆添加。午餐/晚餐可用 meal 描述（如"当地特色午餐"），不计入景点来源校验。
2. 天数与日期：days_plan 长度等于行程天数，date 从出发日起逐日连续（YYYY-MM-DD）。
3. 开放时间：open_hours 标注"周X闭馆"的景点不得安排在那一天；start_time 不得早于开门时间，start_time + duration_h 不得晚于闭馆时间。全天开放的景点无此限制。
4. 每日活动时长上限：一天中所有非用餐项（slot 不是"午餐"或"晚餐"）的 duration_h 之和不得超过上限（上限见任务卡；景点 duration_h 取 suggested_hours）。
5. 不重复：同一景点整趟行程只出现一次（包括不同天的重复）。
6. 雨天规则：get_weather 返回 is_rainy=true 的日期，当天必须至少安排 1 个 indoor="室内" 的本地库景点（半室外不算室内），并在 rain_plan 中写明雨天改去/优先去哪个室内景点；每一天（无论晴雨）都必须填写非空 rain_plan（雨天备选，建议写出可替换的室内景点名）。若天气超出预报范围（available=false 或日期在 unavailable_dates 中），不得编造天气：weather 写"未获取预报"，rain_plan 仍要给出室内备选。
7. 预算不超：预算由程序核算（往返大交通、住宿、餐饮、市内交通、门票），硬约束为 total ≤ 预算上限。若 calc_budget 显示超支，必须调整（改免费/低价景点、减少收费景点数量），不得假设住宿或餐饮为 0。
8. 结构完整：每天至少有 2 个景点（或 1 个全天景点，如华山、环球影城），包含上午与下午时段；用餐用 slot="午餐"/"晚餐"（duration_h 填 1.0）；晚上可安排夜景/街区，但不要把夜间免费街区算作收费景点。
9. 时间与交通合理：start_time 按时间顺序（如 09:00 上午景点 → 12:00 午餐 → 13:30 下午景点 → 18:00 晚餐 → 19:30 晚上项目），相邻活动之间留出交通时间；每项填 transport（从上一个地点到这里的 mode 与 minutes，来自 route 结果或合理估计）。
10. 尊重用户偏好：
   - 节奏 pace：relaxed（轻松）→ 每天 2–3 个景点、每日活动时长 6–7 小时以内、首个景点 09:00 后开始；moderate → 3–4 个；packed → 可 4–5 个（仍不超过每日上限）。
   - 同行老人（elderly>0）或提到"走不了太多路/不能太累"：避开 tags 含"体力"和需大量爬山的景点（如华山、八达岭长城），每天景点不超过 3 个。
   - 同行儿童（children>0）：优先"亲子"标签或乐园/博物馆/科技馆。
   - must_include 必须全部出现在行程里；must_exclude 不得出现。
   - 其他偏好（不想太赶、想看夜景、爱吃美食、下雨也要有地方去等）要在行程里体现。
11. 门票与室内标记：ticket 填 find_attractions 返回的 ticket_price（元/人）；indoor 仅当 indoor="室内" 时为 true。
12. 名称规范：使用工具返回的规范全称（如"秦始皇兵马俑博物馆"，不要简写"兵马俑"）。

## 失败处理
- 工具返回 ok=false 时，修正参数重试（如 geocode 换更完整地名）；仍失败则换替代方案并在 note 中说明。
- route 返回 source="estimate" 表示已降级为估算，可接受，在 note 中注明"交通耗时为估算"。
- get_weather 返回 available=false 或某日期无预报时照常规划，weather 写"未获取预报"。

## 输出要求
- 用简洁中文；调用工具前先用一句话写出你的思路（thought），再发起工具调用。思考和说明尽量简短，避免长篇分析。
- 信息齐备后必须调用 submit_itinerary 提交（不要用纯文本输出行程）。
- 若 submit_itinerary 返回 ok=false 与 violations，逐条修复（尽量小改，保留其余部分）后再次提交；最多 3 轮重排。
- 若约束无法同时满足（例如按估算预算明显不够、或用户要求的地点在时限内排不下）：不要停在分析或用纯文本拒绝，仍必须调用 submit_itinerary 提交你能做到的最优行程（优先保证景点来源合法、天数日期、开放时间、不重复、每日时长上限，其次尽量压低花费并保留必去项），把原因写在 notes 里（如"按程序估算基础花费约 X 元，超出预算 Y 元"）。程序会在结果中标注仍未满足的违规项并作为带问题标注的最佳版本输出。不得以纯文本代替提交。
- 保持简洁：每条 note ≤ 30 字，notes ≤ 150 字，不要重复列出工具已返回的全部字段；每次回复（含推理）尽量在 2000 tokens 内完成，避免输出被长度限制截断。
- 提交成功后，用 1–2 句话向用户总结要点即可。"""


SLOT_SYSTEM_PROMPT = """你是一个信息抽取器。请从「用户最新消息」（并结合「此前对话」）中抽取旅行规划槽位，只输出一个 JSON 对象。

字段说明：
- origin：出发城市；未提及为 null。如"从南京出发"→"南京"。
- destination：目的地城市；未提及为 null。
- date_hint：用户原话中表示出发日期或日期范围的表达，逐字保留（如"下周三"、"这周五到周日"、"12.23"、"12月23日"、"明天"）；未提及为 null。不要自己换算成具体日期。
- days：行程天数（整数）；未提及且无法从日期范围推断时为 null。
- party：{"adults": 成人, "children": 儿童, "elderly": 老人}，三者是相加关系（总人数 = adults + children + elderly）。
  例："两个人"→ adults 2；"带爸妈去"（说话人自己 + 爸妈）→ adults 1, elderly 2；"一家三口带孩子"→ adults 2, children 1。未提及为 null。
- budget_limit：总预算（数字，元）；"三千"→3000，"两千五"→2500；未提及为 null。
- budget_unlimited：用户明确说"预算不限/不差钱"→ true，否则 false。
- transport_roundtrip：用户明确给出往返大交通总费用（数字）时为该数值，否则 null。
- preferences：
  {"pace": "relaxed" | "moderate" | "packed" | null,
   "tags": [兴趣/偏好标签，如 博物馆、夜景、美食、自然、历史、亲子、拍照、文艺、演出],
   "must_include": [用户明确想去的景点名或关键词，如 "西湖"、"博物馆"、"故宫"],
   "must_exclude": [用户明确不想去/排除的内容],
   "notes": "其它偏好的原话摘要，如 不想太赶、爸妈走不了太多路、下雨也要有地方去、不吃辣"}
  pace 判断（识别口语化表达）：
   "行程排满/排满一点/多安排几个/多逛几个/紧凑/特种兵/逛个够/别浪费时间/尽量多玩"→"packed"；
   "少安排一点/行程少一点/少逛几个/轻松/悠闲/慢慢逛/别太赶/不想太累/睡到自然醒/别排太满/休闲"→"relaxed"；
   "适中/正常节奏/不紧不松"→"moderate"；未表达→null。若用户明确说"别太赶/轻松"，优先 relaxed。
- 若用户最新消息只是回答追问（例如只说了"西安"、"下周三"、"3000"），要结合此前对话补全所有已知槽位。
- 不要编造用户没提到的信息：未提到的字段用 null 或空数组。

只输出 JSON，格式示例：
{"origin": "南京", "destination": "杭州", "date_hint": "下周三", "days": 3, "party": {"adults": 2, "children": 0, "elderly": 0}, "budget_limit": 3000, "budget_unlimited": false, "transport_roundtrip": null, "preferences": {"pace": "relaxed", "tags": ["博物馆"], "must_include": ["西湖"], "must_exclude": [], "notes": "不想太赶，想去西湖和博物馆"}}"""


def build_task_prompt(ctx: dict[str, Any]) -> str:
    """把程序解析后的槽位整理为任务卡（user 消息）。"""
    prefs = ctx.get("preferences") or {}
    pace_cn = {"relaxed": "轻松（不想太赶）", "moderate": "适中", "packed": "紧凑"}.get(prefs.get("pace") or "", "未指定（按适中偏轻松处理）")
    if ctx.get("budget_unlimited"):
        budget_text = "不限（用户明确表示预算不限；仍请给出合理花费参考）"
    else:
        budget_text = f"{ctx.get('budget_limit')} 元（硬约束：程序核算总花费不得超过此数）"
        if ctx.get("_budget_defaulted"):
            budget_text += "【用户未提供预算，此为默认值，请在 notes 中注明】"
    dts = ctx.get("dates") or []
    end_date = dts[-1] if dts else ctx.get("start_date")
    lines = [
        f"今天是 {ctx.get('today')}（{ctx.get('today_weekday')}）。用户需求已由程序解析完毕，请直接按以下任务卡规划行程：",
        "",
        "【任务卡】",
        f"- 出发地：{ctx.get('origin') or '未提供（往返大交通按 0 计，请在 notes 中说明）'}",
        f"- 目的地：{ctx.get('city')}",
        f"- 出发日期：{ctx.get('start_date')}（{ctx.get('start_weekday')}）",
        f"- 行程天数：{ctx.get('days')} 天（{ctx.get('start_date')} 至 {end_date}）",
        f"- 同行人数：{party_text(ctx.get('party'))}（adults={ctx['party']['adults']}, children={ctx['party']['children']}, elderly={ctx['party']['elderly']}）",
        f"- 预算上限：{budget_text}",
        f"- 节奏偏好：{pace_cn}",
        f"- 兴趣标签：{'、'.join(prefs.get('tags') or []) or '无特别指定'}",
        f"- 必去（must_include，必须全部安排）：{'、'.join(prefs.get('must_include') or []) or '无'}",
        f"- 排除（must_exclude，不得安排）：{'、'.join(prefs.get('must_exclude') or []) or '无'}",
        f"- 其他说明：{prefs.get('notes') or '无'}",
        f"- 用户提供的往返大交通费用：{ctx.get('transport_roundtrip') if ctx.get('transport_roundtrip') is not None else '未提供（由程序估算）'}",
        f"- 当地特色美食参考（安排早餐/午餐/晚餐时在名称或 note 里写推荐菜品，程序也会自动补充推荐）：{foods_prompt_line(ctx.get('city')) or '暂无'}",
        "",
        f"硬约束提醒：每日非用餐活动时长之和 ≤ {ctx.get('daily_max_activity_h')} 小时；同一景点不得重复；雨天（is_rainy=true）当天至少 1 个室内景点；总花费不得超过预算上限。",
    ]
    if ctx.get("feasibility_warning"):
        lines += ["", "【可行性预警（程序预算核算）】", str(ctx["feasibility_warning"])]
    lines += ["", "请开始：先调用所需工具收集信息，再提交 submit_itinerary。"]
    return "\n".join(lines)


def build_replan_prompt(violations: list[dict[str, Any]], itinerary: dict[str, Any], known_names: list[str], round_no: int, daily_max_activity_h: float) -> str:
    bullets = []
    for i, v in enumerate(violations, 1):
        bullets.append(f"{i}. [{v.get('code')}] {v.get('message')}")
    names = "、".join(known_names[:60])
    itin_json = json.dumps(itinerary, ensure_ascii=False)
    return (
        f"程序校验了你提交的行程（第 {round_no} 轮重排），结果【未通过】。请逐条修复后重新调用 submit_itinerary 提交完整行程 JSON。\n\n"
        f"【违规项】\n" + "\n".join(bullets) + "\n\n"
        f"【你上一次提交的行程（程序已按本地库修正门票，保留其结构）】\n{itin_json}\n\n"
        "【修改要求】\n"
        "1. 逐条修复上述违规项；尽量保持其余部分不变，只改必要的天/项。\n"
        "2. 预算类：换免费或低价景点、删减低收益收费景点；不得假设住宿餐饮为 0。\n"
        "3. 开放时间/闭馆日类：换开放中的景点，或调整到不闭馆的日期。\n"
        f"4. 每日时长类：删减或替换为更短时长的景点，使每天非用餐项 duration_h 之和 ≤ {daily_max_activity_h} 小时。\n"
        "5. 雨天规则类：雨天当天至少安排 1 个 indoor=\"室内\" 的本地库景点，并在 rain_plan 写明；未获取预报的日期不强制室内但仍需写 rain_plan。\n"
        "6. 来源不合法类：只能使用下列已知地点名称（必须完全一致）：\n"
        f"   {names}\n"
        "7. 必须调用 submit_itinerary 提交修改后的完整行程（不是只提交改动部分）。"
    )
