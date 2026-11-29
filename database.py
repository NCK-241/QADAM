import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from passlib.context import CryptContext
from sqlalchemy import (
    JSON, CheckConstraint, ForeignKey, Index, MetaData, String, UniqueConstraint, create_engine, event, select, text,
)
from sqlalchemy.engine import URL
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from seed_catalog import ADDITIONAL_PRODUCTS, SELLER_PRODUCT_SLUGS


PROJECT_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("QADAM_DB", PROJECT_DIR / "data" / "qadam.sqlite3")).expanduser().resolve()
DEMO_ENABLED = os.environ.get("QADAM_DEMO", "1") == "1"
DEMO_PASSWORD = "QadamDemo14!"
DEMO_CUSTOMER = "buyer@qadam.test"
DEMO_SECOND_CUSTOMER = "second-buyer@qadam.test"
DEMO_ADMIN = "admin@qadam.test"
DEMO_SELLER = "seller@qadam.test"
DEMO_SELLER_SHOP = "Steppe Athletics"
DEMO_EMAILS = frozenset({DEMO_CUSTOMER, DEMO_SECOND_CUSTOMER, DEMO_ADMIN, DEMO_SELLER})

password_context = CryptContext(schemes=["bcrypt_sha256"], deprecated="auto")
engine = create_engine(
    URL.create("sqlite", database=str(DB_PATH)),
    connect_args={"timeout": 10},
    json_serializer=lambda value: json.dumps(value, ensure_ascii=False),
)


def make_password(password):
    return password_context.hash(password)


def verify_password(password, password_hash):
    try:
        return password_context.verify(password, password_hash)
    except (TypeError, ValueError):
        return False


def casefold(value):
    return value.casefold() if isinstance(value, str) else value


@event.listens_for(engine, "connect")
def configure_sqlite(connection, _record):
    connection.execute("PRAGMA foreign_keys = ON")
    connection.create_function("CASEFOLD", 1, casefold, deterministic=True)


@contextmanager
def db(write=False):
    with Session(engine, expire_on_commit=False) as session:
        if write:
            with session.begin():
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                yield session
        else:
            yield session


class Base(DeclarativeBase):
    pass


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    icon: Mapped[str]


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("price > 0"),
        CheckConstraint("old_price IS NULL OR old_price > price"),
        CheckConstraint("stock >= 0"),
        CheckConstraint("active IN (0, 1)"),
        CheckConstraint("json_valid(specs) AND json_type(specs) = 'object'"),
        Index("products_category_active", "category_id", "active"),
        Index("products_seller_id", "seller_id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"))
    seller_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    slug: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    brand: Mapped[str]
    price: Mapped[int]
    old_price: Mapped[int | None]
    stock: Mapped[int]
    description: Mapped[str]
    specs: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, server_default="{}")
    image: Mapped[str]
    active: Mapped[bool] = mapped_column(default=True, server_default="1")
    created_at: Mapped[str] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('customer', 'admin', 'seller')"), {"sqlite_autoincrement": True})

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    email: Mapped[str] = mapped_column(String(collation="NOCASE"), unique=True)
    password_hash: Mapped[str]
    role: Mapped[str] = mapped_column(default="customer", server_default="customer")
    shop_name: Mapped[str | None]


class Favorite(Base):
    __tablename__ = "favorites"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)


class Cart(Base):
    __tablename__ = "cart"
    __table_args__ = (CheckConstraint("quantity > 0"),)

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)
    quantity: Mapped[int]


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("total > 0"),
        CheckConstraint("shipping >= 0 AND shipping <= total"),
        CheckConstraint("status IN ('new', 'confirmed', 'shipped', 'delivered', 'cancelled')"),
        Index("orders_user_id", "user_id", "id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str]
    phone: Mapped[str]
    city: Mapped[str]
    address: Mapped[str]
    delivery: Mapped[str]
    payment: Mapped[str]
    total: Mapped[int]
    shipping: Mapped[int] = mapped_column(default=0, server_default="0")
    status: Mapped[str] = mapped_column(default="new", server_default="new")
    created_at: Mapped[str] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (CheckConstraint("unit_price > 0"), CheckConstraint("quantity > 0"))

    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), primary_key=True, index=True)
    name: Mapped[str]
    unit_price: Mapped[int]
    quantity: Mapped[int]


