from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from api import (
    ItemID,
    ProductCreate,
    ProductPage,
    ProductRead,
    api_user,
    create_product,
    edit_product,
    product_details,
    remove_product,
)
from database import Product, User, db
from seller import discard_upload, owned_product
from web import PAGE_SIZE, product_query


router = APIRouter(prefix="/api", tags=["Сатушы"])
Page = Annotated[int, Query(ge=1, le=1_000_000)]
Limit = Annotated[int, Query(ge=1, le=100)]
Search = Annotated[str, Query(max_length=100)]
ListingStatus = Literal["all", "active", "inactive"]


class ShopRead(BaseModel):
    id: int
    shop_name: str
    products: ProductPage


def api_seller(user: Annotated[User, Depends(api_user)]) -> User:
    if user.role != "seller":
        raise HTTPException(403, "Сатушы тіркелгісі қажет.")
    return user


Seller = Annotated[User, Depends(api_seller)]


def seller_products(
    session: Session,
    seller_id: int,
    page: int,
    limit: int,
    *,
    active: bool | None = None,
    q: str = "",
) -> ProductPage:
    filters = [Product.seller_id == seller_id]
    if active is not None:
        filters.append(Product.active.is_(active))
    term = q.strip().casefold()
    if term:
        filters.append(
            func.casefold(Product.name).contains(term, autoescape=True)
            | func.casefold(Product.brand).contains(term, autoescape=True)
        )
    query, _, _ = product_query()
    products = query.where(*filters).order_by(Product.id.desc()).offset((page - 1) * limit).limit(limit)
    total = session.scalar(select(func.count(Product.id)).where(*filters))
    return ProductPage(
        items=[product_details(*row) for row in session.execute(products)],
        total=total,
        page=page,
        limit=limit,
        pages=(total + limit - 1) // limit,
    )


@router.get("/shops/{seller_id}", response_model=ShopRead, summary="Сатушы дүкені")
def get_shop(seller_id: ItemID, page: Page = 1, limit: Limit = PAGE_SIZE) -> ShopRead:
    with db() as session:
        seller = session.scalar(select(User).where(User.id == seller_id, User.role == "seller"))
        if seller is None:
            raise HTTPException(404, "Дүкен табылмады.")
        return ShopRead(
            id=seller.id,
            shop_name=seller.shop_name or seller.name,
            products=seller_products(session, seller.id, page, limit, active=True),
        )


@router.get("/seller/products", response_model=ProductPage, summary="Сатушының тауарлары")
def get_inventory(
    seller: Seller,
    q: Search = "",
    status: ListingStatus = "all",
    page: Page = 1,
    limit: Limit = PAGE_SIZE,
) -> ProductPage:
    active = None if status == "all" else status == "active"
    with db() as session:
        return seller_products(session, seller.id, page, limit, active=active, q=q)


@router.post("/seller/products", response_model=ProductRead, status_code=201, summary="Сатушы тауарын қосу")
def post_product(seller: Seller, data: ProductCreate) -> ProductRead:
    with db(write=True) as session:
        product = create_product(session, data)
        product.seller_id = seller.id
        return ProductRead.model_validate(product)


@router.put("/seller/products/{product_id}", response_model=ProductRead, summary="Сатушы тауарын өңдеу")
def put_product(seller: Seller, product_id: ItemID, data: ProductCreate) -> ProductRead:
    with db(write=True) as session:
        existing = owned_product(session, seller.id, product_id)
        old_image = existing.image
        if "image" not in data.model_fields_set:
            data = data.model_copy(update={"image": old_image})
        product = ProductRead.model_validate(edit_product(session, product_id, data))
    if old_image != product.image:
        discard_upload(old_image)
    return product


@router.delete("/seller/products/{product_id}", status_code=204, summary="Сатушы тауарын жою")
def delete_product(seller: Seller, product_id: ItemID) -> Response:
    with db(write=True) as session:
        product = owned_product(session, seller.id, product_id)
        image = product.image
        archived = remove_product(session, product_id)
    if not archived:
        discard_upload(image)
    return Response(status_code=204, headers={"X-Product-Archived": "true"} if archived else None)
