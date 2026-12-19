from fastapi import APIRouter, Depends
from sqlmodel import Session

from app.database import get_session
from app.services import video_production_service as service
from app.services.video_production_service import (
    BatchDeleteInput,
    ProductionInput,
    ProgressInput,
    PublishInput,
    ReleaseDateInput,
    set_production_release_date,
)

router = APIRouter(prefix="/video-productions", tags=["video-productions"])

__all__ = ["ReleaseDateInput", "router", "set_production_release_date"]


@router.get("")
def list_productions(session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": service.list_productions(session)}


@router.get("/{production_id}")
def get_production(production_id: str, session: Session = Depends(get_session)) -> dict:
    service.get_production_or_raise(session, production_id)
    return {"success": True, "data": service.get_production_entry(session, production_id)}


@router.post("", status_code=201)
def create_production(payload: ProductionInput, session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": service.create_production(session, payload)}


@router.post("/batch-delete")
def batch_delete_productions(payload: BatchDeleteInput, session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": service.batch_delete_productions(session, payload.ids)}


@router.put("/{production_id}/links")
def update_links(
    production_id: str, payload: ProductionInput, session: Session = Depends(get_session)
) -> dict:
    return {"success": True, "data": service.update_links(session, production_id, payload)}


@router.patch("/{production_id}/release-date")
def update_release_date(
    production_id: str, payload: ReleaseDateInput, session: Session = Depends(get_session)
) -> dict:
    return {
        "success": True,
        "data": service.update_release_date(session, production_id, payload.release_date),
    }


@router.patch("/{production_id}/progress")
def update_progress(
    production_id: str, payload: ProgressInput, session: Session = Depends(get_session)
) -> dict:
    return {"success": True, "data": service.update_progress(session, production_id, payload)}


@router.put("/{production_id}/publication")
def publish(
    production_id: str, payload: PublishInput, session: Session = Depends(get_session)
) -> dict:
    return {"success": True, "data": service.publish_production(session, production_id, payload.url)}


@router.delete("/{production_id}")
def delete_production(production_id: str, session: Session = Depends(get_session)) -> dict:
    service.delete_production(session, production_id)
    return {"success": True, "data": None}


@router.delete("/{production_id}/publication")
def undo_publication(production_id: str, session: Session = Depends(get_session)) -> dict:
    return {"success": True, "data": service.undo_publication(session, production_id)}
