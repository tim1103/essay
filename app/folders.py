"""文件夹树工具（多级嵌套，仅教师可建；文件夹不改变权限）。"""
from __future__ import annotations

from .db import query


def all_folders() -> list:
    return query("SELECT * FROM folders ORDER BY sort, name")


def build_tree() -> list[dict]:
    rows = all_folders()
    nodes = {r["id"]: {"id": r["id"], "name": r["name"], "parent_id": r["parent_id"], "children": []} for r in rows}
    roots = []
    for r in rows:
        node = nodes[r["id"]]
        if r["parent_id"] and r["parent_id"] in nodes:
            nodes[r["parent_id"]]["children"].append(node)
        else:
            roots.append(node)
    return roots


def path_of(folder_id) -> list[dict]:
    """返回从根到该文件夹的路径（含自身）。"""
    if not folder_id:
        return []
    rows = {r["id"]: r for r in all_folders()}
    chain = []
    cur = rows.get(int(folder_id))
    guard = 0
    while cur is not None and guard < 32:
        chain.append({"id": cur["id"], "name": cur["name"]})
        cur = rows.get(cur["parent_id"]) if cur["parent_id"] else None
        guard += 1
    return list(reversed(chain))


def descendant_ids(folder_id) -> set[int]:
    rows = all_folders()
    children: dict = {}
    for r in rows:
        children.setdefault(r["parent_id"], []).append(r["id"])
    out, stack = set(), [int(folder_id)]
    while stack:
        cur = stack.pop()
        out.add(cur)
        stack.extend(children.get(cur, []))
    return out


def flatten(tree: list[dict], depth: int = 0, out: list | None = None) -> list[dict]:
    out = [] if out is None else out
    for node in tree:
        out.append({**node, "depth": depth})
        flatten(node["children"], depth + 1, out)
    return out


def select_options() -> list[dict]:
    """<select> 用的扁平列表，带缩进层级。"""
    return flatten(build_tree())


def create(name: str, parent_id=None) -> int:
    from .db import execute
    from .utils import now_iso

    cur = execute(
        "INSERT INTO folders (parent_id, name, sort, created_at) VALUES (?,?,0,?)",
        (parent_id or None, name.strip(), now_iso()),
    )
    return cur.lastrowid
