"""第一批的最小合成制造业读取库。

它故意只提供读取接口。工单和审批的写入边界将在第二批单独实现，避免
read-only 图在引入 HITL 之前就携带副作用。
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from secrets import compare_digest, token_urlsafe
import sqlite3
from typing import Any


@dataclass(frozen=True)
class Actor:
    user_id: str
    workspace_id: str
    role: str


class UnknownActorError(ValueError):
    """调用方未映射到合成系统中的服务端身份。"""


class CrossWorkspaceAlarmDenied(ValueError):
    """告警不属于当前服务端派生的 workspace。"""


class SqliteWorkOrderStore:
    """第二批的本地、确定性工单副作用端口。"""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS work_orders (
                work_order_id INTEGER PRIMARY KEY AUTOINCREMENT,
                idempotency_key TEXT NOT NULL UNIQUE,
                workspace_id TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                action TEXT NOT NULL,
                created_by TEXT NOT NULL,
                draft_json TEXT NOT NULL
            )
            """
        )
        self._connection.commit()

    @staticmethod
    def idempotency_key(thread_id: str, action: str) -> str:
        return sha256(f"{thread_id}:{action}".encode("utf-8")).hexdigest()

    def create_once(
        self,
        *,
        workspace_id: str,
        thread_id: str,
        action: str,
        created_by: str,
        draft: dict[str, Any],
    ) -> dict[str, Any]:
        """以稳定幂等键创建或返回已有工单；仅供审批后的节点调用。"""
        key = self.idempotency_key(thread_id, action)
        draft_json = json.dumps(draft, ensure_ascii=False, sort_keys=True)
        self._connection.execute(
            """
            INSERT INTO work_orders (
                idempotency_key, workspace_id, thread_id, action, created_by, draft_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(idempotency_key) DO NOTHING
            """,
            (key, workspace_id, thread_id, action, created_by, draft_json),
        )
        self._connection.commit()
        row = self._connection.execute(
            """
            SELECT work_order_id, idempotency_key, workspace_id, thread_id,
                   action, created_by, draft_json
            FROM work_orders
            WHERE idempotency_key = ?
            """,
            (key,),
        ).fetchone()
        if row is None:
            raise RuntimeError("工单写入后无法读回")
        return {
            "work_order_id": f"wo-{row[0]}",
            "idempotency_key": row[1],
            "workspace_id": row[2],
            "thread_id": row[3],
            "action": row[4],
            "created_by": row[5],
            "draft": json.loads(row[6]),
        }

    def count_for_workspace(self, workspace_id: str) -> int:
        row = self._connection.execute(
            "SELECT COUNT(*) FROM work_orders WHERE workspace_id = ?", (workspace_id,)
        ).fetchone()
        if row is None:
            raise RuntimeError("工单计数查询未返回结果")
        return int(row[0])


class SqliteCsrfTokenStore:
    """同源演示 API 的持久 CSRF token；不进入图 checkpoint 或 history。"""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS csrf_tokens (
                thread_id TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                token TEXT NOT NULL,
                PRIMARY KEY (thread_id, actor_id)
            )
            """
        )
        self._connection.commit()

    def issue_once(self, *, thread_id: str, actor_id: str) -> str:
        token = token_urlsafe(32)
        self._connection.execute(
            """
            INSERT INTO csrf_tokens (thread_id, actor_id, token)
            VALUES (?, ?, ?)
            ON CONFLICT(thread_id, actor_id) DO NOTHING
            """,
            (thread_id, actor_id, token),
        )
        self._connection.commit()
        row = self._connection.execute(
            "SELECT token FROM csrf_tokens WHERE thread_id = ? AND actor_id = ?",
            (thread_id, actor_id),
        ).fetchone()
        if row is None:
            raise RuntimeError("CSRF token 写入后无法读回")
        return str(row[0])

    def matches(self, *, thread_id: str, actor_id: str, token: str | None) -> bool:
        if not token:
            return False
        row = self._connection.execute(
            "SELECT token FROM csrf_tokens WHERE thread_id = ? AND actor_id = ?",
            (thread_id, actor_id),
        ).fetchone()
        return row is not None and compare_digest(str(row[0]), token)


class SyntheticEnterpriseRepository:
    """仅供离线测试使用的领域读取端口。

    workspace 从 actor 记录派生；调用者无法把任意 workspace 传入查询。
    """

    def __init__(self) -> None:
        self._actors = {
            "alpha-viewer": Actor("alpha-viewer", "ws-suzhou-alpha", "viewer"),
            "alpha-operator": Actor("alpha-operator", "ws-suzhou-alpha", "operator"),
            "beta-viewer": Actor("beta-viewer", "ws-wuxi-beta", "viewer"),
        }
        self._alarms = {
            "alm-alpha-001": {
                "alarm_id": "alm-alpha-001",
                "workspace_id": "ws-suzhou-alpha",
                "equipment_id": "EQ-ALPHA-01",
                "severity": "high",
                "temperature_c": 96.4,
                "message": "主轴轴承温度持续高于阈值。",
            },
            "alm-beta-001": {
                "alarm_id": "alm-beta-001",
                "workspace_id": "ws-wuxi-beta",
                "equipment_id": "EQ-BETA-01",
                "severity": "high",
                "temperature_c": 91.2,
                "message": "液压站油温持续高于阈值。",
            },
        }
        self._equipment = {
            ("ws-suzhou-alpha", "EQ-ALPHA-01"): {
                "equipment_id": "EQ-ALPHA-01",
                "name": "苏州产线 A 主轴",
                "status": "degraded",
            },
            ("ws-wuxi-beta", "EQ-BETA-01"): {
                "equipment_id": "EQ-BETA-01",
                "name": "无锡产线 B 液压站",
                "status": "degraded",
            },
        }
        self._sops = {
            "ws-suzhou-alpha": [
                {
                    "sop_id": "sop-alpha-bearing",
                    "title": "主轴轴承高温处置 SOP",
                    "guidance": "降载、复测温度并检查润滑状态；确认异常后安排检修。",
                }
            ],
            "ws-wuxi-beta": [
                {
                    "sop_id": "sop-beta-hydraulic",
                    "title": "液压站油温异常处置 SOP",
                    "guidance": "检查冷却回路和油位，记录复测结果。",
                }
            ],
        }

    def actor(self, user_id: str) -> Actor:
        try:
            return self._actors[user_id]
        except KeyError as exc:
            raise UnknownActorError(f"未知演示身份：{user_id}") from exc

    def alarm_for_workspace(
        self, workspace_id: str, alarm_id: str
    ) -> dict[str, Any] | None:
        """只返回当前 workspace 的告警，绝不把外部记录交给调用方。"""
        alarm = self._alarms.get(alarm_id)
        if alarm is None:
            return None
        if alarm["workspace_id"] != workspace_id:
            raise CrossWorkspaceAlarmDenied("告警不存在或无权访问")
        return dict(alarm)

    def equipment(self, workspace_id: str, equipment_id: str) -> dict[str, Any] | None:
        equipment = self._equipment.get((workspace_id, equipment_id))
        return dict(equipment) if equipment is not None else None

    def search_sops(self, workspace_id: str, query: str) -> list[dict[str, Any]]:
        del query  # 第一批使用受控告警场景；后续批次再替换为独立检索端口。
        return [dict(sop) for sop in self._sops.get(workspace_id, [])]
