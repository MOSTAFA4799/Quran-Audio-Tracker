import logging
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver

from . import audiofx, quran
from .storage import get_audio_storage


def audio_upload_path(instance, filename):
    # Random name: the original file name never reaches the disk path.
    return f"{instance.owner_id}/{uuid.uuid4().hex}.mp3"


def processed_upload_path(instance, filename):
    return f"{instance.recording.owner_id}/processed/{uuid.uuid4().hex}.mp3"


STATUS_CHOICES = [("draft", "مسودة"), ("reviewed", "تمت المراجعة"), ("published", "منشور")]

# The one place that defines what counts as "recorded": a recording counts toward an ayah only when
# it has an explicit ayah range AND its status is one of these. Drafts never count.
COUNTED_STATUSES = ("reviewed", "published")


class Recording(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="recordings")
    surah = models.PositiveSmallIntegerField()
    start_ayah = models.PositiveSmallIntegerField(null=True, blank=True)
    end_ayah = models.PositiveSmallIntegerField(null=True, blank=True)
    title = models.CharField(max_length=120, blank=True)
    notes = models.TextField(max_length=1000, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="draft")
    audio = models.FileField(upload_to=audio_upload_path, storage=get_audio_storage, max_length=120)
    audio_format = models.CharField(max_length=10, default="mp3")
    duration_seconds = models.FloatField(null=True, blank=True)
    # The selected enhanced version; null means the original is played. Originals are never modified.
    active_version = models.ForeignKey("AudioVersion", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    original_name = models.CharField(max_length=200, blank=True)
    size_bytes = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    recorded_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["surah", "start_ayah", "-created_at"]
        indexes = [models.Index(fields=["owner", "surah"]), models.Index(fields=["owner", "status"])]
        constraints = [
            models.CheckConstraint(condition=models.Q(surah__gte=1, surah__lte=114), name="rec_surah_1_114"),
            models.CheckConstraint(
                condition=models.Q(start_ayah__isnull=True, end_ayah__isnull=True)
                | models.Q(start_ayah__gte=1, end_ayah__gte=models.F("start_ayah")),
                name="rec_range_all_or_none",
            ),
        ]

    def clean(self):
        if (self.start_ayah is None) != (self.end_ayah is None):
            raise ValidationError("حدّد آية البداية والنهاية معاً أو اتركهما فارغتين.")
        if self.surah and 1 <= self.surah <= 114 and self.start_ayah and self.end_ayah:
            count = quran.get_surah(self.surah).count
            if self.end_ayah < self.start_ayah:
                raise ValidationError("آية النهاية يجب ألا تسبق آية البداية.")
            if self.end_ayah > count:
                raise ValidationError(f"عدد آيات هذه السورة {count} فقط.")

    @property
    def has_range(self):
        return self.start_ayah is not None and self.end_ayah is not None

    @property
    def counts_toward_progress(self):
        return self.has_range and self.status in COUNTED_STATUSES

    @property
    def active_audio(self):
        """The file that is played: the selected enhanced version, otherwise the original."""
        if self.active_version_id and self.active_version.audio:
            return self.active_version.audio
        return self.audio

    @property
    def surah_obj(self):
        return quran.get_surah(self.surah)

    @property
    def ayah_total(self):
        return self.end_ayah - self.start_ayah + 1 if self.has_range else None

    @property
    def range_label(self):
        return f"{self.start_ayah}–{self.end_ayah}" if self.has_range else "آيات غير محددة"

    def __str__(self):
        return f"{self.surah}:{self.start_ayah}-{self.end_ayah}"


class AudioVersion(models.Model):
    """An edited copy of a recording with the settings that produced it (the version history)."""

    recording = models.ForeignKey(Recording, on_delete=models.CASCADE, related_name="versions")
    audio = models.FileField(upload_to=processed_upload_path, storage=get_audio_storage, max_length=140)
    preset = models.CharField(max_length=10)  # "custom"; older rows: none, clean or room
    settings = models.JSONField(default=dict, blank=True)  # every processing setting used (audiofx.DEFAULTS)
    trim_start = models.FloatField(null=True, blank=True)
    trim_end = models.FloatField(null=True, blank=True)
    fade_in = models.FloatField(null=True, blank=True)
    fade_out = models.FloatField(null=True, blank=True)
    duration_seconds = models.FloatField(null=True, blank=True)
    size_bytes = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def preset_label(self):
        if self.settings:
            if self.settings.get("reverb", "off") != "off":
                return "نسخة بصدى خفيف"
            return "نسخة محسّنة"
        return {"none": "قص وتلاشي", "clean": "تنقية", "room": "تنقية + صدى خفيف"}.get(self.preset, self.preset)

    @property
    def summary(self):
        """Arabic labels of what was done to this version."""
        if self.settings:
            return audiofx.describe(self.settings)
        return audiofx.describe({"trim_start": self.trim_start, "trim_end": self.trim_end, "fade_in": self.fade_in,
                                 "fade_out": self.fade_out, "loudness": "off"}) + [self.preset_label]

    @property
    def offset(self):
        """Where this version begins inside the original, for side-by-side comparison."""
        return self.trim_start or 0

    @property
    def peak_db(self):
        return (self.settings or {}).get("peak_db")


def preview_upload_path(instance, filename):
    return f"{instance.owner_id}/previews/{uuid.uuid4().hex}.mp3"


class ProcessingJob(models.Model):
    """One background run of the audio engine: a short preview or a saved version."""

    KINDS = [("preview", "معاينة"), ("save", "حفظ نسخة")]
    STATUSES = [("queued", "في الانتظار"), ("running", "جارٍ التنفيذ"), ("done", "اكتمل"),
                ("failed", "فشل"), ("cancelled", "أُلغي")]
    ACTIVE = ("queued", "running")

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    recording = models.ForeignKey(Recording, on_delete=models.CASCADE, related_name="jobs")
    kind = models.CharField(max_length=8, choices=KINDS)
    status = models.CharField(max_length=10, choices=STATUSES, default="queued")
    progress = models.PositiveSmallIntegerField(default=0)
    settings = models.JSONField(default=dict)
    excerpt_start = models.FloatField(null=True, blank=True)  # previews only
    error = models.CharField(max_length=200, blank=True)
    output = models.FileField(upload_to=preview_upload_path, storage=get_audio_storage, max_length=140, blank=True)
    version = models.ForeignKey(AudioVersion, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    cancel_requested = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)  # heartbeat while running

    class Meta:
        ordering = ["-created_at", "-pk"]

    @property
    def active(self):
        return self.status in self.ACTIVE


class RecordingEvent(models.Model):
    """History log: what happened to which recording and when."""

    KINDS = [("uploaded", "رفع"), ("edited", "تعديل"), ("status", "تغيير الحالة"), ("version_created", "نسخة جديدة"),
             ("version_activated", "اعتماد نسخة"), ("version_deleted", "حذف نسخة"), ("deleted", "حذف تسجيل")]

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="events")
    recording = models.ForeignKey(Recording, null=True, blank=True, on_delete=models.SET_NULL, related_name="events")
    label = models.CharField(max_length=160)  # snapshot, survives deletion of the recording
    kind = models.CharField(max_length=20, choices=KINDS)
    detail = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["owner", "-created_at"])]