class Review(Base):
    __tablename__ = "reviews"
    __table_args__ = (
        CheckConstraint("rating BETWEEN 1 AND 5"),
        CheckConstraint("status IN ('pending', 'published', 'hidden')"),
        UniqueConstraint("user_id", "product_id"),
        Index("reviews_product_status", "product_id", "status"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))
    rating: Mapped[int]
    comment: Mapped[str]
    status: Mapped[str] = mapped_column(default="pending", server_default="pending")
    created_at: Mapped[str] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))


class SeedState(Base):
    __tablename__ = "seed_state"

    name: Mapped[str] = mapped_column(primary_key=True)

CATEGORIES = (
    ("fitness", "Фитнес", "dumbbell"),
    ("balls", "Доп спорты", "football"),
    ("running", "Жүгіру", "shoes"),
    ("outdoor", "Туризм", "tent"),
    ("combat", "Жекпе-жек", "gloves"),
)

# Fields are category, slug, name, brand, price, old price, stock, description, specs, image.
PRODUCTS = (
    (
        "fitness", "dumbbell-set", "Гантельдер жинағы 2 × 5 кг", "Qadam Training", 19990, 24990, 16,
        "Үйде күш жаттығуларын жасауға арналған екі гантель. Алты қырлы ұштары еденде домаламайды, ал бедерлі сабы қолға берік ұсталады.",
        {"Салмағы": "2 × 5 кг", "Материалы": "Болат, резеңке", "Жинақ": "2 дана"}, "dumbbell",
    ),
    (
        "balls", "football-match", "Футбол добы Match 5", "Steppe Play", 9990, 12490, 30,
        "Жаттығу мен әуесқой ойынға арналған №5 доп. Текстуралы беті аяқпен қабылдауға және бағыттауға ыңғайлы.",
        {"Өлшемі": "№5", "Салмағы": "420 г", "Қаптамасы": "Полиуретан", "Ойын алаңы": "Табиғи және жасанды шөп"}, "football",
    ),
    (
        "running", "road-runner", "Жүгіру аяқкиімі Road Runner", "Qadam Run", 34990, 42990, 11,
        "Асфальтта күнделікті жүгіруге арналған жеңіл аяқкиім. Торлы үстіңгі бөлігі ауа өткізеді, жұмсақ ортаңғы табаны соққыны бәсеңдетеді.",
        {"Өлшемі": "42 EU", "Түсі": "Сұр және жасыл", "Ұлтарағы": "Алынбалы", "Жабыны": "Асфальт"}, "shoes",
    ),
    (
        "outdoor", "camp-dome-2", "Екі адамдық шатыр Camp Dome 2", "Steppe Outdoor", 39990, None, 7,
        "Демалыс күнгі жорыққа арналған екі қабатты шатыр. Кіреберістегі тор желдетуге, ал алдыңғы тамбур аяқкиім қоюға ыңғайлы.",
        {"Сыйымдылығы": "2 адам", "Салмағы": "2,8 кг", "Су өткізбейтіндігі": "3000 мм", "Өлшемі": "210 × 140 × 105 см"}, "tent",
    ),
    (
        "fitness", "flow-mat", "Йога мен фитнеске арналған төсеніш Flow", "Qadam Training", 7490, 8990, 22,
        "Созылу, йога және дене салмағымен жасалатын жаттығуларға арналған жұмсақ төсеніш. Бедері еденде сырғуды азайтады.",
        {"Қалыңдығы": "6 мм", "Өлшемі": "183 × 61 см", "Материалы": "TPE", "Жинақ": "Төсеніш және тасымалдау бауы"}, "mat",
    ),
    (
        "balls", "basketball-court", "Баскетбол добы Court 7", "Steppe Play", 11990, None, 18,
        "Ашық алаңда жаттығуға арналған №7 баскетбол добы. Терең ойықтары допты айдағанда және лақтырғанда ұстауды жеңілдетеді.",
        {"Өлшемі": "№7", "Материалы": "Резеңке", "Ойын алаңы": "Ашық алаң", "Түсі": "Қызғылт сары"}, "basketball",
    ),
    (
        "combat", "boxing-gloves-12", "Бокс қолғабы Strike 12 oz", "Qadam Fight", 16990, 19990, 9,
        "Қаппен жұмыс істеуге және жұптық жаттығуға арналған қолғап. Жұмсақ толтырғыш буындарды қорғайды, жапсырмалы бау білекті бекітеді.",
        {"Өлшемі": "12 oz", "Қаптамасы": "Жасанды былғары", "Бекіткіші": "Жапсырмалы бау", "Жинақ": "1 жұп"}, "gloves",
    ),
    (
        "outdoor", "sport-bottle-750", "Спорт бөтелкесі Trail 750 мл", "Steppe Outdoor", 4990, None, 38,
        "Жорықта және жаттығуда пайдалануға арналған бөтелке. Қақпағы бұралып жабылады, тасымалдауға арналған ілмегі бар.",
        {"Көлемі": "750 мл", "Материалы": "Tritan", "Түсі": "Жасыл", "Қақпағы": "Бұрандалы"}, "bottle",
    ),
    (
        "fitness", "resistance-bands", "Фитнес таспалары Active Set", "Qadam Training", 6490, 7990, 28,
        "Қыздырынуға және бұлшықетті нығайтуға арналған үш таспа. Қарсылық деңгейі әр жаттығуға тиісті жүктемені таңдау үшін бөлек белгіленген.",
        {"Жинақ": "3 таспа", "Деңгейлері": "Жеңіл, орташа, жоғары", "Материалы": "Латекс", "Ұзындығы": "60 см (шеңбері)"}, "bands",
    ),
)

