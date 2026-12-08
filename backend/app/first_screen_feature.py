"""首屏字节核算报告与取件入口。

发布侧按“一次导航”归集网络事件：跨文档跳转时，旧文档未交回的采样留在原导航，
新文档所需资源进入新导航，坐席操作后才加载的内容单独归类、不计入首屏合计。
响应体大小是压缩前磁盘大小，只作对照；合计与额度只认实际传输量。
取件入口消费冷启动报告的传输量记录，按终端实际已收代码核算真实待传输量，
当天剩余额度在服务端强制扣减，额度用尽的终端不能继续领取。
"""
from __future__ import annotations

from contextlib import closing
import csv
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sqlite3

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/first-screen", tags=["首屏核算报告"])
pickup_router = APIRouter(prefix="/api/pickup", tags=["取件入口"])

CAT_OLD_DOC = "旧文档发起"
CAT_FINAL_DOC = "最终文档所需"
CAT_POST_OP = "坐席后加载"

ROUND_OPEN = "录制中"
ROUND_CLOSED = "已结束"

# 当天剩余额度：够任意一台终端完成更新，不够两台，先领先得。
DAILY_QUOTA = 18000

# 更新包构成：取件入口消费冷启动报告，按来源地址取该轮网络记录的实际传输量。
PACKAGE = [
    {"piece": "entry_doc", "label": "入口文档", "source_url": "/"},
    {"piece": "shared_script", "label": "共享脚本", "source_url": "/desk/client.js"},
    {"piece": "desk_main", "label": "分类台主脚本", "source_url": "/desk/main.js"},
]

TERMINAL_SEED = [
    {"id": "T-01", "name": "门店终端一", "note": "已有共享脚本", "cache": ["shared_script"]},
    {"id": "T-02", "name": "门店终端二", "note": "只取过入口文档", "cache": ["entry_doc"]},
]