class Goal(models.Model):
    """A personal goal. Whether it is achieved is always computed by an explicit rule (services.goal_progress)."""

    KINDS = [("surah", "تغطية سورة كاملة"), ("ayahs", "عدد آيات جديدة"), ("recordings", "عدد تسجيلات")]

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="goals")
    title = models.CharField(max_length=120)
    kind = models.CharField(max_length=12, choices=KINDS)
    surah = models.PositiveSmallIntegerField(null=True, blank=True)
    target = models.PositiveIntegerField(null=True, blank=True)
    start_date = models.DateField()
    deadline = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["deadline", "-created_at"]
        constraints = [
            models.CheckConstraint(condition=models.Q(kind="surah", surah__gte=1, surah__lte=114)
                                   | models.Q(kind__in=["ayahs", "recordings"], target__gte=1),
                                   name="goal_fields_match_kind"),
        ]

    def clean(self):
        if self.kind == "surah" and not self.surah:
            raise ValidationError("اختر السورة المستهدفة.")
        if self.kind in ("ayahs", "recordings") and not self.target:
            raise ValidationError("حدّد العدد المستهدف.")
        if self.deadline and self.start_date and self.deadline < self.start_date:
            raise ValidationError("المهلة قبل تاريخ البداية.")

    def __str__(self):
        return self.title


