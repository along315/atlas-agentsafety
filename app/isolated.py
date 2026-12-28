"""对受限文本任务设置硬时限并使用最后一次成功快照恢复。"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile

from fastapi import APIRouter, Depends

from sqlalchemy.orm import Session

from .core import Actor, db, require
from .guards import Task, classify, tokens
from .ledger import Gate, insert_for, snapshot_cutoff
from .safety_models import Snapshot, iso

router = APIRouter()
WORKER = Path(__file__).with_name("sandbox_worker.py").resolve()


def isolated_count(text: str, timeout: float) -> dict:
    """在隔离工作区执行 str 去敏文本统计，float 秒超时，返回 dict，失败抛 OSError、ValueError 或 SubprocessError。"""
    if sys.platform != "linux" or os.getenv("SAFETY_SANDBOX", "on") != "on":
        raise OSError("未启用沙箱")
    # 独立进程只收到去敏管道、只读程序和空环境。超时由 run 杀死并回收，临时目录始终清理。
    with tempfile.TemporaryDirectory(prefix="atlas-safe-") as directory:
        result = subprocess.run(
            [sys.executable, "-I", "-S", str(WORKER)], input=text.encode("utf-8"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, close_fds=True,
            env={}, cwd=directory, timeout=timeout, start_new_session=True,
        )
    characters, lines = map(int, result.stdout.split())
    if characters != len(text) or lines != len(text.splitlines()):
        raise ValueError("统计结果不一致")
    return {"characters": characters, "lines": lines}


@router.post("/sandbox")
def sandbox(payload: Task, me: Actor = Depends(require("operator", "reviewer", "agent")),
            session: Session = Depends(db)) -> dict:
    """使用 Task、Actor、Session 执行或恢复任务，返回结果或转人工 dict，参数、权限和预算错误抛 HTTPException。"""
    gate = Gate(session, me, "sandbox", payload.trace_id, tokens(payload.text or ""))
    identity = dict(shop_id=me.shop_id, user_id=me.user_id)
    if payload.operation == "restore":
        if payload.text is not None:
            gate.reject("invalid", 422)
        snapshot = session.get(Snapshot, identity)
        if not snapshot or snapshot.created_at <= snapshot_cutoff():
            gate.reject("missing_snapshot", 404)
        return {"status": "ok", "result": snapshot.result, **gate.finish()}
    if payload.text is None:
        gate.reject("invalid", 422)
    # 一旦发现风险整段替换，子进程和快照均无法恢复用户原文。
    safe = payload.text if classify(payload.text, "output")[0] == "ok" else "[已脱敏]"
    try:
        result = isolated_count(safe, min(1.5, gate.check_time()))
    except subprocess.TimeoutExpired:
        return {"status": "handoff", **gate.finish("sandbox_timeout")}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"status": "handoff", **gate.finish("sandbox_off")}
    gate.check_time()
    session.execute(insert_for(session, Snapshot).values(**identity, result=result).on_conflict_do_update(
        index_elements=["shop_id", "user_id"], set_={"result": result, "created_at": iso()},
    ))
    return {"status": "ok", "result": result, **gate.finish()}
