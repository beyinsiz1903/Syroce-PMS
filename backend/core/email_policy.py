"""E-posta doğrulama politikası.

``email_validator`` (pydantic ``EmailStr``) ``.local`` gibi özel kullanım
alan adlarını reddeder. Otel içine kurulan sistemlerde personel hesapları
çoğu zaman ``admin@otel.local`` gibi yerel ağ adresleriyle açılıyor; bu
adreslerle kullanıcı oluşturulabiliyor ama giriş sırasında ``User`` modeli
doğrulanamadığı için giriş 500 ile düşüyordu.

Bu modül yalnız yerel ağda kullanılan adları (``local``, ``lan``, ``home.arpa``
ve ``internal``) izin listesine alır; ``localhost``, ``invalid``, ``test`` gibi
diğer özel adlar reddedilmeye devam eder. İçe aktarıldığında bir kez uygulanır.
"""

from __future__ import annotations

LOCAL_NETWORK_DOMAINS = ("local", "lan", "home.arpa", "internal")


def allow_local_network_email_domains() -> None:
    try:
        import email_validator
    except ImportError:  # pragma: no cover - EmailStr kullanılmıyorsa gerek yok
        return
    names = email_validator.SPECIAL_USE_DOMAIN_NAMES
    for domain in LOCAL_NETWORK_DOMAINS:
        while domain in names:
            names.remove(domain)


allow_local_network_email_domains()
