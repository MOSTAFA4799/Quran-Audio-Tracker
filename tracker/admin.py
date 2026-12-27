from django.contrib import admin

from .models import Hadith, Narrator, Recording


@admin.register(Recording)
class RecordingAdmin(admin.ModelAdmin):
    list_display = ("owner", "surah", "start_ayah", "end_ayah", "created_at")
    exclude = ("audio", "processed_audio")
    readonly_fields = ("sha256", "size_bytes", "original_name")


@admin.register(Narrator)
class NarratorAdmin(admin.ModelAdmin):
    search_fields = ("name", "full_name")


@admin.register(Hadith)
class HadithAdmin(admin.ModelAdmin):
    list_display = ("kind", "number", "title", "narrator", "is_published")
    list_filter = ("kind", "is_published")
    search_fields = ("matn", "title")
    autocomplete_fields = ("narrator",)
