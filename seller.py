import os
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

from fastapi import APIRouter, Form, HTTPException, Request
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import ValidationError
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import FormParser, MultiPartException, MultiPartParser

from api import ItemID, ProductCreate, create_product, edit_product, remove_product
from database import Order, OrderItem, Product, User, db
from web import IMAGE_OPTIONS, ROOT, UPLOAD_TOKEN, checked_csrf, current_user, go, notify, product_cards, product_query, render


router = APIRouter(include_in_schema=False)
UPLOAD_DIR = Path(os.getenv("QADAM_UPLOAD_DIR", ROOT / "data" / "uploads")).expanduser().resolve()
MAX_PHOTO_BYTES = 5 * 1024 * 1024
MAX_FORM_BYTES = MAX_PHOTO_BYTES + 128 * 1024
MAX_PHOTO_PIXELS = 24_000_000
FORM_FIELDS = ("category_id", "name", "slug", "brand", "price", "old_price", "stock", "description", "specs", "image", "active")
FIELD_LABELS = {
    "category_id": "Санат", "name": "Атауы", "slug": "URL атауы", "brand": "Бренд", "price": "Бағасы",
    "old_price": "Бұрынғы баға", "stock": "Қалдық", "description": "Сипаттама", "specs": "Сипаттамалар", "image": "Сурет",
}


def require_seller(request, next_url=None):
    user = current_user(request)
    if user is None and next_url is not None:
        return user, go("/login?" + urlencode({"next": next_url}))
    if user is None or user.role != "seller":
        raise HTTPException(403, "Сатушы тіркелгісі қажет.")
    return user, None


def owned_product(session, seller_id, product_id):
    product = session.scalar(select(Product).where(Product.id == product_id, Product.seller_id == seller_id))
    if product is None:
        raise HTTPException(404, "Тауар табылмады.")
    return product


@router.get("/seller")
def dashboard(request: Request, q: str = "", status: str = "all"):
    seller, redirect = require_seller(request, "/seller")
    if redirect:
        return redirect

    q = q.strip()[:100]
    listing_status = status if status in ("all", "active", "inactive") else "all"
    query, _, _ = product_query()
    query = query.where(Product.seller_id == seller.id)
    if q:
        query = query.where(func.casefold(Product.name).contains(q.casefold(), autoescape=True)
                            | func.casefold(Product.brand).contains(q.casefold(), autoescape=True))
    if listing_status != "all":
        query = query.where(Product.active.is_(listing_status == "active"))

    recent = (select(OrderItem, Order.status, Order.created_at)
              .join(Product, Product.id == OrderItem.product_id)
              .join(Order, Order.id == OrderItem.order_id)
              .where(Product.seller_id == seller.id)
              .order_by(OrderItem.order_id.desc(), OrderItem.product_id)
              .limit(20))
    counts = (select(func.count(Product.id), func.count(Product.id).filter(Product.active.is_(True)),
                     func.count(Product.id).filter(Product.active.is_(True), Product.stock <= 3))
              .where(Product.seller_id == seller.id))
    order_count = (select(func.count()).select_from(OrderItem).join(Product, Product.id == OrderItem.product_id)
                   .where(Product.seller_id == seller.id))
    with db() as session:
        products = product_cards(session, query.order_by(Product.id.desc()), request)
        total, active, low_stock = session.execute(counts).one()
        summary = dict(products=total, active=active, low_stock=low_stock, order_lines=session.scalar(order_count))
        order_lines = [dict(id=item.order_id, order_id=item.order_id, name=item.name, unit_price=item.unit_price,
                            quantity=item.quantity, status=state, created_at=created_at)
                       for item, state, created_at in session.execute(recent)]
    return render(request, "seller.html", products=products, summary=summary, order_lines=order_lines,
                  q=q, listing_status=listing_status)


