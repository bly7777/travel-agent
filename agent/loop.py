"""Agent 主循环：手写 ReAct（工具调用）+ 程序校验 + 违规反馈重排（Reflection）+ Trace。"""
from __future__ import annotations

import copy
import json
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Callable

from agent.config import Settings, get_settings
from agent.constraints import (
    apply_authoritative_prices,
    collect_ticket_lines,
    verify_itinerary,
)
from agent.dates import today as base_today
from agent.llm import BudgetExceeded, LLMClient, LLMError
from agent.prompts import SYSTEM_PROMPT, build_replan_prompt, build_task_prompt
from agent.render import render_itinerary_md
from agent.schema import TOOL_SCHEMAS, validate_args
from agent.slots import (
    Slots,
    apply_defaults,
    build_clarify_question,
    extract_slots,
    missing_slots,
    slots_to_context,
)
from tools import amap
from tools.attractions import find_attractions, library_record_to_place
from tools.budget import compute_budget


def _short(v: Any, n: int = 300) -> str:
    s = "" if v is None else str(v)
    s = s.replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


# 用户可选择“直接开始处理”：对追问中仍缺的槽位应用默认值并立即规划
USE_DEFAULTS_COMMANDS = {"直接开始处理", "直接开始", "直接处理", "开始处理", "按默认", "默认", "跳过"}


