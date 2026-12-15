"""Admin registration for PaymentQRPreset."""

from django.contrib import admin

from .models import PaymentQRPreset


@admin.register(PaymentQRPreset)
class PaymentQRPresetAdmin(admin.ModelAdmin):
    """
    Manage multilingual payment QR presets.

    Slug is editable on creation and becomes read-only after the
    object is saved.  Deletion (individual and bulk) is disabled.
    Standard Django ModelAdmin permission enforcement applies.
    """

    list_display = (
        "slug",
        "text_en_preview",
        "text_es_preview",
        "text_pt_preview",
        "available_for_title",
        "available_for_subtitle",
        "available_for_bottom_message",
        "is_active",
        "display_order",
    )

    list_filter = (
        "is_active",
        "available_for_title",
        "available_for_subtitle",
        "available_for_bottom_message",
    )

    search_fields = (
        "slug",
        "text_en",
        "text_es",
        "text_pt",
    )

    fieldsets = (
        ("Identifier", {
            "fields": ("slug",),
        }),
        ("Phrase translations", {
            "fields": (
                "text_en",
                "text_es",
                "text_pt",
            ),
        }),
        ("Placement eligibility", {
            "fields": (
                "available_for_title",
                "available_for_subtitle",
                "available_for_bottom_message",
            ),
        }),
        ("Meta", {
            "fields": (
                "is_active",
                "display_order",
                "created_at",
                "updated_at",
            ),
            "classes": ("collapse",),
        }),
    )

    actions = ()

    def get_readonly_fields(self, request, obj=None):
        """Make slug read-only on edit; editable on creation."""
        if obj is None:
            return ("created_at", "updated_at")
        return ("slug", "created_at", "updated_at")

    def has_delete_permission(self, request, obj=None):
        """Disable individual deletion and bulk deletion."""
        return False

    @admin.display(description="EN")
    def text_en_preview(self, obj):
        txt = (obj.text_en or "").strip()
        return (txt[:50] + "…") if len(txt) > 50 else (txt or "-")

    @admin.display(description="ES")
    def text_es_preview(self, obj):
        txt = (obj.text_es or "").strip()
        return (txt[:50] + "…") if len(txt) > 50 else (txt or "-")

    @admin.display(description="PT")
    def text_pt_preview(self, obj):
        txt = (obj.text_pt or "").strip()
        return (txt[:50] + "…") if len(txt) > 50 else (txt or "-")
