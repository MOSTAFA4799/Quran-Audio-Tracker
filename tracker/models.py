import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from . import quran
from .storage import get_audio_storage


def audio_upload_path(instance, filename):
    # Random name: the original file name never reaches the disk path.
    return f"{instance.owner_id}/{uuid.uuid4().hex}.mp3"


def processed_upload_path(instance, filename):
    return f"{instance.owner_id}/processed/{uuid.uuid4().hex}.mp3"


class Recording(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="recordings")
    surah = models.PositiveSmallIntegerField()
    start_ayah = models.PositiveSmallIntegerField()
    end_ayah = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=120, blank=True)
    notes = models.TextField(max_length=1000, blank=True)
    audio = models.FileField(upload_to=audio_upload_path, storage=get_audio_storage, max_length=120)
    # Enhanced copy made from the original. The original is never modified.
    processed_audio = models.FileField(upload_to=processed_upload_path, storage=get_audio_storage, max_length=140, blank=True)
    processing_preset = models.CharField(max_length=10, blank=True)  # "", "clean" or "room"
    play_processed = models.BooleanField(default=False)
    is_public = models.BooleanField(default=False)
    original_name = models.CharField(max_length=200, blank=True)
    size_bytes = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    recorded_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["surah", "start_ayah", "-created_at"]
        indexes = [models.Index(fields=["owner", "surah"])]
        constraints = [
            models.CheckConstraint(condition=models.Q(start_ayah__gte=1), name="rec_start_ge_1"),
            models.CheckConstraint(condition=models.Q(end_ayah__gte=models.F("start_ayah")), name="rec_end_ge_start"),
            models.CheckConstraint(condition=models.Q(surah__gte=1, surah__lte=114), name="rec_surah_1_114"),
        ]

    def clean(self):
        if self.surah and 1 <= self.surah <= 114:
            count = quran.get_surah(self.surah).count
            if self.start_ayah and self.end_ayah:
                if self.end_ayah < self.start_ayah:
                    raise ValidationError("آية النهاية يجب ألا تسبق آية البداية.")
                if self.end_ayah > count:
                    raise ValidationError(f"عدد آيات هذه السورة {count} فقط.")

    @property
    def active_audio(self):
        """The version that is played: the enhanced copy only when it exists and is selected."""
        if self.play_processed and self.processed_audio:
            return self.processed_audio
        return self.audio

    def delete_files(self):
        for f in (self.audio, self.processed_audio):
            if f:
                f.delete(save=False)

    @property
    def surah_obj(self):
        return quran.get_surah(self.surah)

    @property
    def ayah_total(self):
        return self.end_ayah - self.start_ayah + 1

    def __str__(self):
        return f"{self.surah}:{self.start_ayah}-{self.end_ayah}"


class HadithExplanation(models.Model):
    """A short explanation written or quoted by the owner. The source is required, so nothing unsourced is shown."""

    kind = models.CharField(max_length=10, choices=[("nabawi", "نبوي"), ("qudsi", "قدسي")])
    number = models.PositiveSmallIntegerField()
    text = models.TextField(max_length=3000)
    source = models.CharField(max_length=200, help_text="اسم الكتاب أو الشيخ الذي أُخذ منه الشرح")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["kind", "number"], name="uniq_hadith_expl")]

    def __str__(self):
        return f"{self.kind} {self.number}"
