"""Initialize an empty hotel's records with the app's production models."""

import json
import os
import secrets
import sys

from pymongo import MongoClient

from core.security import hash_password
from models.enums import UserRole
from models.schemas import Tenant, User
from security.encrypted_lookup import encrypt_user_doc
from security.search_normalize import apply_collection_normalized_fields

payload = json.load(sys.stdin)
if not all(payload[key].strip() for key in ("hotel", "name", "email")):
    sys.exit("Tesis adı, yönetici adı ve e-posta adresi gerekli.")
hotel_id = str(100_000 + secrets.randbelow(900_000))
hotel = Tenant(property_name=payload["hotel"].strip(), contact_email=payload["email"].strip(),
               hotel_id=hotel_id, subscription_tier=payload["tier"])
user = User(tenant_id=hotel.id, username="yonetici", email=payload["email"].strip(),
            name=payload["name"].strip(), role=UserRole.ADMIN)
hotel_record = hotel.model_dump(mode="json")
hotel_record["_id"] = "first-hotel"
user_record = user.model_dump(mode="json")
user_record["hashed_password"] = hash_password(payload["password"])
user_record = encrypt_user_doc(user_record)
apply_collection_normalized_fields(user_record, collection="users")

with MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=6000) as client:
    db = client[os.environ["DB_NAME"]]

    def create(current):
        if db.tenants.find_one({}, session=current) or db.users.find_one({}, session=current):
            sys.exit("Tesiste kayıt mevcut. İlk kurulum mevcut hesapları değiştirmedi.")
        db.tenants.insert_one(hotel_record.copy(), session=current)
        db.users.insert_one(user_record.copy(), session=current)

    with client.start_session() as session:
        session.with_transaction(create)
print(f"Tesis oluşturuldu. Personel giriş kodu {hotel_id}. İlk yönetici kullanıcı adı yonetici.")