# 事件元组：(地址, 类型, 响应体大小, 实际传输量, 缓存命中, 坐席操作后加载, 已交回)
SEED_ROUNDS = [
    {
        "seed_key": "cold",
        "name": "冷启动",
        "path": "清空浏览器缓存后从首页进入分类台",
        "navigations": [
            {
                "url": "/",
                "title": "首页",
                "events": [
                    ("/", "文档", 4096, 1536, 0, 0, 1),
                    ("/assets/index.css", "样式", 24800, 4019, 0, 0, 1),
                    ("/assets/index.js", "脚本", 152000, 18244, 0, 0, 1),
                    ("/assets/logo.png", "图片", 2860, 2860, 0, 0, 1),
                    ("/api/overview", "接口", 856, 856, 0, 0, 0),
                ],
            },
            {
                "url": "/desk/index.html",
                "title": "分类台",
                "events": [
                    ("/desk/index.html", "文档", 2980, 1204, 0, 0, 1),
                    ("/desk/desk.css", "样式", 9120, 2310, 0, 0, 1),
                    ("/desk/client.js", "脚本", 22140, 6442, 0, 0, 1),
                    ("/desk/main.js", "脚本", 38600, 9860, 0, 0, 1),
                    ("/api/intent/recent", "接口", 12340, 5028, 0, 0, 1),
                    ("/api/intent/predict", "接口", 620, 620, 0, 1, 1),
                ],
            },
        ],
    },
    {
        "seed_key": "reentry",
        "name": "同标签再次进入",
        "path": "同一标签页再次从首页进入分类台",
        "navigations": [
            {
                "url": "/",
                "title": "首页",
                "events": [
                    ("/", "文档", 4096, 1536, 0, 0, 1),
                    ("/assets/index.css", "样式", 24800, 0, 1, 0, 1),
                    ("/assets/index.js", "脚本", 152000, 0, 1, 0, 1),
                    ("/assets/logo.png", "图片", 2860, 0, 1, 0, 1),
                    ("/api/overview", "接口", 860, 860, 0, 0, 1),
                ],
            },
            {
                "url": "/desk/index.html",
                "title": "分类台",
                "events": [
                    ("/desk/index.html", "文档", 2980, 1204, 0, 0, 1),
                    ("/desk/desk.css", "样式", 9120, 0, 1, 0, 1),
                    ("/desk/client.js", "脚本", 22140, 0, 1, 0, 1),
                    ("/desk/main.js", "脚本", 38600, 0, 1, 0, 1),
                    ("/api/intent/recent", "接口", 12348, 1290, 0, 0, 1),
                ],
            },
        ],
    },
    {
        "seed_key": "direct",
        "name": "直接访问业务模块",
        "path": "清空缓存后直接打开业务模块",
        "navigations": [
            {
                "url": "/conversation_source",
                "title": "业务模块",
                "events": [
                    ("/conversation_source", "文档", 4096, 1536, 0, 0, 1),
                    ("/assets/index.css", "样式", 24800, 4019, 0, 0, 1),
                    ("/assets/index.js", "脚本", 152000, 18244, 0, 0, 1),
                    ("/assets/logo.png", "图片", 2860, 2860, 0, 0, 1),
                    ("/api/conversation_source?page=1&size=20", "接口", 3120, 3120, 0, 0, 1),
                ],
            },
        ],
    },
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    path = Path(os.environ.get("FIRST_SCREEN_DB", "runtime/first_screen.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def ensure_schema() -> None:
    with closing(connect()) as db, db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS rounds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                seed_key TEXT UNIQUE,
                name TEXT NOT NULL,
                path TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                closed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS navigations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                round_id INTEGER NOT NULL,
                nav_no INTEGER NOT NULL,
                client_id TEXT,
                url TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE (round_id, nav_no),
                UNIQUE (round_id, client_id)
            );
            CREATE TABLE IF NOT EXISTS events (
                event_id TEXT PRIMARY KEY,
                round_id INTEGER NOT NULL,
                nav_id INTEGER NOT NULL,
                url TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                body_size INTEGER NOT NULL,
                transfer_size INTEGER NOT NULL,
                from_cache INTEGER NOT NULL DEFAULT 0,
                post_interaction INTEGER NOT NULL DEFAULT 0,
                returned INTEGER NOT NULL DEFAULT 1,
                seq INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS quota (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                remaining INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS terminals (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                cache_pieces TEXT NOT NULL,
                receipt INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS deliveries (
                terminal_id TEXT NOT NULL,
                piece TEXT NOT NULL,
                delivered_at TEXT NOT NULL,
                PRIMARY KEY (terminal_id, piece)
            );
            CREATE TABLE IF NOT EXISTS claims (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                terminal_id TEXT NOT NULL,
                pieces TEXT NOT NULL,
                charged INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )


def ensure_seed() -> None:
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT COUNT(*) AS c FROM rounds").fetchone()["c"]:
            return
        stamp = now()
        for spec in SEED_ROUNDS:
            cur = db.execute(
                "INSERT INTO rounds(seed_key, name, path, status, created_at, closed_at)"
                " VALUES(?,?,?,?,?,?)",
                (spec["seed_key"], spec["name"], spec["path"], ROUND_CLOSED, stamp, stamp),
            )
            round_id = cur.lastrowid
            for nav_no, nav in enumerate(spec["navigations"], start=1):
                cur = db.execute(
                    "INSERT INTO navigations(round_id, nav_no, client_id, url, title, created_at)"
                    " VALUES(?,?,NULL,?,?,?)",
                    (round_id, nav_no, nav["url"], nav["title"], stamp),
                )
                nav_id = cur.lastrowid
                for seq, (url, kind, body, transfer, cache, post, returned) in enumerate(
                    nav["events"], start=1
                ):
                    db.execute(
                        "INSERT INTO events(event_id, round_id, nav_id, url, resource_type,"
                        " body_size, transfer_size, from_cache, post_interaction, returned, seq)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            f"seed-{spec['seed_key']}-n{nav_no}-e{seq}",
                            round_id,
                            nav_id,
                            url,
                            kind,
                            body,
                            transfer,
                            cache,
                            post,
                            returned,
                            seq,
                        ),
                    )
        db.execute("INSERT INTO quota(id, remaining) VALUES(1, ?)", (DAILY_QUOTA,))
        for terminal in TERMINAL_SEED:
            db.execute(
                "INSERT INTO terminals(id, name, note, cache_pieces, receipt) VALUES(?,?,?,?,0)",
                (
                    terminal["id"],
                    terminal["name"],
                    terminal["note"],
                    json.dumps(terminal["cache"], ensure_ascii=False),
                ),
            )


def category_of(event: sqlite3.Row, is_final_nav: bool) -> str:
    """坐席操作后加载的单独归类；其余按所在导航是否为最终文档区分。"""
    if event["post_interaction"]:
        return CAT_POST_OP
    return CAT_FINAL_DOC if is_final_nav else CAT_OLD_DOC


def round_report(db: sqlite3.Connection, round_id: int) -> dict:
    rnd = db.execute("SELECT * FROM rounds WHERE id=?", (round_id,)).fetchone()
    if rnd is None:
        raise HTTPException(404, f"录制轮次 {round_id} 不存在")
    navs = db.execute(
        "SELECT * FROM navigations WHERE round_id=? ORDER BY nav_no", (round_id,)
    ).fetchall()
    final_nav_id = navs[-1]["id"] if navs else None
    totals = dict(
        first_transfer=0, post_transfer=0, first_body=0, post_body=0,
        cache_hits=0, events=0, unreturned=0,
    )
    navigations = []
    for nav in navs:
        rows = db.execute(
            "SELECT * FROM events WHERE nav_id=? ORDER BY seq", (nav["id"],)
        ).fetchall()
        items = []
        sub = dict(first_transfer=0, post_transfer=0, body=0, cache=0, unreturned=0)
        for event in rows:
            category = category_of(event, nav["id"] == final_nav_id)
            items.append(
                {
                    "event_id": event["event_id"],
                    "url": event["url"],
                    "type": event["resource_type"],
                    "category": category,
                    "body_size": event["body_size"],
                    "transfer_size": event["transfer_size"],
                    "from_cache": bool(event["from_cache"]),
                    "returned": bool(event["returned"]),
                }
            )
            if category == CAT_POST_OP:
                sub["post_transfer"] += event["transfer_size"]
                totals["post_transfer"] += event["transfer_size"]
                totals["post_body"] += event["body_size"]
            else:
                sub["first_transfer"] += event["transfer_size"]
                totals["first_transfer"] += event["transfer_size"]
                totals["first_body"] += event["body_size"]
            sub["body"] += event["body_size"]
            if event["from_cache"]:
                sub["cache"] += 1
                totals["cache_hits"] += 1
            if not event["returned"]:
                sub["unreturned"] += 1
                totals["unreturned"] += 1
            totals["events"] += 1
        navigations.append(
            {
                "nav_no": nav["nav_no"],
                "label": f"NAV-{nav['nav_no']}",
                "url": nav["url"],
                "title": nav["title"],
                "is_final": nav["id"] == final_nav_id,
                "role": CAT_FINAL_DOC if nav["id"] == final_nav_id else CAT_OLD_DOC,
                "items": items,
                "subtotal": sub,
            }
        )
    notes = ["响应体大小是压缩前磁盘大小，仅作对照，不计入网络流量与额度核算"]
    if len(navigations) > 1:
        notes.append(
            f"本轮跨 {len(navigations)} 份文档，旧文档发起的请求保留在原导航，不并入最终文档"
        )
    for nav in navigations:
        if nav["subtotal"]["unreturned"]:
            notes.append(
                f"{nav['label']} 含 {nav['subtotal']['unreturned']} 条未交回采样，仍归属该导航"
            )
    return {
        "round": {
            "id": rnd["id"],
            "name": rnd["name"],
            "path": rnd["path"],
            "status": rnd["status"],
            "created_at": rnd["created_at"],
            "closed_at": rnd["closed_at"],
        },
        "navigations": navigations,
        "totals": {
            "首屏传输合计": totals["first_transfer"],
            "坐席后传输": totals["post_transfer"],
            "首屏响应体合计": totals["first_body"],
            "坐席后响应体": totals["post_body"],
            "缓存命中": totals["cache_hits"],
            "事件数": totals["events"],
            "导航数": len(navigations),
            "未交回": totals["unreturned"],
        },
        "notes": notes,
    }


class RoundPayload(BaseModel):
    name: str = Field(default="实际采集", max_length=60)
    path: str = Field(default="实际导航采集", max_length=120)


class NavigationPayload(BaseModel):
    client_id: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=500)
    title: str = Field(default="", max_length=120)


class EventPayload(BaseModel):
    event_id: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=500)
    resource_type: str = Field(default="其他", max_length=20)
    body_size: int = Field(default=0, ge=0)
    transfer_size: int = Field(default=0, ge=0)
    from_cache: bool = False
    post_interaction: bool = False
    returned: bool = True


class CollectPayload(BaseModel):
    navigation: NavigationPayload
    events: list[EventPayload] = Field(default_factory=list, max_length=2000)


def insert_events(db: sqlite3.Connection, round_id: int, nav_id: int, events: list[EventPayload]):
    """已收到的事件只记一次：event_id 为主键，重复上报按去重处理。"""
    accepted = duplicates = 0
    seq = db.execute(
        "SELECT COALESCE(MAX(seq),0) AS s FROM events WHERE nav_id=?", (nav_id,)
    ).fetchone()["s"]
    for event in events:
        seq += 1
        cur = db.execute(
            "INSERT OR IGNORE INTO events(event_id, round_id, nav_id, url, resource_type,"
            " body_size, transfer_size, from_cache, post_interaction, returned, seq)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                event.event_id,
                round_id,
                nav_id,
                event.url,
                event.resource_type,
                event.body_size,
                event.transfer_size,
                int(event.from_cache),
                int(event.post_interaction),
                int(event.returned),
                seq,
            ),
        )
        if cur.rowcount:
            accepted += 1
        else:
            duplicates += 1
    return accepted, duplicates


def collect_into(db: sqlite3.Connection, round_id: int, payload: CollectPayload) -> dict:
    rnd = db.execute("SELECT * FROM rounds WHERE id=?", (round_id,)).fetchone()
    if rnd is None:
        raise HTTPException(404, f"录制轮次 {round_id} 不存在")
    if rnd["status"] != ROUND_OPEN:
        raise HTTPException(409, "本轮录制已结束（标签页已关闭），不能再归入新事件")
    nav = db.execute(
        "SELECT * FROM navigations WHERE round_id=? AND client_id=?",
        (round_id, payload.navigation.client_id),
    ).fetchone()
    if nav is None:
        # 每一次导航独立编号；下一次采集拿到新编号，不会归到旧首页。
        nav_no = db.execute(
            "SELECT COALESCE(MAX(nav_no),0) AS n FROM navigations WHERE round_id=?",
            (round_id,),
        ).fetchone()["n"] + 1
        cur = db.execute(
            "INSERT INTO navigations(round_id, nav_no, client_id, url, title, created_at)"
            " VALUES(?,?,?,?,?,?)",
            (
                round_id,
                nav_no,
                payload.navigation.client_id,
                payload.navigation.url,
                payload.navigation.title,
                now(),
            ),
        )
        nav_id = cur.lastrowid
    else:
        nav_id, nav_no = nav["id"], nav["nav_no"]
    accepted, duplicates = insert_events(db, round_id, nav_id, payload.events)
    return {
        "recorded": True,
        "round_id": round_id,
        "nav_no": nav_no,
        "nav_label": f"NAV-{nav_no}",
        "accepted": accepted,
        "duplicates": duplicates,
    }


@router.get("/rounds")
def list_rounds() -> dict:
    with closing(connect()) as db:
        ids = db.execute("SELECT id FROM rounds ORDER BY id").fetchall()
        items = []
        for row in ids:
            report = round_report(db, row["id"])
            items.append({**report["round"], "totals": report["totals"]})
    return {"items": items}


@router.post("/rounds")
def create_round(payload: RoundPayload) -> dict:
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        cur = db.execute(
            "INSERT INTO rounds(seed_key, name, path, status, created_at) VALUES(NULL,?,?,?,?)",
            (
                payload.name.strip() or "实际采集",
                payload.path.strip() or "实际导航采集",
                ROUND_OPEN,
                now(),
            ),
        )
        return {"ok": True, "round_id": cur.lastrowid}


@router.get("/rounds/{round_id}/report")
def get_report(round_id: int) -> dict:
    with closing(connect()) as db:
        return round_report(db, round_id)


@router.post("/rounds/{round_id}/collect")
def collect(round_id: int, payload: CollectPayload) -> dict:
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        return collect_into(db, round_id, payload)


@router.post("/collect")
def collect_auto(payload: CollectPayload) -> dict:
    """页面探针入口：归入当前进行中的录制轮次；没有进行中的轮次则落不了笔。"""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT id FROM rounds WHERE status=? ORDER BY id DESC LIMIT 1", (ROUND_OPEN,)
        ).fetchone()
        if row is None:
            return {"recorded": False, "reason": "没有进行中的录制轮次"}
        return collect_into(db, row["id"], payload)


