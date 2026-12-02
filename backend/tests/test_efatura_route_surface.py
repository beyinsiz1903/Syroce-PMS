def test_accounting_document_routes_are_mounted_without_simulated_delivery():
    from server import app

    paths = {route.path for route in app.routes if hasattr(route, "path")}
    accounting = "/api/accounting/invoices/{invoice_id}"
    assert {
        f"{accounting}/generate-efatura",
        f"{accounting}/efatura-xml",
        f"{accounting}/efatura-status",
        f"{accounting}/report-efatura-external",
    } <= paths
    assert not any(path.startswith("/einvoice/") for path in paths)