DEMO_REVIEWS = (
    ("dumbbell-set", 5, "Гантельдер еденде домаламайды, сабы да қолға ыңғайлы. Үйдегі жаттығуға алдым."),
    ("football-match", 5, "Бірнеше рет жасанды алаңда ойнадық. Доптың пішіні мен серпілісі жақсы сақталды."),
    ("road-runner", 4, "Асфальтта жүгіргенде табаны жұмсақ. Алғашқы күні өкшесі сәл қатты болды."),
    ("camp-dome-2", 5, "Екі адамға жетеді. Бірінші жорықта жиналуы оңай болды, желдеткіші ыңғайлы."),
    ("flow-mat", 4, "Ламинатта таймайды. Қаттап қойғаннан кейін жазылуына аз уақыт қажет."),
    ("basketball-court", 5, "Ашық алаңда ұстауға ыңғайлы. Қолдан қолға бергенде сырғып кетпейді."),
)


def seed_catalog(session):
    categories = {slug: Category(slug=slug, name=name, icon=icon) for slug, name, icon in CATEGORIES}
    session.add_all(categories.values())
    session.flush()
    insert_catalog_products(session, categories, PRODUCTS)


def insert_catalog_products(session, categories, records, seller=None):
    existing_slugs = set(session.scalars(select(Product.slug)))
    for category, slug, name, brand, price, old_price, stock, description, specs, image in records:
        product_slug = slug
        suffix = 2
        while product_slug in existing_slugs:
            product_slug = f"{slug}-{suffix}"
            suffix += 1
        existing_slugs.add(product_slug)
        session.add(Product(
            category_id=categories[category].id,
            seller_id=seller.id if seller and slug in SELLER_PRODUCT_SLUGS else None,
            slug=product_slug,
            name=name,
            brand=brand,
            price=price,
            old_price=old_price,
            stock=stock,
            description=description,
            specs=specs,
            image=image,
        ))


def seed_additional_catalog(session, seller):
    categories = {category.slug: category for category in session.scalars(select(Category))}
    for original_id, (slug, name, icon) in enumerate(CATEGORIES, start=1):
        if slug not in categories:
            category = session.get(Category, original_id)
            if category is None:
                category = Category(slug=slug, name=name, icon=icon)
                session.add(category)
            categories[slug] = category
    session.flush()
    insert_catalog_products(session, categories, ADDITIONAL_PRODUCTS, seller)


def demo_date(days_ago):
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")


def insert_demo_order(session, user, products, status, days_ago):
    order = Order(
        user_id=user.id,
        name=user.name,
        phone="+7 700 000 00 00",
        city="Алматы",
        address="",
        delivery="pickup",
        payment="cash",
        total=sum(product.price for product in products),
        status=status,
        created_at=demo_date(days_ago),
    )
    session.add(order)
    session.flush()
    session.add_all(
        OrderItem(order_id=order.id, product_id=product.id, name=product.name, unit_price=product.price, quantity=1)
        for product in products
    )