@router.post("/rounds/{round_id}/close")
def close_round(round_id: int) -> dict:
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        rnd = db.execute("SELECT * FROM rounds WHERE id=?", (round_id,)).fetchone()
        if rnd is None:
            raise HTTPException(404, f"录制轮次 {round_id} 不存在")
        if rnd["status"] == ROUND_CLOSED:
            return {"ok": True, "message": "本轮录制已结束，标签页已关闭"}
        db.execute(
            "UPDATE rounds SET status=?, closed_at=? WHERE id=?",
            (ROUND_CLOSED, now(), round_id),
        )
        return {"ok": True, "message": "本轮录制已结束（标签页已关闭）"}


@router.get("/rounds/{round_id}/reconcile")
def reconcile(round_id: int) -> dict:
    """逐项核对：报告里的每个总数都要能对回同轮网络记录。"""
    with closing(connect()) as db:
        report = round_report(db, round_id)
        agg = db.execute(
            "SELECT COUNT(*) AS c,"
            " COALESCE(SUM(transfer_size),0) AS t,"
            " COALESCE(SUM(body_size),0) AS b,"
            " COALESCE(SUM(CASE WHEN from_cache=1 THEN 1 ELSE 0 END),0) AS cache,"
            " COALESCE(SUM(CASE WHEN post_interaction=1 THEN transfer_size ELSE 0 END),0) AS post_t,"
            " COALESCE(SUM(CASE WHEN post_interaction=1 THEN body_size ELSE 0 END),0) AS post_b"
            " FROM events WHERE round_id=?",
            (round_id,),
        ).fetchone()

        def event_ids(where: str) -> list[str]:
            return [
                row["event_id"]
                for row in db.execute(
                    f"SELECT event_id FROM events WHERE round_id=? AND {where}"
                    " ORDER BY nav_id, seq",
                    (round_id,),
                )
            ]

        first_ids = event_ids("post_interaction=0")
        checks = [
            {
                "label": "首屏传输合计",
                "report": report["totals"]["首屏传输合计"],
                "records": agg["t"] - agg["post_t"],
                "event_ids": first_ids,
            },
            {
                "label": "坐席后传输",
                "report": report["totals"]["坐席后传输"],
                "records": agg["post_t"],
                "event_ids": event_ids("post_interaction=1"),
            },
            {
                "label": "首屏响应体合计（不计入流量）",
                "report": report["totals"]["首屏响应体合计"],
                "records": agg["b"] - agg["post_b"],
                "event_ids": first_ids,
            },
            {
                "label": "缓存命中",
                "report": report["totals"]["缓存命中"],
                "records": agg["cache"],
                "event_ids": event_ids("from_cache=1"),
            },
        ]
        for check in checks:
            check["event_count"] = len(check["event_ids"])
            check["match"] = check["report"] == check["records"]
        duplicates = db.execute(
            "SELECT COUNT(*) - COUNT(DISTINCT event_id) AS d FROM events WHERE round_id=?",
            (round_id,),
        ).fetchone()["d"]
        orphans = db.execute(
            "SELECT COUNT(*) AS c FROM events e"
            " LEFT JOIN navigations n ON n.id=e.nav_id AND n.round_id=e.round_id"
            " WHERE e.round_id=? AND n.id IS NULL",
            (round_id,),
        ).fetchone()["c"]
        anomalies = []
        if duplicates:
            anomalies.append(f"重复事件 {duplicates} 条")
        if orphans:
            anomalies.append(f"跨导航孤儿事件 {orphans} 条")
        ok = all(check["match"] for check in checks) and not anomalies
        return {
            "ok": ok,
            "round_id": round_id,
            "checks": checks,
            "anomalies": anomalies,
        }


