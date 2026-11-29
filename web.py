import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import jwt
from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select

from database import DEMO_EMAILS, DEMO_ENABLED, Cart, Category, Favorite, Order, OrderItem, Product, Review, User, db

ROOT = Path(__file__).resolve().parent
COOKIE = "qadam_token"
TOKEN_LIFETIME = timedelta(hours=12)
SECURE_COOKIE = os.getenv("QADAM_SECURE_COOKIE") == "1"
IMAGE_OPTIONS = {
    "dumbbell": "Гантель", "football": "Футбол добы", "shoes": "Жүгіру аяқ киімі",
    "tent": "Шатыр", "mat": "Жаттығу кілемшесі", "basketball": "Баскетбол добы",
    "gloves": "Бокс қолғабы", "bottle": "Спорт бөтелкесі", "bands": "Фитнес резеңкелері",
    "rope": "Секіртпе", "kettlebell": "Гиря", "roller": "Массаж ролигі",
    "pushup": "Кеуде жаттығуына арналған тіреуіш", "pullup": "Тартылу кермесі", "ankle": "Аяққа тағылатын салмақ",
    "grip": "Қол эспандері", "balance": "Тепе-теңдік жастығы", "blocks": "Йога блоктары",
    "volleyball": "Волейбол добы", "badminton": "Бадминтон жинағы", "tabletennis": "Үстел теннисі жинағы",
    "keeper": "Қақпашы қолғабы", "trail": "Трейл аяқкиімі", "belt": "Жүгіру белдігі",
    "headlamp": "Маңдай шамы", "sleepingbag": "Ұйықтайтын қап", "poles": "Треккинг таяқтары",
    "placeholder": "Бейтарап сурет",
}
UPLOAD_TOKEN = re.compile(r"upload/[0-9a-f]{32}\.webp")
CATEGORY_ICONS = {name: IMAGE_OPTIONS[name] for name in ("dumbbell", "football", "shoes", "tent", "gloves", "bottle")}
STATUS_LABELS = {
    "new": "Жаңа", "confirmed": "Расталды", "shipped": "Жолда",
    "delivered": "Аяқталды", "cancelled": "Бас тартылды",
}
TRANSITIONS = {"new": ("confirmed", "cancelled"), "confirmed": ("shipped", "cancelled"), "shipped": ("delivered",)}
REVIEW_LABELS = {"pending": "Тексерілуде", "published": "Жарияланды", "hidden": "Жасырылды"}
SHIP_FEE = 1500
FREE_FROM = 35000
PAGE_SIZE = 12


def get_secret():
    value = os.getenv("QADAM_SECRET")
    if value:
        return value
    path = ROOT / "data" / ".secret"
    path.parent.mkdir(exist_ok=True)
    if not path.exists():
        try:
            with path.open("x", encoding="utf-8") as file:
                file.write(secrets.token_hex(32))
        except FileExistsError:
            pass
    return path.read_text(encoding="utf-8").strip()


SECRET = get_secret()
templates = Jinja2Templates(directory=str(ROOT / "templates"))


def display_date(value):
    if not value:
        return ""
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone(timedelta(hours=5))).strftime("%d.%m.%Y")


def number(value):
    return f"{int(value or 0):,}".replace(",", " ")


def asset(value):
    if isinstance(value, str) and UPLOAD_TOKEN.fullmatch(value):
        return f"/uploads/{value.split('/', 1)[1]}"
    name = value if value in IMAGE_OPTIONS else "placeholder"
    return f"/static/img/{name}.webp"


templates.env.filters.update(money=lambda x: f"{number(x)} ₸", number=number, date=display_date, asset=asset)


def token_for(user):
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": str(user.id), "iat": now, "exp": now + TOKEN_LIFETIME}, SECRET, algorithm="HS256")


def user_from_token(token):
    if not token:
        return None
    try:
        claims = jwt.decode(token, SECRET, algorithms=["HS256"], options={"require": ["sub", "exp", "iat"]})
        user_id = int(claims["sub"])
    except (jwt.InvalidTokenError, ValueError, TypeError):
        return None
    with db() as session:
        user = session.get(User, user_id)
        return user if user and (DEMO_ENABLED or user.email not in DEMO_EMAILS) else None


def current_user(request):
    if not hasattr(request.state, "user"):
        request.state.user = user_from_token(request.cookies.get(COOKIE))
    return request.state.user


def checked_csrf(request, submitted):
    expected = request.session.get("csrf", "")
    if not expected or not isinstance(submitted, str) or not secrets.compare_digest(expected.encode(), submitted.encode()):
        raise HTTPException(403, "Парақтың сессиясы аяқталды. Парақты қайта ашыңыз.")


def safe_next(value, fallback="/catalog"):
    if not isinstance(value, str) or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return fallback
    if any(ord(ch) < 32 for ch in value) or urlsplit(value).netloc:
        return fallback
    return value


def go(url):
    return RedirectResponse(url, status_code=303)


def notify(request, message, kind="success"):
    request.session["flash"] = {"message": message, "type": kind}


def guest_cart(request):
    return request.session.get("guest_cart", {})


