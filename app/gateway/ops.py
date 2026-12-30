"""运维接口：看灰度状态、看工单、关工单。全部要带值班令牌（Authorization: Bearer <OPS_TOKEN>）。

GET  /v1/ops/rollout               现在用的灰度配置、最近一次加载错误、最近的改动记录
GET  /v1/ops/tickets?status=open   工单列表，最急的在前
POST /v1/ops/tickets/{id}/close    关闭工单，写明谁关的、怎么处理的
"""
from __future__ import annotations

import hmac
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app.ops.log import OpsLog
from app.ops.rollout import Rollout
from app.ops.tickets import TicketStore


def require_token(token: str):
    """没设置令牌时整组接口不开放，而不是不检查：忘了配置，结果应该是用不了，不是人人都能看。"""
    def check(authorization: str | None = Header(default=None)) -> None:
        if not token:
            raise HTTPException(404, "没有设置 OPS_TOKEN，运维接口不开放")
        given = (authorization or "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(given.encode(), token.encode()):      # 比较耗时固定，不能靠计时猜令牌
            raise HTTPException(401, "需要值班令牌", headers={"WWW-Authenticate": "Bearer"})
    return check


class CloseIn(BaseModel):
    by: str = Field(min_length=1, max_length=40)
    note: str = Field(default="", max_length=500)


def build_ops_router(token: str, rollout: Rollout, tickets: TicketStore, ops_log: OpsLog) -> APIRouter:
    r = APIRouter(prefix="/v1/ops", dependencies=[Depends(require_token(token))])

    @r.get("/rollout")
    def rollout_status():
        return {"config": rollout.current().to_dict(), "error": rollout.error,
                "history": [x for x in ops_log.recent(20) if x["action"].startswith("rollout.")]}

    @r.get("/tickets")
    def list_tickets(status: Literal["open", "closed"] = "open", limit: int = 50):
        return tickets.list(status, max(1, min(limit, 200)))

    @r.post("/tickets/{ticket_id}/close")
    def close_ticket(ticket_id: str, body: CloseIn):
        if not tickets.close(ticket_id, body.by, body.note):
            raise HTTPException(404, "没有这张工单，或者已经关闭")
        return {"ticket_id": ticket_id, "status": "closed"}

    return r
