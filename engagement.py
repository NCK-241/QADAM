from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from database import Favorite, Order, OrderItem, Product, Review, User
from web import product_query


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    rating: int = Field(ge=1, le=5, strict=True, examples=[5])
    comment: str = Field(min_length=5, max_length=1000, examples=["Жаттығуға ыңғайлы, сапасы жақсы."])


def review_product_id(session, slug):
    product_id = session.scalar(select(Product.id).where(Product.slug == slug, Product.active.is_(True)))
    if product_id is None:
        raise HTTPException(404, "Тауар табылмады.")
    return product_id


def can_review(session, user, product_id):
    if user is None or user.role != "customer":
        return False
    delivered = (select(Order.id).join(OrderItem, OrderItem.order_id == Order.id)
                 .where(Order.user_id == user.id, Order.status == "delivered", OrderItem.product_id == product_id)
                 .limit(1))
    return session.scalar(delivered) is not None


def buyer_review(session, user_id, product_id):
    return session.scalar(select(Review).where(Review.user_id == user_id, Review.product_id == product_id))


def own_product_review(session, user, product_id):
    if not can_review(session, user, product_id):
        raise HTTPException(403, "Пікірді тауарды алған сатып алушы ғана қалдыра алады.")
    return buyer_review(session, user.id, product_id)


def save_buyer_review(session, user, product_id, rating, comment):
    review = own_product_review(session, user, product_id)
    data = ReviewInput(rating=rating, comment=comment)
    if review is None:
        review = Review(user_id=user.id, product_id=product_id)
        session.add(review)
    review.rating = data.rating
    review.comment = data.comment
    review.status = "pending"
    session.flush()
    return review


def published_reviews(session, product_id, offset=0, limit=None):
    query = (select(Review.id, User.name.label("author"), Review.rating, Review.comment, Review.created_at)
             .join(User, User.id == Review.user_id)
             .where(Review.product_id == product_id, Review.status == "published")
             .order_by(Review.id.desc()))
    if limit is not None:
        query = query.offset(offset).limit(limit)
    return session.execute(query).mappings().all()


def review_counts(session, product_id):
    query = (select(Review.rating, func.count(Review.id))
             .where(Review.product_id == product_id, Review.status == "published").group_by(Review.rating))
    return dict(session.execute(query).all())


def change_review_status(session, review_id, status):
    if status not in {"published", "hidden"}:
        raise HTTPException(422, "Пікір күйін таңдаңыз.")
    review = session.get(Review, review_id)
    if review is None:
        raise HTTPException(404, "Пікір табылмады.")
    review.status = status
    return review


def favorites_query(user_id):
    query, _, _ = product_query()
    return (query.join(Favorite, Favorite.product_id == Product.id)
            .where(Favorite.user_id == user_id, Product.active.is_(True)).order_by(Product.id))


def set_favorite(session, user_id, product_id, favorited=None):
    favorite = session.get(Favorite, (user_id, product_id))
    selected = (favorite is None) if favorited is None else favorited
    if selected:
        product = session.get(Product, product_id)
        if product is None or not product.active:
            raise HTTPException(404, "Тауар табылмады.")
        if favorite is None:
            session.add(Favorite(user_id=user_id, product_id=product_id))
    elif favorite is not None:
        session.delete(favorite)
    return selected