@router.get("/rounds/{round_id}/export")
def export_round(round_id: int) -> StreamingResponse:
    """导出本轮资源清单；导航编号与明细页一致。"""
    with closing(connect()) as db:
        report = round_report(db, round_id)
    output = io.StringIO()
    output.write("﻿")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(
        ["导航编号", "导航地址", "资源", "类型", "类别", "响应体大小", "实际传输量", "缓存命中", "交回状态"]
    )

    def safe(value):
        text = str(value)
        return "'" + text if text.startswith(("=", "+", "-", "@")) else text

    for nav in report["navigations"]:
        for item in nav["items"]:
            writer.writerow(
                [
                    nav["label"],
                    safe(nav["url"]),
                    safe(item["url"]),
                    item["type"],
                    item["category"],
                    item["body_size"],
                    item["transfer_size"],
                    "是" if item["from_cache"] else "否",
                    "已交回" if item["returned"] else "未交回",
                ]
            )
    totals = report["totals"]
    writer.writerow(["首屏传输合计", "", "", "", "", "", totals["首屏传输合计"], "", ""])
    writer.writerow(["坐席后传输", "", "", "", "", "", totals["坐席后传输"], "", ""])
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="first-screen-round-{round_id}.csv"'
        },
    )


# ---------- 取件入口：消费冷启动报告，核算终端真实传输额度 ----------


