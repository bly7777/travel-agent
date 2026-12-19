"""需求理解与槽位管理：LLM 抽取槽位 → 程序解析相对日期 / 金额 / 校验缺失。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from agent.dates import parse_date_range, weekday_cn
from agent.prompts import SLOT_SYSTEM_PROMPT
from tools.attractions import normalize_city, supported_cities

REQUIRED_LABELS = {
    "destination": "目的地城市",
    "start_date": "出发日期",
    "days": "行程天数",
    "origin": "出发城市",
    "budget": "预算上限",
}

MAX_DAYS = 15
DEFAULT_BUDGET = 3000.0
DEFAULT_DAYS = 3


@dataclass
class Slots:
    origin: str | None = None
    destination: str | None = None
    date_hint: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    days: int | None = None
    party: dict[str, int] = field(default_factory=lambda: {"adults": 1, "children": 0, "elderly": 0})
    budget_limit: float | None = None
    budget_unlimited: bool = False
    transport_roundtrip: float | None = None
    preferences: dict[str, Any] = field(default_factory=lambda: {"pace": None, "tags": [], "must_include": [], "must_exclude": [], "notes": ""})
    declared_defaults: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    unsupported_city: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin": self.origin, "destination": self.destination, "date_hint": self.date_hint,
            "start_date": self.start_date, "end_date": self.end_date, "days": self.days,
            "party": self.party, "budget_limit": self.budget_limit, "budget_unlimited": self.budget_unlimited,
            "transport_roundtrip": self.transport_roundtrip, "preferences": self.preferences,
            "declared_defaults": self.declared_defaults, "unsupported_city": self.unsupported_city,
        }


# --------------------------------------------------------------------------
# 金额解析
# --------------------------------------------------------------------------
_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000}


def _cn_section(s: str) -> float:
    total = 0.0
    number = 0
    last_unit = 0
    for ch in s:
        if ch in _CN_DIGIT:
            number = _CN_DIGIT[ch]
        elif ch in _CN_UNIT:
            unit = _CN_UNIT[ch]
            if number == 0:
                number = 1
            total += number * unit
            number = 0
            last_unit = unit
        else:
            return 0.0
    if number:
        # 口语简写："两千五" = 2500（末尾数字承接上一单位的下一位）
        if last_unit >= 100:
            total += number * (last_unit // 10)
        else:
            total += number
    return total


def _cn_to_num(s: str) -> float | None:
    s = s.strip()
    if not s:
        return None
    if "万" in s:
        a, b = s.split("万", 1)
        head = _cn_section(a) if a else 1.0
        tail = _cn_section(b) if b else 0.0
        if head <= 0:
            return None
        return head * 10000 + tail
    v = _cn_section(s)
    return v if v > 0 else None


def parse_cny(v: Any) -> float | None:
    """解析金额：3000 / '3000' / '3千' / '1.2万' / '两千五' / '¥2,500'。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if v >= 0 else None
    t = str(v).strip()
    if not t:
        return None
    t = re.sub(r"[¥￥元块钱预算约大概左右\s,，]", "", t)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(千|k|K|万|w|W)?", t)
    if m:
        num = float(m.group(1))
        unit = (m.group(2) or "").lower()
        mult = {"千": 1000, "k": 1000, "万": 10000, "w": 10000}.get(unit, 1)
        return num * mult
    if re.fullmatch(r"[零一二两三四五六七八九十百千万]+", t):
        return _cn_to_num(t)
    m2 = re.search(r"(\d+(?:\.\d+)?)", t)
    if m2:
        return float(m2.group(1))
    return None


