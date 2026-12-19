import pytest
from fastapi import HTTPException
from sqlalchemy import event
from sqlmodel import Session, create_engine

from app import database
from app.api import standard_prompts as api
from app.models.video_plan import TRANSCRIPT_PROMPT_KEY


def test_v48_preserves_prompts_and_persists_library_changes(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}", connect_args={"check_same_thread": False})
    event.listen(engine, "connect", database._enable_sqlite_foreign_keys)
    monkeypatch.setattr(database, "engine", engine)
    database._apply_migrations(target_version=47)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE standard_prompts SET title = ?, content = ?, updated_at = ? WHERE key = ?",
            ("自定义分段", "保留所有原文。", "previous", TRANSCRIPT_PROMPT_KEY),
        )
    database.create_db_and_tables()

    with Session(engine) as session:
        legacy, = api.list_prompts(session)["data"]
        assert legacy.model_dump() == {
            "key": TRANSCRIPT_PROMPT_KEY, "title": "自定义分段", "content": "保留所有原文。",
            "usage_notes": "", "updated_at": "previous", "category_id": "voice",
            "position": 0,
        }
        original = [row.model_dump() for row in api.list_categories(session)["data"]]
        proposed = [original[1], {**original[0], "name": "口播"}, {"name": "发布"}]
        categories = api.update_categories(api.CategoryUpdate(expected=original, categories=proposed), session)["data"]
        assert [row["name"] for row in categories] == ["分镜", "口播", "发布"]
        with pytest.raises(HTTPException) as stale:
            api.update_categories(api.CategoryUpdate(expected=original, categories=[]), session)
        assert stale.value.status_code == 409
        session.rollback()

        category_id = categories[-1]["id"]
        custom = api.create_prompt(api.PromptCreate(title="标题", content="生成标题。", category_id=category_id), session)["data"]
        custom_key = custom.key
        assert custom.category_id == category_id
        delete_category = api.CategoryUpdate(expected=categories, categories=categories[:-1])
        with pytest.raises(HTTPException) as in_use:
            api.update_categories(delete_category, session)
        assert in_use.value.status_code == 409
        session.rollback()
        assert [row.model_dump() for row in api.list_categories(session)["data"]] == categories

        update = api.PromptUpdate(title="标题改写", content="  保留换行。\n", category_id=None)
        saved = api.update_prompt(custom_key, update, session)["data"]
        assert saved.content == "  保留换行。\n"
        saved = api.update_prompt(TRANSCRIPT_PROMPT_KEY, api.PromptUpdate(content="每行一句。"), session)["data"]
        assert saved.category_id == "voice"
        assert api.update_categories(delete_category, session)["data"] == categories[:-1]
        assert api.delete_prompt(custom_key, session)["success"]

    engine.dispose()
    database.create_db_and_tables()
    with Session(engine) as session:
        assert [row.model_dump() for row in api.list_categories(session)["data"]] == categories[:-1]
        only_prompt, = api.list_prompts(session)["data"]
        assert only_prompt.content == "每行一句。"
        assert only_prompt.title == "自定义分段"
        assert api.delete_prompt(TRANSCRIPT_PROMPT_KEY, session)["success"]
    database.create_db_and_tables()
    with Session(engine) as session:
        assert api.list_prompts(session)["data"] == []
    engine.dispose()


