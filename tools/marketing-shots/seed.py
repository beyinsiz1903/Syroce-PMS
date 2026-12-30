"""Throwaway demo data for marketing screenshots (CI database only). Every name is invented."""
import asyncio, os, random, sys, uuid
from datetime import UTC, datetime, timedelta, time
from zoneinfo import ZoneInfo

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))
sys.path.insert(0, BACKEND)
from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402

VARIANT = sys.argv[1] if len(sys.argv) > 1 else "resort"
TZ = ZoneInfo("Europe/Istanbul")
TODAY = datetime.now(TZ).date()
R = random.Random({"resort": 11, "bungalov": 5, "butik": 23}[VARIANT])
uid = lambda: str(uuid.uuid4())

HOTELS = {"resort": "Demo Resort Golf & Spa", "bungalov": "Demo Bungalov Köyü", "butik": "Demo Butik Otel"}
GUESTS = """Ece Yalınkaya|Deniz Akarsu|Mert Sönmezer|Selin Korkutan|Kerem Altınok|Zehra Tunalı|Barış Ulusoy|Nil Karaduman|Onur Teker|Defne Saygıner
Lena Hartwig|Jonas Brandl|Emily Rowntree|Oliver Pennick|Clara Vestergren|Anton Lindqvist|Sofia Marchetti|Luca Bernasco|Anya Sokolnik|Pavel Dorosh
İpek Günışık|Tolga Yenidoğan|Aslı Bozkaya|Cem Dağıstan|Yasemin Örnek|Efe Kıvanç|Melis Toprakçı|Arda Gürsel|Pelin Uzunyol|Sarp Kocaman
Hannah Ellerby|Felix Umlauf|Marta Zielonka|Piotr Gawlak|Nora Feldt|Hugo Laurentin|Camille Dorval|Ingrid Solheim|Tomas Verhoeven|Elise Brouwers
Gökçe Elmas|Kaan Sezgin|Derya Işıkol|Umut Baransel|Ceren Atlıhan|Berk Tanyeli|Naz Özgüner|Alp Demirkol|Leyla Sarıca|Koray Pekin
Maya Greenhalgh|Ethan Whitcroft|Isabel Quintero|Mateo Salvat|Freya Nørholm|Lars Ekholm|Greta Ahlers|Moritz Keilbach|Julia Wrobel|Adam Nowicki""".replace("\n", "|").split("|")
_f, _l = [n.split(" ", 1)[0] for n in GUESTS], [n.split(" ", 1)[1] for n in GUESTS]
GUESTS += [f"{_f[(i // 10) * 10 + (i + 3) % 10]} {_l[(i // 10) * 10 + (i + 7) % 10]}" for i in range(60)]
GUESTS += [f"{_f[(i // 10) * 10 + (i + 6) % 10]} {_l[(i // 10) * 10 + (i + 1) % 10]}" for i in range(60)]

ROOMS = {
    "resort": [("Standart Oda", 101, 7, 1, 5200, 2), ("Deniz Manzaralı", 201, 8, 2, 7400, 3), ("Aile Odası", 301, 6, 3, 9100, 5), ("Suit", 401, 5, 4, 14500, 4), ("Golf Villası", 501, 4, 5, 21000, 6)],
    "bungalov": [("Göl Bungalov", "Göl", 7, 0, 6900, 2), ("Orman Bungalov", "Orman", 7, 0, 5800, 4), ("Jakuzili Bungalov", "Jakuzi", 5, 0, 9800, 2), ("Aile Bungalov", "Aile", 5, 0, 8600, 6)],
    "butik": [("Avlu Oda", 1, 5, 1, 5400, 2), ("Cumbalı Oda", 6, 5, 2, 6800, 2), ("Taş Suit", 11, 4, 3, 9900, 3)],
}
CHANNELS = {
    "resort": [("booking_com", 24), ("direct", 18), ("expedia", 12), ("etstur", 16), ("web", 12), ("agency", 8), ("phone", 6), ("hotels_com", 4)],
    "bungalov": [("web", 30), ("airbnb", 24), ("booking_com", 20), ("direct", 14), ("phone", 12)],
    "butik": [("booking_com", 28), ("web", 24), ("direct", 18), ("airbnb", 14), ("expedia", 10), ("phone", 6)],
}[VARIANT]