@router.get("/shops/{seller_id}")
def public_shop(request: Request, seller_id: ItemID):
    query, _, _ = product_query()
    with db() as session:
        seller = session.scalar(select(User).where(User.id == seller_id, User.role == "seller"))
        if seller is None:
            raise HTTPException(404, "Дүкен табылмады.")
        shop_name = seller.shop_name or seller.name
        products = product_cards(session, query.where(Product.seller_id == seller_id, Product.active.is_(True))
                                 .order_by(Product.id.desc()), request)
        shop = dict(id=seller.id, name=shop_name, shop_name=shop_name)
    return render(request, "shop.html", seller=shop, products=products, count=len(products))


def product_form(request, product=None, values=None, error=None, status_code=400):
    if values is None and product is not None:
        values = {field: getattr(product, field) for field in FORM_FIELDS}
        values["specs"] = "\n".join(f"{key}: {value}" for key, value in product.specs.items())
    return render(request, "seller_product.html", status_code=status_code if error else 200,
                  product=product, values=values or {"active": True}, error=error, image_options=IMAGE_OPTIONS)


@router.get("/seller/products/new")
def new_product_screen(request: Request):
    _, redirect = require_seller(request, "/seller/products/new")
    return redirect or product_form(request)


@router.get("/seller/products/{product_id}/edit")
def product_edit_screen(request: Request, product_id: ItemID):
    seller, redirect = require_seller(request, f"/seller/products/{product_id}/edit")
    if redirect:
        return redirect
    with db() as session:
        product = owned_product(session, seller.id, product_id)
    return product_form(request, product)


def form_text(form, key, fallback=""):
    value = form.get(key, fallback)
    return value if isinstance(value, str) else fallback


class FormTooLarge(MultiPartException):
    pass


async def limited_body(request, limit):
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise FormTooLarge("Сурет 5 МБ-тан аспауы керек.")
        yield chunk


async def read_product_form(request):
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type == "multipart/form-data":
        stream = limited_body(request, MAX_FORM_BYTES)
        parser = MultiPartParser(request.headers, stream, max_files=1, max_fields=len(FORM_FIELDS) + 2, max_part_size=16_384)
    elif content_type == "application/x-www-form-urlencoded":
        parser = FormParser(request.headers, limited_body(request, 64 * 1024))
    else:
        raise HTTPException(415, "Қолдау көрсетілетін тауар пішінін пайдаланыңыз.")
    try:
        return await parser.parse()
    except FormTooLarge as error:
        raise HTTPException(413, str(error)) from error
    except MultiPartException as error:
        raise HTTPException(400, "Тауар пішінін оқу мүмкін болмады.") from error


def prepare_image(raw):
    try:
        with Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as original:
            if original.width * original.height > MAX_PHOTO_PIXELS or getattr(original, "is_animated", False):
                raise ValueError("Бір кадрлы, ең көбі 24 мегапиксель сурет таңдаңыз.")
            image = ImageOps.exif_transpose(original)
            image.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
            with BytesIO() as output:
                mode = "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"
                image.convert(mode).save(output, format="WEBP", quality=84, method=4)
                return output.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as error:
        raise ValueError("JPEG, PNG немесе WebP пішіміндегі жарамды суретті таңдаңыз.") from error


def upload_path(token):
    if isinstance(token, str) and UPLOAD_TOKEN.fullmatch(token):
        return UPLOAD_DIR / token.removeprefix("upload/")
    return None


def discard_upload(token):
    path = upload_path(token)
    if path is not None:
        with db(write=True) as session:
            if session.scalar(select(Product.id).where(Product.image == token).limit(1)) is None:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass


def store_image(token, content):
    path = upload_path(token)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as image:
        image.write(content)


def parse_specs(text):
    specs = {}
    for line in text.splitlines():
        if line.strip():
            name, sep, value = line.partition(":")
            name, value = name.strip(), value.strip()
            if not sep or not name or not value or name in specs:
                raise ValueError("Сипаттамаларды әр жолға «Атауы: мәні» түрінде жазыңыз.")
            specs[name] = value
    return specs


