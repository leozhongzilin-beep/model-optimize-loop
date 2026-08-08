"""report_channel — 报告通道 (M3, PRD scope 9/10, Option A)。

待通知队列落地 `state/pending_notifications.json`，append-only 审计 + 状态标记：
  - enqueue(level=high|low, ...)  追加一条待通知
  - pending()                     取全部待通知（FIFO）
  - drain()                       取走全部待通知（不自动交付）
  - mark_delivered(ids)           标记已交付（幂等；已交付条目保留在归档可追溯）

Option A 定案（无 Python 推送基建，out of scope）：
  agent 会话唤醒时执行 `python -m orchestration.report_channel --drain`：
    高风险结论打印（供转发桌面/手机通知），低风险打印会话输出；打印即交付。
  无会话盲区接受"下次会话呈现"兜底——未交付条目一直在队列，下次唤醒再 drain。

分级（risk_level）：ROLLBACK / ROLLBACK_EXHAUSTED / REQUEST_HUMAN_REVIEW / STOP_* → high，
其余决策 → low。晋级 Best 独立只读审查结论（scope 9）也经本通道告知用户。

M7 归因风险分级（Q15）：REVISION_PACKAGE（归因对策，L2 自动放行、不停 loop）→ low；
预算耗尽（方向舍弃 O1，reason=ATTRIBUTION_EXHAUSTED_REASON）与证据不足
（failure_mode=INSUFFICIENT_EVIDENCE，无法归因）→ high。分级输入除 decision 外还需
reason / is_revision / failure_mode（loop 调度层接线时透传）。
"""

from __future__ import annotations

import argparse
import json
import uuid
from pathlib import Path

from orchestration._common import write_text_atomic
from orchestration.decision_engine import ATTRIBUTION_EXHAUSTED_REASON
from orchestration.schema import utcnow_iso

HIGH_RISK_DECISIONS: frozenset[str] = frozenset({
    "ROLLBACK",
    "ROLLBACK_EXHAUSTED",
    "REQUEST_HUMAN_REVIEW",
    "ROLLBACK_FAILED",
})
STOP_PREFIX = "STOP_"


def default_queue_file(framework_root: str | Path | None = None) -> Path:
    root = Path(framework_root) if framework_root else Path(__file__).resolve().parents[1]
    return root / "state" / "pending_notifications.json"


