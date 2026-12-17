"""Assistant-status bridge tests: «موسي وصل لفين؟» -> spoken answer.

Run: python -m pytest tests/test_assistant_status.py
 or: python tests/test_assistant_status.py
No browser, no network, no real status file (temp fixtures only).
"""
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_assistant.assistant_status import (
    answer_status_query, detect_status_intent, spoken_summary)
from voice_assistant.core import plan_rules

NOW = datetime(2026, 12, 17, 7, 35, tzinfo=timezone.utc)


def fixture(updated_minutes_ago=5):
    updated = NOW - timedelta(minutes=updated_minutes_ago)
    return {"schema_version": 1, "assistants": [{
        "name": "muse", "display_name_ar": "موسي",
        "updated_at": updated.isoformat(),
        "headline_ar": "شغال على المساعد الصوتي P0",
        "running_tasks": [
            {"title": "المساعد الصوتي P0", "status": "running",
             "progress_note": "إصلاحات الأمان شغالة"},
            {"title": "باك أب الفون كله", "status": "running",
             "progress_note": "وصل ١٢٪"}],
        "latest_reports": [
            {"title": "إصلاح WAKE", "summary_ar": "اتصلح خلط يا بلا",
             "at": updated.isoformat(), "path": ""}],
        "blockers": ["قرار Mozilla"],
        "next_steps": ["تجربة بصوت أحمد"],
    }]}


def write_status(data):
    f = tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8")
    json.dump(data, f, ensure_ascii=False)
    f.close()
    return [Path(f.name)]


def test_intents_match():
    for cmd in ["موسي وصل لفين", "موسي وصل لفين؟", "آخر تقرير",
                "ايه اللي شغال دلوقتي", "الشغل وصل لفين",
                "وصلت لفين في الباك أب", "ايه الاخبار"]:
        assert detect_status_intent(cmd), cmd
    assert detect_status_intent("وصلت لفين في الباك أب")["topic"]


def test_intents_do_not_steal_other_paths():
    # Explicit search/open and news-with-subject stay browser/answers.
    for cmd in ["دور على آخر تقرير", "افتح جوجل", "ايه اخبار الطقس",
                "كم سعر الدولار النهارده", "شغل أغنية"]:
        assert detect_status_intent(cmd) is None, cmd


def test_spoken_summary_fresh():
    paths = write_status(fixture(5))
    text = answer_status_query("موسي وصل لفين", paths=paths, now=NOW)
    assert "شغال على المساعد الصوتي" in text
    assert "باك أب الفون" in text
    assert "آخر تقرير" in text and "اتصلح خلط يا بلا" in text
    assert "قرار Mozilla" in text
    assert "أقولك التفاصيل؟" in text
    assert "آخر تحديث" not in text  # fresh: no staleness warning


def test_topic_query():
    paths = write_status(fixture(5))
    text = answer_status_query("وصلت لفين في الباك أب", paths=paths, now=NOW)
    assert "باك أب الفون" in text and "١٢٪" in text
    assert "قرار Mozilla" not in text  # topic answer stays focused


def test_stale_is_spoken_honestly():
    paths = write_status(fixture(180))
    text = answer_status_query("آخر تقرير", paths=paths, now=NOW)
    assert "آخر تحديث من موسي كان من حوالي 3 ساعة" in text


def test_missing_file_fallback_no_browser():
    text = answer_status_query(
        "موسي وصل لفين", paths=[Path("/nonexistent/status.json")], now=NOW)
    assert "لسه موصلنيش أي تقرير من موسي" in text


def test_corrupt_file_fallback():
    f = tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8")
    f.write("{not json")
    f.close()
    text = answer_status_query("آخر تقرير", paths=[Path(f.name)], now=NOW)
    assert "لسه موصلنيش" in text


def test_legacy_top_level_schema():
    data = fixture(5)["assistants"][0]
    text = answer_status_query("موسي وصل لفين",
                               paths=write_status(data), now=NOW)
    assert "شغال على المساعد الصوتي" in text


def test_multiple_assistants():
    data = fixture(5)
    data["assistants"].append({
        "name": "other", "display_name_ar": "المساعد التاني",
        "updated_at": NOW.isoformat(), "headline_ar": "بيعمل حاجة تانية",
        "running_tasks": [], "latest_reports": [],
        "blockers": [], "next_steps": []})
    text = answer_status_query("المساعد التاني وصل لفين",
                               paths=write_status(data), now=NOW)
    assert "بيعمل حاجة تانية" in text


def test_planner_answer_action_green_no_browser():
    # plan_rules reads the real synced file if present; either way the
    # status question must become a green spoken answer, never search.
    plan = plan_rules("موسي وصل لفين")
    assert len(plan.actions) == 1
    action = plan.actions[0]
    assert action.kind == "answer", plan
    assert action.risk == "green"
    assert action.value  # spoken Arabic text
    assert "google.com" not in action.target


if __name__ == "__main__":
    for name, fn in sorted(dict(globals()).items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    print("all assistant-status tests passed")
