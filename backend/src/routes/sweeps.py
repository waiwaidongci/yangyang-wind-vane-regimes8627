from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.sweeps import AdvanceInput, OrderInput, OrderItem, ReadingInput, ReclassifyInput
from src.services import sweep_orders


router = APIRouter(prefix="/sweep-orders", tags=["Incidence trial sweeps"])


@router.post("", response_model=OrderItem, status_code=201)
def issue(data: OrderInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"sweep-issue:{user['id']}", 12):
        raise Problem(429, "sweep_limited", "Sweep order quota reached.")
    return sweep_orders.create(data, user["id"])


@router.get("", response_model=list[OrderItem])
def list_orders(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return sweep_orders.list_orders(limit, offset)


@router.get("/{order_id}")
def read_back(order_id: UUID, _user=Depends(current_user)):
    """Per-step read-back: the two-direction readings used and the approved map."""
    return sweep_orders.detail(order_id)


@router.post("/{order_id}/readings", status_code=201)
def post_reading(order_id: UUID, data: ReadingInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"sweep-reading:{user['id']}", 60):
        raise Problem(429, "sweep_limited", "Reading quota reached.")
    return sweep_orders.record_reading(order_id, data, user["id"])


@router.post("/{order_id}/reclassify", status_code=201)
def post_reclassify(order_id: UUID, data: ReclassifyInput, user=Depends(require(Role.REVIEWER))):
    if not write_allowed(f"sweep-reclassify:{user['id']}", 30):
        raise Problem(429, "sweep_limited", "Re-classification quota reached.")
    return sweep_orders.reclassify(order_id, data, user["id"])


@router.post("/{order_id}/advance", status_code=201)
def advance(order_id: UUID, data: AdvanceInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"sweep-advance:{user['id']}", 60):
        raise Problem(429, "sweep_limited", "Advance quota reached.")
    return sweep_orders.advance(order_id, data, user["id"])