def package_pieces(db: sqlite3.Connection) -> list[dict]:
    """更新包各件的传输量直接读冷启动轮的网络记录，不照抄标价。"""
    cold = db.execute("SELECT id FROM rounds WHERE seed_key='cold'").fetchone()
    pieces = []
    for piece in PACKAGE:
        row = None
        if cold is not None:
            row = db.execute(
                "SELECT e.event_id, e.transfer_size, e.body_size, n.nav_no"
                " FROM events e JOIN navigations n ON n.id = e.nav_id"
                " WHERE e.round_id=? AND e.url=? AND e.post_interaction=0"
                " ORDER BY n.nav_no, e.seq LIMIT 1",
                (cold["id"], piece["source_url"]),
            ).fetchone()
        pieces.append(
            {
                **piece,
                "transfer_size": row["transfer_size"] if row else 0,
                "body_size": row["body_size"] if row else 0,
                "source_event": row["event_id"] if row else None,
                "source_nav": f"NAV-{row['nav_no']}" if row else None,
            }
        )
    return pieces


def pickup_state(db: sqlite3.Connection) -> dict:
    quota = db.execute("SELECT remaining FROM quota WHERE id=1").fetchone()["remaining"]
    pieces = package_pieces(db)
    terminals = []
    for terminal in db.execute("SELECT * FROM terminals ORDER BY id"):
        cache = json.loads(terminal["cache_pieces"])
        delivered = [
            row["piece"]
            for row in db.execute(
                "SELECT piece FROM deliveries WHERE terminal_id=? ORDER BY rowid",
                (terminal["id"],),
            )
        ]
        have = set(cache) | set(delivered)
        pending = [piece for piece in pieces if piece["piece"] not in have]
        needed = sum(piece["transfer_size"] for piece in pending)
        complete = not pending
        receipt = bool(terminal["receipt"])
        if complete:
            status = "已签收·可离线办案" if receipt else "可离线办案（签收未回传）"
        elif needed <= quota:
            status = "可接着取件"
        else:
            status = "额度不足"
        terminals.append(
            {
                "id": terminal["id"],
                "name": terminal["name"],
                "note": terminal["note"],
                "cache_pieces": cache,
                "delivered_pieces": delivered,
                "pending_pieces": [piece["piece"] for piece in pending],
                "pending_detail": pending,
                "needed_transfer": needed,
                "quota_remaining": quota,
                "can_claim": bool(pending) and needed <= quota,
                "can_work_offline": complete,
                "can_continue_pickup": bool(pending),
                "receipt": receipt,
                "status": status,
            }
        )
    return {
        "daily_quota": DAILY_QUOTA,
        "quota_remaining": quota,
        "package": pieces,
        "package_total": sum(piece["transfer_size"] for piece in pieces),
        "terminals": terminals,
    }


