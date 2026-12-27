from django.contrib import admin

from .models import HadithExplanation, Recording


@admin.register(Recording)
class RecordingAdmin(admin.ModelAdmin):
    list_display = ("owner", "surah", "start_ayah", "end_ayah", "created_at")
    exclude = ("audio", "processed_audio")
    readonly_fields = ("sha256", "size_bytes", "original_name")


@admin.register(HadithExplanation)
class HadithExplanationAdmin(admin.ModelAdmin):
    list_display = ("kind", "number", "source", "updated_at")
    list_filter = ("kind",)
