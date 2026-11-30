import hashlib
from pathlib import Path

from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Session, select

from app.infrastructure.atomic_files import atomic_output_path
from app.infrastructure.file_storage import ensure_inside_workspace
from app.models.shot_book import BookAsset, BookAssetImage, BookShotAsset
from app.services.shot_output_paths import book_archive_path


MAX_REFERENCES = 5


def reference_path(workspace: str, book_id: str, sha256: str, extension: str, archive_name: str = "") -> Path:
    root = Path(workspace)
    if archive_name:
        return book_archive_path(root, archive_name, "参考图", f"{sha256}.{extension}")
    book_key = hashlib.sha256(book_id.encode()).hexdigest()[:24]
    return ensure_inside_workspace(root / "shot-books" / book_key / "references" / f"{sha256}.{extension}", root)


def image_status(image: BookAssetImage | None) -> str:
    if image is None:
        return "missing"
    if not reference_path(image.workspace, image.book_id, image.sha256, image.extension, image.archive_name).is_file():
        return "missing"
    return "approved" if image.approved else "review"


def describe_asset(asset: BookAsset, image: BookAssetImage | None) -> dict:
    return {
        **asset.model_dump(),
        "image_status": image_status(image),
        "image_sha256": image.sha256 if image else "",
    }


def store_reference(session: Session, book_id: str, asset_id: str, workspace: str,
                    data: bytes, extension: str, archive_name: str = "") -> None:
    sha256 = hashlib.sha256(data).hexdigest()
    path = reference_path(workspace, book_id, sha256, extension, archive_name)
    with atomic_output_path(path) as temporary:
        temporary.write_bytes(data)
    values = {"sha256": sha256, "extension": extension, "workspace": workspace, "archive_name": archive_name, "approved": True}
    statement = insert(BookAssetImage).values(book_id=book_id, asset_id=asset_id, **values)
    session.execute(statement.on_conflict_do_update(
        index_elements=["book_id", "asset_id"], set_=values,
    ))


def load_references(session: Session, book_id: str, shot_id: str):
    return session.exec(
        select(BookAsset, BookShotAsset, BookAssetImage)
        .join(BookShotAsset, (BookShotAsset.book_id == BookAsset.book_id) & (BookShotAsset.asset_id == BookAsset.asset_id))
        .outerjoin(BookAssetImage, (BookAssetImage.book_id == BookAsset.book_id) & (BookAssetImage.asset_id == BookAsset.asset_id))
        .where(BookShotAsset.book_id == book_id, BookShotAsset.shot_id == shot_id)
        .order_by(BookShotAsset.ref_order, BookShotAsset.asset_id)
    ).all()
