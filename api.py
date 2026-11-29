import re
from typing import Annotated, Literal, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationInfo, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from accounts import authenticate, register_account
from database import Cart, Category, Favorite, OrderItem, Product, User, db
from web import CATEGORY_ICONS, IMAGE_OPTIONS, PAGE_SIZE, SLUG_PATTERN, UPLOAD_TOKEN, product_query, token_for, user_from_token


router = APIRouter(prefix="/api")
oauth2 = OAuth2PasswordBearer(tokenUrl="/api/auth/token")
CatalogModel = TypeVar("CatalogModel", Product, Category)
Slug = Annotated[str, Path(max_length=72, pattern=rf"^{SLUG_PATTERN.pattern}$")]
ItemID = Annotated[int, Path(gt=0, le=2**63 - 1)]
Price = Annotated[int, Field(gt=0, le=999_999_999)]


class CatalogWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=120)
    slug: str | None = Field(default=None, max_length=72)

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str | None) -> str | None:
        if not value:
            return None
        if not SLUG_PATTERN.fullmatch(value):
            raise ValueError("Мекенжайда кіші латын әріптерін, сандар мен сызықшаны қолданыңыз.")
        return value


class ProductCreate(CatalogWrite):
    category_id: int = Field(gt=0, le=2**63 - 1)
    brand: str = Field(min_length=1, max_length=80)
    price: Price
    old_price: Price | None = None
    stock: int = Field(ge=0, le=100_000)
    description: str = Field(min_length=5, max_length=3000)
    specs: dict[str, str] = Field(default_factory=dict, max_length=20)
    image: str = "placeholder"
    active: bool = True

    @field_validator("old_price", mode="before")
    @classmethod
    def blank_old_price(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("old_price")
    @classmethod
    def compare_prices(cls, value: int | None, info: ValidationInfo) -> int | None:
        price = info.data.get("price")
        if value is not None and price is not None and value <= price:
            raise ValueError("Бұрынғы баға қазіргі бағадан жоғары болуы керек.")
        return value

    @field_validator("specs")
    @classmethod
    def validate_specs(cls, value: dict[str, str]) -> dict[str, str]:
        result = {}
        for key, description in value.items():
            key, description = key.strip(), description.strip()
            if not 1 <= len(key) <= 60 or not 1 <= len(description) <= 150:
                raise ValueError("Сипаттаманың атауы 1–60, мәні 1–150 таңбадан тұруы керек.")
            if key in result:
                raise ValueError("Сипаттаманың атаулары қайталанбауы керек.")
            result[key] = description
        return result

    @field_validator("image")
    @classmethod
    def validate_image(cls, value: str) -> str:
        if value not in IMAGE_OPTIONS and not UPLOAD_TOKEN.fullmatch(value):
            raise ValueError("Тізімнен тауар суретін таңдаңыз.")
        return value


class CategoryCreate(CatalogWrite):
    icon: str

    @field_validator("icon")
    @classmethod
    def validate_icon(cls, value: str) -> str:
        if value not in CATEGORY_ICONS:
            raise ValueError("Тізімнен санат белгішесін таңдаңыз.")
        return value


class CategoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    slug: str
    icon: str


class ProductRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    category_id: int
    name: str
    slug: str
    brand: str
    price: int
    old_price: int | None
    stock: int
    description: str
    specs: dict[str, str]
    image: str
    seller_id: int | None = None
    active: bool
    created_at: str


class ProductDetails(ProductRead):
    category_name: str
    rating: float
    review_count: int


class ProductPage(BaseModel):
    items: list[ProductDetails]
    total: int
    page: int
    limit: int
    pages: int


class TokenRead(BaseModel):
    access_token: str
    token_type: str = "bearer"


class AccountCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=80, examples=["Айдана Сәрсен"])
    email: str = Field(max_length=254, examples=["aidana@example.test"])
    password: SecretStr = Field(max_length=72, examples=["QadamTest123!"])
    role: Literal["customer", "seller"] = "customer"
    shop_name: str = Field(default="", max_length=80, description="Сатушыға міндетті дүкен атауы.")


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: str
    role: str
    shop_name: str | None = None


TRANSLITERATION = str.maketrans({
    "а": "a", "ә": "a", "б": "b", "в": "v", "г": "g", "ғ": "gh", "д": "d",
    "е": "e", "ё": "yo", "ж": "zh", "з": "z", "и": "i", "й": "i", "к": "k",
    "қ": "q", "л": "l", "м": "m", "н": "n", "ң": "ng", "о": "o", "ө": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ұ": "u", "ү": "u",
    "ф": "f", "х": "kh", "һ": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "і": "i", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})


