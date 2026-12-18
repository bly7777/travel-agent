"""相对日期 / 中文日期表达的程序化解析（不交给 LLM 心算）。"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

WEEKDAY_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6, "1": 0, "2": 1, "3": 2, "4": 3, "5": 4, "6": 5, "7": 6}
WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _parse_weekday(text: str) -> int | None:
    """把 '三' / '3' 等映射到 0-6。"""
    t = text.strip()
    if t in WEEKDAY_MAP:
        return WEEKDAY_MAP[t]
    return None


_RE_REL_DAYS = re.compile(r"([0-9]+|[一二两三四五六七八九十]+)\s*天后")
_RE_ISO = re.compile(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})[日号]?")
_RE_MD = re.compile(r"(?<!\d)(\d{1,2})月(\d{1,2})[日号]")
_RE_DOT_MD = re.compile(r"(?<![\d.])(\d{1,2})\.(\d{1,2})(?![\d.])")  # 12.23 / 12.23号（排除 ISO 与小数）
_RE_WEEK = re.compile(r"(下下|下|本|这)?(?:个)?(?:周|星期|礼拜)([一二三四五六日天1-7])")
_RE_MONTH_DAY = re.compile(r"(下个?月|本月|这个月)?(\d{1,2})[日号]")
_RE_DAY_ONLY = re.compile(r"(\d{1,2})[日号]?")


def _cn_num(s: str) -> int | None:
    digits = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if s.startswith("十") and len(s) == 2:
        return 10 + digits.get(s[1], 0)
    if "十" in s:
        a, b = s.split("十", 1)
        return digits.get(a, 1) * 10 + (digits.get(b, 0) if b else 0)
    return digits.get(s)


def resolve_date(text: str | None, base: date) -> date | None:
    """把单个日期表达解析为 date；无法解析返回 None。

    支持：今天/明天/后天/大后天、N天后、本周X/这周X/周X、下周X、下下周X、
    ISO 日期（2026-12-23 / 2026年12月23日）、月日（12月23日 / 12月23号）。
    """
    if not text:
        return None
    t = str(text).strip()
    if not t:
        return None
    norm = t.replace(" ", "")

    if "大后天" in norm:
        return base + timedelta(days=3)
    if "后天" in norm:
        return base + timedelta(days=2)
    if "明天" in norm:
        return base + timedelta(days=1)
    if "今天" in norm or "今日" in norm:
        return base

    m = _RE_REL_DAYS.search(norm)
    if m:
        n = _cn_num(m.group(1))
        if n is not None:
            return base + timedelta(days=n)

    m = _RE_ISO.search(norm)
    if m:
        return _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    # 周几：优先匹配带前缀的（下周三 / 这周五 / 下下周一）
    m = _RE_WEEK.search(norm)
    if m:
        prefix = m.group(1) or ""
        wd = _parse_weekday(m.group(2))
        if wd is not None:
            this_monday = monday_of(base)
            if prefix == "下下":
                week_start = this_monday + timedelta(days=14)
            elif prefix == "下":
                week_start = this_monday + timedelta(days=7)
            else:
                week_start = this_monday
            d = week_start + timedelta(days=wd)
            # "这周五/周X" 若已过，则顺延到下一周（用户说"这周五"通常指即将到来的那天）
            if prefix in ("", "这", "本") and d < base:
                d += timedelta(days=7)
            return d

    m = _RE_MD.search(norm)
    if m:
        y = base.year
        d = _safe_date(y, int(m.group(1)), int(m.group(2)))
        if d is None:
            return None
        if d < base - timedelta(days=1):  # 明显指明年
            d = _safe_date(y + 1, int(m.group(1)), int(m.group(2)))
        return d

    # 点号月日：12.23 / 12.23出发 / 12.23号（ISO 2026.12.23 已在前面匹配）
    m = _RE_DOT_MD.search(norm)
    if m:
        y = base.year
        d = _safe_date(y, int(m.group(1)), int(m.group(2)))
        if d is None:
            return None
        if d < base - timedelta(days=1):
            d = _safe_date(y + 1, int(m.group(1)), int(m.group(2)))
        return d

    return None


def parse_date_range(text: str | None, base: date) -> tuple[date | None, date | None]:
    """解析日期区间，如 '这周五到周日'、'下周三到周五'、'12月23日到25日'、'12.23-12.25'、'12.23-25'。

    返回 (start, end)；无法解析端则返回 None。单日期时 (d, None)。
    """
    if not text:
        return None, None
    t = str(text).strip()
    if not t:
        return None, None
    # 1) 先按中文/波浪线分隔符切分（不破坏 2026-12-23 这类 ISO 日期内部的 '-'）
    parts = [p.strip() for p in re.split(r"\s*(?:到|至|~|～|—|–)\s*", t) if p and p.strip()]
    if len(parts) == 1:
        if not _RE_ISO.search(t):
            # 2) 非 ISO 的 '-' 区间：12.23-12.25、12.23-25、12月23日-25日
            converted = re.sub(r"(?<=[\d日号])\s*-\s*(?=\d)", "到", t)
            parts = [p.strip() for p in converted.split("到") if p.strip()]
        else:
            # 3) ISO 区间：2026-12-23-2026-12-25
            m = re.fullmatch(r"\s*(\d{4}[-/.]\d{1,2}[-/.]\d{1,2})\s*[-—–]\s*(\d{4}[-/.]\d{1,2}[-/.]\d{1,2})\s*", t)
            if m:
                parts = [m.group(1), m.group(2)]
    if len(parts) >= 2:
        left, right = parts[0], parts[1]
        start = resolve_date(left, base)
        if start is None:
            return None, None
        end = _resolve_end(right, base, start)
        return start, end
    return resolve_date(t, base), None


def _resolve_end(text: str, base: date, start: date) -> date | None:
    t = text.strip()
    # 只有 "周日" / "周三" 时，结合 start 所在周
    m = _RE_WEEK.search(t.replace(" ", ""))
    if m and not re.search(r"\d{4}|\d{1,2}[月.]", t):
        prefix = m.group(1) or ""
        wd = _parse_weekday(m.group(2))
        if wd is None:
            return None
        week_start = monday_of(start if prefix in ("", "这", "本") else base)
        if prefix == "下":
            week_start = monday_of(base) + timedelta(days=7)
        elif prefix == "下下":
            week_start = monday_of(base) + timedelta(days=14)
        d = week_start + timedelta(days=wd)
        if prefix in ("", "这", "本") and d < start:
            d += timedelta(days=7)
        return d
    # 只有 "25日/25号/25"：沿用 start 的年月
    m = _RE_MONTH_DAY.fullmatch(t.replace(" ", ""))
    if m and not m.group(1):
        return _same_month_day(start, int(m.group(2)))
    m = _RE_DAY_ONLY.fullmatch(t.replace(" ", ""))
    if m:
        return _same_month_day(start, int(m.group(1)))
    d = resolve_date(t, start)
    if d is not None and d < start:
        # "下周三到周五" 等已处理；其它情况顺延一年（月日表达）
        if re.search(r"\d{1,2}[月.]\d{1,2}", t):
            d = d.replace(year=d.year + 1)
    return d


def _same_month_day(start: date, day: int) -> date | None:
    d = _safe_date(start.year, start.month, day)
    if d is None and start.month == 12:
        d = _safe_date(start.year + 1, 1, day)
    if d is not None and d < start:
        # 跨月：尝试下个月
        y, mo = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
        d2 = _safe_date(y, mo, day)
        if d2 is not None:
            return d2
    return d


def date_range(start: date, days: int) -> list[date]:
    return [start + timedelta(days=i) for i in range(max(0, days))]


def today(base_override: str | None = None) -> date:
    """系统当天日期；若给出 EVAL_BASE_DATE 则以其为基准（评测可复现）。"""
    if base_override:
        try:
            return datetime.strptime(base_override.strip()[:10], "%Y-%m-%d").date()
        except ValueError:
            pass
    return datetime.now().date()


def weekday_cn(d: date) -> str:
    return WEEKDAY_CN[d.weekday()]


def parse_time_hhmm(s: str | None) -> int | None:
    """'09:30' / '9:30' / '09：30' → 分钟数；失败返回 None。"""
    if not s:
        return None
    m = re.match(r"^\s*(\d{1,2})\s*[:：]\s*(\d{2})\s*$", str(s))
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        return None
    return h * 60 + mi
