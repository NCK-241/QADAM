from contextlib import asynccontextmanager
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy import func, select
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from accounts import authenticate, register_account
from api import router as api_router
from commerce import (
    CheckoutInput, can_checkout, cancel_order, cart_quantity, cart_subtotal, change_cart, checkout_validation_message,
    get_customer_cart, get_guest_cart, place_order, shipping_fee,
)
from commerce_api import router as commerce_router
from database import Category, Product, db, init_db
from engagement import buyer_review, can_review, favorites_query, published_reviews, review_product_id, save_buyer_review, set_favorite
from engagement_api import router as engagement_router
from seller import UPLOAD_DIR, router as seller_router
from seller_api import router as seller_api_router
from staff import router as admin_router
from web import (
    COOKIE, PAGE_SIZE, ROOT, SECRET, SECURE_COOKIE,
    checked_csrf, current_user, get_orders, go, guest_cart, notify, product_cards, product_query, render, safe_next,
    signed_in_redirect,
)


@asynccontextmanager
async def lifespan(app):
    init_db()
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    yield


api_tags = [
    {"name": "Тіркелгі", "description": "Тіркелу, кіру және ағымдағы аккаунт деректерін алу."},
    {"name": "Тауарлар", "description": "Тауарларды іздеу, сүзгілеу және каталогты басқару."},
    {"name": "Санаттар", "description": "Санаттарды көру және басқару."},
    {"name": "Себет", "description": "Сатып алушының себеті және тауар саны."},
    {"name": "Тапсырыстар", "description": "Тапсырыс рәсімдеу және жеке тапсырыстарды көру."},
    {"name": "Пікірлер", "description": "Тауарға берілген бағалар және сатып алушының пікірі."},
    {"name": "Таңдаулылар", "description": "Аккаунтта сақталған тауарлар."},
    {"name": "Сатушы", "description": "Дүкен витринасы және сатушының өз тауарларын басқаруы."},
    {"name": "Әкімші", "description": "Тапсырыстардың күйі және пікірлерді модерациялау."},
]
app = FastAPI(
    title="QADAM Sport API",
    description=(
        "Спорт тауарлары интернет-дүкенінің API-і. Каталогты көру үшін тіркелгі қажет емес. "
        "Қорғалған операцияларды орындау үшін **Authorize** батырмасын басып, "
        "username өрісіне аккаунтыңыздың электрондық поштасын енгізіңіз."
    ),
    version="1.1",
    openapi_tags=api_tags,
    swagger_ui_parameters={"docExpansion": "none", "filter": True},
    lifespan=lifespan,
)
app.add_middleware(SessionMiddleware, secret_key=SECRET, session_cookie="qadam_session", same_site="lax", https_only=SECURE_COOKIE)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR, check_dir=False), name="uploads")
app.include_router(api_router)
app.include_router(commerce_router)
app.include_router(engagement_router)
app.include_router(seller_api_router)
app.include_router(admin_router)
app.include_router(seller_router)


@app.get("/health", include_in_schema=False)
def health():
    return {"app": "qadam-sport", "status": "ok"}


