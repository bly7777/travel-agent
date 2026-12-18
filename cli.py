"""命令行调试入口。

用法：
  python cli.py "下周三从北京出发去西安玩3天，2个人，预算3000，不想太赶"
  python cli.py --mock --trace "明天从北京出发去西安玩3天"     # 高德走离线模拟
  python cli.py -i --mock                                       # 交互模式（支持多轮澄清）

注意：--mock 只影响高德工具，LLM 仍调用 .env 中配置的模型。
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime

from agent.config import get_settings
from agent.loop import AgentResult, TravelAgent


def _fmt_trace(t) -> str:
    if t["tool"] == "LLM":
        tools = t.get("result") or ""
        return f"  [{t['step']:>2}] {t['phase']:<6} LLM {t['latency_ms']}ms {tools} {t.get('tokens') or ''}"
    ok = "OK " if t["ok"] else "ERR"
    extra = []
    if t.get("degraded"):
        extra.append("降级")
    if t.get("retried"):
        extra.append("重试")
    e = f" | {t['error'][:60]}" if t.get("error") else ""
    return f"  [{t['step']:>2}] {t['phase']:<6} {ok} {t['tool']:<18} {t['latency_ms']:>5}ms {'/'.join(extra)}{e}"


def _print_result(r: AgentResult, show_trace: bool = False) -> None:
    if show_trace:
        print("\n--- Trace ---")
        for t in r.trace:
            print(_fmt_trace(t))
    print("\n" + "=" * 70)
    print(r.answer)
    if r.usage:
        u = r.usage
        print(f"\n[用量] 模型调用 {u.get('llm_calls')} 次；prompt {u.get('prompt_tokens')} / completion {u.get('completion_tokens')} tokens（缓存命中 {u.get('cache_hit_tokens')}）；"
              f"估算费用 ¥{u.get('cost_cny', 0):.4f}；工具调用 {u.get('tool_ok')}/{u.get('tool_calls')} 成功")
    if r.run_file:
        print(f"[落盘] {r.run_file}")


def main() -> int:
    ap = argparse.ArgumentParser(description="旅行规划 Agent 命令行")
    ap.add_argument("request", nargs="*", help="用户需求（不填则进入交互模式）")
    ap.add_argument("--mock", action="store_true", help="强制高德工具使用离线模拟数据")
    ap.add_argument("--trace", action="store_true", help="打印完整调用轨迹")
    ap.add_argument("--base-date", default=None, help="基准日期 YYYY-MM-DD（用于复现相对日期，评测用）")
    ap.add_argument("-i", "--interactive", action="store_true", help="交互模式，支持多轮澄清")
    args = ap.parse_args()

    cfg = get_settings()
    if not cfg.llm_ready():
        print("未检测到可用的 LLM_API_KEY。请复制 .env.example 为 .env 并填写 DeepSeek Key 后再运行。")
        return 2
    base = date.fromisoformat(args.base_date) if args.base_date else None
    mode = "mock" if args.mock else None
    agent = TravelAgent(mode=mode, base_date=base)
    print(f"[配置] 模型={cfg.llm_model} | 高德模式={agent.mode} | 基准日={agent.base_date}")

    text = " ".join(args.request).strip()
    interactive = args.interactive or not text
    if text:
        r = agent.handle(text)
        _print_result(r, show_trace=args.trace)
        if r.status != "clarify" and not interactive:
            return 0 if r.status in ("done", "done_with_issues") else 1

    if interactive:
        print("交互模式：输入旅行需求，输入 q 退出。")
        while True:
            try:
                user = input("\n你> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not user:
                continue
            if user.lower() in ("q", "quit", "exit", "退出"):
                break
            r = agent.handle(user)
            _print_result(r, show_trace=args.trace)
    return 0


if __name__ == "__main__":
    sys.exit(main())