def seed_demo(session):
    customer_name = "Демо сатып алушы"
    reviewer_name = "Айдана (демо)"
    accounts = (
        (customer_name, DEMO_CUSTOMER, "customer"),
        (reviewer_name, DEMO_SECOND_CUSTOMER, "customer"),
        ("Демо әкімші", DEMO_ADMIN, "admin"),
    )
    users = {
        email: User(name=name, email=email, password_hash=make_password(DEMO_PASSWORD), role=role)
        for name, email, role in accounts
    }
    session.add_all(users.values())
    session.flush()

    products = {product.slug: product for product in session.scalars(select(Product))}
    buyer_products = [products[slug] for slug in ("dumbbell-set", "sport-bottle-750") if slug in products]
    if buyer_products:
        insert_demo_order(session, users[DEMO_CUSTOMER], buyer_products, "delivered", 4)
    pending_product = products.get("boxing-gloves-12")
    if pending_product and pending_product.stock:
        pending_product.stock -= 1
        insert_demo_order(session, users[DEMO_CUSTOMER], [pending_product], "new", 1)

    reviewer_products = [products[slug] for slug, _, _ in DEMO_REVIEWS if slug in products]
    if reviewer_products:
        reviewer = users[DEMO_SECOND_CUSTOMER]
        insert_demo_order(session, reviewer, reviewer_products, "delivered", 12)
        session.add_all(
            Review(user_id=reviewer.id, product_id=products[slug].id, rating=rating, comment=comment,
                   status="published", created_at=demo_date(8))
            for slug, rating, comment in DEMO_REVIEWS if slug in products
        )


def seed_demo_seller(session):
    if session.scalar(select(User.id).where(User.email == DEMO_SELLER)) is not None:
        return None
    seller = User(
        name="Демо сатушы",
        email=DEMO_SELLER,
        password_hash=make_password(DEMO_PASSWORD),
        role="seller",
        shop_name=DEMO_SELLER_SHOP,
    )
    session.add(seller)
    session.flush()
    return seller


def migrate_store_accounts(connection, user_columns):
    replacement = User.__table__.to_metadata(MetaData(), name="qadam_users_upgrade")
    replacement.create(connection)
    old_sequence = connection.exec_driver_sql("SELECT seq FROM sqlite_sequence WHERE name = 'users'").scalar()
    shop_name = "shop_name" if "shop_name" in user_columns else "NULL"
    connection.exec_driver_sql(
        "INSERT INTO qadam_users_upgrade (id, name, email, password_hash, role, shop_name) "
        f"SELECT id, name, email, password_hash, role, {shop_name} FROM users"
    )
    connection.exec_driver_sql("DROP TABLE users")
    connection.exec_driver_sql("ALTER TABLE qadam_users_upgrade RENAME TO users")
    if old_sequence is not None:
        new_sequence = connection.exec_driver_sql("SELECT seq FROM sqlite_sequence WHERE name = 'users'").scalar()
        connection.exec_driver_sql("DELETE FROM sqlite_sequence WHERE name = 'users'")
        connection.exec_driver_sql("INSERT INTO sqlite_sequence (name, seq) VALUES ('users', ?)",
                                   (max(old_sequence, new_sequence or 0),))


def migrate_sellers():
    with engine.connect() as connection:
        # SQLite requires foreign-key enforcement to be disabled outside the table rebuild transaction.
        connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
        connection.commit()
        try:
            with connection.begin():
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                results = connection.exec_driver_sql("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
                tables = {name: sql for name, sql in results}
                if "users" not in tables:
                    return

                changed = False
                user_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(users)")}
                if "shop_name" not in user_columns or "'seller'" not in tables["users"].lower():
                    migrate_store_accounts(connection, user_columns)
                    changed = True

                product_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(products)")}
                if product_columns:
                    if "seller_id" not in product_columns:
                        connection.exec_driver_sql(
                            "ALTER TABLE products ADD COLUMN seller_id INTEGER REFERENCES users (id) ON DELETE SET NULL"
                        )
                        changed = True
                    connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS products_seller_id ON products (seller_id)")

                if changed and connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
                    raise RuntimeError("The Qadam Sport seller migration found an invalid foreign-key relationship.")
        finally:
            connection.exec_driver_sql("PRAGMA foreign_keys = ON")
            connection.commit()


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    migrate_sellers()
    with db(write=True) as session:
        Base.metadata.create_all(session.connection())
        seeded = set(session.scalars(select(SeedState.name)))
        if "catalog" not in seeded:
            seed_catalog(session)
            session.add(SeedState(name="catalog"))
        if DEMO_ENABLED and "demo" not in seeded:
            seed_demo(session)
            session.add(SeedState(name="demo"))
        seller = None
        if DEMO_ENABLED and "demo_seller" not in seeded:
            seller = seed_demo_seller(session)
            if seller is not None:
                session.add(SeedState(name="demo_seller"))
        if "catalog_50" not in seeded:
            seed_additional_catalog(session, seller)
            session.add(SeedState(name="catalog_50"))