def catalog_slug(session: Session, model: type[CatalogModel], data: CatalogWrite, existing: CatalogModel | None = None) -> str:
    used = select(model.id)
    if existing is not None:
        if not data.slug:
            return existing.slug
        used = used.where(model.id != existing.id)
    if data.slug:
        if session.scalar(used.where(model.slug == data.slug)) is not None:
            raise HTTPException(409, "Бұл мекенжай бұрыннан қолданылып тұр.")
        return data.slug

    base = re.sub(r"[^a-z0-9]+", "-", data.name.casefold().translate(TRANSLITERATION)).strip("-")[:56].rstrip("-")
    if not base:
        base = "product" if model is Product else "category"
    candidate = base
    suffix = 2
    while session.scalar(used.where(model.slug == candidate)) is not None:
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def get_catalog_record(session: Session, model: type[CatalogModel], item_id: int) -> CatalogModel:
    item = session.get(model, item_id)
    if item is None:
        raise HTTPException(404, "Тауар табылмады." if model is Product else "Санат табылмады.")
    return item


def product_values(session: Session, data: ProductCreate, existing: Product | None = None) -> dict:
    if session.get(Category, data.category_id) is None:
        raise HTTPException(422, "Таңдалған санат табылмады.")
    if UPLOAD_TOKEN.fullmatch(data.image) and (existing is None or existing.image != data.image):
        raise HTTPException(422, "Жүктелген сурет тек осы тауарға тиесілі болуы керек.")
    return {**data.model_dump(exclude={"slug"}), "slug": catalog_slug(session, Product, data, existing)}


def create_product(session: Session, data: ProductCreate) -> Product:
    product = Product(**product_values(session, data))
    session.add(product)
    session.flush()
    return product


def clear_product_selections(session: Session, product_id: int) -> None:
    session.execute(delete(Cart).where(Cart.product_id == product_id))
    session.execute(delete(Favorite).where(Favorite.product_id == product_id))


def edit_product(session: Session, product_id: int, data: ProductCreate) -> Product:
    product = get_catalog_record(session, Product, product_id)
    for key, value in product_values(session, data, product).items():
        setattr(product, key, value)
    if not product.active:
        clear_product_selections(session, product.id)
    session.flush()
    return product


def remove_product(session: Session, product_id: int) -> bool:
    product = get_catalog_record(session, Product, product_id)
    ordered = session.scalar(select(OrderItem.product_id).where(OrderItem.product_id == product_id).limit(1))
    if ordered is not None:
        product.active = False
        clear_product_selections(session, product.id)
        session.flush()
        return True
    session.delete(product)
    session.flush()
    return False


def category_values(session: Session, data: CategoryCreate, existing: Category | None = None) -> dict:
    duplicates = select(Category.id).where(func.casefold(Category.name) == data.name.casefold())
    if existing is not None:
        duplicates = duplicates.where(Category.id != existing.id)
    if session.scalar(duplicates) is not None:
        raise HTTPException(409, "Бұл атаумен санат бар.")
    return {**data.model_dump(exclude={"slug"}), "slug": catalog_slug(session, Category, data, existing)}


def create_category(session: Session, data: CategoryCreate) -> Category:
    category = Category(**category_values(session, data))
    session.add(category)
    session.flush()
    return category


def edit_category(session: Session, category_id: int, data: CategoryCreate) -> Category:
    category = get_catalog_record(session, Category, category_id)
    for key, value in category_values(session, data, category).items():
        setattr(category, key, value)
    session.flush()
    return category


def remove_category(session: Session, category_id: int) -> None:
    category = get_catalog_record(session, Category, category_id)
    contains_products = session.scalar(select(Product.id).where(Product.category_id == category_id).limit(1))
    if contains_products is not None:
        raise HTTPException(409, "Санатты өшіру үшін осы санаттағы тауарларды басқа санатқа ауыстырыңыз.")
    session.delete(category)
    session.flush()


def auth_failure(message: str) -> HTTPException:
    return HTTPException(401, message, headers={"WWW-Authenticate": "Bearer"})


def api_user(token: Annotated[str, Depends(oauth2)]) -> User:
    user = user_from_token(token)
    if user is None:
        raise auth_failure("Сессия аяқталды. Қайта кіріңіз.")
    return user


def api_admin(user: Annotated[User, Depends(api_user)]) -> User:
    if user.role != "admin":
        raise HTTPException(403, "Бұл әрекет тек әкімшіге қолжетімді.")
    return user


@router.post("/auth/register", response_model=UserRead, status_code=201, tags=["Тіркелгі"],
             summary="Сатып алушыны немесе сатушыны тіркеу",
             responses={409: {"description": "Электрондық пошта тіркелген"}})
def sign_up(data: AccountCreate) -> UserRead:
    user = register_account(data.name, data.email, data.password.get_secret_value(), data.role, data.shop_name)
    return UserRead.model_validate(user)


@router.post("/auth/token", response_model=TokenRead, tags=["Тіркелгі"], summary="Кіру токенін алу")
def issue_token(form: Annotated[OAuth2PasswordRequestForm, Depends()]) -> TokenRead:
    user = authenticate(form.username, form.password)
    if user is None:
        raise auth_failure("Электрондық пошта немесе құпиясөз қате.")
    return TokenRead(access_token=token_for(user))


@router.get("/auth/me", response_model=UserRead, tags=["Тіркелгі"], summary="Өз тіркелгімді көру")
def get_profile(user: Annotated[User, Depends(api_user)]) -> UserRead:
    return UserRead.model_validate(user)