def test_prompt_order_preserves_legacy_order_and_other_category_slots(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    monkeypatch.setattr(database, "engine", engine)
    database._apply_migrations(target_version=59)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO standard_prompts (key, title, content, updated_at, category_id) VALUES (?, ?, ?, ?, ?)",
            [("b", "分镜", "内容", "previous", "storyboard"), ("a", "配音", "内容", "previous", "voice")],
        )
    database.create_db_and_tables()

    with Session(engine) as session:
        rows = api.list_prompts(session)["data"]
        assert [row.key for row in rows] == ["a", "b", TRANSCRIPT_PROMPT_KEY]
        transcript_updated_at = rows[-1].updated_at
        payload = api.PromptOrderUpdate(
            category_id="voice", expected=["a", TRANSCRIPT_PROMPT_KEY], keys=[TRANSCRIPT_PROMPT_KEY, "a"],
        )
        api.update_prompt_order(payload, session)
        with pytest.raises(HTTPException) as stale:
            api.update_prompt_order(payload, session)
        assert stale.value.status_code == 409
        session.rollback()
        with pytest.raises(HTTPException) as invalid:
            api.update_prompt_order(api.PromptOrderUpdate(
                category_id="voice", expected=payload.keys, keys=["b", "a"],
            ), session)
        assert invalid.value.status_code == 400
        session.rollback()
        api.update_prompt("a", api.PromptUpdate(content="修改"), session)
        new_key = api.create_prompt(api.PromptCreate(title="新提示词", content="内容"), session)["data"].key

    engine.dispose()
    database.create_db_and_tables()
    with Session(engine) as session:
        rows = api.list_prompts(session)["data"]
        assert [row.key for row in rows] == [TRANSCRIPT_PROMPT_KEY, "b", "a", new_key]
        assert rows[0].updated_at == transcript_updated_at
    engine.dispose()


def test_all_prompts_order_cannot_be_changed(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    monkeypatch.setattr(database, "engine", engine)
    database.create_db_and_tables()

    with Session(engine) as session:
        storyboard = api.create_prompt(
            api.PromptCreate(title="分镜提示词", content="内容", category_id="storyboard"), session,
        )["data"].key
        original = [TRANSCRIPT_PROMPT_KEY, storyboard]
        with pytest.raises(HTTPException) as rejected:
            api.update_prompt_order(api.PromptOrderUpdate(
                category_id=None, expected=original, keys=original[::-1],
            ), session)
        assert rejected.value.status_code == 400
        assert [row.key for row in api.list_prompts(session)["data"]] == original
    engine.dispose()


def test_standard_prompt_allows_long_markdown_content(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    monkeypatch.setattr(database, "engine", engine)
    database.create_db_and_tables()

    long_markdown = "# 长文档标题\n\n" + ("这是一段用于测试无字符上限的 Markdown 正文。\n" * 1200)
    assert len(long_markdown) > 20000

    with Session(engine) as session:
        created = api.create_prompt(
            api.PromptCreate(title="长文档", content=long_markdown, category_id="storyboard"), session,
        )["data"]
        assert created.content == long_markdown

        updated_markdown = long_markdown + "\n## 补充章节\n- 条目一\n"
        updated = api.update_prompt(
            created.key, api.PromptUpdate(content=updated_markdown), session,
        )["data"]
        assert updated.content == updated_markdown
    engine.dispose()


def test_v78_adds_optional_usage_notes_and_preserves_existing_prompts(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    monkeypatch.setattr(database, "engine", engine)
    database._apply_migrations(target_version=77)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO standard_prompts (key, title, content, updated_at, category_id, position) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("legacy_key", "旧提示词", "旧内容", "previous", "voice", 1),
        )
    database.create_db_and_tables()

    with Session(engine) as session:
        rows = {row.key: row for row in api.list_prompts(session)["data"]}
        assert rows["legacy_key"].usage_notes == ""

        created_empty = api.create_prompt(
            api.PromptCreate(title="无说明", content="正文"), session,
        )["data"]
        assert created_empty.usage_notes == ""

        created_with_notes = api.create_prompt(
            api.PromptCreate(title="带说明", content="正文", usage_notes="第一步：上传风格文档\n第二步：粘贴大纲"),
            session,
        )["data"]
        assert created_with_notes.usage_notes == "第一步：上传风格文档\n第二步：粘贴大纲"

        # Partial update omitting usage_notes preserves existing notes
        kept = api.update_prompt(
            created_with_notes.key, api.PromptUpdate(content="更新后的正文"), session,
        )["data"]
        assert kept.usage_notes == "第一步：上传风格文档\n第二步：粘贴大纲"

        # Whitespace-only or None clears usage_notes
        cleared = api.update_prompt(
            created_with_notes.key, api.PromptUpdate(content="更新后的正文", usage_notes="   \n  "), session,
        )["data"]
        assert cleared.usage_notes == ""

        updated = api.update_prompt(
            created_with_notes.key, api.PromptUpdate(content="更新后的正文", usage_notes="用于生成首章脚本"), session,
        )["data"]
        assert updated.usage_notes == "用于生成首章脚本"
    engine.dispose()
