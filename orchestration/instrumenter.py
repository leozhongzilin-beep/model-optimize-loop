"""M4: instrumenter — 训练脚本 diagnosability 契约检查 + AST 静态注入 (归因闭环 PRD §5/§6, Q3)。

每 epoch 评估（聚合行 `[Epoch N]: L2 ...; PVBand ...; EPE ...`）+ best checkpoint 保存
= 硬性准入契约。非规范脚本由本模块做**语义等价** AST 注入（仅在训练循环末尾追加评估打印，
loss/optimizer/scheduler 零改动），生成改写副本（不污染原文件）；无法调整 → REJECT_INSTRUMENTATION。

本模块是纯函数（给定源码 → InstrumentResult），审计（CHANGE_REPORT/events.jsonl）在调用方
（preflight / loop_harness 接线）完成。
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

# metric_parser 每 epoch 聚合行格式（与 domain_adapters/ai_ilt/metric_parser.py 同构）。
# 源码模板匹配 f-string 占位（`[Epoch {epoch}]`）与字面量（`[Epoch 3]`）两种形态。
_EPOCH_EVAL_LINE = re.compile(r"\[Epoch\s*[^\]]*\]\s*:\s*L2")


@dataclass
class InstrumentResult:
    status: str  # PASS | INSTRUMENTED | REJECT_INSTRUMENTATION
    reason: str
    source: str
    injected: list[str] = field(default_factory=list)


def check_diagnosability(src: str) -> dict:
    """契约检查：per_epoch_eval / best_checkpoint / adjustable 三布尔。

    - per_epoch_eval: 训练循环内已有 `[Epoch N]: L2 ...` 聚合打印
    - best_checkpoint: 源码含 best checkpoint 保存调用
    - adjustable: 训练循环存在且可定位指标 dict（评估打印可注入；best checkpoint 无法合成）

    已知盲区（L2，code-review 文档约定）：
    - `while epoch < epochs:` 训练循环不被识别 → 判不可调整（保守 REJECT，不误注入）
    - `_has_best_checkpoint` 扫描全树，`.save(..., "best_*")` 若保存的是非 checkpoint
      （如 plot/config）也会误判契约满足 → 偏保守可接受，配合人工复核
    - `_find_metric_source` 只认循环体直接字面量 dict 赋值；`.update()` 构建的指标 dict
      不识别 → 判不可调整（保守）
    """
    tree = _parse(src)
    loop = _find_training_loop(tree)
    per_epoch_eval = loop is not None and _has_epoch_eval_print(src, loop)
    best_checkpoint = _has_best_checkpoint(tree, src)
    metric_source = _find_metric_source(loop) if loop is not None else None
    adjustable = loop is not None and metric_source is not None
    return {
        "per_epoch_eval": per_epoch_eval,
        "best_checkpoint": best_checkpoint,
        "adjustable": adjustable,
    }


def instrument(src: str) -> InstrumentResult:
    """按 diagnosability 契约注入每 epoch 评估打印。

    - 规范脚本（已有每 epoch 打印）→ PASS，源码零改动
    - 非规范但可调整（循环内可定位指标 dict）→ INSTRUMENTED：循环末尾注入
      `[Epoch N]: L2 ...; PVBand ...; EPE ...` 打印，其余源码逐字节保留
    - 无法调整（无训练循环 / 无指标源 / 缺 best checkpoint）→ REJECT_INSTRUMENTATION
    """
    tree = _parse(src)
    loop = _find_training_loop(tree)
    if loop is None:
        return InstrumentResult("REJECT_INSTRUMENTATION", "no_training_loop: 未找到 for ... in range/enumerate 训练循环", src)
    if _has_epoch_eval_print(src, loop):
        return InstrumentResult("PASS", "already_conformant: 训练循环已有每 epoch 评估打印", src)
    metric = _find_metric_source(loop)
    if metric is None:
        return InstrumentResult("REJECT_INSTRUMENTATION", "metric_source: 循环内无法定位 L2/PVB/EPE 指标 dict", src)
    if not _has_best_checkpoint(tree, src):
        return InstrumentResult(
            "REJECT_INSTRUMENTATION",
            "best_checkpoint: 缺 best checkpoint 保存（instrumenter 无法合成，须模型作者补充）",
            src,
        )
    epoch_var = _loop_epoch_var(loop)
    if epoch_var is None:
        return InstrumentResult(
            "REJECT_INSTRUMENTATION",
            "epoch_var: 训练循环目标非单 Name（如 for epoch, batch in enumerate），无法安全注入 epoch 引用",
            src,
        )
    injected = [f"print(f\"[Epoch {{{epoch_var}}}]: L2 {{{metric}['L2']:.0f}}; "
                f"PVBand {{{metric}['PVB']:.0f}}; EPE {{{metric}['EPE']:.1f}}\")"]
    rewritten = _insert_after_last_body_stmt(src, loop, injected[0])
    return InstrumentResult(
        "INSTRUMENTED",
        f"injected_epoch_eval: 在训练循环末尾注入每 epoch 评估打印（读 {metric}）",
        rewritten,
        injected,
    )


# --------------------------------------------------------------------------- #
# 内部工具（AST 定位 + 语义等价文本改写）
# --------------------------------------------------------------------------- #


def _parse(src: str) -> ast.Module:
    try:
        return ast.parse(src)
    except SyntaxError:
        return ast.Module(body=[], type_ignores=[])


def _find_training_loop(tree: ast.Module) -> ast.For | None:
    """找到训练循环（源码顺序取最早）：`for ... in range/enumerate(...)` 且循环体含训练信号。

    只用 BFS（ast.walk）会命中辅助函数里更早定义的非训练循环（H1，code-review）——
    误注入产生虚假 `[Epoch]` 行污染 eval 曲线 / 缺指标 dict 时 NameError。
    因此按 lineno 升序取最早，且要求循环体内有训练信号（.backward / optimizer.step /
    model.train / zero_grad）才认定是训练循环。
    """
    candidates = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.For) and _is_range_or_enumerate(n.iter) and _has_training_signal(n)
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda n: n.lineno)


def _has_training_signal(loop: ast.For) -> bool:
    """循环体内是否存在训练机制调用（backward / optimizer.step / model.train / zero_grad）。

    空循环或纯数据准备的循环（如 prepare 辅助函数）不算训练循环。
    """
    for node in ast.walk(loop):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in (
                "backward", "step", "zero_grad", "train", "optimize",
            ):
                return True
            if isinstance(f, ast.Name) and f.id in ("backward", "zero_grad"):
                return True
    return False


def _is_range_or_enumerate(iter_node: ast.expr) -> bool:
    if not isinstance(iter_node, ast.Call):
        return False
    f = iter_node.func
    if isinstance(f, ast.Name) and f.id in ("range", "enumerate"):
        return True
    if isinstance(f, ast.Attribute) and f.attr in ("range", "enumerate"):
        return True
    return False


def _loop_epoch_var(loop: ast.For) -> str | None:
    """训练循环的 epoch 变量名；非单 Name 目标（如 `for epoch, batch in enumerate`）返回 None。

    None → instrument 拒绝（注入会引用不存在的 epoch 变量，违反语义等价承诺，H2）。
    """
    if isinstance(loop.target, ast.Name):
        return loop.target.id
    return None


def _has_epoch_eval_print(src: str, loop: ast.For) -> bool:
    segment = ast.get_source_segment(src, loop)
    if segment is None:
        return False
    return bool(_EPOCH_EVAL_LINE.search(segment))


def _has_best_checkpoint(tree: ast.Module, src: str) -> bool:
    """AST 检测 best checkpoint 保存调用：save(...) 的实参含 "best"（忽略大小写）。

    覆盖 torch.save(model.state_dict(), "best_model.pt") / model.save("best.pt")
    / checkpoint.save(f"best_{epoch}.pt") 等常见写法。
    """
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        is_save = (isinstance(func, ast.Attribute) and func.attr == "save") or (
            isinstance(func, ast.Name) and func.id == "save"
        )
        if not is_save:
            continue
        # 收集 save 调用的字符串实参 + JoinedStr 片段（文件名）
        for arg in list(node.args) + [kw.value for kw in node.keywords]:
            text = _arg_text(arg)
            if text is not None and "best" in text.lower():
                return True
    return False


def _arg_text(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = [p.value for p in node.values if isinstance(p, ast.Constant) and isinstance(p.value, str)]
        return "".join(parts)
    return None


def _find_metric_source(loop: ast.For) -> str | None:
    """循环体**直接语句**中第一个含 L2/PVB/EPE 三键的字面量 dict 的目标变量名。

    仅接受无条件（直属于 loop.body）的赋值——条件分支内赋值在循环末尾注入可能
    引用未绑定变量 → NameError（H2，语义等价承诺）。不递归进 if/for 子块。
    """
    for node in loop.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and isinstance(node.value, ast.Dict):
                keys = {
                    k.value
                    for k in node.value.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)
                }
                if {"L2", "PVB", "EPE"} <= keys:
                    return target.id
    return None


def _detect_eol(src: str) -> str:
    """检测源码主导换行符（CRLF 脚本保持 CRLF，避免注入行混合行尾，L1）。"""
    if "\r\n" in src:
        return "\r\n"
    return "\n"


def _insert_after_last_body_stmt(src: str, loop: ast.For, stmt: str) -> str:
    """在训练循环最后一条语句之后插入 stmt（保持循环体缩进），其余源码逐字节不变。

    L1（code-review）：注入行沿用源文件主导换行符，避免 CRLF 脚本出现混合行尾。
    """
    if not loop.body:
        return src
    last = loop.body[-1]
    end_lineno = getattr(last, "end_lineno", last.lineno)  # 1-based
    first_col = loop.body[0].col_offset
    indent = " " * first_col
    eol = _detect_eol(src)
    lines = src.splitlines(keepends=True)
    if end_lineno - 1 >= len(lines):
        return src
    insert = indent + stmt + eol
    lines.insert(end_lineno, insert)  # 插到 end_lineno 行之后
    return "".join(lines)
