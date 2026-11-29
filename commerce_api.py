from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from api import ItemID, api_admin, api_user
from commerce import CheckoutInput, can_checkout, cancel_order, cart_subtotal, change_cart, get_customer_cart, place_order
from database import Order, User, db
from web import change_order_status, get_orders


router = APIRouter(prefix="/api")
OrderStatus = Literal["new", "confirmed", "shipped", "delivered", "cancelled"]


class CartQuantity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: int = Field(strict=True, gt=0, le=2**63 - 1, examples=[2])


class CartItemRead(BaseModel):
    product_id: int = Field(validation_alias="id")
    slug: str
    name: str
    brand: str
    image: str
    price: int
    stock: int
    active: bool
    quantity: int
    subtotal: int


class CartRead(BaseModel):
    items: list[CartItemRead]
    subtotal: int
    checkout_allowed: bool


class OrderItemRead(BaseModel):
    product_id: int
    name: str
    slug: str
    active: bool
    unit_price: int
    quantity: int


class OrderRead(BaseModel):
    id: int
    name: str
    phone: str
    city: str
    address: str
    delivery: Literal["courier", "pickup"]
    payment: Literal["cash", "card_demo"]
    total: int
    shipping: int
    status: OrderStatus
    created_at: str
    items: list[OrderItemRead]


class OrderStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: OrderStatus = Field(examples=["confirmed"])


class OrderStatusRead(BaseModel):
    id: int
    status: OrderStatus


def api_customer(user: Annotated[User, Depends(api_user)]) -> User:
    if user.role != "customer":
        raise HTTPException(403, "Бұл бөлім сатып алушыға арналған.")
    return user


Customer = Annotated[User, Depends(api_customer)]


def read_cart(session, user_id):
    items = get_customer_cart(session, user_id)
    return CartRead(items=items, subtotal=cart_subtotal(items), checkout_allowed=can_checkout(items))


def read_order(session, user_id, order_id):
    orders = get_orders(session, user_id=user_id, order_id=order_id)
    if not orders:
        raise HTTPException(404, "Тапсырыс табылмады.")
    return OrderRead.model_validate(orders[0])


@router.get("/cart", response_model=CartRead, tags=["Себет"], summary="Өз себетімді көру")
def get_cart(user: Customer) -> CartRead:
    with db() as session:
        return read_cart(session, user.id)


@router.put("/cart/items/{product_id}", response_model=CartRead, tags=["Себет"], summary="Себеттегі тауар санын белгілеу")
def set_cart_quantity(product_id: ItemID, data: CartQuantity, user: Customer) -> CartRead:
    """Тауар себетте болмаса қосылады. Қайталап жіберілген сұрау тауар санын арттырмайды."""
    with db(write=True) as session:
        change_cart(session, user.id, product_id, data.quantity, "set")
        return read_cart(session, user.id)


@router.delete("/cart/items/{product_id}", status_code=204, tags=["Себет"], summary="Себеттен тауарды алып тастау")
def delete_cart_item(product_id: ItemID, user: Customer) -> Response:
    with db(write=True) as session:
        change_cart(session, user.id, product_id, 0, "remove")
    return Response(status_code=204)


@router.get("/orders", response_model=list[OrderRead], tags=["Тапсырыстар"], summary="Өз тапсырыстарымның тарихын көру")
def list_orders(user: Customer) -> list[OrderRead]:
    with db() as session:
        return [OrderRead.model_validate(order) for order in get_orders(session, user_id=user.id)]


@router.post("/orders", response_model=OrderRead, status_code=201, tags=["Тапсырыстар"], summary="Тапсырысты рәсімдеу")
def post_order(data: CheckoutInput, user: Customer) -> OrderRead:
    """Себеттегі тауарларға тапсырыс береді. Жеткізу ақысы мен тауардың қолдағы санын сервер тексереді."""
    with db(write=True) as session:
        order = place_order(session, user.id, data)
        return read_order(session, user.id, order.id)


@router.get("/orders/{order_id}", response_model=OrderRead, tags=["Тапсырыстар"], summary="Өз тапсырысымның деректерін көру")
def get_order(order_id: ItemID, user: Customer) -> OrderRead:
    with db() as session:
        return read_order(session, user.id, order_id)


@router.post("/orders/{order_id}/cancel", response_model=OrderRead, tags=["Тапсырыстар"], summary="Өз тапсырысымнан бас тарту")
def post_cancel_order(order_id: ItemID, user: Customer) -> OrderRead:
    """Жаңа немесе расталған тапсырыстан бас тартады. Жойылған тапсырыстағы тауарлар қорға қайтарылады."""
    with db(write=True) as session:
        cancel_order(session, user.id, order_id)
        return read_order(session, user.id, order_id)


@router.patch("/admin/orders/{order_id}/status", response_model=OrderStatusRead, dependencies=[Depends(api_admin)],
              tags=["Әкімші"], summary="Тапсырыстың күйін өзгерту")
def patch_order_status(order_id: ItemID, data: OrderStatusUpdate) -> OrderStatusRead:
    """Тапсырысты растау, жөнелту, аяқтау немесе тапсырыстан бас тарту."""
    with db(write=True) as session:
        order = session.get(Order, order_id)
        if order is None:
            raise HTTPException(404, "Тапсырыс табылмады.")
        change_order_status(session, order, data.status)
        return OrderStatusRead(id=order.id, status=order.status)
