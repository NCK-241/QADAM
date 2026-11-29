from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict

from api import ItemID, ProductDetails, Slug, api_admin, api_user, product_details
from database import User, db
from engagement import (
    ReviewInput, change_review_status, favorites_query, own_product_review, published_reviews,
    review_counts, review_product_id, save_buyer_review, set_favorite,
)


router = APIRouter(prefix="/api")
Account = Annotated[User, Depends(api_user)]
ReviewStatus = Literal["pending", "published", "hidden"]


class ReviewRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    rating: int
    comment: str
    created_at: str


class PublicReview(ReviewRead):
    author: str


class OwnReview(ReviewRead):
    status: ReviewStatus


class ReviewRatingCount(BaseModel):
    rating: int
    count: int


class ReviewPage(BaseModel):
    items: list[PublicReview]
    average: float
    total: int
    breakdown: list[ReviewRatingCount]
    page: int
    limit: int
    pages: int


class ReviewModeration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["published", "hidden"]


@router.get("/products/{slug}/reviews", response_model=ReviewPage, tags=["Пікірлер"], summary="Тауардың жарияланған пікірлері")
def list_reviews(
    slug: Slug,
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
) -> ReviewPage:
    with db() as session:
        product_id = review_product_id(session, slug)
        counts = review_counts(session, product_id)
        rows = published_reviews(session, product_id, (page - 1) * limit, limit)
    total = sum(counts.values())
    return ReviewPage(
        items=[PublicReview.model_validate(row) for row in rows],
        average=round(sum(rating * amount for rating, amount in counts.items()) / total, 1) if total else 0.0,
        total=total,
        breakdown=[ReviewRatingCount(rating=rating, count=counts.get(rating, 0)) for rating in range(5, 0, -1)],
        page=page,
        limit=limit,
        pages=(total + limit - 1) // limit,
    )


@router.get("/products/{slug}/reviews/me", response_model=OwnReview | None, tags=["Пікірлер"], summary="Менің тауар туралы пікірім")
def get_own_review(slug: Slug, user: Account) -> OwnReview | None:
    with db() as session:
        review = own_product_review(session, user, review_product_id(session, slug))
        return OwnReview.model_validate(review) if review is not None else None


@router.put("/products/{slug}/reviews/me", response_model=OwnReview, tags=["Пікірлер"], summary="Тауарға пікір қалдыру немесе өзгерту")
def put_review(slug: Slug, data: ReviewInput, user: Account) -> OwnReview:
    with db(write=True) as session:
        review = save_buyer_review(session, user, review_product_id(session, slug), data.rating, data.comment)
        return OwnReview.model_validate(review)


@router.get("/favorites", response_model=list[ProductDetails], tags=["Таңдаулылар"], summary="Менің таңдаулы тауарларым")
def list_favorites(user: Account) -> list[ProductDetails]:
    with db() as session:
        return [product_details(*row) for row in session.execute(favorites_query(user.id))]


@router.put("/favorites/{product_id}", status_code=204, tags=["Таңдаулылар"], summary="Тауарды таңдаулыларға қосу")
def add_favorite(product_id: ItemID, user: Account) -> Response:
    with db(write=True) as session:
        set_favorite(session, user.id, product_id, favorited=True)
    return Response(status_code=204)


@router.delete("/favorites/{product_id}", status_code=204, tags=["Таңдаулылар"], summary="Тауарды таңдаулылардан өшіру")
def delete_favorite(product_id: ItemID, user: Account) -> Response:
    with db(write=True) as session:
        set_favorite(session, user.id, product_id, favorited=False)
    return Response(status_code=204)


@router.patch("/admin/reviews/{review_id}/status", response_model=OwnReview, dependencies=[Depends(api_admin)],
              tags=["Әкімші"], summary="Пікірді жариялау немесе жасыру")
def moderate_review(review_id: ItemID, data: ReviewModeration) -> OwnReview:
    with db(write=True) as session:
        return OwnReview.model_validate(change_review_status(session, review_id, data.status))
