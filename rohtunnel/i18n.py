"""Small translation catalogue and language helpers for the public storefront."""

from __future__ import annotations

from typing import Mapping

DEFAULT_LANGUAGE = "en"
LANG_COOKIE = "rohtunnel_lang"
LANGUAGES: Mapping[str, str] = {
    "en": "English",
    "id": "Indonesia",
}

_STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "nav_menu": "Open menu",
        "choose_language": "Choose language",
        "nav_plans": "Plans",
        "nav_admin": "Admin",
        "nav_dashboard": "Dashboard",
        "nav_products": "Products",
        "nav_panels": "Panels",
        "nav_storefront": "Storefront",
        "nav_logout": "Log out",
        "footer": "RohTunnel · self-hosted VPN storefront and order automation for FN AutoSC",
        "storefront_title": "VPN plans",
        "hero_tag": "VPN plans · instant delivery",
        "hero_title": "Fast, self-serve VPN access.",
        "hero_lead": (
            "Pick an XRAY or SSH plan. Once payment is confirmed your credentials "
            "appear on a private order page — no operator needed."
        ),
        "section_hemat": "Hemat",
        "section_standard": "Standard",
        "section_ssh": "SSH",
        "section_other": "Other plans",
        "note_hemat": "100 GB plans",
        "note_standard": "200 GB plans",
        "note_ssh": "SSH accounts",
        "note_other": "Custom plans",
        "note_addons": "Optional extras",
        "addons_title": "Add-ons",
        "addons_xray_200_label": "XRAY 200GB variants only",
        "addons_xray_200_detail": "add 100GB for IDR 2.000 · add 200GB for IDR 4.000.",
        "addons_all_label": "All XRAY and SSH variants",
        "addons_all_detail": "add 1 IP for IDR 2.000 · add 2 IP for IDR 4.000.",
        "empty_plans": "No plans are on sale yet. Check back soon.",
        "view_plan": "View plan",
        "days": "days",
        "no_quota_limit": "No quota limit",
        "no_description": "No description provided.",
        "plan_all_plans": "All plans",
        "plan_duration": "Duration",
        "plan_quota": "Quota",
        "plan_ip_limit": "IP limit",
        "devices": "device(s)",
        "plan_notice": (
            "Checkout and automatic delivery open in Phase 2. This plan is already "
            "loaded from the store database and ready for manual fulfilment."
        ),
        "plan_back": "Back to plans",
        "plan_not_found_heading": "Plan not found",
        "plan_not_found_message": "That plan does not exist or is no longer on sale.",
        "error_heading": "Something went wrong",
        "error_back": "Back to storefront",
    },
    "id": {
        "nav_menu": "Buka menu",
        "choose_language": "Pilih bahasa",
        "nav_plans": "Paket",
        "nav_admin": "Admin",
        "nav_dashboard": "Dasbor",
        "nav_products": "Produk",
        "nav_panels": "Panel",
        "nav_storefront": "Toko",
        "nav_logout": "Keluar",
        "footer": "RohTunnel · storefront VPN mandiri dan otomasi pesanan untuk FN AutoSC",
        "storefront_title": "Paket VPN",
        "hero_tag": "Paket VPN · pengiriman instan",
        "hero_title": "Akses VPN cepat, serba mandiri.",
        "hero_lead": (
            "Pilih paket XRAY atau SSH. Setelah pembayaran dikonfirmasi, kredensial "
            "Anda muncul di halaman pesanan privat — tanpa perlu operator."
        ),
        "section_hemat": "Hemat",
        "section_standard": "Standard",
        "section_ssh": "SSH",
        "section_other": "Paket lainnya",
        "note_hemat": "Paket 100 GB",
        "note_standard": "Paket 200 GB",
        "note_ssh": "Akun SSH",
        "note_other": "Paket kustom",
        "note_addons": "Ekstra opsional",
        "addons_title": "Tambahan",
        "addons_xray_200_label": "Khusus varian XRAY 200GB",
        "addons_xray_200_detail": "tambah 100GB seharga IDR 2.000 · tambah 200GB seharga IDR 4.000.",
        "addons_all_label": "Semua varian XRAY dan SSH",
        "addons_all_detail": "tambah 1 IP seharga IDR 2.000 · tambah 2 IP seharga IDR 4.000.",
        "empty_plans": "Belum ada paket yang dijual. Cek lagi nanti.",
        "view_plan": "Lihat paket",
        "days": "hari",
        "no_quota_limit": "Tanpa batas kuota",
        "no_description": "Tidak ada deskripsi.",
        "plan_all_plans": "Semua paket",
        "plan_duration": "Durasi",
        "plan_quota": "Kuota",
        "plan_ip_limit": "Batas IP",
        "devices": "perangkat",
        "plan_notice": (
            "Checkout dan pengiriman otomatis tersedia di Fase 2. Paket ini sudah "
            "dimuat dari basis data toko dan siap untuk pemenuhan manual."
        ),
        "plan_back": "Kembali ke paket",
        "plan_not_found_heading": "Paket tidak ditemukan",
        "plan_not_found_message": "Paket tersebut tidak ada atau sudah tidak dijual.",
        "error_heading": "Terjadi kesalahan",
        "error_back": "Kembali ke toko",
    },
}


def normalize_lang(value: str | None) -> str:
    return value if value in LANGUAGES else DEFAULT_LANGUAGE


def get_strings(lang: str | None) -> dict[str, str]:
    return dict(_STRINGS[normalize_lang(lang)])
