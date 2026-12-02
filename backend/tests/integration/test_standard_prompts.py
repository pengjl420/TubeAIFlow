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
            "updated_at": "previous", "category_id": "voice",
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