def save_product(request, seller_id, product_id, values, raw_photo):
    product = None
    if product_id is not None:
        with db() as session:
            product = owned_product(session, seller_id, product_id)
    current_image = product.image if product is not None else None
    chosen_image = values["image"] or "placeholder"
    image_to_preserve = chosen_image == current_image and upload_path(chosen_image) is not None
    try:
        data = ProductCreate.model_validate({**values, "slug": values["slug"] if product is None else None,
                                             "specs": parse_specs(values["specs"]),
                                             "image": "placeholder" if raw_photo or image_to_preserve else chosen_image})
        encoded_photo = prepare_image(raw_photo) if raw_photo else None
    except ValidationError as error:
        field = FIELD_LABELS.get(error.errors()[0]["loc"][0], "Енгізілген деректер")
        return product_form(request, product, values, f"«{field}» өрісінің мәнін тексеріңіз.")
    except ValueError as error:
        return product_form(request, product, values, str(error))

    new_image = f"upload/{uuid4().hex}.webp" if encoded_photo is not None else None
    previous_image = None
    saved = False
    try:
        with db(write=True) as session:
            if product_id is None:
                updated = create_product(session, data)
                updated.seller_id = seller_id
            else:
                owned = owned_product(session, seller_id, product_id)
                previous_image = owned.image
                if image_to_preserve and previous_image != chosen_image:
                    raise HTTPException(409, "Тауар суреті өзгертілген. Өңдеу бетін қайта ашыңыз.")
                updated = edit_product(session, product_id, data)
                if image_to_preserve:
                    updated.image = previous_image
            if new_image is not None:
                store_image(new_image, encoded_photo)
                updated.image = new_image
            resulting_image = updated.image
        saved = True
    except HTTPException as error:
        if error.status_code == 404:
            raise
        return product_form(request, product, values, error.detail)
    except OSError:
        return product_form(request, product, values, "Суретті сақтау мүмкін болмады. Қайта көріңіз.", 503)
    finally:
        if new_image is not None and not saved:
            discard_upload(new_image)

    if previous_image != resulting_image:
        discard_upload(previous_image)
    notify(request, "Тауар сақталды.")
    return go("/seller#products")


async def submit_product(request, product_id=None):
    seller, _ = await run_in_threadpool(require_seller, request)
    if product_id is not None:
        def verify_owner():
            with db() as session:
                owned_product(session, seller.id, product_id)

        await run_in_threadpool(verify_owner)

    form = await read_product_form(request)
    try:
        checked_csrf(request, form_text(form, "csrf"))
        values = {key: form_text(form, key) for key in FORM_FIELDS}
        values["active"] = values["active"].lower() in ("on", "true", "1", "yes")
        photo = form.get("photo")
        raw = None
        if isinstance(photo, UploadFile) and photo.filename:
            raw = await photo.read(MAX_PHOTO_BYTES + 1)
            if len(raw) > MAX_PHOTO_BYTES:
                raise HTTPException(413, "Сурет 5 МБ-тан аспауы керек.")
            if not raw:
                raise HTTPException(400, "Сурет файлы бос.")
    finally:
        await form.close()
    return await run_in_threadpool(save_product, request, seller.id, product_id, values, raw)


@router.post("/seller/products/new")
async def add_product(request: Request):
    return await submit_product(request)


@router.post("/seller/products/{product_id}/edit")
async def update_product(request: Request, product_id: ItemID):
    return await submit_product(request, product_id)


@router.post("/seller/products/{product_id}/delete")
def delete_product(request: Request, product_id: ItemID, csrf: str = Form("")):
    seller, _ = require_seller(request)
    checked_csrf(request, csrf)
    with db(write=True) as session:
        product = owned_product(session, seller.id, product_id)
        image = product.image
        archived = remove_product(session, product_id)
    if not archived:
        discard_upload(image)
    notify(request, "Тауар сатылымнан алынды." if archived else "Тауар жойылды.")
    return go("/seller#products")
