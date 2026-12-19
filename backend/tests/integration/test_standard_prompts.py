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

        update = api.PromptUpdate(title="标题改写", content="  保留换行。\n", category_id=None)
        saved = api.update_prompt(custom_key, update, session)["data"]
        assert saved.content == "  保留换行。\n"
        saved = api.update_prompt(TRANSCRIPT_PROMPT_KEY, api.PromptUpdate(content="每行一句。"), session)["data"]
        assert saved.category_id == "voice"
        delete_category = api.CategoryUpdate(expected=categories, categories=categories[:-1])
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


def test_export_and_import_categories_roundtrip_and_auto_suffix_duplicates(tmp_path, monkeypatch):
    source_engine = create_engine(f"sqlite:///{tmp_path / 'source.db'}")
    monkeypatch.setattr(database, "engine", source_engine)
    database.create_db_and_tables()

    with Session(source_engine) as session:
        existing_cats = [row.model_dump() for row in api.list_categories(session)["data"]]
        cats = api.update_categories(
            api.CategoryUpdate(
                expected=existing_cats,
                categories=[*existing_cats, {"name": "基督3"}, {"name": "空分类"}],
            ),
            session,
        )["data"]
        cat_a = next(row for row in cats if row["name"] == "基督3")
        cat_empty = next(row for row in cats if row["name"] == "空分类")

        api.create_prompt(
            api.PromptCreate(
                title="内容大纲策划",
                usage_notes="先粘贴频道定位",
                content="# 大纲\n\n第一行\n  缩进保留\n",
                category_id=cat_a["id"],
            ),
            session,
        )
        api.create_prompt(
            api.PromptCreate(
                title="封面生成",
                usage_notes="",
                content="Generate thumbnail.",
                category_id=cat_a["id"],
            ),
            session,
        )

        # Requesting categories in reverse order still exports in system category order
        bundle = api.export_categories(
            api.CategoryExportRequest(category_ids=[cat_empty["id"], cat_a["id"], cat_a["id"]]),
            session,
        )["data"]
        assert bundle["format"] == api.CATEGORY_BUNDLE_FORMAT
        assert bundle["version"] == api.CATEGORY_BUNDLE_VERSION
        assert [c["name"] for c in bundle["categories"]] == ["基督3", "空分类"]
        assert bundle["categories"][0]["prompts"] == [
            {
                "title": "内容大纲策划",
                "usage_notes": "先粘贴频道定位",
                "content": "# 大纲\n\n第一行\n  缩进保留\n",
            },
            {
                "title": "封面生成",
                "usage_notes": "",
                "content": "Generate thumbnail.",
            },
        ]
        assert bundle["categories"][1]["prompts"] == []

        with pytest.raises(HTTPException) as missing:
            api.export_categories(api.CategoryExportRequest(category_ids=["nonexistent"]), session)
        assert missing.value.status_code == 404
    source_engine.dispose()

    # Import into another database
    target_engine = create_engine(f"sqlite:///{tmp_path / 'target.db'}")
    monkeypatch.setattr(database, "engine", target_engine)
    database.create_db_and_tables()
    monkeypatch.setattr(api, "_current_unix_seconds", lambda: 1797682831)

    with Session(target_engine) as session:
        first_import = api.import_categories(api.CategoryImportRequest(**bundle), session)["data"]
        assert [c["name"] for c in first_import["categories"]] == ["基督3", "空分类"]
        assert first_import["renamed"] == []
        assert [p["title"] for p in first_import["prompts"]] == ["内容大纲策划", "封面生成"]
        assert first_import["prompts"][0]["content"] == "# 大纲\n\n第一行\n  缩进保留\n"
        assert first_import["prompts"][0]["usage_notes"] == "先粘贴频道定位"

        # Importing again with same names automatically appends second-level timestamp suffix
        second_import = api.import_categories(api.CategoryImportRequest(**bundle), session)["data"]
        assert [c["name"] for c in second_import["categories"]] == ["基督3_1797682831", "空分类_1797682831"]
        assert second_import["renamed"] == [
            {"original": "基督3", "resolved": "基督3_1797682831"},
            {"original": "空分类", "resolved": "空分类_1797682831"},
        ]

        # Same-second third import increments timestamp so names remain unique
        third_import = api.import_categories(api.CategoryImportRequest(**bundle), session)["data"]
        assert [c["name"] for c in third_import["categories"]] == ["基督3_1797682832", "空分类_1797682832"]

        # Long duplicate category name stays within 30 characters
        long_name = "这是一个长度刚好等于三十个字符的超长分类名称测试一二三四五六"
        assert len(long_name) == 30
        long_bundle = {
            "format": api.CATEGORY_BUNDLE_FORMAT,
            "version": api.CATEGORY_BUNDLE_VERSION,
            "categories": [
                {"name": long_name, "prompts": []},
                {"name": long_name, "prompts": []},
            ],
        }
        long_import = api.import_categories(api.CategoryImportRequest(**long_bundle), session)["data"]
        assert long_import["categories"][0]["name"] == long_name
        suffixed = long_import["categories"][1]["name"]
        assert suffixed.endswith("_1797682831")
        assert len(suffixed) <= 30
    target_engine.dispose()


