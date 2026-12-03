from pathlib import Path

from app.infrastructure.file_storage import ensure_inside_workspace
from app.infrastructure.output_names import safe_file_stem, without_video_extension
from app.models.shot_book import ShotBook


def book_archive_name(book: ShotBook) -> str:
    if book.archive_name:
        return book.archive_name
    title = safe_file_stem(without_video_extension(book.project_title.strip()), "分镜计划")
    return f"{title}__{book.id[:10]}"


def book_archive_path(workspace: Path, archive_name: str, *parts: str) -> Path:
    root = ensure_inside_workspace(workspace / "shot-books", workspace)
    directory = ensure_inside_workspace(root / archive_name, root)
    if directory.parent != root:
        raise ValueError("Invalid storyboard archive directory")
    return ensure_inside_workspace(directory.joinpath(*parts), directory)