@dataclass
class AgentResult:
    status: str  # clarify | done | done_with_issues | error
    question: str | None = None
    itinerary: dict[str, Any] | None = None
    budget: dict[str, Any] | None = None
    checks: dict[str, bool] | None = None
    violations: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    answer: str = ""
    run_file: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    context: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class TravelAgent:
    """旅行规划 Agent。

    用法：
        agent = TravelAgent()
        r = agent.handle("下周三从北京出发去西安玩3天，两个人，预算3000，不想太赶")
        if r.status == "clarify": print(r.question)   # 继续 agent.handle(补充信息)
        else: print(r.answer)
    """

    def __init__(
        self,
        settings: Settings | None = None,
        llm: Any | None = None,
        mode: str | None = None,
        base_date: Any | None = None,
        on_event: Callable[[str, Any], None] | None = None,
        ablation: set[str] | list[str] | None = None,
    ):
        self.settings = settings or get_settings()
        self.llm = llm if llm is not None else LLMClient(self.settings)
        self.mode = (mode or self.settings.effective_amap_mode()).lower()
        self.base_date = base_date or base_today(self.settings.eval_base_date)
        self.on_event = on_event
        # 消融实验开关（仅评测用；默认全部关闭）：no_library / no_weather / no_verify / no_maps
        self.ablation: set[str] = set(ablation or [])

        self._utterances: list[str] = []
        self._clarify_round = 0
        self._completed = False
        self._last_slots: Slots | None = None
        self._trace: list[dict[str, Any]] = []
        self._known_places: dict[str, dict[str, Any]] = {}
        self._weather: dict[str, dict[str, Any]] = {}
        self._weather_unavailable: list[str] = []
        self._tool_stats = {"calls": 0, "ok": 0, "degraded": 0, "retried": 0}

    # ------------------------------------------------------------------
    def reset(self) -> None:
        self._utterances = []
        self._clarify_round = 0
        self._completed = False
        self._last_slots = None
        self._trace = []
        self._known_places = {}
        self._weather = {}
        self._weather_unavailable = []
        self._tool_stats = {"calls": 0, "ok": 0, "degraded": 0, "retried": 0}

    def _emit(self, kind: str, payload: Any) -> None:
        if self.on_event:
            try:
                self.on_event(kind, payload)
            except Exception:  # noqa: BLE001 - 回调异常不影响主流程
                pass

    def _add_trace(
        self,
        phase: str,
        tool: str,
        args: Any = "",
        result: Any = "",
        ok: bool = True,
        thought: str = "",
        latency_ms: int = 0,
        degraded: bool = False,
        error: str | None = None,
        retried: bool = False,
        tokens: dict[str, Any] | None = None,
        cost_cny: float | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "step": len(self._trace) + 1,
            "phase": phase,
            "thought": thought,
            "tool": tool,
            "args": _short(args, 400),
            "result": _short(result, 500),
            "latency_ms": int(latency_ms),
            "ok": bool(ok),
            "degraded": bool(degraded),
            "retried": bool(retried),
            "error": error,
            "model": model,
            "tokens": tokens,
            "cost_cny": cost_cny,
        }
        self._trace.append(entry)
        self._emit("trace", entry)
        return entry

    # ------------------------------------------------------------------
    def handle(self, user_text: str) -> AgentResult:
        text = (user_text or "").strip()
        if not text:
            return AgentResult(status="error", answer="请输入旅行需求，例如：『下周三从北京出发去西安玩3天，两个人，预算4500，不想太赶』。")
        # 用户选择“直接开始处理”：沿用上一轮已识别的槽位，对缺项应用默认值并立即规划（不再调用模型抽槽位）
        if text in USE_DEFAULTS_COMMANDS and self._last_slots is not None and not self._completed:
            return self.handle_use_defaults()
        if self._completed:
            self.reset()
        self._utterances.append(text)

        # 1) 槽位抽取（LLM）+ 程序化日期/城市/金额解析
        t0 = time.perf_counter()
        try:
            slots = extract_slots(self.llm, list(self._utterances), self.base_date)
        except BudgetExceeded as e:
            return self._error_result(str(e))
        except LLMError as e:
            return self._error_result(f"槽位抽取失败：{e}")
        self._last_slots = slots
        self._add_trace(
            phase="slot", tool="slot_extraction",
            args=" / ".join(u[-40:] for u in self._utterances[-3:]) or text,
            result=json.dumps({k: v for k, v in slots.to_dict().items() if k != "raw"}, ensure_ascii=False),
            latency_ms=round((time.perf_counter() - t0) * 1000), ok=True,
        )

        # 2) 澄清 / 默认值
        missing = missing_slots(slots)
        if missing:
            if self._clarify_round < 2:
                self._clarify_round += 1
                q = build_clarify_question(slots, missing, self._clarify_round - 1)
                return AgentResult(status="clarify", question=q, answer=q, trace=self._trace, context=slots.to_dict(), usage=self._usage_summary())
            if (not slots.destination) or slots.unsupported_city:
                q = build_clarify_question(slots, [k for k in missing if k == "destination"] or missing, 1)
                return AgentResult(status="clarify", question=q, answer=q, trace=self._trace, context=slots.to_dict(), usage=self._usage_summary())
            slots = apply_defaults(slots, self.base_date)
            # 追问两轮后：出发地/预算/日期/天数可按默认值处理并声明；目的地不可缺省
            if (not slots.destination) or slots.unsupported_city or not slots.start_date or not slots.days:
                q = build_clarify_question(slots, [k for k in missing if k == "destination"] or missing, 1)
                return AgentResult(status="clarify", question=q, answer=q, trace=self._trace, context=slots.to_dict(), usage=self._usage_summary())

        # 3) 进入 ReAct 规划
        return self._run_planning(self._build_ctx(slots), slots)

    def _available_tools(self) -> list[dict[str, Any]]:
        """按消融开关过滤可用工具（默认返回全部 7 个工具）。"""
        excluded: set[str] = set()
        if "no_library" in self.ablation:
            excluded.add("find_attractions")
        if "no_weather" in self.ablation:
            excluded.add("get_weather")
        if "no_maps" in self.ablation:
            excluded.update({"search_pois", "route"})
        return [t for t in TOOL_SCHEMAS if t["function"]["name"] not in excluded]

    def _system_prompt(self) -> str:
        if not self.ablation:
            return SYSTEM_PROMPT
        return SYSTEM_PROMPT + "\n\n【本次运行说明】部分工具不可用，请只使用本轮提供的工具；缺失的信息按常识合理估算，并在对应 note 中注明（如“估算”）。"

    def _build_ctx(self, slots: Slots) -> dict[str, Any]:
        ctx = slots_to_context(slots, self.base_date, self.settings.daily_max_activity_h)
        ctx["amap_mode"] = self.mode
        ctx["feasibility_warning"] = self._feasibility_warning(ctx)
        return ctx

    def handle_use_defaults(self) -> AgentResult:
        """用户选择“直接开始处理”：对追问中仍缺的槽位应用默认值并声明，然后直接进入规划。"""
        if self._completed or self._last_slots is None:
            q = "请先告诉我目的地、出发日期和天数（例如：下周三从北京出发去西安玩 3 天，2 个人，预算 4500）。"
            return AgentResult(status="clarify", question=q, answer=q, trace=self._trace, usage=self._usage_summary())
        slots = apply_defaults(copy.deepcopy(self._last_slots), self.base_date)
        if (not slots.destination) or slots.unsupported_city or not slots.start_date or not slots.days:
            missing = [k for k in missing_slots(slots) if k in ("destination", "start_date", "days")] or ["destination"]
            q = build_clarify_question(slots, missing, 0)
            return AgentResult(status="clarify", question=q, answer=q, trace=self._trace, context=slots.to_dict(), usage=self._usage_summary())
        self._add_trace(
            phase="slot", tool="use_defaults", args="直接开始处理",
            result=json.dumps(slots.declared_defaults or ["无需默认值，按已提供信息规划"], ensure_ascii=False), ok=True,
        )
        return self._run_planning(self._build_ctx(slots), slots)

    def _feasibility_warning(self, ctx: dict[str, Any]) -> str | None:
        """预算可行性预判：即使门票全免，基础花费（交通+住宿+餐饮+市内交通）是否已超预算上限。"""
        limit = None if ctx.get("budget_unlimited") else ctx.get("budget_limit")
        if limit is None:
            return None
        try:
            overrides: dict[str, float] = {}
            if ctx.get("transport_roundtrip") is not None:
                overrides["transport_roundtrip"] = float(ctx["transport_roundtrip"])
            b = compute_budget(
                city=ctx["city"], days=ctx["days"], party=ctx["party"], limit=float(limit),
                origin=ctx.get("origin"), overrides=overrides or None, ticket_lines=[],
            )
        except Exception:  # noqa: BLE001
            return None
        bd = b["breakdown"]
        base = float(bd["transport_roundtrip"]) + float(bd["hotel"]) + float(bd["food"]) + float(bd["local_transport"])
        if base <= float(limit) + 1e-6:
            return None
        return (
            f"按程序估算口径，即使所有景点门票全免，基础花费（往返大交通 {bd['transport_roundtrip']:.0f} 元 + 住宿 {bd['hotel']:.0f} 元 + "
            f"餐饮 {bd['food']:.0f} 元 + 市内交通 {bd['local_transport']:.0f} 元）约 {base:.0f} 元，已超过预算上限 {float(limit):.0f} 元。"
            "预算约束在现有条件下无法满足：请不要停下或只用文字解释，仍必须调用 submit_itinerary 提交你能做到的最优行程"
            "（全部选免费景点、保证来源合法/天数/开放时间/不重复/每日时长，并尽量保留必去项），在 notes 中说明超支原因；"
            "程序会把预算违规标注出来并输出该最佳版本。"
        )

    # ------------------------------------------------------------------
    def _run_planning(self, ctx: dict[str, Any], slots: Slots) -> AgentResult:
        tools = self._available_tools()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self._system_prompt()},
            {"role": "user", "content": build_task_prompt(ctx)},
        ]
        max_calls = int(self.settings.max_steps) + int(self.settings.max_replan) + 3
        llm_calls = 0
        replan_rounds = 0
        nudges = 0
        trunc_retries = 0
        final: dict[str, Any] | None = None
        self._emit("status", "开始规划：模型将自主选择工具收集天气、景点与路线信息…")

        while llm_calls < max_calls and final is None:
            phase = "plan" if replan_rounds == 0 else "replan"
            try:
                resp = self.llm.chat(messages, tools=tools, tool_choice="auto", temperature=0.2)
            except BudgetExceeded as e:
                return self._error_result(str(e), ctx)
            except LLMError as e:
                return self._error_result(f"模型调用失败：{e}", ctx)
            llm_calls += 1
            tcs = resp.get("tool_calls") or []
            usage = resp.get("usage") or {}
            tokens = {
                "prompt": usage.get("prompt_tokens"),
                "completion": usage.get("completion_tokens"),
                "cache_hit": usage.get("prompt_cache_hit_tokens"),
            }
            finish_reason = resp.get("finish_reason")
            truncated = finish_reason == "length"
            if tcs:
                llm_trace_result = "调用工具：" + "、".join(tc["name"] for tc in tcs)
            elif truncated:
                llm_trace_result = "(未调用工具：输出被输出长度上限截断 finish_reason=length)"
            else:
                llm_trace_result = "(未调用工具，仅返回文本)"
            self._add_trace(
                phase=phase, tool="LLM", thought=_short(resp.get("content"), 300),
                result=llm_trace_result,
                ok=True, latency_ms=resp.get("latency_ms") or 0, tokens=tokens,
                cost_cny=resp.get("cost_cny"), model=resp.get("model"),
            )
            if not tcs:
                messages.append({
                    "role": "assistant",
                    "content": resp.get("content") or ("（上一条回复因输出长度限制被截断，未产生内容）" if truncated else ""),
                })
                if truncated:
                    trunc_retries += 1
                    if trunc_retries >= 3:
                        return self._error_result(
                            "模型连续 3 次回复被输出长度限制截断（finish_reason=length），未能提交结构化行程。"
                            "请调高 .env 中的 LLM_MAX_TOKENS、简化需求或稍后重试。", ctx,
                        )
                    messages.append({
                        "role": "user",
                        "content": "你的上一条回复因输出长度限制被截断，未能产生有效工具调用。请立刻精简：不要再展开长篇分析，直接调用 submit_itinerary 提交行程"
                                   "（每条 note ≤ 20 字、notes ≤ 100 字，行程从简）；若约束无法同时满足（如预算明显不够），也提交能做到的最优方案并在 notes 说明原因，不要只输出文字。",
                    })
                else:
                    nudges += 1
                    if nudges >= 2:
                        return self._error_result("模型连续两次仅返回文本而未调用 submit_itinerary，无法得到结构化行程。", ctx)
                    messages.append({
                        "role": "user",
                        "content": "请不要只输出文字：信息齐备后必须调用 submit_itinerary 提交结构化行程；若约束无法同时满足（如预算明显不够），也要提交能做到的最优行程并在 notes 中说明，不得以纯文本代替提交。",
                    })
                continue

            messages.append({
                "role": "assistant",
                "content": resp.get("content") or "",
                "tool_calls": [
                    {"id": tc["id"], "type": "function", "function": {"name": tc["name"], "arguments": tc.get("arguments") or "{}"}}
                    for tc in tcs
                ],
            })

            for tc in tcs:
                name = tc.get("name") or ""
                tc_id = tc.get("id") or ""
                if final is not None:
                    messages.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": False, "error": "行程已处理完毕，此调用被忽略"}, ensure_ascii=False)})
                    continue
                parsed, err = self._parse_args(name, tc.get("arguments"))
                if err:
                    err_txt = f"参数校验失败：{err}"
                    self._add_trace(phase=phase, tool=name, args=_short(tc.get("arguments"), 200), result=err_txt, ok=False, error=err_txt)
                    messages.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": False, "error": f"参数校验失败：{err}。请修正参数后重试。"}, ensure_ascii=False)})
                    continue

                # ---- 终止工具：提交行程 → 程序校验 → 不通过则反馈重排 ----
                if name == "submit_itinerary":
                    itin = parsed.model_dump(by_alias=True)
                    outcome = self._evaluate_submission(itin, ctx)
                    self._add_trace(
                        phase="verify", tool="submit_itinerary",
                        args=f"days_plan={len(itin.get('days_plan') or [])} 天",
                        result=outcome["summary"] + (f"；程序修正：{_short('；'.join(outcome['fix_notes']), 160)}" if outcome.get("fix_notes") else ""),
                        ok=outcome["passed"], latency_ms=outcome["latency_ms"],
                        error=None if outcome["passed"] else "; ".join(v["message"] for v in outcome["violations"])[:300],
                    )
                    if outcome["passed"] or "no_verify" in self.ablation:
                        final = outcome
                        note_msg = "行程已通过全部程序校验" if outcome["passed"] else "本次运行关闭校验重排，直接采用首次提交的行程（违规项仅用于评测记录）"
                        messages.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": outcome["passed"], "message": note_msg}, ensure_ascii=False)})
                        continue
                    # 结构性超预算（不含门票的基础花费已超上限）：继续重排无意义，直接输出带标注的最佳版本
                    codes = {v.get("code") for v in outcome["violations"]}
                    _b = outcome.get("budget") or {}
                    _bd = _b.get("breakdown") or {}
                    base_cost = float(_b.get("total") or 0) - float(_bd.get("tickets") or 0)
                    structurally_infeasible = (
                        codes == {"budget_exceeded"} and _b.get("limit") is not None
                        and base_cost > float(_b["limit"]) + 1e-6
                    )
                    if structurally_infeasible:
                        final = outcome
                        messages.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps({
                            "ok": False,
                            "note": "预算约束在现有条件下结构性无法满足（不含门票的基础花费已超上限），程序将直接输出当前最佳版本并标注违规项，无需继续重排",
                            "violations": outcome["violations"],
                        }, ensure_ascii=False)})
                        continue
                    replan_rounds += 1
                    messages.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": False, "error": "程序校验未通过，请按后续消息逐条修复后重新调用 submit_itinerary 提交完整行程", "violations": outcome["violations"]}, ensure_ascii=False)})
                    if replan_rounds > int(self.settings.max_replan):
                        final = outcome  # 达到重排上限：输出带问题标注的最佳版本
                        continue
                    self._emit("status", f"校验未通过（{len(outcome['violations'])} 项违规），进入第 {replan_rounds} 轮重排…")
                    messages.append({
                        "role": "user",
                        "content": build_replan_prompt(outcome["violations"], outcome["itinerary"], list(self._known_places.keys()), replan_rounds, ctx["daily_max_activity_h"]),
                    })
                    continue

                # ---- 普通业务工具 ----
                result, meta = self._dispatch(name, parsed, ctx)
                self._add_trace(
                    phase=phase, tool=name, args=_short(parsed.model_dump_json(exclude_none=True), 300),
                    result=_short(json.dumps(result, ensure_ascii=False, default=str), 300),
                    ok=meta["ok"], degraded=meta["degraded"], latency_ms=meta["latency_ms"],
                    error=meta.get("error"), retried=meta.get("retried", False),
                )
                messages.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps(result, ensure_ascii=False, default=str)})

        if final is None:
            return self._error_result(f"达到步数上限（{max_calls} 次模型调用）仍未产出通过校验的行程。请简化需求或提高 MAX_STEPS 后重试。", ctx)
        return self._build_result(final, ctx, slots)

    # ------------------------------------------------------------------
    def _parse_args(self, name: str, raw: Any) -> tuple[Any, str | None]:
        if isinstance(raw, dict):
            args = raw
        else:
            s = "" if raw is None else str(raw).strip()
            if not s:
                args = {}
            else:
                try:
                    args = json.loads(s)
                except ValueError as e:
                    return None, f"参数不是合法 JSON（{e}）"
        return validate_args(name, args)

    def _dispatch(self, name: str, args: Any, ctx: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """执行工具：注册已知地点/天气，记录调用统计。"""
        meta: dict[str, Any] = {"ok": False, "degraded": False, "retried": False, "error": None, "latency_ms": 0}
        t0 = time.perf_counter()

        def run() -> dict[str, Any]:
            if name == "geocode":
                return amap.geocode(args.address, args.city, mode=self.mode)
            if name == "search_pois":
                return amap.search_pois(args.city, args.keyword, types=args.types, limit=args.limit, location=args.location, radius=args.radius, mode=self.mode)
            if name == "route":
                return amap.route(args.origin, args.destination, args.mode, city=args.city, cityd=args.cityd, mode_override=self.mode)
            if name == "get_weather":
                return amap.get_weather(args.city, args.dates, mode=self.mode)
            if name == "find_attractions":
                recs = find_attractions(
                    city=args.city, keyword=args.keyword, category=args.category,
                    max_price=args.max_price, tags=args.tags, indoor=args.indoor, limit=args.limit,
                )
                for r in recs:
                    self._known_places[r["name"]] = library_record_to_place(r)
                compact = [{
                    "name": r["name"], "category": r["category"], "ticket_price": r["ticket_price"],
                    "open_hours": r["open_hours"], "suggested_hours": r["suggested_hours"], "indoor": r["indoor"],
                    "area": r["area"], "tags": r["tags"], "lng": r["lng"], "lat": r["lat"],
                    "booking_required": r["booking_required"], "note": _short(r["note"], 80),
                } for r in recs[:25]]
                out: dict[str, Any] = {"ok": True, "count": len(compact), "city": r_city(args.city), "attractions": compact}
                if not compact:
                    out["hint"] = "本地景点库无匹配结果，请改用 search_pois 搜索，或放宽 keyword / tags / max_price 等筛选条件"
                return out
            if name == "calc_budget":
                overrides: dict[str, float] = {}
                for k in ("transport_roundtrip", "hotel_per_night", "food_per_person_day", "local_transport_per_person_day"):
                    v = getattr(args, k, None)
                    if v is not None:
                        overrides[k] = float(v)
                res = compute_budget(
                    city=args.city, days=args.days, party=args.party.model_dump(),
                    tickets_per_person=args.tickets_per_person, limit=args.limit,
                    origin=args.origin, overrides=overrides or None,
                )
                res["ok"] = True
                res["note"] = "以上金额由程序计算（分项之和 = 合计），可直接据此判断是否超预算"
                return res
            return {"ok": False, "error": f"未知工具：{name}"}

        try:
            result = run()
        except Exception as e:  # noqa: BLE001 - 瞬态异常自动重试一次
            meta["retried"] = True
            self._emit("status", f"工具 {name} 异常，正在重试一次：{e}")
            try:
                result = run()
            except Exception as e2:  # noqa: BLE001
                result = {"ok": False, "error": f"工具执行异常：{e2}", "degraded": True}

        meta["latency_ms"] = round((time.perf_counter() - t0) * 1000)
        meta["ok"] = bool(result.get("ok", True))
        meta["degraded"] = bool(result.get("degraded"))
        if not meta["ok"]:
            meta["error"] = str(result.get("error") or "工具返回失败")

        # 工具调用统计
        self._tool_stats["calls"] += 1
        if meta["ok"]:
            self._tool_stats["ok"] += 1
        if meta["degraded"]:
            self._tool_stats["degraded"] += 1
        if meta["retried"]:
            self._tool_stats["retried"] += 1

        # 注册工具返回的事实
        if name == "search_pois" and meta["ok"]:
            for p in result.get("pois") or []:
                if p.get("name"):
                    self._known_places[p["name"]] = {
                        "name": p["name"], "city": p.get("city") or ctx.get("city"),
                        "source": "amap:search_pois（高德 POI 检索）", "lng": p["lng"], "lat": p["lat"],
                        "category": p.get("category", ""), "area": p.get("area", ""), "address": p.get("address", ""),
                    }
        if name == "get_weather" and meta["ok"]:
            wanted = set()
            for d in args.dates:
                wanted.add(str(d)[:10])
            for d, fc in (result.get("forecasts") or {}).items():
                if d in wanted:
                    self._weather[d] = fc
            for d in result.get("unavailable_dates") or []:
                if d not in self._weather_unavailable:
                    self._weather_unavailable.append(d)
            # 回给模型的天气只保留请求日期，节省 token
            result = dict(result)
            result["forecasts"] = {d: fc for d, fc in (result.get("forecasts") or {}).items() if d in wanted}
            result["forecasts_requested_only"] = True
        return result, meta

    # ------------------------------------------------------------------
    def _evaluate_submission(self, itin: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        """程序权威化（门票/城市/人数/预算口径）→ 计算预算 → 约束校验。"""
        t0 = time.perf_counter()
        itin = json.loads(json.dumps(itin, ensure_ascii=False))
        itin["city"] = ctx["city"]
        itin["origin"] = ctx.get("origin")
        itin["start_date"] = ctx["start_date"]
        itin["days"] = ctx["days"]
        itin["party"] = ctx["party"]
        itin["budget_limit"] = None if ctx.get("budget_unlimited") else ctx.get("budget_limit")

        fix_notes = apply_authoritative_prices(itin, self._known_places)
        ticket_lines = collect_ticket_lines(itin, self._known_places)
        overrides: dict[str, float] = {}
        if ctx.get("transport_roundtrip") is not None:
            overrides["transport_roundtrip"] = float(ctx["transport_roundtrip"])
        limit = None if ctx.get("budget_unlimited") else ctx.get("budget_limit")
        budget = compute_budget(
            city=ctx["city"], days=ctx["days"], party=ctx["party"], limit=limit,
            origin=ctx.get("origin"), overrides=overrides or None, ticket_lines=ticket_lines,
        )
        vctx = {
            "days": ctx["days"], "start_date": ctx["start_date"], "known_places": self._known_places,
            "weather": self._weather, "budget": budget, "daily_max_activity_h": ctx["daily_max_activity_h"],
            "preferences": ctx.get("preferences") or {}, "party": ctx.get("party") or {},
            "city": ctx["city"], "weather_unavailable_dates": list(self._weather_unavailable),
        }
        vr = verify_itinerary(itin, vctx)
        self._decorate(itin, ctx)
        latency_ms = round((time.perf_counter() - t0) * 1000)
        summary = "校验通过" if vr.passed else f"校验未通过：{len(vr.violations)} 项违规（{sorted(set(v['code'] for v in vr.violations))}）"
        return {
            "passed": vr.passed, "itinerary": itin, "budget": budget, "checks": vr.checks,
            "violations": vr.violations, "warnings": vr.warnings, "summary": summary,
            "latency_ms": latency_ms, "fix_notes": fix_notes,
        }

    def _decorate(self, itin: dict[str, Any], ctx: dict[str, Any]) -> None:
        """用程序掌握的事实覆盖/补充行程展示字段（天气、信息来源引用）。"""
        for d in itin.get("days_plan") or []:
            dstr = str(d.get("date") or "")
            fc = self._weather.get(dstr)
            if fc:
                rain = "，有降水" if fc.get("is_rainy") else ""
                d["weather"] = f"{fc.get('day_weather')} {fc.get('night_temp')}~{fc.get('day_temp')}℃{rain}"
            else:
                d["weather"] = "未获取预报"
        cits: list[dict[str, Any]] = []
        seen: set[str] = set()
        from agent.constraints import is_meal, resolve_place
        from tools.foods import meal_food_names, meal_recommendation

        for d in itin.get("days_plan") or []:
            for it in d.get("items") or []:
                if is_meal(it):
                    # 早餐/午餐/晚餐：程序补充当地特色推荐（模型已写则不重复追加）
                    slot = str(it.get("slot") or "")
                    nm = str(it.get("name") or "")
                    existing = str(it.get("note") or "").strip()
                    rec = meal_recommendation(ctx.get("city"), slot, nm)
                    if rec:
                        known_foods = meal_food_names(ctx.get("city"), slot, nm)
                        if "本地特色推荐" not in existing and not any(f in existing for f in known_foods):
                            it["note"] = (existing + "；" + rec) if existing else rec
                    continue
                canon = resolve_place(str(it.get("name") or ""), self._known_places)
                if not canon or canon in seen:
                    continue
                seen.add(canon)
                p = self._known_places[canon]
                src = p.get("source") or ""
                cit: dict[str, Any] = {"name": canon, "source": src}
                if "ticket_price" in p:
                    cit["ticket_price"] = p["ticket_price"]
                if p.get("open_hours"):
                    cit["open_hours"] = p["open_hours"]
                if p.get("updated_at"):
                    cit["updated_at"] = p["updated_at"]
                cits.append(cit)
        itin["citations"] = cits

    # ------------------------------------------------------------------
    def _usage_summary(self) -> dict[str, Any]:
        log = getattr(self.llm, "usage_log", None) or []
        calls = len(log)
        prompt = sum(int(x.get("prompt_tokens") or 0) for x in log)
        completion = sum(int(x.get("completion_tokens") or 0) for x in log)
        hit = sum(int(x.get("cache_hit_tokens") or 0) for x in log)
        cost = round(sum(float(x.get("cost_cny") or 0) for x in log), 6)
        return {
            "llm_calls": calls, "prompt_tokens": prompt, "completion_tokens": completion,
            "cache_hit_tokens": hit, "cost_cny": cost,
            "tool_calls": self._tool_stats["calls"], "tool_ok": self._tool_stats["ok"],
            "tool_degraded": self._tool_stats["degraded"], "tool_retried": self._tool_stats["retried"],
            "cost_cap_cny": self.settings.run_budget_cny,
        }

    def _build_result(self, final: dict[str, Any], ctx: dict[str, Any], slots: Slots | None = None) -> AgentResult:
        status = "done" if final["passed"] else "done_with_issues"
        usage = self._usage_summary()
        answer = render_itinerary_md(
            final["itinerary"], final["budget"], final["checks"], final["violations"], final["warnings"], ctx=ctx,
        )
        res = AgentResult(
            status=status, itinerary=final["itinerary"], budget=final["budget"], checks=final["checks"],
            violations=final["violations"], warnings=final["warnings"], trace=self._trace,
            answer=answer, usage=usage, context=ctx,
        )
        res.run_file = self._save_run(res, final)
        self._completed = True
        self._emit("done", res)
        return res

    def _error_result(self, message: str, ctx: dict[str, Any] | None = None) -> AgentResult:
        self._completed = True
        res = AgentResult(
            status="error", answer=message + "\n（本次调用轨迹见 Trace，可直接展开查看）",
            trace=self._trace, usage=self._usage_summary(), context=ctx,
        )
        res.run_file = self._save_run(res, None)
        self._emit("done", res)
        return res

    def _save_run(self, res: AgentResult, final: dict[str, Any] | None) -> str | None:
        try:
            d = self.settings.runs_dir
            d.mkdir(parents=True, exist_ok=True)
            now = datetime.now()
            fname = f"run_{now.strftime('%Y%m%d-%H%M%S')}-{now.microsecond // 1000:03d}.json"
            payload = {
                "run_id": fname.replace(".json", ""),
                "timestamp": now.isoformat(timespec="seconds"),
                "status": res.status,
                "amap_mode": self.mode,
                "ablation": sorted(self.ablation),
                "base_date": self.base_date.isoformat(),
                "model": getattr(self.llm, "settings", None).llm_model if hasattr(self.llm, "settings") else None,
                "context": res.context,
                "itinerary": res.itinerary,
                "budget": res.budget,
                "checks": res.checks,
                "violations": res.violations,
                "warnings": res.warnings,
                "trace": res.trace,
                "usage": res.usage,
                "fix_notes": (final or {}).get("fix_notes") if final else None,
                "answer": res.answer,
            }
            if res.status == "clarify":
                payload["question"] = res.question
            path = d / fname
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            return str(path)
        except Exception:  # noqa: BLE001 - 落盘失败不影响主流程
            return None


def r_city(c: str | None) -> str:
    from tools.attractions import normalize_city

    return normalize_city(c)