# --------------------------------------------------------------------------
# 槽位抽取
# --------------------------------------------------------------------------
def _as_str(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() in ("null", "none", "未知", "未提及", "未提供"):
        return None
    return s


def _as_list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        parts = re.split(r"[、,，;；/]+", v)
        return [p.strip() for p in parts if p.strip()]
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return []


def _norm_party(v: Any) -> dict[str, int] | None:
    if not isinstance(v, dict):
        return None
    try:
        adults = int(v.get("adults") or 0)
        children = int(v.get("children") or 0)
        elderly = int(v.get("elderly") or 0)
    except (TypeError, ValueError):
        return None
    if adults < 0 or children < 0 or elderly < 0:
        return None
    if adults + children + elderly <= 0:
        return None
    return {"adults": adults, "children": children, "elderly": elderly}


def raw_to_slots(raw: dict[str, Any]) -> Slots:
    """把 LLM 抽取的 JSON 转为原始 Slots（尚未做程序化日期/城市解析）。"""
    s = Slots(raw=raw)
    s.origin = _as_str(raw.get("origin"))
    s.destination = _as_str(raw.get("destination"))
    s.date_hint = _as_str(raw.get("date_hint"))
    d = raw.get("days")
    try:
        s.days = int(d) if d is not None and str(d).strip() not in ("", "null", "None") else None
    except (TypeError, ValueError):
        s.days = None
    s.party = _norm_party(raw.get("party")) or {"adults": 1, "children": 0, "elderly": 0}
    if _norm_party(raw.get("party")) is None:
        s.party["_defaulted"] = 1  # type: ignore[assignment]
    s.budget_limit = parse_cny(raw.get("budget_limit"))
    s.budget_unlimited = bool(raw.get("budget_unlimited"))
    s.transport_roundtrip = parse_cny(raw.get("transport_roundtrip"))
    prefs = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
    pace = _as_str(prefs.get("pace"))
    if pace not in ("relaxed", "moderate", "packed"):
        pace = None
    s.preferences = {
        "pace": pace,
        "tags": _as_list(prefs.get("tags")),
        "must_include": _as_list(prefs.get("must_include")),
        "must_exclude": _as_list(prefs.get("must_exclude")),
        "notes": _as_str(prefs.get("notes")) or "",
    }
    return s


_PACE_RELAXED = (
    "少一点", "少点", "少排", "少安排", "少逛", "别太满", "不要太满", "别排太满", "不要排太满",
    "不要排满", "别排满", "不要排得太满", "别排得太满", "不想排满", "排少一点", "轻松", "悠闲",
    "慢慢", "别太赶", "不要太赶", "不想太赶", "别太累", "不要太累", "不想太累", "睡到自然醒",
    "休闲", "松散", "宽松",
)
_PACE_PACKED_RE = re.compile(
    r"(?<![别不没勿])(?:排满|排得太满|紧凑|特种兵|多安排|多逛|多玩|多去几个|逛个够|尽量多|别浪费时间|塞满|满满当当)"
)


def infer_pace_from_text(text: str | None) -> str | None:
    """从用户原话推断节奏（作为 LLM 抽取 pace 为空时的程序兜底）。

    支持口语化表达：'行程排满/紧凑/多安排几个/特种兵' → packed；'少一点/少安排/悠闲/别太赶/轻松' → relaxed。
    """
    if not text:
        return None
    t = str(text)
    has_relaxed = any(k in t for k in _PACE_RELAXED)
    has_packed = bool(_PACE_PACKED_RE.search(t))
    if has_relaxed:
        return "relaxed"  # 明确出现"别太赶/轻松/少一点"等，优先轻松
    if has_packed:
        return "packed"
    return None


def extract_slots(llm: Any, history_lines: list[str], base: date) -> Slots:
    """调用 LLM 抽取槽位（结合此前对话），再用程序解析日期/城市。"""
    convo = "\n".join(f"- {line}" for line in history_lines) if history_lines else "（无）"
    user_msg = (
        f"【此前对话】\n{convo}\n\n"
        f"【用户最新消息】\n{history_lines[-1] if history_lines else ''}\n\n"
        "请抽取槽位并只输出 JSON 对象。"
    )
    messages = [
        {"role": "system", "content": SLOT_SYSTEM_PROMPT},
        {"role": "user", "content": user_msg},
    ]
    resp = llm.chat_json(messages, max_tokens=800)
    raw = resp.get("json") or {}
    slots = raw_to_slots(raw)
    slots = finalize_slots(slots, base)
    if slots.preferences.get("pace") is None:
        inferred = infer_pace_from_text(history_lines[-1] if history_lines else "")
        if inferred:
            slots.preferences["pace"] = inferred
    return slots


def finalize_slots(raw_slots: Slots, base: date) -> Slots:
    """程序化解析：相对日期换算、城市规范化、区间→天数、合理性检查。"""
    s = raw_slots
    s.declared_defaults = []
    # 城市
    if s.destination:
        s.destination = normalize_city(s.destination)
    if s.origin:
        s.origin = normalize_city(s.origin)
    supported = supported_cities()
    s.unsupported_city = None
    if s.destination and supported and s.destination not in supported:
        # 尝试一次包含匹配（如 "西安市" 已被 normalize；"西安周边" → 西安）
        hit = [c for c in supported if c in s.destination]
        if len(hit) == 1:
            s.destination = hit[0]
        else:
            s.unsupported_city = s.destination

    # 日期范围 / 出发日期
    start, end = parse_date_range(s.date_hint, base) if s.date_hint else (None, None)
    s.start_date = start.isoformat() if start else None
    s.end_date = end.isoformat() if end else None

    # 天数的确定优先级：日期区间 > 显式天数
    range_days = (end - start).days + 1 if (start and end) else None
    if range_days is not None:
        if range_days < 1:
            s.end_date = None
            range_days = None
        elif s.days and s.days != range_days:
            s.days = range_days  # 区间优先，覆盖模型推断的天数
        else:
            s.days = range_days
    if s.days is not None and s.days > MAX_DAYS:
        s.days = None

    # 过去日期：仅当给了明确日期（非相对表达）且已过去时清空，要求重新给
    if start and start < base and not re.search(r"今天|明天|后天|下周|下下周|这周|本周|周[一二三四五六日天]|星期|礼拜|\d+\s*天后", s.date_hint or ""):
        # 月日表达已经由 resolve_date 顺延到明年，这里只剩显式旧日期
        s.start_date = None
        s.declared_defaults.append(f"原日期 {start.isoformat()} 早于今天，已忽略")
        s.end_date = None
        start, end = None, None
        if not s.date_hint or re.fullmatch(r"\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}[日号]?", (s.date_hint or "").strip()):
            s.days = s.days
    return s


def missing_slots(s: Slots) -> list[str]:
    """返回缺失的必填槽位 key 列表（有序）。"""
    m: list[str] = []
    if not s.destination or s.unsupported_city:
        m.append("destination")
    if not s.start_date:
        m.append("start_date")
    if not s.days:
        m.append("days")
    if not s.origin:
        m.append("origin")
    if not s.budget_unlimited and not s.budget_limit:
        m.append("budget")
    return m


def build_clarify_question(s: Slots, missing: list[str], attempt: int) -> str:
    """模板化追问（程序生成，避免 LLM 追问跑偏）。"""
    if s.unsupported_city:
        # 目的地不在覆盖城市内：只提示换城市，不再附带“还需要确认几项信息”等追问
        return (
            f"目前本地景点库只覆盖「{' / '.join(supported_cities())}」，"
            f"暂时无法为「{s.unsupported_city}」排多约束行程。\n"
            "请换一个支持的目的地（直接回复城市名即可）。"
        )
    known: list[str] = []
    if s.destination and not s.unsupported_city:
        known.append(f"目的地 {s.destination}")
    if s.start_date:
        known.append(f"出发 {s.start_date}（{weekday_cn(date.fromisoformat(s.start_date))}）")
    if s.days:
        known.append(f"玩 {s.days} 天")
    if s.origin:
        known.append(f"从 {s.origin} 出发")
    if s.budget_limit:
        known.append(f"预算 {s.budget_limit:g} 元")
    elif s.budget_unlimited:
        known.append("预算不限")

    prompts = {
        "destination": "目的地城市（目前本地景点库覆盖：" + " / ".join(supported_cities()) + "）",
        "start_date": "出发日期（例如「2026-12-23」「下周三」「12月23日」）",
        "days": "玩几天（例如「3天」或给个日期范围「下周三到周五」）",
        "origin": "从哪个城市出发（用于估算往返大交通）",
        "budget": "预算大概多少（总预算，元；也可以说「预算不限」）",
    }
    lines: list[str] = []
    if attempt == 0:
        lines.append("好的，为了帮你排行程，还需要确认几项信息：")
    else:
        lines.append("还差一点信息就能开始规划了：")
    for i, k in enumerate(missing, 1):
        lines.append(f"{i}. {prompts[k]}")
    if known:
        lines.append("已了解：" + "，".join(known) + "。")
    lines.append("可以一次说完，例如：『从北京出发，下周三去西安玩3天，2个人，预算4500，不想太赶』。")
    if attempt >= 1:
        lines.append("如果暂时没有更多信息，直接开始处理即可（按常见默认：3 天、明天出发、预算 3000 元）。")
    return "\n".join(lines)


def apply_defaults(s: Slots, base: date) -> Slots:
    """两轮追问后仍缺失时应用默认值，并在 declared_defaults 中声明。"""
    s.declared_defaults = [d for d in s.declared_defaults if not d.startswith("默认")]
    if not s.start_date:
        d = base + timedelta(days=1)
        s.start_date = d.isoformat()
        s.declared_defaults.append(f"未提供出发日期，默认明天（{s.start_date}）")
    if not s.days:
        s.days = DEFAULT_DAYS
        s.declared_defaults.append(f"未提供天数，默认 {DEFAULT_DAYS} 天")
    if not s.origin:
        s.declared_defaults.append("未提供出发地，往返大交通按 0 元计（未含）")
    if not s.budget_unlimited and not s.budget_limit:
        s.budget_limit = DEFAULT_BUDGET
        s.declared_defaults.append(f"未提供预算，默认按 {DEFAULT_BUDGET:g} 元上限核算")
    if s.party.get("_defaulted"):
        s.declared_defaults.append("未提供同行人数，默认 1 位成人")
    return s


def slots_to_context(s: Slots, base: date, settings_daily_max_h: float) -> dict[str, Any]:
    """生成任务卡上下文（供 prompts.build_task_prompt / constraints 使用）。"""
    start = date.fromisoformat(s.start_date)
    days = int(s.days or 1)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    party = {k: int(s.party.get(k, 0)) for k in ("adults", "children", "elderly")}
    if party["adults"] + party["children"] + party["elderly"] <= 0:
        party["adults"] = 1
    return {
        "today": base.isoformat(),
        "today_weekday": weekday_cn(base),
        "origin": s.origin,
        "city": s.destination,
        "start_date": s.start_date,
        "start_weekday": weekday_cn(start),
        "end_date": dates[-1],
        "dates": dates,
        "days": days,
        "party": party,
        "budget_limit": s.budget_limit,
        "budget_unlimited": s.budget_unlimited,
        "budget": "不限" if s.budget_unlimited else s.budget_limit,
        "transport_roundtrip": s.transport_roundtrip,
        "preferences": s.preferences,
        "daily_max_activity_h": settings_daily_max_h,
        "_budget_defaulted": any("默认按" in d and "预算" in d for d in s.declared_defaults),
        "declared_defaults": list(s.declared_defaults),
    }
