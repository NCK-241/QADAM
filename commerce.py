from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import delete, select

from database import Cart, Order, OrderItem, Product
from web import FREE_FROM, SHIP_FEE, change_order_status


class CheckoutInput(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={"examples": [
            {"name": "Айдана Әлиева", "phone": "+7 700 000 00 00", "city": "Қызылорда",
             "address": "Абай көшесі, 15", "delivery": "courier", "payment": "cash"},
            {"name": "Айдана Әлиева", "phone": "+7 700 000 00 00", "delivery": "pickup", "payment": "card_demo"},
        ]},
    )

    name: str = Field(min_length=2, max_length=80, description="Тапсырысты алушының аты-жөні")
    phone: str = Field(min_length=10, max_length=32, description="10–12 цифр. Бос орын, жақша, + және сызықша қолдануға болады.")
    city: str = Field(default="", max_length=60, description="Курьерлік жеткізу үшін міндетті")
    address: str = Field(default="", max_length=160, description="Курьерлік жеткізу үшін міндетті")
    delivery: Literal["courier", "pickup"] = Field(description="Курьермен жеткізу немесе дүкеннен алып кету")
    payment: Literal["cash", "card_demo"] = Field(description="Қолма-қол төлем немесе оқу жобасындағы карта төлемі")

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        digits = value.translate(str.maketrans("", "", "+ ()-"))
        if not (10 <= len(digits) <= 12 and digits.isascii() and digits.isdigit()):
            raise ValueError("Телефон нөмірін дұрыс енгізіңіз.")
        return value

    @model_validator(mode="after")
    def require_courier_address(self):
        if self.delivery == "courier" and (len(self.city) < 2 or len(self.address) < 5):
            raise ValueError("Жеткізу үшін қала мен мекенжайды енгізіңіз.")
        return self


def checkout_validation_message(error: ValidationError) -> str:
    location = error.errors()[0]["loc"]
    field = location[0] if location else None
    messages = {
        "name": "Алушының есімін тексеріңіз.",
        "phone": "Телефон нөмірін дұрыс енгізіңіз.",
        "delivery": "Жеткізу және төлем тәсілін таңдаңыз.",
        "payment": "Жеткізу және төлем тәсілін таңдаңыз.",
        "city": "Қала атауы немесе мекенжай тым ұзын.",
        "address": "Қала атауы немесе мекенжай тым ұзын.",
    }
    return messages.get(field, "Жеткізу үшін қала мен мекенжайды енгізіңіз.")


def customer_cart_rows(session, user_id):
    return session.execute(
        select(Product, Cart.quantity).join(Cart, Product.id == Cart.product_id)
        .where(Cart.user_id == user_id).order_by(Product.id)
    ).all()


def cart_items(rows):
    return [dict(id=product.id, slug=product.slug, name=product.name, brand=product.brand, image=product.image,
                 price=product.price, stock=product.stock, active=product.active, quantity=quantity,
                 subtotal=product.price * quantity) for product, quantity in rows]


def get_customer_cart(session, user_id):
    return cart_items(customer_cart_rows(session, user_id))


def get_guest_cart(session, quantities):
    if not quantities:
        return []
    products = session.scalars(select(Product).where(Product.id.in_([int(key) for key in quantities])).order_by(Product.id))
    return cart_items((product, quantities[str(product.id)]) for product in products)


def cart_subtotal(items):
    return sum(item["subtotal"] for item in items)


def can_checkout(items):
    return bool(items) and all(item["active"] and item["stock"] >= item["quantity"] for item in items)


def cart_quantity(session, product_id, quantity, previous, mode):
    if mode == "update" and not previous:
        raise HTTPException(404, "Бұл тауар себетте жоқ.")
    updated = previous + quantity if mode == "add" else quantity
    product = session.get(Product, product_id) if 0 < product_id < 2**63 else None
    if not product or not product.active:
        raise HTTPException(404, "Бұл тауар сатылымда жоқ.")
    if quantity < 1 or updated > product.stock:
        raise HTTPException(409, "Тауар саны қолдағы қалдықтан аспауы керек.")
    return updated


def change_cart(session, user_id, product_id, quantity, mode):
    saved = session.get(Cart, (user_id, product_id)) if 0 < product_id < 2**63 else None
    if mode == "remove":
        if saved:
            session.delete(saved)
        return
    updated = cart_quantity(session, product_id, quantity, saved.quantity if saved else 0, mode)
    if saved:
        saved.quantity = updated
    else:
        session.add(Cart(user_id=user_id, product_id=product_id, quantity=updated))


def shipping_fee(subtotal, delivery):
    return 0 if delivery == "pickup" or subtotal >= FREE_FROM else SHIP_FEE


def place_order(session, user_id, checkout: CheckoutInput):
    rows = customer_cart_rows(session, user_id)
    items = cart_items(rows)
    if not can_checkout(items):
        raise HTTPException(409, "Себеттегі тауарлардың қолдағы санын тексеріңіз.")

    values = checkout.model_dump()
    if checkout.delivery == "pickup":
        values.update(city="Қызылорда", address="QADAM Sport алып кету орны")
    subtotal = cart_subtotal(items)
    shipping = shipping_fee(subtotal, checkout.delivery)
    order = Order(user_id=user_id, status="new", total=subtotal + shipping, shipping=shipping, **values)
    session.add(order)
    session.flush()

    for product, quantity in rows:
        product.stock -= quantity
        session.add(OrderItem(order_id=order.id, product_id=product.id, name=product.name,
                              unit_price=product.price, quantity=quantity))
    session.execute(delete(Cart).where(Cart.user_id == user_id))
    return order


def cancel_order(session, user_id, order_id):
    order = session.scalar(select(Order).where(Order.id == order_id, Order.user_id == user_id))
    if order is None:
        raise HTTPException(404, "Тапсырыс табылмады.")
    change_order_status(session, order, "cancelled")