@app.exception_handler(RequestValidationError)
async def handle_validation_error(_request, exc):
    errors = [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


@app.exception_handler(StarletteHTTPException)
async def handle_http_error(request, exc):
    if request.url.path.startswith(("/api/", "/static/", "/uploads/")):
        from fastapi.exception_handlers import http_exception_handler
        return await http_exception_handler(request, exc)
    message = {404: "Іздеген парағыңыз табылмады.", 403: "Бұл әрекетке рұқсатыңыз жоқ."}.get(exc.status_code, str(exc.detail))
    if exc.detail not in ("Not Found", "Forbidden"):
        message = str(exc.detail)
    return render(request, "error.html", status_code=exc.status_code, message=message)


@app.get("/", include_in_schema=False)
def home(request: Request):
    query, rating, count = product_query()
    with db() as session:
        featured = product_cards(session, query.where(Product.active.is_(True)).order_by((Product.stock > 0).desc(), count.desc(), Product.id).limit(4), request)
    return render(request, "home.html", products=featured)


@app.get("/catalog", include_in_schema=False)
def catalog(request: Request, q: str = "", category: str = "", sort: str = "popular", min_price: str = "",
            max_price: str = "", in_stock: str = "", page: str = "1"):
    q = q.strip()[:100]
    minimum = int(min_price) if min_price.isascii() and min_price.isdigit() and len(min_price) < 10 else None
    maximum = int(max_price) if max_price.isascii() and max_price.isdigit() and len(max_price) < 10 else None
    page_number = max(int(page), 1) if page.isascii() and page.isdigit() and len(page) < 10 else 1
    where = [Product.active.is_(True)]
    if q:
        term = q.casefold()
        where.append(func.casefold(Product.name).contains(term, autoescape=True) | func.casefold(Product.brand).contains(term, autoescape=True))
    if category:
        where.append(Category.slug == category)
    if minimum is not None:
        where.append(Product.price >= minimum)
    if maximum is not None:
        where.append(Product.price <= maximum)
    if in_stock == "1":
        where.append(Product.stock > 0)
    query, rating, count = product_query()
    orders = {"popular": (count.desc(), rating.desc()), "new": (Product.created_at.desc(), Product.id.desc()),
              "price_asc": (Product.price.asc(),), "price_desc": (Product.price.desc(),), "rating": (rating.desc(), count.desc())}
    sort = sort if sort in orders else "popular"
    with db() as session:
        total = session.scalar(select(func.count(Product.id)).join(Category, Product.category_id == Category.id).where(*where))
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page_number = min(page_number, pages)
        products = product_cards(session, query.where(*where).order_by(*orders[sort], Product.id)
                                 .offset((page_number - 1) * PAGE_SIZE).limit(PAGE_SIZE), request)
    params = {key: value for key, value in dict(q=q, category=category, sort=sort, min_price=min_price, max_price=max_price,
                                                in_stock=in_stock).items() if value}
    return render(request, "catalog.html", q=q, category=category, sort=sort, min_price=min_price, max_price=max_price,
                  in_stock=in_stock == "1", products=products, total=total, page=page_number, pages=pages,
                  prev_url="/catalog?" + urlencode({**params, "page": page_number - 1}) if page_number > 1 else None,
                  next_url="/catalog?" + urlencode({**params, "page": page_number + 1}) if page_number < pages else None)


@app.get("/product/{slug}", include_in_schema=False)
def product_page(request: Request, slug: str):
    user = current_user(request)
    query, rating, count = product_query()
    with db() as session:
        records = product_cards(session, query.where(Product.slug == slug, Product.active.is_(True)), request)
        if not records:
            raise HTTPException(404)
        product = records[0]
        reviews = published_reviews(session, product["id"])
        related = product_cards(session, query.where(Product.category_id == product["category_id"], Product.id != product["id"],
                                                     Product.active.is_(True)).order_by(count.desc(), rating.desc()).limit(4), request)
        available = can_review(session, user, product["id"])
        own_review = buyer_review(session, user.id, product["id"]) if available else None
    grouped = [(value, sum(row["rating"] == value for row in reviews)) for value in range(5, 0, -1)]
    breakdown = [(value, amount, round(amount * 100 / len(reviews)) if reviews else 0) for value, amount in grouped]
    return render(request, "product.html", product=product, reviews=reviews, related=related, review_available=available,
                  own_review=own_review, review_breakdown=breakdown)


@app.post("/product/{slug}/review", include_in_schema=False)
def save_review(request: Request, slug: str, csrf: str = Form(""), rating: int = Form(...), comment: str = Form("")):
    checked_csrf(request, csrf)
    user = current_user(request)
    if not user:
        return go("/login?" + urlencode({"next": f"/product/{slug}#reviews"}))
    try:
        with db(write=True) as session:
            save_buyer_review(session, user, review_product_id(session, slug), rating, comment)
    except ValidationError:
        notify(request, "1–5 жұлдыз таңдап, 5–1000 таңбадан тұратын пікір жазыңыз.", "error")
        return go(f"/product/{slug}#reviews")
    notify(request, "Пікіріңіз тексеруге жіберілді.")
    return go(f"/product/{slug}#reviews")


def account_destination(user, next_url, buyer_default="/orders"):
    routes = {"admin": "/admin", "seller": "/seller", "customer": buyer_default}
    target = safe_next(next_url, routes[user.role])
    target_path = target.split("?", 1)[0].split("#", 1)[0]
    private_sections = {"/admin": "admin", "/seller": "seller", "/orders": "customer", "/checkout": "customer"}
    for prefix, role in private_sections.items():
        if (target_path == prefix or target_path.startswith(prefix + "/")) and user.role != role:
            return routes[user.role]
    return target


@app.get("/login", include_in_schema=False)
def login_page(request: Request, next: str = ""):
    if user := current_user(request):
        return go(account_destination(user, next))
    return render(request, "auth.html", mode="login", next=safe_next(next, ""), values={}, error=None)


@app.post("/login", include_in_schema=False)
def login(request: Request, csrf: str = Form(""), email: str = Form(""), password: str = Form(""), next: str = Form("")):
    checked_csrf(request, csrf)
    user = authenticate(email, password)
    if not user:
        return render(request, "auth.html", status_code=400, mode="login", next=safe_next(next, ""), values={"email": email.strip()},
                      error="Электрондық пошта немесе құпиясөз қате.")
    return signed_in_redirect(request, user, account_destination(user, next))


@app.get("/register", include_in_schema=False)
def register_page(request: Request, next: str = "", role: str = "customer"):
    if user := current_user(request):
        return go(account_destination(user, next))
    values = {"role": "seller" if role == "seller" else "customer"}
    return render(request, "auth.html", mode="register", next=safe_next(next, ""), values=values, error=None)


@app.post("/register", include_in_schema=False)
def register(request: Request, csrf: str = Form(""), name: str = Form(""), email: str = Form(""),
             password: str = Form(""), next: str = Form(""), role: str = Form("customer"), shop_name: str = Form("")):
    checked_csrf(request, csrf)
    try:
        user = register_account(name, email, password, role, shop_name)
    except HTTPException as error:
        return render(request, "auth.html", status_code=400, mode="register", next=safe_next(next, ""),
                      values=dict(name=name.strip(), email=email.strip(), role=role, shop_name=shop_name.strip()), error=error.detail)
    response = signed_in_redirect(request, user, account_destination(user, next, "/catalog"))
    notify(request, "Тіркелгіңіз құрылды.")
    return response


@app.post("/logout", include_in_schema=False)
def logout(request: Request, csrf: str = Form("")):
    checked_csrf(request, csrf)
    request.session.clear()
    response = go("/")
    response.delete_cookie(COOKIE, httponly=True, samesite="lax", secure=SECURE_COOKIE)
    return response


@app.post("/favorites/toggle", include_in_schema=False)
def favorite_toggle(request: Request, product_id: int = Form(...), csrf: str = Form(""), next: str = Form("")):
    checked_csrf(request, csrf)
    target = safe_next(next)
    user = current_user(request)
    if not user:
        notify(request, "Таңдаулыларды сақтау үшін кіріңіз.", "info")
        return go("/login?" + urlencode({"next": target}))
    with db(write=True) as session:
        favorited = set_favorite(session, user.id, product_id)
    notify(request, "Тауар таңдаулыларға қосылды." if favorited else "Тауар таңдаулылардан алынды.")
    return go(target)


@app.get("/favorites", include_in_schema=False)
def favorites(request: Request):
    user = current_user(request)
    if not user:
        return go("/login?next=/favorites")
    with db() as session:
        products = product_cards(session, favorites_query(user.id), request)
    return render(request, "favorites.html", products=products)


@app.post("/compare/toggle", include_in_schema=False)
def compare_toggle(request: Request, product_id: int = Form(...), csrf: str = Form(""), next: str = Form("")):
    checked_csrf(request, csrf)
    products = request.session.get("compare", [])
    if product_id in products:
        products.remove(product_id)
        notify(request, "Тауар салыстыру тізімінен алынды.")
    elif len(products) >= 3:
        notify(request, "Бір мезетте үш тауарға дейін салыстыруға болады.", "error")
    else:
        with db() as session:
            product = session.get(Product, product_id)
            if not product or not product.active:
                raise HTTPException(404)
        products.append(product_id)
        notify(request, "Тауар салыстыру тізіміне қосылды.")
    request.session["compare"] = products
    return go(safe_next(next))


@app.get("/compare", include_in_schema=False)
def compare(request: Request):
    ids = request.session.get("compare", [])
    query, _, _ = product_query()
    with db() as session:
        products = product_cards(session, query.where(Product.id.in_(ids), Product.active.is_(True)), request)
    products.sort(key=lambda product: ids.index(product["id"]))
    request.session["compare"] = [product["id"] for product in products]
    return render(request, "compare.html", products=products)


def buyer_cart(session, request, user):
    if user:
        return get_customer_cart(session, user.id)
    return get_guest_cart(session, guest_cart(request))


def edit_cart(request, csrf, product_id, quantity, mode):
    checked_csrf(request, csrf)
    user = current_user(request)
    if user and user.role != "customer":
        raise HTTPException(403, "Себетті сатып алушы тіркелгісімен пайдалануға болады.")
    key = str(product_id)
    guest = guest_cart(request)
    if not user and mode == "add" and key not in guest and len(guest) >= 30:
        return "Себетке көбірек тауар салу үшін тіркелгіге кіріңіз."

    try:
        with db(write=bool(user)) as session:
            if user:
                change_cart(session, user.id, product_id, quantity, mode)
            elif mode == "remove":
                guest.pop(key, None)
                request.session["guest_cart"] = guest
            else:
                guest[key] = cart_quantity(session, product_id, quantity, guest.get(key, 0), mode)
                request.session["guest_cart"] = guest
    except HTTPException as error:
        return error.detail
    return None


@app.get("/cart", include_in_schema=False)
def cart_page(request: Request):
    user = current_user(request)
    with db() as session:
        items = buyer_cart(session, request, user)
    return render(request, "cart.html", items=items, subtotal=cart_subtotal(items),
                  checkout_allowed=can_checkout(items))


@app.post("/cart/add", include_in_schema=False)
def cart_add(request: Request, product_id: int = Form(...), quantity: int = Form(1), csrf: str = Form(""), next: str = Form("")):
    issue = edit_cart(request, csrf, product_id, quantity, "add")
    notify(request, issue or "Тауар себетке қосылды.", "error" if issue else "success")
    return go(safe_next(next, "/cart"))


@app.post("/cart/update", include_in_schema=False)
def cart_update(request: Request, product_id: int = Form(...), quantity: int = Form(...), csrf: str = Form("")):
    issue = edit_cart(request, csrf, product_id, quantity, "update")
    notify(request, issue or "Тауар саны жаңартылды.", "error" if issue else "success")
    return go("/cart")


@app.post("/cart/remove", include_in_schema=False)
def cart_remove(request: Request, product_id: int = Form(...), csrf: str = Form("")):
    edit_cart(request, csrf, product_id, 0, "remove")
    notify(request, "Тауар себеттен алынды.")
    return go("/cart")


def buyer(request, next_url):
    user = current_user(request)
    if user and user.role != "customer":
        raise HTTPException(403, "Бұл бөлім сатып алушыға арналған.")
    return user, go("/login?" + urlencode({"next": next_url})) if not user else None


def checkout_view(request, items, values, error=None):
    subtotal = cart_subtotal(items)
    shipping = shipping_fee(subtotal, values.get("delivery", "courier"))
    return render(request, "checkout.html", status_code=400 if error else 200, items=items, values=values, error=error,
                  subtotal=subtotal, shipping=shipping, total=subtotal + shipping)


@app.get("/checkout", include_in_schema=False)
def checkout_page(request: Request):
    user, redirect = buyer(request, "/checkout")
    if redirect:
        return redirect
    with db() as session:
        items = buyer_cart(session, request, user)
    if not can_checkout(items):
        notify(request, "Тапсырыс рәсімдеу үшін себеттегі тауар санын тексеріңіз.", "error")
        return go("/cart")
    return checkout_view(request, items, {"name": user.name, "delivery": "courier", "payment": "cash"})


@app.post("/checkout", include_in_schema=False)
def checkout(request: Request, csrf: str = Form(""), name: str = Form(""), phone: str = Form(""), city: str = Form(""),
             address: str = Form(""), delivery: str = Form(""), payment: str = Form("")):
    checked_csrf(request, csrf)
    user, redirect = buyer(request, "/checkout")
    if redirect:
        return redirect
    values = {key: value.strip() for key, value in dict(name=name, phone=phone, city=city, address=address,
                                                       delivery=delivery, payment=payment).items()}
    try:
        data = CheckoutInput.model_validate(values)
    except ValidationError as error:
        with db() as session:
            items = get_customer_cart(session, user.id)
        if not can_checkout(items):
            notify(request, "Себеттегі тауарлардың қолдағы санын тексеріңіз.", "error")
            return go("/cart")
        return checkout_view(request, items, values, checkout_validation_message(error))

    try:
        with db(write=True) as session:
            order_id = place_order(session, user.id, data).id
    except HTTPException as error:
        notify(request, error.detail, "error")
        return go("/cart")

    notify(request, f"№{order_id} тапсырыс қабылданды.")
    return go(f"/orders#order-{order_id}")


@app.get("/orders", include_in_schema=False)
def orders_page(request: Request):
    user, redirect = buyer(request, "/orders")
    if redirect:
        return redirect
    with db() as session:
        orders = get_orders(session, user.id)
    return render(request, "orders.html", orders=orders)


@app.post("/orders/{order_id}/cancel", include_in_schema=False)
def buyer_cancel(request: Request, order_id: int, csrf: str = Form("")):
    checked_csrf(request, csrf)
    user, redirect = buyer(request, "/orders")
    if redirect:
        return redirect
    with db(write=True) as session:
        cancel_order(session, user.id, order_id)
    notify(request, f"№{order_id} тапсырыс тоқтатылды.")
    return go(f"/orders#order-{order_id}")
