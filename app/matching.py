"""自动识别与匹配算法（§6）。"""
from __future__ import annotations

from .utils import find_student_ids, normalize_name_text


def build_roster(students):
    """students: 学生行列表（已启用）。"""
    by_id = {s["id"]: s for s in students}
    by_name: dict[str, list] = {}
    by_exam: dict[str, list] = {}
    for s in students:
        by_name.setdefault(normalize_name_text(s["name"]), []).append(s)
        if s["exam_no"]:
            by_exam.setdefault(normalize_name_text(s["exam_no"]), []).append(s)
    return {"by_id": by_id, "by_name": by_name, "by_exam": by_exam, "students": students}


def _names_in_text(text: str, roster) -> list[str]:
    """按姓名长度降序扫描，长名优先（避免“张三”误匹配“张三丰”）。"""
    norm = normalize_name_text(text)
    hits: list[str] = []
    for name in sorted(roster["by_name"].keys(), key=len, reverse=True):
        if not name:
            continue
        if name in norm:
            if any(name in hit for hit in hits):
                continue
            hits.append(name)
    return hits


def match_filename(filename: str, roster) -> dict:
    """返回 {status, student_id, name, note}。

    status: matched / unmatched / dup_name / multi_match / conflict
    """
    text = filename or ""
    # 同一学号重复出现（如 "2023001_2023001_张三.pdf"）只算一个；去重后再判多匹配
    ids = list(dict.fromkeys(i for i in find_student_ids(text) if i in roster["by_id"]))
    names = _names_in_text(text, roster)

    if len(ids) > 1:
        return {"status": "multi_match", "student_id": None, "name": None,
                "note": "文件名含多个学号：" + "、".join(sorted(set(ids)))}

    if len(ids) == 1:
        sid = ids[0]
        target = roster["by_id"][sid]
        # 学号与姓名指向不同人 → 冲突
        name_students = {s["id"] for n in names for s in roster["by_name"][n]}
        if name_students and sid not in name_students:
            other = "、".join(
                f"{s['id']}{s['name']}" for s in roster["students"] if s["id"] in (name_students - {sid})
            )
            return {"status": "conflict", "student_id": None, "name": target["name"],
                    "note": f"学号 {sid} 与文件名中的姓名指向不同学生（{other}）"}
        return {"status": "matched", "student_id": sid, "name": target["name"], "note": "学号匹配"}

    if not names:
        return {"status": "unmatched", "student_id": None, "name": None, "note": "未识别到姓名或学号"}

    candidates = []
    for n in names:
        candidates.extend(roster["by_name"][n])
    uniq = {s["id"]: s for s in candidates}
    if len(uniq) == 1:
        s = next(iter(uniq.values()))
        # 名单中存在同名 → 重名需手动
        if len(roster["by_name"][normalize_name_text(s["name"])]) > 1:
            return {"status": "dup_name", "student_id": None, "name": s["name"], "note": "名单中存在同名，请手动指定"}
        return {"status": "matched", "student_id": s["id"], "name": s["name"], "note": "姓名匹配"}
    if len(names) == 1:
        return {"status": "dup_name", "student_id": None, "name": names[0],
                "note": "重名：" + "、".join(f"{s['id']}{s['name']}" for s in uniq.values())}
    return {"status": "multi_match", "student_id": None, "name": "、".join(names),
            "note": "匹配到多名学生：" + "、".join(f"{s['id']}{s['name']}" for s in uniq.values())}


MATCH_LABEL = {
    "matched": "已匹配",
    "unmatched": "未匹配",
    "dup_name": "重名",
    "multi_match": "多匹配",
    "conflict": "冲突",
    "manual_rebound": "已手动改绑",
    "pending": "待处理",
}


def match_grade_row(raw: dict, roster) -> dict:
    """raw: {'no','exam','name','class'}（原始字符串，可为空）。"""
    def s(v):
        return (v or "").strip() if isinstance(v, str) else ("" if v is None else str(v).strip())

    no, exam, name, cls = s(raw.get("no")), s(raw.get("exam")), s(raw.get("name")), s(raw.get("class"))

    if no:
        hit = roster["by_id"].get(no) or roster["by_id"].get(no.zfill(7))
        if hit:
            return {"status": "matched", "student_id": hit["id"], "note": "学号匹配"}
        return {"status": "unmatched", "student_id": None, "note": f"学号 {no} 不在名单"}

    if exam:
        hits = roster["by_exam"].get(normalize_name_text(exam), [])
        if len(hits) == 1:
            return {"status": "matched", "student_id": hits[0]["id"], "note": "考号匹配"}
        if len(hits) > 1:
            return {"status": "multi_match", "student_id": None, "note": f"考号 {exam} 对应多名学生"}

    if name:
        hits = roster["by_name"].get(normalize_name_text(name), [])
        if cls:
            narrowed = [x for x in hits if normalize_name_text(x["class_name"]) == normalize_name_text(cls)]
            if len(narrowed) == 1:
                return {"status": "matched", "student_id": narrowed[0]["id"], "note": "姓名+班级匹配"}
            if len(narrowed) > 1:
                return {"status": "dup_name", "student_id": None, "note": "姓名+班级仍有重名"}
            # 班级收窄为空：填写的班级与系统不一致。绝不能回退成「仅按姓名匹配」——
            # 那会把高一(2)班的学生成绩发给高一(1)班的同名同学。
            return {"status": "conflict", "student_id": None, "note": "班级不一致，请核对"}
        if len(hits) == 1:
            return {"status": "matched", "student_id": hits[0]["id"], "note": "姓名匹配"}
        if len(hits) > 1:
            return {"status": "dup_name", "student_id": None, "note": "重名，请手动指定"}
    return {"status": "unmatched", "student_id": None, "note": "无法匹配"}