def product_details(product: Product, category: str, rating: float, count: int) -> ProductDetails:
    values = ProductRead.model_validate(product).model_dump()
    return ProductDetails(**values, category_name=category, rating=round(float(rating), 1), review_count=count)


@router.get("/products", response_model=ProductPage, tags=["Тауарлар"], summary="Каталогты іздеу және сүзгілеу")
def list_products(
    q: Annotated[str, Query(max_length=100)] = "",
    category: Annotated[str | None, Query(max_length=72, pattern=rf"^{SLUG_PATTERN.pattern}$")] = None,
    min_price: Annotated[int | None, Query(ge=0, le=999_999_999)] = None,
    max_price: Annotated[int | None, Query(ge=0, le=999_999_999)] = None,
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = PAGE_SIZE,
    in_stock: bool = False,
) -> ProductPage:
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(422, "Ең төменгі баға ең жоғары бағадан аспауы керек.")
    filters = [Product.active.is_(True)]
    term = q.strip().casefold()
    if term:
        filters.append(func.casefold(Product.name).contains(term, autoescape=True) |
                       func.casefold(Product.brand).contains(term, autoescape=True))
    if category:
        filters.append(Category.slug == category)
    if min_price is not None:
        filters.append(Product.price >= min_price)
    if max_price is not None:
        filters.append(Product.price <= max_price)
    if in_stock:
        filters.append(Product.stock > 0)
    query, _, _ = product_query()
    count_query = select(func.count(Product.id)).join(Category, Product.category_id == Category.id).where(*filters)
    catalog_query = query.where(*filters).order_by(Product.id).offset((page - 1) * limit).limit(limit)
    with db() as session:
        total = session.scalar(count_query)
        results = [product_details(*row) for row in session.execute(catalog_query)]
    return ProductPage(items=results, total=total, page=page, limit=limit, pages=(total + limit - 1) // limit)


@router.get("/products/{slug}", response_model=ProductDetails, tags=["Тауарлар"], summary="Тауарды толық көру")
def get_product(slug: Slug) -> ProductDetails:
    query, _, _ = product_query()
    with db() as session:
        row = session.execute(query.where(Product.slug == slug, Product.active.is_(True))).one_or_none()
        if row is None:
            raise HTTPException(404, "Тауар табылмады.")
        return product_details(*row)


@router.post("/products", response_model=ProductRead, status_code=201, dependencies=[Depends(api_admin)],
             tags=["Тауарлар"], summary="Тауар қосу (әкімші)")
def post_product(data: ProductCreate) -> ProductRead:
    with db(write=True) as session:
        return ProductRead.model_validate(create_product(session, data))


@router.put("/products/{product_id}", response_model=ProductRead, dependencies=[Depends(api_admin)],
            tags=["Тауарлар"], summary="Тауарды өңдеу (әкімші)")
def put_product(product_id: ItemID, data: ProductCreate) -> ProductRead:
    with db(write=True) as session:
        return ProductRead.model_validate(edit_product(session, product_id, data))


@router.delete("/products/{product_id}", status_code=204, dependencies=[Depends(api_admin)],
               tags=["Тауарлар"], summary="Тауарды жою немесе мұрағаттау (әкімші)")
def delete_product(product_id: ItemID) -> Response:
    with db(write=True) as session:
        archived = remove_product(session, product_id)
    return Response(status_code=204, headers={"X-Product-Archived": "true"} if archived else None)


@router.get("/categories", response_model=list[CategoryRead], tags=["Санаттар"], summary="Санаттарды көру")
def list_categories() -> list[CategoryRead]:
    with db() as session:
        return [CategoryRead.model_validate(category) for category in session.scalars(select(Category).order_by(Category.id))]


@router.get("/categories/{slug}", response_model=CategoryRead, tags=["Санаттар"], summary="Бір санатты көру")
def get_category(slug: Slug) -> CategoryRead:
    with db() as session:
        category = session.scalar(select(Category).where(Category.slug == slug))
        if category is None:
            raise HTTPException(404, "Санат табылмады.")
        return CategoryRead.model_validate(category)


@router.post("/categories", response_model=CategoryRead, status_code=201, dependencies=[Depends(api_admin)],
             tags=["Санаттар"], summary="Санат қосу (әкімші)")
def post_category(data: CategoryCreate) -> CategoryRead:
    with db(write=True) as session:
        return CategoryRead.model_validate(create_category(session, data))


@router.put("/categories/{category_id}", response_model=CategoryRead, dependencies=[Depends(api_admin)],
            tags=["Санаттар"], summary="Санатты өңдеу (әкімші)")
def put_category(category_id: ItemID, data: CategoryCreate) -> CategoryRead:
    with db(write=True) as session:
        return CategoryRead.model_validate(edit_category(session, category_id, data))


@router.delete("/categories/{category_id}", status_code=204, dependencies=[Depends(api_admin)],
               tags=["Санаттар"], summary="Бос санатты жою (әкімші)")
def delete_category(category_id: ItemID) -> Response:
    with db(write=True) as session:
        remove_category(session, category_id)
    return Response(status_code=204)
