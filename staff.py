from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import select

from api import CategoryCreate, ProductCreate, create_category, create_product, edit_category, edit_product, remove_category, remove_product
from database import Order, Product, Review, User, db
from engagement import change_review_status
from seller import discard_upload
from web import CATEGORY_ICONS, IMAGE_OPTIONS, REVIEW_LABELS, TRANSITIONS, change_order_status, checked_csrf, current_user, get_orders, go, notify, product_cards, product_query, render

router = APIRouter(prefix="/admin", include_in_schema=False)


def require_staff(request, redirect_to=None):
    user = current_user(request)
    if user and user.role == "admin":
        return None
    if not user and redirect_to:
        return go("/login?" + urlencode({"next": redirect_to}))
    raise HTTPException(403, "Әкімші тіркелгісі қажет.")


@router.get("")
def dashboard(request: Request):
    if redirect := require_staff(request, "/admin"):
        return redirect
    query, _, _ = product_query()
    with db() as session:
        products = product_cards(session, query.order_by(Product.id), request)
        orders = get_orders(session)
        rows = session.execute(select(Review, User.name, Product.name).join(User, User.id == Review.user_id)
                               .join(Product, Product.id == Review.product_id)
                               .order_by((Review.status == "pending").desc(), Review.id.desc()))
        reviews = [dict(id=r.id, author=name, product_name=product, rating=r.rating, comment=r.comment,
                        status=r.status, created_at=r.created_at) for r, name, product in rows]
    summary = dict(products=sum(p["active"] for p in products), orders=len(orders),
                   pending_reviews=sum(r["status"] == "pending" for r in reviews),
                   low_stock=sum(p["active"] and p["stock"] <= 3 for p in products))
    return render(request, "admin.html", products=products, orders=orders, reviews=reviews, summary=summary,
                  status_options={order["id"]: TRANSITIONS.get(order["status"], ()) for order in orders})


@router.post("/orders/{order_id}/status")
def update_order(request: Request, order_id: int, status: str = Form(""), csrf: str = Form("")):
    require_staff(request)
    checked_csrf(request, csrf)
    with db(write=True) as session:
        order = session.get(Order, order_id)
        if not order:
            raise HTTPException(404)
        change_order_status(session, order, status)
    notify(request, f"№{order_id} тапсырыстың күйі жаңартылды.")
    return go("/admin#orders")


@router.post("/reviews/{review_id}/status")
def moderate_review(request: Request, review_id: int, status: str = Form(""), csrf: str = Form("")):
    require_staff(request)
    checked_csrf(request, csrf)
    with db(write=True) as session:
        change_review_status(session, review_id, status)
    notify(request, REVIEW_LABELS[status])
    return go("/admin#reviews")


def product_form(request, product=None, values=None, error=None):
    if values is None and product is not None:
        values = {k: getattr(product, k) for k in ("category_id", "name", "slug", "brand", "price", "old_price",
                                                      "stock", "description", "image", "active")}
        values["specs"] = "\n".join(f"{key}: {value}" for key, value in product.specs.items())
    return render(request, "admin_product.html", status_code=400 if error else 200, product=product,
                  values=values or {"active": True}, error=error, image_options=IMAGE_OPTIONS)


def validation_message(exc):
    labels = {"name": "Атауы", "category_id": "Санат", "slug": "URL атауы", "brand": "Бренд", "price": "Бағасы",
              "old_price": "Бұрынғы баға", "stock": "Қалдық", "description": "Сипаттама", "specs": "Сипаттамалары",
              "image": "Сурет", "icon": "Санат белгішесі"}
    field = labels.get(str(exc.errors()[0]["loc"][0]), "Енгізілген деректер") if exc.errors()[0]["loc"] else "Енгізілген деректер"
    return f"«{field}» өрісінің мәнін тексеріңіз."


