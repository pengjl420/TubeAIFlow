from fastapi import APIRouter, Depends, HTTPException, UploadFile
from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Session, select

from app.database import get_session
from app.models.shot_book import (
    BookAsset, BookCue, BookIssue, BookShot, BookShotAsset, BookShotCue, ShotBook, ShotFields,
)
from app.services.shot_book_import import MAX_FILE_SIZE, parse_shot_book


router = APIRouter(prefix="/shot-books", tags=["shot-books"])


def _read(file: UploadFile):
    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    try:
        return parse_shot_book(file.file.read(MAX_FILE_SIZE + 1), filename)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _require(session, book_id, shot_id=None):
    model = BookShot if shot_id is not None else ShotBook
    row = session.get(model, (book_id, shot_id) if shot_id is not None else book_id)
    if row is None:
        raise HTTPException(404, "分镜不存在" if shot_id is not None else "分镜生产文档不存在")
    return row


@router.post("/preview")
def preview(file: UploadFile, session: Session = Depends(get_session)):
    book, tables = _read(file)
    return {"success": True, "data": {
        "book": book,
        "shots": len(tables[BookShot]),
        "cues": len(tables[BookCue]),
        "assets": len(tables[BookAsset]),
        "warnings": len(tables[BookIssue]),
        "imported": session.get(ShotBook, book.id) is not None,
    }}


@router.post("/import")
def import_book(file: UploadFile, session: Session = Depends(get_session)):
    book, tables = _read(file)
    cursor = session.execute(insert(ShotBook.__table__).values(**book.model_dump()).on_conflict_do_nothing())
    if cursor.rowcount:
        for model, rows in tables.items():
            if rows:
                session.execute(model.__table__.insert(), rows)
    session.commit()
    return {"success": True, "data": _require(session, book.id)}


@router.get("")
def list_books(session: Session = Depends(get_session)):
    return {"success": True, "data": session.exec(
        select(ShotBook).order_by(ShotBook.created_at.desc(), ShotBook.id)
    ).all()}


@router.get("/{book_id}")
def get_book(book_id: str, session: Session = Depends(get_session)):
    return {"success": True, "data": {
        "book": _require(session, book_id),
        "shots": session.exec(select(BookShot).where(BookShot.book_id == book_id).order_by(BookShot.shot_order)).all(),
        "issues": session.exec(select(BookIssue).where(BookIssue.book_id == book_id).order_by(BookIssue.issue_order)).all(),
    }}


@router.get("/{book_id}/shots/{shot_id}")
def get_shot(book_id: str, shot_id: str, session: Session = Depends(get_session)):
    shot = _require(session, book_id, shot_id)
    cues = session.exec(select(BookCue).join(BookShotCue).where(
        BookShotCue.book_id == book_id, BookShotCue.shot_id == shot_id,
    ).order_by(BookCue.cue_order)).all()
    references = session.exec(select(BookAsset, BookShotAsset.usage_note).join(BookShotAsset).where(
        BookShotAsset.book_id == book_id, BookShotAsset.shot_id == shot_id,
    ).order_by(BookShotAsset.ref_order)).all()
    return {"success": True, "data": {
        "shot": shot, "cues": cues,
        "references": [{**asset.model_dump(), "usage_note": note} for asset, note in references],
    }}


@router.put("/{book_id}/shots/{shot_id}")
def update_shot(book_id: str, shot_id: str, payload: ShotFields, session: Session = Depends(get_session)):
    shot = _require(session, book_id, shot_id)
    values = payload.model_dump()
    if any(len(value) > 32767 for value in values.values()):
        raise HTTPException(422, "每项内容最多支持 32,767 字符")
    if not payload.visual_description.strip():
        raise HTTPException(422, "画面描述不能为空")
    if shot.visual_source == "generate_image" and not payload.image_prompt.strip():
        raise HTTPException(422, "生成图片镜头必须填写正向提示词")
    if shot.visual_source == "source_asset" and not payload.review_note.strip():
        raise HTTPException(422, "外部素材镜头必须填写审核备注")
    shot.sqlmodel_update(values)
    session.add(shot)
    session.commit()
    session.refresh(shot)
    return {"success": True, "data": shot}
