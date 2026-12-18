"""约束校验器（规则校验，程序判定）+ 行程门票权威化。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date as _date
from typing import Any

from agent.dates import parse_time_hhmm, weekday_cn
from tools.attractions import parse_open_hours
from tools.budget import verify_budget_sum


@dataclass
class VerifyResult:
    passed: bool
    checks: dict[str, bool] = field(default_factory=dict)
    violations: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "checks": self.checks, "violations": self.violations, "warnings": self.warnings}


def _norm(s: str) -> str:
    return re.sub(r"[\s（）()·•\-—－]", "", str(s or ""))


def is_meal(item: dict[str, Any]) -> bool:
    slot = str(item.get("slot") or "")
    name = str(item.get("name") or "")
    if "餐" in slot:
        return True
    return name in ("午餐", "晚餐", "早餐", "午饭", "晚饭", "当地特色午餐", "当地特色晚餐")


def resolve_place(name: str, known_places: dict[str, dict[str, Any]]) -> str | None:
    """把模型输出的名称对齐到已知地点规范名；歧义或未知返回 None。"""
    if not name:
        return None
    if name in known_places:
        return name
    nn = _norm(name)
    if not nn:
        return None
    for k in known_places:
        if _norm(k) == nn:
            return k
    cands = [k for k in known_places if nn in _norm(k) or _norm(k) in nn]
    if len(cands) == 1:
        return cands[0]
    return None


def apply_authoritative_prices(itinerary: dict[str, Any], known_places: dict[str, dict[str, Any]]) -> list[str]:
    """将行程中的景点名对齐到规范名，并用本地库权威票价/室内外覆盖模型填写值。原地修改并返回修正说明。"""
    notes: list[str] = []
    for d in itinerary.get("days_plan") or []:
        for it in d.get("items") or []:
            if is_meal(it):
                continue
            raw = str(it.get("name") or "").strip()
            canon = resolve_place(raw, known_places)
            if not canon:
                continue
            place = known_places.get(canon) or {}
            if canon != raw:
                notes.append(f"名称规范化：「{raw}」→「{canon}」")
                it["name"] = canon
            if "ticket_price" in place:
                try:
                    old = float(it.get("ticket") or 0)
                except (TypeError, ValueError):
                    old = 0.0
                new = float(place["ticket_price"])
                if abs(old - new) > 1e-6:
                    notes.append(f"门票以本地库为准：「{canon}」{old:g} → {new:g} 元")
                it["ticket"] = new
            if place.get("indoor") in ("室内", "室外", "半室外"):
                it["indoor"] = place["indoor"] == "室内"
    return notes


def collect_ticket_lines(itinerary: dict[str, Any], known_places: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """按行程收集门票行（每人票价），用于预算计算。"""
    lines: list[dict[str, Any]] = []
    for d in itinerary.get("days_plan") or []:
        for it in d.get("items") or []:
            if is_meal(it):
                continue
            name = str(it.get("name") or "")
            canon = resolve_place(name, known_places)
            if canon and "ticket_price" in (known_places.get(canon) or {}):
                price = float(known_places[canon]["ticket_price"])
                lines.append({"name": canon, "price": price})
            else:
                try:
                    price = max(0.0, float(it.get("ticket") or 0))
                except (TypeError, ValueError):
                    price = 0.0
                lines.append({"name": name, "price": price})
    return lines


def _is_indoor(item: dict[str, Any], known_places: dict[str, dict[str, Any]]) -> bool:
    canon = resolve_place(str(item.get("name") or ""), known_places)
    if canon and (known_places.get(canon) or {}).get("indoor") in ("室内", "室外", "半室外"):
        return known_places[canon]["indoor"] == "室内"
    return bool(item.get("indoor"))


def _item_hours(it: dict[str, Any]) -> float:
    try:
        return float(it.get("duration_h") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def verify_itinerary(itinerary: dict[str, Any], ctx: dict[str, Any]) -> VerifyResult:
    """校验硬约束。

    ctx 需包含：days, start_date, known_places, weather(按日期), budget, daily_max_activity_h,
              preferences{must_include, must_exclude}, party, city, weather_unavailable_dates
    可在预算未计算时跳过 budget 检查（budget=None 时 budget_ok=True）。
    """
    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    checks: dict[str, bool] = {}
    known: dict[str, dict[str, Any]] = ctx.get("known_places") or {}
    days_plan: list[dict[str, Any]] = itinerary.get("days_plan") or []
    req_days = int(ctx.get("days") or len(days_plan))
    start = _date.fromisoformat(str(ctx["start_date"])[:10])
    expected_dates = [_date.fromordinal(start.toordinal() + i).isoformat() for i in range(req_days)]
    daily_limit = float(ctx.get("daily_max_activity_h") or 9.0)
    weather: dict[str, Any] = ctx.get("weather") or {}
    prefs = ctx.get("preferences") or {}

    def add_v(code: str, message: str, day_index: int | None = None, item: str | None = None, hint: str | None = None) -> None:
        v: dict[str, Any] = {"code": code, "message": message}
        if day_index is not None:
            v["day"] = day_index + 1
        if item:
            v["item"] = item
        if hint:
            v["hint"] = hint
        violations.append(v)

    # ---------------- 1. 天数与日期 ----------------
    days_ok = True
    if len(days_plan) != req_days:
        days_ok = False
        add_v("days_count", f"行程天数不符：要求 {req_days} 天（{expected_dates[0]} 至 {expected_dates[-1]}），days_plan 实际 {len(days_plan)} 天")
    for i, d in enumerate(days_plan[: req_days]):
        if str(d.get("date")) != expected_dates[i]:
            days_ok = False
            add_v("date_mismatch", f"第 {i + 1} 天日期为 {d.get('date')}，应为 {expected_dates[i]}", day_index=i)
    checks["days_ok"] = days_ok

    # ---------------- 2. 来源合法 / 重复 ----------------
    source_ok = True
    dup_ok = True
    seen: dict[str, int] = {}
    for i, d in enumerate(days_plan):
        for it in d.get("items") or []:
            if is_meal(it):
                continue
            raw = str(it.get("name") or "").strip()
            if not raw:
                source_ok = False
                add_v("source_illegal", f"第 {i + 1} 天存在空名称的行程项", day_index=i)
                continue
            canon = resolve_place(raw, known)
            key = canon or raw
            if not canon:
                source_ok = False
                add_v(
                    "source_illegal",
                    f"第 {i + 1} 天「{raw}」不在本地景点库或本次检索结果中（疑似幻觉景点或名称不规范）",
                    day_index=i, item=raw,
                    hint="只能使用 find_attractions / search_pois 返回的规范名称",
                )
            if key in seen:
                dup_ok = False
                add_v("duplicate", f"「{key}」重复出现：第 {seen[key]} 天与第 {i + 1} 天", day_index=i, item=key, hint="同一景点整趟行程只能安排一次")
            else:
                seen[key] = i + 1
    checks["source_ok"] = source_ok
    checks["no_duplicate_ok"] = dup_ok

    # ---------------- 3. 开放时间 ----------------
    open_ok = True
    for i, d in enumerate(days_plan):
        try:
            dt = _date.fromisoformat(str(d.get("date"))[:10])
        except ValueError:
            open_ok = False
            add_v("open_hours", f"第 {i + 1} 天日期无法解析：{d.get('date')}", day_index=i)
            continue
        for it in d.get("items") or []:
            if is_meal(it):
                continue
            raw = str(it.get("name") or "").strip()
            canon = resolve_place(raw, known)
            if not canon:
                continue
            place = known.get(canon) or {}
            oh = place.get("open_hours")
            if not oh:
                continue  # 高德 POI 无开放时间信息，跳过并记录提示
            info = parse_open_hours(oh)
            if dt.weekday() in info["closed_weekdays"]:
                open_ok = False
                add_v("closed_day", f"第 {i + 1} 天（{d.get('date')} {weekday_cn(dt)}）「{canon}」闭馆（{oh}），不能安排在这天", day_index=i, item=canon, hint="换到不闭馆的日期或改去其它景点")
                continue
            if info["all_day"] or not info["open"] or not info["close"]:
                continue
            st_txt = it.get("start_time")
            st = parse_time_hhmm(st_txt) if st_txt else None
            if st is None:
                warnings.append({"code": "no_start_time", "message": f"第 {i + 1} 天「{canon}」未提供 start_time，未校验开放时段（{oh}）"})
                continue
            op = parse_time_hhmm(info["open"])
            cl = 1440 if info["close"] == "24:00" else parse_time_hhmm(info["close"])
            if op is None or cl is None:
                continue
            en = st + int(round(_item_hours(it) * 60))
            if st < op:
                open_ok = False
                add_v("open_hours", f"第 {i + 1} 天「{canon}」计划 {st_txt} 开始，早于开门时间 {info['open']}（{oh}）", day_index=i, item=canon, hint=f"改为 {info['open']} 之后开始")
            elif en > cl:
                en_txt = f"{en // 60:02d}:{en % 60:02d}"
                open_ok = False
                add_v("open_hours", f"第 {i + 1} 天「{canon}」计划 {st_txt} 开始、时长 {_item_hours(it):g}h，到 {en_txt} 结束，晚于闭馆时间 {info['close']}（{oh}）", day_index=i, item=canon, hint=f"提前开始或缩短时长，确保 {info['close']} 前结束")
    checks["open_hours_ok"] = open_ok

    # ---------------- 4. 每日活动时长 ----------------
    daily_ok = True
    for i, d in enumerate(days_plan):
        act_items = [it for it in (d.get("items") or []) if not is_meal(it)]
        act_h = round(sum(_item_hours(it) for it in act_items), 2)
        if act_h > daily_limit + 1e-6:
            daily_ok = False
            add_v("daily_hours", f"第 {i + 1} 天（{d.get('date')}）活动时长 {act_h:g}h，超过上限 {daily_limit:g}h（景点：{'、'.join(str(it.get('name')) for it in act_items)}）", day_index=i, hint=f"删减或替换为更短时长的景点，使当天非用餐项时长之和 ≤ {daily_limit:g}h")
        if not act_items:
            daily_ok = False
            add_v("empty_day", f"第 {i + 1} 天（{d.get('date')}）没有安排任何景点", day_index=i)
    checks["daily_hours_ok"] = daily_ok

    # ---------------- 5. 雨天规则 ----------------
    rain_ok = True
    for i, d in enumerate(days_plan):
        dt_s = str(d.get("date"))
        rp = str(d.get("rain_plan") or "").strip()
        if not rp:
            rain_ok = False
            add_v("rain_plan_missing", f"第 {i + 1} 天（{dt_s}）缺少 rain_plan（雨天备选方案，每天都必须填写）", day_index=i, hint="写一个可替换的室内景点作为雨天备选")
        fc = weather.get(dt_s)
        if fc and fc.get("is_rainy"):
            items = [it for it in (d.get("items") or []) if not is_meal(it)]
            if not any(_is_indoor(it, known) for it in items):
                rain_ok = False
                add_v(
                    "rain_rule",
                    f"第 {i + 1} 天（{dt_s}）预报有雨（{fc.get('day_weather') or fc.get('night_weather')}），但当天没有安排任何室内景点（indoor=\"室内\"）",
                    day_index=i,
                    hint=f"当天至少安排 1 个本地库 indoor=\"室内\" 的景点，并在 rain_plan 中写明",
                )
    checks["weather_ok"] = rain_ok

    # ---------------- 6. 预算 ----------------
    budget_ok = True
    budget = ctx.get("budget")
    if budget is not None:
        if not verify_budget_sum(budget):
            budget_ok = False
            add_v("budget_sum", f"预算汇总校验失败：分项之和 {sum(budget.get('breakdown', {}).values()):.2f} ≠ 合计 {budget.get('total')}")
        if budget.get("limit") is not None and not budget.get("within_limit", True):
            budget_ok = False
            b = budget.get("breakdown", {})
            total, limit = float(budget["total"]), float(budget["limit"])
            base_cost = total - float(b.get("tickets", 0) or 0)
            structural = base_cost > limit + 1e-6
            msg = (
                f"预算超支：总花费 {total:.0f} 元 > 预算上限 {limit:.0f} 元（超出 {total - limit:.0f} 元）。"
                f"分项：往返大交通 {b.get('transport_roundtrip', 0):.0f}、住宿 {b.get('hotel', 0):.0f}、餐饮 {b.get('food', 0):.0f}、"
                f"市内交通 {b.get('local_transport', 0):.0f}、门票 {b.get('tickets', 0):.0f} 元"
            )
            if structural:
                msg += (
                    f"。注意：不含门票的基础花费已达 {base_cost:.0f} 元，超过预算上限 {limit:.0f} 元，"
                    f"即使全部选免费景点也无法满足，需提高预算、缩短天数或更换出发地/住宿标准"
                )
                hint = "结构性问题：基础花费已超预算上限，继续减门票无济于事；请保留当前最省方案并在 notes 说明"
            else:
                hint = "优先减少收费景点、改免费景点或降低住宿标准（overrides 仅在用户给定价格时可改）"
            add_v("budget_exceeded", msg, hint=hint)
    checks["budget_ok"] = budget_ok

    # ---------------- 7. 必去 / 排除 ----------------
    must_inc_ok = True
    must_inc_ok, w = _check_must_include(days_plan, known, prefs, ctx, add_v, warnings)
    must_exc_ok = _check_must_exclude(days_plan, prefs, add_v)
    checks["must_include_ok"] = must_inc_ok and must_exc_ok

    # ---------------- 8. 软性提示（不判违规） ----------------
    _soft_warnings(days_plan, known, prefs, ctx, warnings)

    passed = all(checks.values())
    return VerifyResult(passed=passed, checks=checks, violations=violations, warnings=warnings)


def _iter_attractions(days_plan: list[dict[str, Any]], known: dict[str, dict[str, Any]]):
    for i, d in enumerate(days_plan):
        for it in d.get("items") or []:
            if is_meal(it):
                continue
            raw = str(it.get("name") or "").strip()
            canon = resolve_place(raw, known)
            yield i, d, it, canon or raw, known.get(canon or "")


def _check_must_include(days_plan, known, prefs, ctx, add_v, warnings) -> tuple[bool, list]:
    ok = True
    kws = [str(k).strip() for k in (prefs.get("must_include") or []) if str(k).strip()]
    if not kws:
        return True, warnings
    from tools.attractions import find_attractions

    city = ctx.get("city")
    for kw in kws:
        placed = False
        for _, _, it, name, place in _iter_attractions(days_plan, known):
            hay = " ".join([name, str(it.get("name") or ""), (place or {}).get("category", ""), " ".join((place or {}).get("tags") or [])])
            if kw in hay:
                placed = True
                break
        if placed:
            continue
        # 本地库中是否存在可能的候选？
        cands = find_attractions(city, keyword=kw, limit=5)
        if not cands:
            warnings.append({"code": "must_include_unsupported", "message": f"必去偏好「{kw}」在本地景点库中没有匹配景点，无法强制安排（已忽略）"})
            continue
        ok = False
        names = "、".join(c["name"] for c in cands[:3])
        add_v("must_include_missing", f"用户必去偏好「{kw}」未出现在行程中（可安排：{names} 等）", hint=f"把含「{kw}」的景点排进行程")
    return ok, warnings


def _check_must_exclude(days_plan, prefs, add_v) -> bool:
    ok = True
    kws = [str(k).strip() for k in (prefs.get("must_exclude") or []) if str(k).strip()]
    if not kws:
        return True
    for i, d in enumerate(days_plan):
        for it in d.get("items") or []:
            if is_meal(it):
                continue
            nm = str(it.get("name") or "")
            for kw in kws:
                if kw and kw in nm:
                    ok = False
                    add_v("must_exclude_violation", f"第 {i + 1} 天安排了用户明确排除的「{kw}」（{nm}）", day_index=i, item=nm)
    return ok


def _soft_warnings(days_plan, known, prefs, ctx, warnings) -> None:
    party = ctx.get("party") or {}
    elderly = int(party.get("elderly") or 0)
    children = int(party.get("children") or 0)
    pace = prefs.get("pace")
    for i, d in enumerate(days_plan):
        atts = list(_iter_attractions([d], known))
        if elderly > 0:
            for _, _, it, name, place in atts:
                tags = (place or {}).get("tags") or []
                if "体力" in tags:
                    warnings.append({"code": "elderly_intensity", "message": f"第 {i + 1} 天安排了较耗体力的「{name}」，同行有老人请酌情调整"})
            if len(atts) > 3:
                warnings.append({"code": "elderly_pace", "message": f"第 {i + 1} 天安排了 {len(atts)} 个景点，同行有老人节奏偏紧"})
        elif pace == "relaxed":
            act_h = sum(_item_hours(it) for _, _, it, _, _ in atts)
            if act_h > 7.0:
                warnings.append({"code": "pace_relaxed", "message": f"第 {i + 1} 天活动时长 {act_h:g}h，与『不想太赶』的轻松节奏略有出入"})
            if len(atts) > 3:
                warnings.append({"code": "pace_relaxed", "message": f"第 {i + 1} 天安排了 {len(atts)} 个景点，与轻松节奏略有出入"})
        if children > 0:
            good = any(("亲子" in ((place or {}).get("tags") or [])) or ((place or {}).get("category") in ("主题乐园", "博物馆")) for _, _, _, _, place in atts)
            if not good and i == 0:
                warnings.append({"code": "children_tip", "message": "同行有儿童，行程中暂未看到明显的亲子向景点（亲子标签/乐园/博物馆）"})
        for _, _, it, name, place in atts:
            if (place or {}).get("booking_required"):
                warnings.append({"code": "booking_required", "message": f"「{name}」需提前预约，请出行前在官方渠道预约"})
    if ctx.get("weather_unavailable_dates"):
        warnings.append({"code": "weather_unavailable", "message": f"以下日期未获取天气预报（超出高德预报范围，未编造天气）：{'、'.join(ctx['weather_unavailable_dates'])}"})