class TerminalPayload(BaseModel):
    terminal_id: str = Field(min_length=1, max_length=40)


@pickup_router.get("/state")
def get_pickup_state() -> dict:
    with closing(connect()) as db:
        return pickup_state(db)


@pickup_router.post("/claim")
def claim(payload: TerminalPayload) -> dict:
    """领取更新：额度在服务端原子扣减，不够就拒，不看页面上的数字。"""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        terminal = db.execute(
            "SELECT * FROM terminals WHERE id=?", (payload.terminal_id,)
        ).fetchone()
        if terminal is None:
            raise HTTPException(404, f"终端 {payload.terminal_id} 未登记")
        state = pickup_state(db)
        current = next(item for item in state["terminals"] if item["id"] == terminal["id"])
        pending = current["pending_detail"]
        if not pending:
            raise HTTPException(409, "更新包已全部到账，无需重复领取")
        needed = current["needed_transfer"]
        remaining = state["quota_remaining"]
        if needed > remaining:
            raise HTTPException(
                409, f"当天剩余额度不足：还需 {needed} 字节，剩余 {remaining} 字节"
            )
        stamp = now()
        for piece in pending:
            db.execute(
                "INSERT INTO deliveries(terminal_id, piece, delivered_at) VALUES(?,?,?)",
                (terminal["id"], piece["piece"], stamp),
            )
        db.execute("UPDATE quota SET remaining = remaining - ? WHERE id=1", (needed,))
        db.execute(
            "INSERT INTO claims(terminal_id, pieces, charged, created_at) VALUES(?,?,?,?)",
            (
                terminal["id"],
                json.dumps([piece["piece"] for piece in pending], ensure_ascii=False),
                needed,
                stamp,
            ),
        )
        message = f"{terminal['name']} 已领取 {needed} 字节更新，代码已下发"
    with closing(connect()) as db:
        return {"ok": True, "message": message, "state": pickup_state(db)}


