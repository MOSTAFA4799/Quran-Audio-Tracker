from django.contrib import admin

from .models import Background, Hadith, Narrator, Recording, VideoProject


@admin.register(Recording)
class RecordingAdmin(admin.ModelAdmin):
    list_display = ("owner", "surah", "start_ayah", "end_ayah", "created_at")
    exclude = ("audio",)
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


@admin.register(VideoProject)
class VideoProjectAdmin(admin.ModelAdmin):
    list_display = ("owner", "recording", "status", "orientation", "created_at")
    exclude = ("output",)


@admin.register(Background)
class BackgroundAdmin(admin.ModelAdmin):
    list_display = ("owner", "name", "credit", "created_at")
    exclude = ("image",)