def test_import_categories_rejects_invalid_payloads_without_partial_writes(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    monkeypatch.setattr(database, "engine", engine)
    database.create_db_and_tables()

    with Session(engine) as session:
        before_cats = [row.id for row in api.list_categories(session)["data"]]
        before_prompts = [row.key for row in api.list_prompts(session)["data"]]

        with pytest.raises(HTTPException) as bad_format:
            api.import_categories(
                api.CategoryImportRequest(format="other", version=1, categories=[{"name": "测试", "prompts": []}]),
                session,
            )
        assert bad_format.value.status_code == 400

        with pytest.raises(HTTPException) as bad_name:
            api.import_categories(
                api.CategoryImportRequest(
                    format=api.CATEGORY_BUNDLE_FORMAT,
                    version=api.CATEGORY_BUNDLE_VERSION,
                    categories=[{"name": "全部", "prompts": []}],
                ),
                session,
            )
        assert bad_name.value.status_code == 400

        with pytest.raises(HTTPException) as bad_prompt:
            api.import_categories(
                api.CategoryImportRequest(
                    format=api.CATEGORY_BUNDLE_FORMAT,
                    version=api.CATEGORY_BUNDLE_VERSION,
                    categories=[
                        {"name": "有效分类", "prompts": [{"title": "好", "content": "有效正文"}]},
                        {"name": "坏分类", "prompts": [{"title": "空内容", "content": "   "}]},
                    ],
                ),
                session,
            )
        assert bad_prompt.value.status_code == 400

        assert [row.id for row in api.list_categories(session)["data"]] == before_cats
        assert [row.key for row in api.list_prompts(session)["data"]] == before_prompts
    engine.dispose()


def test_deleting_category_cascades_to_all_prompts_in_that_category(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}", connect_args={"check_same_thread": False})
    event.listen(engine, "connect", database._enable_sqlite_foreign_keys)
    monkeypatch.setattr(database, "engine", engine)
    database.create_db_and_tables()

    with Session(engine) as session:
        existing_cats = [row.model_dump() for row in api.list_categories(session)["data"]]
        cats = api.update_categories(
            api.CategoryUpdate(expected=existing_cats, categories=[*existing_cats, {"name": "待删分类"}]),
            session,
        )["data"]
        target_cat = next(row for row in cats if row["name"] == "待删分类")

        p1 = api.create_prompt(api.PromptCreate(title="提示1", content="内容1", category_id=target_cat["id"]), session)["data"]
        p2 = api.create_prompt(api.PromptCreate(title="提示2", content="内容2", category_id=target_cat["id"]), session)["data"]
        uncat = api.create_prompt(api.PromptCreate(title="未分类提示", content="保留内容", category_id=None), session)["data"]

        remaining_cats = api.update_categories(
            api.CategoryUpdate(expected=cats, categories=[row for row in cats if row["id"] != target_cat["id"]]),
            session,
        )["data"]
        assert all(row["id"] != target_cat["id"] for row in remaining_cats)

        remaining_keys = {row.key for row in api.list_prompts(session)["data"]}
        assert p1.key not in remaining_keys
        assert p2.key not in remaining_keys
        assert uncat.key in remaining_keys
        assert TRANSCRIPT_PROMPT_KEY in remaining_keys
    engine.dispose()
