"""Hotel facts the assistant may state, taken only from the hotel's own records."""

_NOT_RECORDED = (
    "- Kahvaltı, giriş/çıkış ve havuz saatleri, evcil hayvan, iptal ve spa koşulları gibi otel kurallarında yalnızca "
    "aşağıdaki kayıtlı bilgileri, veritabanı verilerini ve bilgi bankasını kullan.\n"
    "- Burada olmayan bir saat, ücret veya koşulu asla tahmin etme; 'Bu bilgi sistemde kayıtlı değil, otel yönetimine "
    "sorun.' de.\n"
)


async def hotel_facts_prompt(db, tenant_id: str) -> str:
    """Prompt section with each property's recorded breakfast and check-out details.

    The Wi-Fi text is left out: it can hold a password and is not needed here.
    """
    # The guide managers fill in on the room QR screen, one record per property.
    guides = await db["room_qr_guest_settings"].find(
        {"tenant_id": tenant_id}, {"_id": 0, "property_id": 1, "breakfast": 1, "checkout_time": 1}
    ).to_list(100)
    guide_by_id = {row["property_id"]: row for row in guides if row.get("property_id")}
    properties = await db["properties"].find({"tenant_id": tenant_id}, {"_id": 0}).to_list(100)
    by_id = {row["id"]: row for row in properties if row.get("id")}
    # Before the first property record the settings are kept under the tenant id.
    legacy = await db["hotel_settings"].find_one({"tenant_id": tenant_id}, {"_id": 0}) or {}
    property_ids = sorted(set(guide_by_id) | set(by_id) | {tenant_id})

    sections = []
    for property_id in property_ids:
        record = by_id.get(property_id) or (legacy if property_id == tenant_id else {})
        guide = guide_by_id.get(property_id, {})
        lines = []
        texts = guide.get("breakfast") or {}
        breakfast = texts.get("tr") or next(iter(texts.values()), None)
        if breakfast:
            lines.append(f"- Kahvaltı: {breakfast}")
        checkout = guide.get("checkout_time") or record.get("checkout_time")
        if checkout:
            lines.append(f"- Çıkış saati: {checkout}")
        if lines:
            sections.append((record.get("property_name") or record.get("name") or property_id, lines))

    text = "## OTEL KURALLARI:\n" + _NOT_RECORDED
    if not sections:
        return text + "- Kayıtlı kahvaltı veya çıkış saati yok.\n"
    if len(sections) == 1:
        return text + "\n".join(sections[0][1]) + "\n"
    return text + "".join(f"### {name}\n" + "\n".join(lines) + "\n" for name, lines in sections)