@receiver(post_delete, sender=Recording)
def _delete_recording_file(sender, instance, **kwargs):
    if instance.audio:
        instance.audio.delete(save=False)


def background_upload_path(instance, filename):
    return f"{instance.owner_id}/backgrounds/{uuid.uuid4().hex}.jpg"


def video_upload_path(instance, filename):
    return f"{instance.owner_id}/videos/{uuid.uuid4().hex}.mp4"


class Background(models.Model):
    """A picture the owner uploaded and confirmed they may use."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    name = models.CharField(max_length=80)
    credit = models.CharField(max_length=200)  # where it came from and under what licence
    image = models.FileField(upload_to=background_upload_path, storage=get_audio_storage, max_length=140)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return self.name


class VideoProject(models.Model):
    """Settings, timing and the latest export of one video. Nothing is ever published automatically."""

    STATUSES = [("draft", "لم يُصدَّر بعد"), ("queued", "في الانتظار"), ("running", "جارٍ التصدير"),
                ("done", "جاهز للتنزيل"), ("failed", "فشل التصدير"), ("cancelled", "أُلغي")]
    ACTIVE = ("queued", "running")
    TIMING_MODES = [("approximate", "تقريبي"), ("manual", "يدوي")]

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    recording = models.ForeignKey(Recording, on_delete=models.CASCADE, related_name="videos")
    audio_source = models.CharField(max_length=20, default="original")  # "original" or "v<AudioVersion id>"
    start_ayah = models.PositiveSmallIntegerField()
    end_ayah = models.PositiveSmallIntegerField()
    basmala = models.BooleanField(default=False)

    theme = models.CharField(max_length=20, default="dawn")
    background = models.ForeignKey(Background, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    orientation = models.CharField(max_length=10, default="landscape")
    font_scale = models.PositiveSmallIntegerField(default=100)
    align = models.CharField(max_length=10, default="center")
    position = models.CharField(max_length=10, default="center")
    color = models.CharField(max_length=7, default="#ffffff")
    scrim = models.PositiveSmallIntegerField(default=30)
    show_reference = models.BooleanField(default=True)
    motion = models.BooleanField(default=True)

    translation_key = models.CharField(max_length=40, blank=True)
    translation = models.JSONField(default=dict, blank=True)  # snapshot from QuranEnc: name, version, ayahs
    timings = models.JSONField(default=list)  # start second of each segment (basmala, then each ayah)
    timing_mode = models.CharField(max_length=12, choices=TIMING_MODES, default="approximate")
    duration_seconds = models.FloatField(default=0)  # of the audio the timings were made for

    status = models.CharField(max_length=10, choices=STATUSES, default="draft")
    progress = models.PositiveSmallIntegerField(default=0)
    error = models.CharField(max_length=200, blank=True)
    cancel_requested = models.BooleanField(default=False)
    output = models.FileField(upload_to=video_upload_path, storage=get_audio_storage, max_length=140, blank=True)
    exported_at = models.DateTimeField(null=True, blank=True)
    stale = models.BooleanField(default=False)  # settings changed after the last export
    published_at = models.DateTimeField(null=True, blank=True)  # marked by the owner; the app uploads nothing
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)  # heartbeat while exporting

    class Meta:
        ordering = ["-created_at", "-pk"]

    @property
    def active(self):
        return self.status in self.ACTIVE

    @property
    def segment_count(self):
        return self.end_ayah - self.start_ayah + 1 + int(self.basmala)


@receiver(post_delete, sender=Background)
def _delete_background_file(sender, instance, **kwargs):
    if instance.image:
        instance.image.delete(save=False)


@receiver(post_delete, sender=VideoProject)
def _delete_video_file(sender, instance, **kwargs):
    if instance.output:
        try:
            instance.output.delete(save=False)
        except PermissionError:  # Windows: still being played
            logging.getLogger(__name__).warning("video file left behind: %s", instance.output.name)


@receiver(post_delete, sender=ProcessingJob)
def _delete_preview_file(sender, instance, **kwargs):
    if instance.output:
        try:
            instance.output.delete(save=False)
        except PermissionError:  # Windows: the player may still hold the old preview open
            logging.getLogger(__name__).warning("preview file left behind: %s", instance.output.name)


@receiver(post_delete, sender=AudioVersion)
def _delete_version_file(sender, instance, **kwargs):
    if instance.audio:
        instance.audio.delete(save=False)


class Narrator(models.Model):
    """A narrator (راوي) with a short biography. Written by the owner."""

    name = models.CharField("اسم الراوي", max_length=150, unique=True)
    full_name = models.CharField("الاسم الكامل والنسب", max_length=250, blank=True)
    lifespan = models.CharField("الميلاد والوفاة (مختصر)", max_length=120, blank=True)
    born = models.CharField("الميلاد", max_length=300, blank=True)
    died = models.CharField("الوفاة", max_length=300, blank=True)
    battles = models.TextField("الغزوات والمعارك (كل واحدة في سطر)", max_length=2000, blank=True)
    battles_note = models.TextField("أبرز ما في المعارك", max_length=2000, blank=True)
    hadith_count = models.PositiveIntegerField("عدد الأحاديث المروية", null=True, blank=True)
    hadith_count_note = models.TextField("من عدّها وتفصيل العدد", max_length=1000, blank=True)
    sources = models.TextField("المراجع (كل مرجع في سطر)", max_length=5000, blank=True)
    is_published = models.BooleanField("منشور للزوار", default=False)
    bio = models.TextField("التعريف بالراوي", max_length=5000, blank=True)
    bio_source = models.CharField("مصدر التعريف", max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Hadith(models.Model):
    """A hadith written by the owner: text (matn), chain (isnad), narrator, source and explanation."""

    KIND_CHOICES = [("nabawi", "حديث نبوي"), ("qudsi", "حديث قدسي")]

    kind = models.CharField("النوع", max_length=10, choices=KIND_CHOICES, default="nabawi")
    number = models.PositiveIntegerField("الرقم", null=True, blank=True, help_text="اتركه فارغاً ليُرقَّم تلقائياً")
    title = models.CharField("عنوان (اختياري)", max_length=150, blank=True)
    matn = models.TextField("المتن", max_length=5000)
    isnad = models.TextField("الإسناد", max_length=3000, blank=True)
    narrator = models.ForeignKey(Narrator, verbose_name="الراوي", null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="hadiths")
    takhrij = models.CharField("المصدر والتخريج", max_length=250, blank=True,
                               help_text="مثال: رواه البخاري، كتاب كذا، رقم كذا")
    sharh = models.TextField("الشرح", max_length=8000, blank=True)
    sharh_source = models.CharField("مصدر الشرح", max_length=200, blank=True)
    is_published = models.BooleanField("منشور", default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["kind", "number"]
        constraints = [models.UniqueConstraint(fields=["kind", "number"], name="uniq_hadith_kind_number")]

    def save(self, *args, **kwargs):
        if self.number is None:
            last = Hadith.objects.filter(kind=self.kind).aggregate(m=models.Max("number"))["m"] or 0
            self.number = last + 1
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.get_kind_display()} {self.number}"