class ReportChannel:
    """待通知队列：enqueue 追加、drain 取走、mark_delivered 交付（幂等、可追溯）。"""

    def __init__(self, framework_root: str | Path | None = None,
                 queue_file: str | Path | None = None):
        self.queue_file = Path(queue_file) if queue_file else default_queue_file(framework_root)

    # ------------------------------------------------------------------ #
    # 持久化
    # ------------------------------------------------------------------ #

    def _load(self) -> list[dict]:
        if not self.queue_file.exists():
            return []
        try:
            data = json.loads(self.queue_file.read_text(encoding="utf-8"))
            return data.get("items", []) if isinstance(data, dict) else []
        except json.JSONDecodeError:
            return []  # 队列损坏容错：不阻塞 drain，但保留文件待人工排查

    def _save(self, items: list[dict]) -> None:
        # 原子落盘：崩溃不损坏队列（已交付条目是唯一审计痕迹）
        write_text_atomic(self.queue_file, json.dumps({"items": items}, ensure_ascii=False, indent=2))

    # ------------------------------------------------------------------ #
    # 队列操作
    # ------------------------------------------------------------------ #

    def enqueue(self, *, level: str, title: str, detail: str = "",
                experiment_id: str | None = None, source: str | None = None) -> dict:
        if level not in ("high", "low"):
            raise ValueError(f"非法通知级别: {level!r}（仅 high/low）")
        items = self._load()
        entry = {
            "id": str(uuid.uuid4()),
            "level": level,
            "title": title,
            "detail": detail,
            "experiment_id": experiment_id,
            "source": source,
            "status": "pending",
            "created_at": utcnow_iso(),
        }
        items.append(entry)
        self._save(items)
        return entry

    def pending(self) -> list[dict]:
        return [n for n in self._load() if n["status"] == "pending"]

    def drain(self) -> list[dict]:
        """取走全部待通知（FIFO）。不自动交付——交付责任在调用方（会话唤醒处理）。"""
        return self.pending()

    def mark_delivered(self, ids: list[str]) -> int:
        """将给定 id 标记为 delivered（幂等；未知 id 忽略）。返回本次新交付数。"""
        items = self._load()
        wanted = set(ids)
        delivered = 0
        updated = []
        for n in items:
            if n["id"] in wanted and n["status"] != "delivered":
                delivered += 1
                updated.append({**n, "status": "delivered"})  # 不可变更新
            else:
                updated.append(n)
        if delivered:
            self._save(updated)
        return delivered

    # ------------------------------------------------------------------ #
    # 决策 → 通知级别
    # ------------------------------------------------------------------ #

    @staticmethod
    def risk_level(decision: str, *, reason: str | None = None,
                   is_revision: bool = False, failure_mode: str | None = None) -> str:
        """决策到通知级别的映射（M7 归因风险分级，Q15）。

        REVISION_PACKAGE 复用 ROLLBACK 决策（is_revision 标识）→ low：L2 自动放行、不停 loop；
        预算耗尽 REJECT（reason=ATTRIBUTION_EXHAUSTED_REASON）→ high：O1 方向舍弃，需用户注意；
        证据不足（failure_mode=INSUFFICIENT_EVIDENCE）→ high：无法归因，不静默放行。
        其余沿用 M3 分级（ROLLBACK / ROLLBACK_EXHAUSTED / REQUEST_HUMAN_REVIEW / STOP_* → high）。
        """
        # 证据不足防御优先（review LOW-1）：即使碰巧落在 REVISION 降级组合上也按 high 送达——
        # 当前决策空间不可达（决策引擎只对 OVERFITTING/PATTERN_REGRESSION 生成 REVISION_PACKAGE），
        # 但公共 API 组合语义自洽（无法归因的结果不静默放行）。
        if failure_mode == "INSUFFICIENT_EVIDENCE":
            return "high"
        if decision == "ROLLBACK" and is_revision:
            return "low"
        if decision == "REJECT" and reason == ATTRIBUTION_EXHAUSTED_REASON:
            return "high"
        if decision in HIGH_RISK_DECISIONS or decision.startswith(STOP_PREFIX):
            return "high"
        return "low"


def main(argv: list[str] | None = None) -> int:
    """CLI: 会话唤醒时 drain 待通知队列。

    用法：
      python -m orchestration.report_channel --drain [--queue <file>]

    高风险 [HIGH] 打印（供转发桌面/手机通知），低风险 [LOW] 打印会话输出；打印即交付。
    """
    parser = argparse.ArgumentParser(description="报告通道 — 待通知队列 drain（会话唤醒处理）")
    parser.add_argument("--drain", action="store_true", help="取走并打印全部待通知，标记交付")
    parser.add_argument("--queue", default=None, help="覆盖队列文件路径")
    args = parser.parse_args(argv)

    channel = ReportChannel(queue_file=args.queue) if args.queue else ReportChannel()
    if args.drain:
        items = channel.drain()
        if not items:
            print("无待通知")
            return 0
        for n in items:
            tag = "[HIGH]" if n["level"] == "high" else "[LOW]"
            who = n.get("experiment_id") or "-"
            print(f"{tag} {n['title']} ({who}) — {n.get('detail', '')}")
        channel.mark_delivered([n["id"] for n in items])
        return 0

    pending = channel.pending()
    print(f"待通知 {len(pending)} 条（--drain 取走）")
    for n in pending:
        tag = "[HIGH]" if n["level"] == "high" else "[LOW]"
        print(f"{tag} {n['title']} ({n.get('experiment_id') or '-'}) — {n.get('detail', '')}")
    return 0


__all__ = ["ReportChannel", "default_queue_file", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