def at(day, h, m=0):
    return datetime.combine(day, time(h, m), TZ).astimezone(UTC).isoformat()


async def main():
    from seed._helpers import _encrypt_doc
    db = AsyncIOMotorClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
    tenant = await db.tenants.find_one({"hotel_id": "100001"})
    tid = tenant.get("id") or tenant.get("tenant_id")
    mods = {f"modules.{k}": True for k in ("spa", "mice", "pos", "pos_fnb", "golf", "hr", "housekeeping", "reservation_calendar", "pms", "rms", "gm_dashboards", "channel_manager")}
    await db.tenants.update_one({"_id": tenant["_id"]}, {"$set": {"property_name": HOTELS[VARIANT], "hotel_name": HOTELS[VARIANT], "name": HOTELS[VARIANT], "timezone": "Europe/Istanbul", **mods}})
    await db.users.update_many({"tenant_id": tid}, {"$set": {"name": "Demo Kullanıcı", "full_name": "Demo Kullanıcı"}})
    await db.tenant_settings.update_one({"tenant_id": tid}, {"$set": {"business_date": TODAY.isoformat(), "timezone": "Europe/Istanbul"}}, upsert=True)
    for c in ("rooms", "guests", "bookings", "room_blocks", "housekeeping_tasks", "folios", "pos_outlets", "pos_menu_items", "table_layouts", "pos_orders", "pos_transactions", "kitchen_orders",
              "spa_services", "spa_therapists", "spa_rooms", "spa_appointments", "golf_courses", "golf_players", "golf_tee_bookings", "golf_tournaments"):
        await db[c].delete_many({"tenant_id": tid})

    guests = []
    for i, n in enumerate(GUESTS):
        first, last = n.split(" ", 1)
        g = {"id": uid(), "tenant_id": tid, "name": n, "first_name": first, "last_name": last, "email": f"misafir{i}@example.com", "phone": f"+90 555 000 {i:04d}"[:17],
             "vip_status": i % 9 == 0, "loyalty_tier": "standard", "nationality": "TR", "total_stays": i % 4, "created_at": at(TODAY - timedelta(days=90), 9)}
        guests.append(g)
    await db.guests.insert_many([_encrypt_doc(dict(g), "guests") for g in guests])

    rooms = []
    for rtype, start, count, floor, price, cap in ROOMS[VARIANT]:
        for i in range(count):
            no = f"{start} {i + 1}" if isinstance(start, str) else str(start + i)
            rooms.append({"id": uid(), "tenant_id": tid, "property_id": "prop-001", "room_number": no, "room_type": rtype, "floor": floor, "capacity": cap, "max_occupancy": cap,
                          "base_price": price, "price_per_night": price, "status": "available", "amenities": ["WiFi", "TV", "AC"], "view": "sea", "bed_type": "king", "images": [], "is_active": True,
                          "deleted_at": None, "current_booking_id": None, "last_cleaned": at(TODAY, 8), "notes": None, "created_at": at(TODAY - timedelta(days=200), 9)})

    pool, bookings, gi = [c for c, w in CHANNELS for _ in range(w)], [], 0
    order = list(range(len(guests))); R.shuffle(order)
    for ri, room in enumerate(rooms):
        day = TODAY - timedelta(days=R.choice([9, 8, 7, 7, 6]))
        while day < TODAY + timedelta(days=24):
            if R.random() < 0.30:
                day += timedelta(days=R.choice([1, 1, 2]))
            nights = R.choice([2, 3, 3, 4, 4, 5, 6, 7] if VARIANT == "resort" else [1, 2, 2, 3, 3, 4, 5])
            out = day + timedelta(days=nights)
            g = guests[order[gi % len(order)]]; gi += 1
            status = "checked_out" if out < TODAY or (out == TODAY and R.random() < .5) else "checked_in" if day < TODAY or (day == TODAY and R.random() < .45) else "confirmed"
            adults, kids = R.choice([1, 2, 2, 2]), (R.choice([0, 1, 2]) if room["capacity"] > 3 else 0)
            total = room["base_price"] * nights
            ch = R.choice(pool)
            b = {"id": uid(), "tenant_id": tid, "guest_id": g["id"], "room_id": room["id"], "guest_name": g["name"], "room_number": room["room_number"], "room_type": room["room_type"],
                 "check_in": at(day, 14), "check_out": at(out, 12), "nights": nights, "adults": adults, "children": kids, "children_ages": [7] * kids, "guests_count": adults + kids,
                 "total_amount": total, "base_rate": room["base_price"], "paid_amount": total if status != "confirmed" or R.random() < .5 else 0, "currency": "TRY", "status": status, "channel": ch, "source_channel": ch,
                 "origin": "ui", "hold_status": "none", "allocation_source": "manual", "rate_plan": "Standard", "special_requests": None, "group_booking_id": None, "company_id": None,
                 "booking_number": f"R{1000 + len(bookings)}", "created_at": at(day - timedelta(days=R.randint(5, 40)), 10)}
            if ch == "agency":
                b["agency_name"] = "Örnek Acente"
            bookings.append(b)
            if status == "checked_in":
                room["status"], room["current_booking_id"] = "occupied", b["id"]
                b["checked_in_at"] = at(day, 14, 20)
            day = out
    free = [r for r in rooms if r["status"] == "available"]
    for r, s in zip(free, ["dirty", "inspected", "cleaning", "available", "dirty", "inspected"]):
        r["status"] = s
    await db.rooms.insert_many([dict(r) for r in rooms])
    await db.bookings.insert_many([_encrypt_doc(dict(b), "bookings") for b in bookings])
    inhouse = [b for b in bookings if b["status"] == "checked_in"]
    for b in inhouse:
        await db.folios.insert_one({"id": uid(), "tenant_id": tid, "booking_id": b["id"], "guest_id": b["guest_id"], "folio_number": "F" + b["booking_number"], "folio_type": "guest", "status": "open", "balance": 0.0, "currency": "TRY", "created_at": b["check_in"]})
    staff = ["Hatice Y.", "Songül K.", "Emine T.", "Recep D."]
    tasks = []
    for i, r in enumerate([r for r in rooms if r["status"] in ("dirty", "cleaning", "inspected", "occupied")][:14]):
        tasks.append({"id": uid(), "tenant_id": tid, "room_id": r["id"], "room_number": r["room_number"], "task_type": "cleaning", "priority": ["normal", "high", "normal"][i % 3],
                      "status": ["pending", "in_progress", "completed"][i % 3], "assigned_to": staff[i % 4], "notes": None, "created_at": at(TODAY, 8, 30)})
    await db.housekeeping_tasks.insert_many(tasks)
    print(VARIANT, "rooms", len(rooms), "bookings", len(bookings), "inhouse", len(inhouse))

    names = iter([b["guest_name"] for b in inhouse] * 6)
    # Restaurant / POS
    outs = [("Ana Restoran", "restaurant", "Zemin kat"), ("Sahil Bar", "bar", "Plaj"), ("Lobi Kafe", "cafe", "Lobi")]
    menu = {"appetizer": [("Mevsim Salata", 240), ("Humus", 190), ("Mercimek Çorbası", 160), ("Atom", 180)], "main": [("Izgara Levrek", 690), ("Kuzu Tandır", 780), ("Tavuk Şiş", 460), ("Mantar Risotto", 430), ("Adana Kebap", 520)],
            "dessert": [("Künefe", 280), ("Sütlaç", 190), ("Dondurma", 170)], "beverage": [("Ayran", 70), ("Limonata", 120), ("Türk Kahvesi", 95), ("Maden Suyu", 60)]}
    now = datetime.combine(TODAY, time(11, 25), TZ).astimezone(UTC)
    for oi, (n, t, loc) in enumerate(outs):
        oid = uid()
        await db.pos_outlets.insert_one({"id": oid, "tenant_id": tid, "outlet_name": n, "name": n, "outlet_type": t, "location": loc, "capacity": 80, "opening_hours": "07:00-23:00", "status": "active", "created_at": now.isoformat()})
        items = []
        for cat, rows in menu.items():
            for name, price in rows:
                items.append({"id": uid(), "tenant_id": tid, "outlet_id": oid, "item_name": name, "name": name, "category": {"appetizer": "food", "main": "food"}.get(cat, cat), "price": price, "unit_price": price,
                              "cost": price * .3, "tax_rate": 0.10, "status": "active", "available": True, "station": "bar" if cat == "beverage" else "tatlı" if cat == "dessert" else "mutfak", "created_at": now.isoformat()})
        await db.pos_menu_items.insert_many(items)
        for k in range(12):
            occupied = k in (1, 2, 4, 7, 8, 10)
            tdoc = {"id": uid(), "tenant_id": tid, "outlet_id": oid, "table_number": str(k + 1), "seats": [2, 4, 4, 6][k % 4], "position_x": (k % 4) * 160, "position_y": (k // 4) * 120, "shape": "rectangle",
                    "width": 120, "height": 80, "status": "available", "server_assigned": None, "created_at": now.isoformat()}
            if k == 5: tdoc["status"] = "reserved"
            if k == 9: tdoc["status"] = "dirty"
            if occupied:
                lines, order_id = R.sample(items, 4), uid()
                sub = 0; oitems = []
                for l in lines:
                    q = R.choice([1, 2, 2]); sub += q * l["price"]
                    oitems.append({"line_id": uid(), "item_id": l["id"], "item_name": l["name"], "category": l["category"], "quantity": q, "unit_price": l["price"], "total_price": q * l["price"], "tax_rate": .1, "station": l["station"], "status": "active"})
                opened = (now - timedelta(minutes=12 + 9 * k)).isoformat()
                num = f"ORD-{100 + k + oi * 20}"
                await db.pos_orders.insert_one({"id": order_id, "tenant_id": tid, "outlet_id": oid, "order_number": num, "order_type": "dine_in", "table_number": str(k + 1), "guest_name": next(names), "booking_id": None,
                    "order_items": oitems, "total_amount": sub, "tax_amount": round(sub * .1, 2), "grand_total": round(sub * 1.1, 2), "currency": "TRY", "status": "preparing", "payment_status": "unpaid", "business_date": TODAY.isoformat(), "created_at": opened})
                tdoc.update(status="occupied", current_order_id=order_id, opened_at=opened)
                if oi == 0:
                    for it in oitems:
                        await db.kitchen_orders.insert_one({"id": uid(), "tenant_id": tid, "order_id": order_id, "order_number": num, "outlet_id": oid, "table_number": str(k + 1), "item_name": it["item_name"], "line_id": it["line_id"],
                            "quantity": it["quantity"], "special_instructions": None, "station": it["station"], "status": R.choice(["pending", "preparing", "ready"]), "ordered_at": (now - timedelta(minutes=2 + k)).isoformat()})
            await db.table_layouts.insert_one(tdoc)
        for k in range(26):
            amt = R.choice([420, 780, 1240, 960, 1830, 2210, 640])
            await db.pos_transactions.insert_one({"id": uid(), "tenant_id": tid, "outlet_id": oid, "outlet_name": n, "order_number": f"ORD-{k}", "table_number": str(k % 12 + 1), "status": "completed", "total_amount": amt, "amount": amt, "guests": 2,
                "payment_method": R.choice(["cash", "card", "room_charge"]), "currency": "TRY", "business_date": TODAY.isoformat(), "transaction_date": TODAY.isoformat(), "created_at": (now - timedelta(minutes=20 * k)).isoformat()})

    # Spa
    svc = [("İsveç Masajı", "massage", 60, 2400), ("Türk Hamamı ve Köpük", "hammam", 45, 1800), ("Aromaterapi", "massage", 75, 2900), ("Cilt Bakımı", "facial", 60, 2200), ("Sıcak Taş Terapisi", "massage", 90, 3400)]
    S = [{"id": uid(), "tenant_id": tid, "name": n, "category": c, "duration_minutes": d, "price": p, "currency": "TRY", "tax_rate": .20, "active": True, "requires_room_type": None, "created_at": now.isoformat()} for n, c, d, p in svc]
    T = [{"id": uid(), "tenant_id": tid, "name": n, "specialties": [], "active": True, "work_start": "09:00", "work_end": "21:00", "created_at": now.isoformat()} for n in ("Gülşen Aydınlı", "Wayan Sari", "Elif Doruk", "Nam Pranee")]
    RM = [{"id": uid(), "tenant_id": tid, "name": n, "room_type": t, "active": True, "created_at": now.isoformat()} for n, t in (("Lotus Odası", "massage"), ("Zeytin Odası", "massage"), ("Hamam", "hammam"), ("Çift Odası", "couples"))]
    A = []
    for i, (h, m) in enumerate([(9, 30), (10, 0), (10, 30), (11, 0), (11, 30), (12, 30), (13, 0), (14, 0), (14, 30), (15, 30), (16, 0), (17, 0), (18, 30)]):
        s = S[i % 5]; b = inhouse[(i * 3) % len(inhouse)]
        st = datetime.fromisoformat(at(TODAY, h, m))
        A.append({"id": uid(), "tenant_id": tid, "service_id": s["id"], "service_name": s["name"], "service_category": s["category"], "therapist_id": T[i % 4]["id"], "room_id": RM[i % 4]["id"], "starts_at": st.isoformat(),
                  "ends_at": (st + timedelta(minutes=s["duration_minutes"])).isoformat(), "duration_minutes": s["duration_minutes"], "price": s["price"], "currency": "TRY", "tax_rate": .2, "guest_id": b["guest_id"], "guest_name": b["guest_name"], "guest_phone": None,
                  "reservation_id": b["id"], "folio_id": None, "notes": None, "charge_to_room": i % 2 == 0, "status": "completed" if i < 3 else "in_progress" if i < 5 else "scheduled", "created_at": now.isoformat(), "created_by": "demo"})
    await db.spa_services.insert_many(S); await db.spa_therapists.insert_many(T); await db.spa_rooms.insert_many(RM); await db.spa_appointments.insert_many(A)

    # Golf
    C = [{"id": uid(), "tenant_id": tid, "name": n, "holes": h, "par": p, "course_rating": 72.0, "slope_rating": 121, "tee_interval_minutes": 10, "slot_capacity": 4, "open_time": "07:00", "close_time": "18:00", "green_fee": f, "member_green_fee": f * .7,
          "cart_fee": 1500, "currency": "TRY", "active": True, "created_at": now.isoformat()} for n, h, p, f in (("Çam Sahası", 18, 72, 4200), ("Göl Sahası", 9, 36, 2600))]
    P = [{"id": uid(), "tenant_id": tid, "name": b["guest_name"], "guest_id": b["guest_id"], "handicap": round(R.uniform(4, 30), 1), "member_tier": ["guest", "member", "vip"][i % 3], "created_at": now.isoformat()} for i, b in enumerate(inhouse[:16])]
    await db.golf_courses.insert_many(C); await db.golf_players.insert_many(P)
    tour = {"id": uid(), "tenant_id": tid, "name": "Kış Kupası (demo)", "day": TODAY.isoformat(), "course_ids": [C[0]["id"]], "scoring_mode": "stableford", "created_at": now.isoformat()}
    await db.golf_tournaments.insert_one(tour)
    G = []
    for i, (h, m) in enumerate([(7, 30), (8, 10), (8, 40), (9, 20), (10, 0), (10, 30), (11, 20), (12, 40), (13, 30), (14, 10)]):
        p, c, size = P[i % len(P)], C[i % 4 == 3], R.choice([2, 3, 4, 4])
        G.append({"id": uid(), "tenant_id": tid, "course_id": c["id"], "course_name": c["name"], "green_fee": c["green_fee"], "cart_fee": 1500, "green_total": c["green_fee"] * size, "tee_time": at(TODAY, h, m), "lead_player": p["name"], "party_size": size,
                  "player_ids": [p["id"]], "cart_count": size // 2, "guest_id": p["guest_id"], "reservation_id": None, "notes": None, "charge_to_room": False, "price": c["green_fee"] * size + 1500 * (size // 2), "currency": "TRY",
                  "status": ["completed", "completed", "checked_in", "checked_in"][i] if i < 4 else "confirmed", "created_at": now.isoformat(), "created_by": "demo"})
    for i in range(3):
        four = P[4 + i * 4: 8 + i * 4]
        if len(four) == 4:
            G.append({"id": uid(), "tenant_id": tid, "course_id": C[0]["id"], "course_name": C[0]["name"], "green_fee": 4200, "cart_fee": 1500, "green_total": 16800, "tee_time": at(TODAY, 15, i * 10), "lead_player": four[0]["name"], "party_size": 4,
                      "player_ids": [x["id"] for x in four], "cart_count": 2, "guest_id": None, "reservation_id": None, "notes": None, "charge_to_room": False, "price": 19800, "currency": "TRY", "status": "confirmed", "tournament_id": tour["id"], "created_at": now.isoformat(), "created_by": "demo"})
    await db.golf_tee_bookings.insert_many(G)
    print("ok", tid)

asyncio.run(main())
