"""把行程 / 预算 / 校验结果渲染为 Markdown（CLI 输出、导出、界面下载共用）。"""
from __future__ import annotations

from typing import Any

from agent.dates import weekday_cn
from datetime import date as _date
from tools.budget import format_budget_markdown, party_text

CHECK_LABELS = {
    "budget_ok": "预算不超",
    "days_ok": "天数与日期正确",
    "open_hours_ok": "开放时间匹配",
    "daily_hours_ok": "每日活动时长",
    "weather_ok": "雨天规则/备选",
    "no_duplicate_ok": "景点不重复",
    "source_ok": "景点来源合法",
    "must_include_ok": "必去/排除偏好",
}


def friendly_source(src: str | None) -> str:
    """把内部数据来源标识转成面向读者的说明（不暴露文件路径/技术标识）。"""
    s = str(src or "").strip()
    if s.startswith("data/attractions.csv"):
        return "本地景点库（人工整理）"
    if s.startswith("amap"):
        return "高德地图 POI 检索"
    return s or "—"


def _fmt_h(h: float) -> str:
    return f"{h:g}h"


def render_itinerary_md(
    itinerary: dict[str, Any],
    budget: dict[str, Any] | None = None,
    checks: dict[str, bool] | None = None,
    violations: list[dict[str, Any]] | None = None,
    warnings: list[dict[str, Any]] | None = None,
    ctx: dict[str, Any] | None = None,
    trace: list[dict[str, Any]] | None = None,
    include_trace: bool = False,
) -> str:
    it = itinerary or {}
    ctx = ctx or {}
    days_plan = it.get("days_plan") or []
    city = it.get("city") or ctx.get("city") or ""
    days = it.get("days") or ctx.get("days") or len(days_plan)
    start = it.get("start_date") or ctx.get("start_date") or ""
    end = ctx.get("end_date") or (days_plan[-1].get("date") if days_plan else "")
    party = it.get("party") or ctx.get("party") or {}

    lines: list[str] = []
    lines.append(f"# {city} {days} 天行程")
    lines.append("")
    meta = [f"出发地：{it.get('origin') or ctx.get('origin') or '未提供'}",
            f"日期：{start} 至 {end}",
            f"同行：{party_text(party)}"]
    if budget:
        if budget.get("limit") is not None:
            meta.append(f"预算上限：{budget['limit']:.0f} 元")
            meta.append(f"预计总花费：{budget['total']:.0f} 元（{'未超预算' if budget.get('within_limit') else '超预算'}）")
        else:
            meta.append(f"预计总花费：{budget['total']:.0f} 元（预算不限）")
    lines.append("｜".join(meta))
    lines.append("")

    # 每日行程
    lines.append("## 每日行程")
    for i, d in enumerate(days_plan, 1):
        dstr = str(d.get("date") or "")
        try:
            wd = weekday_cn(_date.fromisoformat(dstr))
        except ValueError:
            wd = ""
        weather = d.get("weather") or "未获取预报"
        lines.append("")
        lines.append(f"### 第 {i} 天　{dstr}（{wd}）　天气：{weather}")
        lines.append("")
        for itm in d.get("items") or []:
            slot = itm.get("slot") or ""
            st = itm.get("start_time") or ""
            nm = itm.get("name") or ""
            dur = itm.get("duration_h") or 0
            ticket = itm.get("ticket")
            indoor = "室内" if itm.get("indoor") else ("室外/半室外" if itm.get("indoor") is False else "")
            extra = []
            if ticket is not None:
                extra.append(f"门票 ¥{float(ticket):g}")
            if indoor:
                extra.append(indoor)
            head = f"- **{st + ' ' if st else ''}{slot}｜{nm}**（{_fmt_h(dur)}{'，' + '，'.join(extra) if extra else ''}）"
            lines.append(head)
            tr = itm.get("transport") or {}
            if tr and float(tr.get("minutes") or 0) > 0:
                frm = tr.get("from") or "上一地点"
                lines.append(f"  - 交通：{frm} → 此处，{tr.get('mode') or '交通'} 约 {float(tr.get('minutes') or 0):g} 分钟")
            if itm.get("note"):
                lines.append(f"  - 提示：{itm['note']}")
        if d.get("rain_plan"):
            lines.append(f"- 雨天备选：{d['rain_plan']}")
        if d.get("note"):
            lines.append(f"- 备注：{d['note']}")
    lines.append("")

    # 预算
    if budget:
        lines.append("## 预算明细（程序计算）")
        lines.append("")
        lines.append(format_budget_markdown(budget))
        if budget.get("assumptions"):
            lines.append("")
            lines.append("口径说明：" + "；".join(budget["assumptions"]))
        lines.append("")

    # 校验
    if checks is not None:
        passed = all(checks.values())
        lines.append("## 约束校验")
        lines.append("")
        lines.append(("校验通过：" if passed else "校验未完全通过：") + "；".join(
            f"{CHECK_LABELS.get(k, k)}：{'通过' if v else '未通过'}" for k, v in checks.items()
        ))
        lines.append("")
    if violations:
        lines.append("未通过的违规项（最佳版本仍存在的问题）：")
        for v in violations:
            lines.append(f"- [{v.get('code')}] {v.get('message')}")
        lines.append("")
    if warnings:
        lines.append("提示：")
        for w in warnings:
            lines.append(f"- {w.get('message')}")
        lines.append("")
    if ctx.get("declared_defaults"):
        lines.append("默认假设声明：")
        for d in ctx["declared_defaults"]:
            lines.append(f"- {d}")
        lines.append("")

    # 引用
    cits = it.get("citations") or []
    if cits:
        lines.append("## 景点信息来源")
        lines.append("")
        for c in cits:
            extra = []
            if c.get("ticket_price") is not None:
                extra.append(f"票价 ¥{float(c['ticket_price']):g}")
            if c.get("open_hours"):
                extra.append(str(c["open_hours"]))
            lines.append(f"- {c.get('name')}：{friendly_source(c.get('source'))}" + (f"（{'，'.join(extra)}）" if extra else ""))
        lines.append("")
    if it.get("notes"):
        lines.append("## 备注")
        lines.append("")
        lines.append(str(it["notes"]))
        lines.append("")

    if include_trace and trace:
        lines.append("## 调用轨迹（Trace）")
        lines.append("")
        lines.append("| 步 | 阶段 | 工具 | 耗时ms | 结果 |")
        lines.append("|---:|---|---|---:|---|")
        for t in trace:
            lines.append(f"| {t.get('step')} | {t.get('phase')} | {t.get('tool')} | {t.get('latency_ms')} | {str(t.get('result') or t.get('error') or '')[:60].replace('|', '/')} |")
        lines.append("")
    return "\n".join(lines).strip() + "\n"
