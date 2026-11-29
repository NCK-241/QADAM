from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from database import DEMO_EMAILS, DEMO_ENABLED, User, db, make_password, verify_password
from web import EMAIL_PATTERN


def authenticate(email, password):
    email = email.strip().casefold()
    if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email) or len(password) > 200:
        return None
    if not DEMO_ENABLED and email in DEMO_EMAILS:
        return None
    with db() as session:
        user = session.scalar(select(User).where(User.email == email))
    return user if user and verify_password(password, user.password_hash) else None


def register_account(name, email, password, role, shop_name):
    name, email, shop_name = name.strip(), email.strip().casefold(), shop_name.strip()
    if not 2 <= len(name) <= 80:
        raise HTTPException(422, "Есіміңіз 2–80 таңбадан тұруы керек.")
    if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
        raise HTTPException(422, "Электрондық пошта мекенжайын тексеріңіз.")
    if email in DEMO_EMAILS:
        raise HTTPException(422, "Бұл электрондық пошта демонстрацияға арналған.")
    if len(password) < 8 or len(password.encode()) > 72:
        raise HTTPException(422, "Құпиясөз кемінде 8 таңбадан және ең көбі 72 байттан тұруы керек.")
    if role not in {"customer", "seller"}:
        raise HTTPException(422, "Тіркелгі түрін таңдаңыз.")
    if role == "seller" and not 2 <= len(shop_name) <= 80:
        raise HTTPException(422, "Дүкен атауы 2–80 таңбадан тұруы керек.")
    user = User(name=name, email=email, password_hash=make_password(password), role=role,
                shop_name=shop_name if role == "seller" else None)
    try:
        with db(write=True) as session:
            session.add(user)
            session.flush()
    except IntegrityError as error:
        raise HTTPException(409, "Бұл электрондық пошта тіркелген.") from error
    return user