@pickup_router.post("/receipt")
def receipt(payload: TerminalPayload) -> dict:
    """签收回传：只确认实际收齐的代码；回传丢失不影响已下发的代码。"""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        terminal = db.execute(
            "SELECT * FROM terminals WHERE id=?", (payload.terminal_id,)
        ).fetchone()
        if terminal is None:
            raise HTTPException(404, f"终端 {payload.terminal_id} 未登记")
        state = pickup_state(db)
        current = next(item for item in state["terminals"] if item["id"] == terminal["id"])
        if current["pending_pieces"]:
            raise HTTPException(409, "代码未收齐，不能签收")
        if terminal["receipt"]:
            return {"ok": True, "message": "签收已回传过，不重复登记", "state": pickup_state(db)}
        db.execute("UPDATE terminals SET receipt=1 WHERE id=?", (terminal["id"],))
        message = f"{terminal['name']} 签收已回传"
    with closing(connect()) as db:
        return {"ok": True, "message": message, "state": pickup_state(db)}


@pickup_router.post("/reset")
def reset_pickup() -> dict:
    """演示复位：恢复当天额度与两台终端的初始缓存。"""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM deliveries")
        db.execute("DELETE FROM claims")
        db.execute("UPDATE quota SET remaining=? WHERE id=1", (DAILY_QUOTA,))
        for terminal in TERMINAL_SEED:
            db.execute(
                "UPDATE terminals SET cache_pieces=?, receipt=0 WHERE id=?",
                (json.dumps(terminal["cache"], ensure_ascii=False), terminal["id"]),
            )
    with closing(connect()) as db:
        return {"ok": True, "message": "演示已重置", "state": pickup_state(db)}


ensure_schema()
ensure_seed()
