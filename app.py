"""Streamlit 单页 Demo：旅行规划 Agent（参数侧栏 / 对话区 / 行程卡片 / 预算表 / Trace 展开）。

启动：streamlit run app.py
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

from agent.config import get_settings
from agent.dates import weekday_cn
from agent.loop import AgentResult, TravelAgent
from agent.render import CHECK_LABELS, friendly_source
from tools.attractions import supported_cities

st.set_page_config(page_title="旅行规划 Agent · 多约束行程规划", layout="wide", initial_sidebar_state="expanded")

cfg = get_settings()
ss = st.session_state
ss.setdefault("turns", [])
ss.setdefault("agent", None)
ss.setdefault("mode", cfg.effective_amap_mode())
ss.setdefault("pending_prompt", None)
ss.setdefault("last_result", None)

EXAMPLES = [
    ("典型需求 1：西安 3 天 · 预算 4500", "12.23从北京出发去西安玩3天，2个人，预算4500，不想太赶，想去博物馆和城墙。"),
    ("典型需求 2：带爸妈 · 雨天备选", "这周五到周日从北京出发带爸妈去呼和浩特，预算4000，爸妈走不了太多路，下雨也要有地方去。"),
    ("典型需求 3：缺少信息先追问", "我想去西安玩4天，预算2500，但还没想好哪天走。"),
]


# ==========================================================================
# 侧栏
# ==========================================================================
with st.sidebar:
    st.markdown("### 旅行规划 Agent")
    st.caption("多步推理与工具调用 · 预算自动核算 · 约束校验与重排")

    st.divider()
    with st.form("quick_form"):
        st.markdown("**快速参数**（自动生成一句需求）")
        c1, c2 = st.columns(2)
        origin = c1.text_input("出发地", value="北京")
        dest = c2.selectbox("目的地", supported_cities(), index=1 if "西安" in supported_cities() else 0)
        date_text = st.text_input("出发日期 / 日期范围", value="明天", help="支持：明天 / 下周三 / 这周五到周日 / 12.23 / 12月23日 / 2026-12-23")
        c3, c4 = st.columns(2)
        days = c3.number_input("天数", min_value=1, max_value=10, value=3, step=1)
        budget = c4.number_input("预算上限（元）", min_value=0, max_value=100000, value=4500, step=100)
        c5, c6, c7 = st.columns(3)
        adults = c5.number_input("成人", min_value=1, max_value=10, value=2, step=1)
        children = c6.number_input("儿童", min_value=0, max_value=10, value=0, step=1)
        elderly = c7.number_input("老人", min_value=0, max_value=10, value=0, step=1)
        pace = st.selectbox("节奏", ["轻松", "适中", "紧凑"], index=0)
        extra = st.text_input("偏好 / 必去 / 排除", value="", placeholder="如：想去博物馆，下雨也要有地方去，不吃辣")
        submitted = st.form_submit_button("生成需求并规划", type="primary", width="stretch")

    if submitted:
        who = []
        if adults:
            who.append(f"{int(adults)}个成人")
        if children:
            who.append(f"{int(children)}个儿童")
        if elderly:
            who.append(f"{int(elderly)}位老人")
        sentence = f"{date_text.strip()}从{origin.strip() or '（未填出发地）'}出发去{dest}玩{int(days)}天，{'、'.join(who)}，预算{int(budget)}元"
        if pace != "适中":
            sentence += f"，节奏{pace}"
        if extra.strip():
            sentence += f"，{extra.strip()}"
        ss.pending_prompt = sentence + "。"
        st.rerun()

    st.divider()
    if st.button("清空对话", width="stretch"):
        ss.turns = []
        ss.agent = None
        ss.pending_prompt = None
        ss.last_result = None
        st.rerun()

    # 侧栏“小接口”：调用轨迹与运行记录 JSON 下载（脚本末尾填充内容）
    st.divider()
    trace_slot = st.container()


# ==========================================================================
# 主区：执行与渲染
# ==========================================================================
def get_agent() -> TravelAgent:
    if ss.agent is None or ss.agent.mode != ss.mode:
        ss.agent = TravelAgent(mode=ss.mode)
    return ss.agent


def run_agent(text: str) -> AgentResult:
    agent = get_agent()
    events: list[dict] = []
    with st.chat_message("assistant"):
        box = st.status("Agent 正在规划：抽取需求 → 自主调用工具 → 程序校验 → 输出行程…", expanded=True)
        area = box.empty()

        def on_event(kind: str, payload) -> None:
            if kind == "status":
                events.append({"type": "status", "text": str(payload)})
            elif kind == "trace":
                events.append({"type": "trace", "t": payload})
            try:
                lines: list[str] = []
                for e in events[-8:]:
                    if e["type"] == "status":
                        lines.append("- " + e["text"])
                    else:
                        t = e["t"]
                        if t["tool"] == "LLM":
                            if t.get("thought"):
                                lines.append(f"- 思考：{str(t['thought'])[:120]}")
                            lines.append(f"- 模型决策：{t.get('result')}")
                        else:
                            mark = "成功" if t["ok"] else "失败"
                            line = f"- 工具 `{t['tool']}`：{mark}（{t['latency_ms']} ms）"
                            if t.get("degraded"):
                                line += " [降级/估算]"
                            if t.get("retried"):
                                line += " [含重试]"
                            if not t["ok"] and t.get("error"):
                                line += f" {str(t['error'])[:80]}"
                            lines.append(line)
                area.markdown("  \n".join(lines))
            except Exception:  # noqa: BLE001
                pass

        agent.on_event = on_event
        res = agent.handle(text)
        agent.on_event = None
        label_map = {
            "done": "规划完成，全部硬约束校验通过",
            "done_with_issues": "规划完成（仍有未解决的违规项，输出的是最佳版本）",
            "clarify": "需要补充信息",
            "error": "未能完成",
        }
        box.update(
            label=label_map.get(res.status, res.status),
            state="error" if res.status == "error" else "complete",
            expanded=False,
        )
    ss.last_result = res
    return res


def render_trace_sidebar(res: AgentResult | None) -> None:
    """侧栏小接口：调用轨迹与运行记录 JSON 下载（面向调试与答辩，普通使用无需展开）。"""
    with st.expander("调用轨迹 · 运行记录", expanded=False):
        if res is None or not res.trace:
            st.caption("完成一次规划后，可在此查看每一步调用记录，并下载运行记录（JSON）。")
            return
        u = res.usage or {}
        st.caption(
            f"模型调用 {u.get('llm_calls', 0)} 次 ｜ 工具调用 {u.get('tool_ok', 0)}/{u.get('tool_calls', 0)} 成功"
            f" ｜ 估算费用 ¥{float(u.get('cost_cny') or 0):.4f}"
        )
        rows = []
        for t in res.trace:
            rows.append({
                "步": t["step"],
                "阶段": t["phase"],
                "工具": t["tool"],
                "耗时(ms)": t["latency_ms"],
                "成功": "是" if t["ok"] else "否",
                "说明": str(t.get("result") or t.get("error") or "")[:160],
            })
        if rows:
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        if res.run_file and Path(res.run_file).exists():
            st.download_button(
                "下载运行记录（JSON，含行程/预算/校验/轨迹）",
                Path(res.run_file).read_text(encoding="utf-8"),
                file_name=Path(res.run_file).name,
                mime="application/json",
                width="stretch",
                key=f"dl_json_{res.run_file}",
            )


def render_result(res: AgentResult) -> None:
    it = res.itinerary or {}
    budget = res.budget or {}
    checks = res.checks or {}
    days_plan = it.get("days_plan") or []
    passed = res.status == "done" and all(checks.values()) if checks else False
    ctx = res.context or {}

    # ---- 头部指标 ----
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("行程天数", f"{len(days_plan)} 天")
    if budget.get("limit") is not None:
        m2.metric("预计总花费", f"¥{budget.get('total', 0):.0f}", delta=f"预算上限 ¥{budget['limit']:.0f}", delta_color="off")
        rem = float(budget.get("remaining") or 0)
        m3.metric("预算结余", f"¥{rem:.0f}" if rem >= 0 else f"-¥{-rem:.0f}", delta="未超预算" if rem >= 0 else "已超预算", delta_color="normal" if rem >= 0 else "inverse")
    else:
        m2.metric("预计总花费", f"¥{budget.get('total', 0):.0f}")
        m3.metric("预算上限", "不限")
    m4.metric("约束校验", "全部通过" if passed else f"{sum(1 for v in checks.values() if v)}/{len(checks)} 项通过")

    if checks:
        badges = "　".join(
            f"`{'通过' if v else '未通过'}｜{CHECK_LABELS.get(k, k)}`" for k, v in checks.items()
        )
        st.markdown(badges)

    if res.violations:
        st.error("以下硬约束仍未满足（已在重排上限内输出最佳版本，可据此手动调整或补充预算后重试）：\n"
                 + "\n".join(f"- {v.get('message')}" for v in res.violations))

    no_fc = [d.get("date") for d in days_plan if (d.get("weather") or "") == "未获取预报"]
    if no_fc:
        st.info(
            f"天气说明：{'、'.join(str(x) for x in no_fc)} 的天气预报未获取（高德天气预报约覆盖未来 3–4 天，超出范围不编造），"
            "行程中已标注「未获取预报」，请出行前自行确认天气；这些日期不做强制室内要求，但仍给出了雨天备选。"
        )

    if ctx.get("declared_defaults"):
        st.warning("默认假设声明：\n" + "\n".join(f"- {d}" for d in ctx["declared_defaults"]))

    # ---- 每日行程卡片 ----
    st.markdown("#### 每日行程")
    for i, d in enumerate(days_plan, 1):
        dstr = str(d.get("date") or "")
        try:
            wd = weekday_cn(date.fromisoformat(dstr))
        except ValueError:
            wd = ""
        with st.container(border=True):
            st.markdown(f"**第 {i} 天　{dstr}（{wd}）　天气：{d.get('weather') or '未获取预报'}**")
            for itm in d.get("items") or []:
                slot = str(itm.get("slot") or "")
                st_txt = str(itm.get("start_time") or "--:--")
                nm = str(itm.get("name") or "")
                dur = float(itm.get("duration_h") or 0)
                ticket = float(itm.get("ticket") or 0)
                indoor = itm.get("indoor")
                if "餐" in slot:
                    st.markdown(f"`{st_txt}` **{slot}｜{nm}**　（{dur:g}h）")
                    meal_note = str(itm.get("note") or "").strip()
                    if meal_note:
                        st.caption(meal_note)
                else:
                    ind_txt = "室内" if indoor is True else ("室外/半室外" if indoor is False else "")
                    extra = " ｜ ".join(x for x in [f"{dur:g}h", f"门票 ¥{ticket:g}", ind_txt] if x)
                    st.markdown(f"`{st_txt}` **{slot}｜{nm}**　{extra}")
                    tr = itm.get("transport") or {}
                    if tr and float(tr.get("minutes") or 0) > 0:
                        st.caption(f"交通：{tr.get('from') or '上一地点'} → {nm}，{tr.get('mode') or '交通'}约 {float(tr.get('minutes') or 0):g} 分钟")
                    if itm.get("note"):
                        st.caption(f"提示：{itm['note']}")
            if d.get("rain_plan"):
                st.markdown(f"**雨天备选：** {d['rain_plan']}")
            if d.get("note"):
                st.caption(f"备注：{d['note']}")

    # ---- 预算表 ----
    if budget:
        st.markdown("#### 预算明细（程序自动核算，分项之和 = 合计）")
        rows = [{
            "项目": x.get("item"),
            "金额（元）": round(float(x.get("amount") or 0), 2),
            "计算口径": x.get("method"),
            "来源": "用户给定" if x.get("source") == "user" else ("按行程计算" if x.get("source") == "computed" else "估算"),
        } for x in budget.get("details") or []]
        if rows:
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        if budget.get("limit") is not None:
            status = "未超预算，结余" if budget.get("within_limit") else "超出预算"
            rem = abs(float(budget.get("remaining") or 0))
            st.markdown(f"**合计 ¥{float(budget.get('total') or 0):.2f}** ｜ 预算上限 ¥{float(budget['limit']):.2f} ｜ {status} ¥{rem:.2f}")
        else:
            st.markdown(f"**合计 ¥{float(budget.get('total') or 0):.2f}** ｜ 预算不限")
        if budget.get("assumptions"):
            st.caption("口径说明：" + "；".join(budget["assumptions"]))

    # ---- 提示 / 信息来源 / 备注 ----
    if res.warnings:
        with st.expander(f"提示与不确定性说明（{len(res.warnings)} 条）", expanded=False):
            for w in res.warnings:
                st.markdown(f"- {w.get('message')}")

    cits = it.get("citations") or []
    if cits:
        with st.expander(f"景点信息来源（{len(cits)} 个）｜票价与开放时间以景区官方公告为准", expanded=False):
            for c in cits:
                bits = [friendly_source(c.get("source"))]
                if c.get("ticket_price") is not None:
                    bits.append(f"门票 ¥{float(c['ticket_price']):g}")
                if c.get("open_hours"):
                    bits.append(str(c["open_hours"]))
                if c.get("updated_at"):
                    bits.append(f"更新于 {c['updated_at']}")
                st.markdown(f"- **{c.get('name')}**：" + "；".join(b for b in bits if b))

    if it.get("notes"):
        st.caption("补充说明：" + str(it["notes"]))


# ==========================================================================
# 页面渲染
# ==========================================================================
st.markdown("## 旅行规划 Agent　·　多约束行程规划")
st.caption(
    "输入一句旅行需求：Agent 会自动查天气、查景点、算路线、算预算，程序校验不通过时自动重排，最终给出可核对的每日行程与预算表。"
    "　当前覆盖城市：北京 / 西安 / 呼和浩特；门票与开放时间以景区官方公告为准。"
)
if not cfg.llm_ready():
    st.error("系统尚未完成配置，请检查项目根目录的 .env 后刷新本页。")

if not ss.turns:
    st.markdown("**示例需求（点击直接体验）**")
    cols = st.columns(len(EXAMPLES))
    for col, (label, text) in zip(cols, EXAMPLES):
        if col.button(label, help=text, width="stretch"):
            ss.pending_prompt = text
            st.rerun()
    st.divider()

last_idx = len(ss.turns) - 1
for idx, turn in enumerate(ss.turns):
    if turn["role"] == "user":
        with st.chat_message("user"):
            st.markdown(turn["text"])
    else:
        res: AgentResult = turn["result"]
        with st.chat_message("assistant"):
            if res.status == "clarify":
                st.markdown(res.question or res.answer)
                if idx == last_idx:
                    if st.button(
                        "直接开始处理", key=f"use_defaults_{idx}",
                        help="未提供的出发日期、天数、预算等按常见默认值继续，并在结果中注明。",
                    ):
                        ss.pending_prompt = "直接开始处理"
                        st.rerun()
            elif res.status == "error":
                st.error(res.answer)
            else:
                render_result(res)

prompt = st.chat_input("描述你的旅行需求，例如：12.23 从北京出发去西安玩 3 天，2 个人，预算 4500，不想太赶")
pending = ss.pending_prompt or prompt
ss.pending_prompt = None
if pending:
    ss.turns.append({"role": "user", "text": pending})
    res = run_agent(pending)
    ss.turns.append({"role": "assistant", "result": res})
    st.rerun()

# 侧栏小接口：调用轨迹与运行记录 JSON（放在侧栏底部，不打扰主界面）
with trace_slot:
    render_trace_sidebar(ss.last_result)