def process_product(request, csrf, product_id, values):
    require_staff(request)
    checked_csrf(request, csrf)
    product = None
    if product_id is not None:
        with db() as session:
            product = session.get(Product, product_id)
        if not product:
            raise HTTPException(404)
    specs = {}
    for line in values["specs"].splitlines():
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep or not key.strip() or not value.strip() or key.strip() in specs:
            return product_form(request, product, values, "Сипаттамаларды әр жолға «Атауы: мәні» түрінде жазыңыз.")
        specs[key.strip()] = value.strip()
    try:
        data = ProductCreate.model_validate({**values, "specs": specs, "old_price": values["old_price"] or None,
                                             "slug": values["slug"] or None})
        previous_image = None
        with db(write=True) as session:
            if product_id is None:
                create_product(session, data)
            else:
                current = session.get(Product, product_id)
                previous_image = current.image if current else None
                edit_product(session, product_id, data)
    except ValidationError as error:
        return product_form(request, product, values, validation_message(error))
    except HTTPException as error:
        return product_form(request, product, values, error.detail)
    if previous_image and previous_image != data.image:
        discard_upload(previous_image)
    notify(request, "Тауар сақталды.")
    return go("/admin#products")


@router.get("/products/new")
def new_product_screen(request: Request):
    return require_staff(request, "/admin/products/new") or product_form(request)


@router.get("/products/{product_id}/edit")
def product_edit_screen(request: Request, product_id: int):
    if redirect := require_staff(request, f"/admin/products/{product_id}/edit"):
        return redirect
    with db() as session:
        product = session.get(Product, product_id)
    if not product:
        raise HTTPException(404)
    return product_form(request, product)


def product_inputs(category_id: str = Form(""), name: str = Form(""), slug: str = Form(""), brand: str = Form(""),
                   price: str = Form(""), old_price: str = Form(""), stock: str = Form(""), description: str = Form(""),
                   specs: str = Form(""), image: str = Form("placeholder"), active: bool = Form(False)):
    return dict(category_id=category_id, name=name, slug=slug, brand=brand, price=price, old_price=old_price, stock=stock,
                description=description, specs=specs, image=image, active=active)


@router.post("/products/new")
def add_product(request: Request, csrf: str = Form(""), values: dict = Depends(product_inputs)):
    return process_product(request, csrf, None, values)


@router.post("/products/{product_id}/edit")
def update_product(request: Request, product_id: int, csrf: str = Form(""), values: dict = Depends(product_inputs)):
    return process_product(request, csrf, product_id, values)


@router.post("/products/{product_id}/delete")
def delete_product(request: Request, product_id: int, csrf: str = Form("")):
    require_staff(request)
    checked_csrf(request, csrf)
    with db(write=True) as session:
        product = session.get(Product, product_id)
        previous_image = product.image if product else None
        archived = remove_product(session, product_id)
    if not archived:
        discard_upload(previous_image)
    notify(request, "Тауар сатылымнан алынды." if archived else "Тауар жойылды.")
    return go("/admin#products")


@router.get("/categories")
def categories_screen(request: Request):
    return require_staff(request, "/admin/categories") or render(request, "admin_categories.html", values={}, error=None, category_icons=CATEGORY_ICONS)


def process_category(request, csrf, category_id, values):
    require_staff(request)
    checked_csrf(request, csrf)
    try:
        data = CategoryCreate.model_validate({**values, "slug": values["slug"] or None})
        with db(write=True) as session:
            if category_id is None:
                create_category(session, data)
            else:
                edit_category(session, category_id, data)
    except ValidationError as error:
        notify(request, validation_message(error), "error")
    except HTTPException as error:
        notify(request, error.detail, "error")
    else:
        notify(request, "Санат сақталды.")
    return go("/admin/categories")


@router.post("/categories/new")
def add_category(request: Request, csrf: str = Form(""), name: str = Form(""), slug: str = Form(""), icon: str = Form("dumbbell")):
    return process_category(request, csrf, None, dict(name=name, slug=slug, icon=icon))


@router.post("/categories/{category_id}/edit")
def update_category(request: Request, category_id: int, csrf: str = Form(""), name: str = Form(""), slug: str = Form(""), icon: str = Form("dumbbell")):
    return process_category(request, csrf, category_id, dict(name=name, slug=slug, icon=icon))


@router.post("/categories/{category_id}/delete")
def delete_category(request: Request, category_id: int, csrf: str = Form("")):
    require_staff(request)
    checked_csrf(request, csrf)
    try:
        with db(write=True) as session:
            remove_category(session, category_id)
    except HTTPException as error:
        notify(request, error.detail, "error")
    else:
        notify(request, "Санат жойылды.")
    return go("/admin/categories")