def catalog_categories(session):
    counts = (select(Product.category_id, func.count(Product.id).label("total"))
              .where(Product.active.is_(True)).group_by(Product.category_id).subquery())
    rows = session.execute(select(Category, func.coalesce(counts.c.total, 0)).outerjoin(counts, Category.id == counts.c.category_id)
                           .order_by(Category.id))
    return [dict(id=c.id, slug=c.slug, name=c.name, icon=c.icon, count=count) for c, count in rows]


def render(request, template, status_code=200, **context):
    user = current_user(request)
    csrf = request.session.setdefault("csrf", secrets.token_urlsafe(24))
    with db() as session:
        categories = catalog_categories(session)
        if user:
            cart_count = session.scalar(select(func.coalesce(func.sum(Cart.quantity), 0)).where(Cart.user_id == user.id))
        else:
            cart_count = sum(guest_cart(request).values())
    common = dict(user=user, csrf=csrf, flash=request.session.pop("flash", None), cart_count=cart_count,
                  compare_count=len(request.session.get("compare", [])), categories=categories,
                  status_labels=STATUS_LABELS, review_labels=REVIEW_LABELS, demo_enabled=DEMO_ENABLED)
    return templates.TemplateResponse(request, template, {**common, **context}, status_code=status_code)


def aggregates():
    return (select(Review.product_id, func.avg(Review.rating).label("rating"), func.count(Review.id).label("review_count"))
            .where(Review.status == "published").group_by(Review.product_id).subquery())


def product_query():
    stats = aggregates()
    rating = func.coalesce(stats.c.rating, 0)
    count = func.coalesce(stats.c.review_count, 0)
    query = (select(Product, Category.name, rating, count).join(Category, Product.category_id == Category.id)
             .outerjoin(stats, stats.c.product_id == Product.id))
    return query, rating, count


def product_cards(session, query, request):
    user = current_user(request)
    favorite_ids = set(session.scalars(select(Favorite.product_id).where(Favorite.user_id == user.id))) if user else set()
    compared = set(request.session.get("compare", []))
    rows = session.execute(query).all()
    seller_ids = {product.seller_id for product, _, _, _ in rows if product.seller_id is not None}
    sellers = dict(session.execute(select(User.id, User.shop_name).where(User.id.in_(seller_ids))).all()) if seller_ids else {}
    return [dict(id=p.id, slug=p.slug, name=p.name, brand=p.brand, price=p.price, old_price=p.old_price,
                 stock=p.stock, description=p.description, specs=p.specs, image=p.image, active=p.active,
                 category_id=p.category_id, category_name=category, rating=round(float(rating), 1), review_count=count,
                 seller_id=p.seller_id, seller_name=sellers.get(p.seller_id) or "QADAM Sport",
                 is_favorite=p.id in favorite_ids, is_compared=p.id in compared)
            for p, category, rating, count in rows]


def get_orders(session, user_id=None, order_id=None):
    query = select(Order).order_by(Order.id.desc())
    if user_id is not None:
        query = query.where(Order.user_id == user_id)
    if order_id is not None:
        query = query.where(Order.id == order_id)
    orders = session.scalars(query).all()
    if not orders:
        return []
    items = {order.id: [] for order in orders}
    rows = session.execute(select(OrderItem, Product.slug, Product.active).join(Product, OrderItem.product_id == Product.id)
                           .where(OrderItem.order_id.in_(items)).order_by(OrderItem.order_id, OrderItem.product_id))
    for item, slug, active in rows:
        items[item.order_id].append(dict(product_id=item.product_id, name=item.name, slug=slug, active=active,
                                        unit_price=item.unit_price, quantity=item.quantity))
    return [dict(id=o.id, user_id=o.user_id, name=o.name, phone=o.phone, city=o.city, address=o.address,
                 delivery=o.delivery, payment=o.payment, total=o.total, shipping=o.shipping,
                 status=o.status, created_at=o.created_at, items=items[o.id]) for o in orders]


def change_order_status(session, order, status):
    if status not in TRANSITIONS.get(order.status, ()):
        raise HTTPException(409, "Тапсырысты бұл күйге ауыстыруға болмайды.")
    if status == "cancelled":
        for item in session.scalars(select(OrderItem).where(OrderItem.order_id == order.id)):
            session.get(Product, item.product_id).stock += item.quantity
    order.status = status


def signed_in_redirect(request, user, next_url):
    compare = request.session.get("compare", [])
    if user.role == "customer":
        with db(write=True) as session:
            for product_id, qty in guest_cart(request).items():
                product = session.get(Product, int(product_id))
                if product and product.active and product.stock:
                    item = session.get(Cart, (user.id, product.id))
                    if item:
                        item.quantity = min(product.stock, qty + item.quantity)
                    else:
                        session.add(Cart(user_id=user.id, product_id=product.id, quantity=min(product.stock, qty)))
    request.session.clear()
    request.session["compare"] = compare
    response = go(next_url)
    response.set_cookie(COOKIE, token_for(user), max_age=int(TOKEN_LIFETIME.total_seconds()),
                        httponly=True, samesite="lax", secure=SECURE_COOKIE)
    return response


EMAIL_PATTERN = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
SLUG_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
