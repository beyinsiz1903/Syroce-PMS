"""Shared guidance for financial operations on linked minibar charges."""

from fastapi import HTTPException

MINIBAR_VOID_NOTICE = "Bağlı minibar kalemini Minibar ekranında Tüketimi iptal et işlemiyle düzeltin."

MINIBAR_TRANSFER_NOTICE = "İptal edilen minibar kalemi ve bağlı ters kayıt kendi folyosunda kalır."

_REVERSAL_ERRORS = {
    'chargeEvidence': (409, 'Minibar ücretinin kaynak satırları doğrulanamadı. Folyo hareketlerini inceleyin.'),
    'stockEvidence': (409, 'Minibar stok çıkışı doğrulanamadı. Depo hareketlerini inceleyin.'),
    'openFolio': (409, 'Minibar iptali aynı rezervasyonun açık, faturasız folyosunda yapılabilir.'),
    'invoiced': (409, 'Bu rezervasyon için fatura kaydı var. Fatura düzeltme akışını kullanın.'),
    'balance': (409, 'Folyo bakiyesi iptal tutarını karşılamıyor veya kaleme ödeme uygulanmış. Ödeme ya da mahsup kaydını inceleyin.'),
    'missingBooking': (409, 'Tüketimin bağlı rezervasyonu bulunamadı.'),
    'stockUnit': (409, 'Stok kartı veya ölçü birimi değişmiş. Depo hareketlerini inceleyin.'),
    'stockChanged': (409, 'Stok miktarı değişti. Minibar iptalini yeniden deneyin.'),
    'reason': (422, 'En az 5 karakterlik iptal gerekçesi yazın.'),
    'notFound': (404, 'Minibar tüketimi bulunamadı.'),
    'stale': (409, 'Tüketim tutarı veya para birimi değişti. Listeyi yenileyin.'),
    'ineligible': (409, 'Bu minibar kaydı iptal için doğrulanamadı.'),
    'dayChanged': (409, 'PMS iş günü değişti. Minibar iptalini yeniden deneyin.'),
    'noPendingCharge': (409, 'İnceleme bekleyen geç ücret kaydı bulunamadı.'),
    'permission': (403, 'Minibar tüketimini iptal etme yetkiniz yok.'),
}


def reversal_error(code: str) -> HTTPException:
    status, message = _REVERSAL_ERRORS[code]
    return HTTPException(status, {'code': code, 'message': message})
