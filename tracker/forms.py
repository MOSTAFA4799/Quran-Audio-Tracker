import hashlib

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError

from . import quran
from .models import Hadith, Narrator, Recording


def _looks_like_mp3(head: bytes) -> bool:
    if head[:3] == b"ID3":
        return True
    return len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0


class RecordingFields(forms.ModelForm):
    surah = forms.TypedChoiceField(coerce=int, label="السورة")

    class Meta:
        model = Recording
        fields = ["surah", "start_ayah", "end_ayah", "title", "recorded_on", "notes", "is_public"]
        labels = {"start_ayah": "من الآية", "end_ayah": "إلى الآية", "title": "عنوان (اختياري)",
                  "recorded_on": "تاريخ التسجيل (اختياري)", "notes": "ملاحظات (اختياري)",
                  "is_public": "نشر في صفحة الاستماع العامة (صدقة جارية)"}
        widgets = {
            "recorded_on": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
            "start_ayah": forms.NumberInput(attrs={"min": 1, "inputmode": "numeric"}),
            "end_ayah": forms.NumberInput(attrs={"min": 1, "inputmode": "numeric"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["surah"].choices = [(s.number, f"{s.number}. {s.name_ar} ({s.count})") for s in quran.surahs()]

    def clean(self):
        data = super().clean()
        surah, start, end = data.get("surah"), data.get("start_ayah"), data.get("end_ayah")
        if surah and start and end:
            count = quran.get_surah(surah).count
            if end < start:
                raise ValidationError("آية النهاية يجب ألا تسبق آية البداية.")
            if end > count:
                raise ValidationError(f"عدد آيات هذه السورة {count} فقط.")
        return data


class UploadForm(RecordingFields):
    audio = forms.FileField(label="ملف الصوت (MP3)")

    field_order = ["audio", "surah", "start_ayah", "end_ayah", "title", "recorded_on", "notes", "is_public"]

    def clean_audio(self):
        f = self.cleaned_data["audio"]
        limit = settings.MAX_AUDIO_MB * 1024 * 1024
        if f.size > limit:
            raise ValidationError(f"حجم الملف أكبر من {settings.MAX_AUDIO_MB} ميجابايت.")
        if not f.name.lower().endswith(".mp3"):
            raise ValidationError("الصيغة المسموحة: MP3 فقط.")
        head = f.read(4)
        f.seek(0)
        if not _looks_like_mp3(head):
            raise ValidationError("الملف ليس MP3 صالحاً.")
        return f

    def save(self, owner, commit=True):
        rec = super().save(commit=False)
        rec.owner = owner
        f = self.cleaned_data["audio"]
        rec.audio = f  # not a ModelForm field, so it must be assigned explicitly
        digest = hashlib.sha256()
        for chunk in f.chunks():
            digest.update(chunk)
        f.seek(0)
        rec.sha256 = digest.hexdigest()
        rec.size_bytes = f.size
        rec.original_name = f.name[:200]
        if commit:
            rec.save()
        return rec


class EditForm(RecordingFields):
    pass


class ProcessForm(forms.Form):
    preset = forms.ChoiceField(
        label="نوع التحسين",
        choices=[("none", "بدون مؤثرات: قص وتلاشي فقط"),
                 ("clean", "تنقية: إزالة الضوضاء وضبط مستوى الصوت"),
                 ("room", "تنقية + صدى خفيف جداً (اختياري)")],
        widget=forms.RadioSelect,
        initial="clean",
    )
    trim_start = forms.FloatField(required=False, min_value=0, max_value=3600, label="بداية المقطع (ثانية)")
    trim_end = forms.FloatField(required=False, min_value=0, max_value=3600, label="نهاية المقطع (ثانية)")
    fade_in = forms.FloatField(required=False, min_value=0, max_value=30, label="تلاشي الدخول (ثانية)")
    fade_out = forms.FloatField(required=False, min_value=0, max_value=30, label="تلاشي الخروج (ثانية)")
    confirm_room = forms.BooleanField(
        required=False,
        label="سمعتُ النتيجة وتأكدتُ أن الصدى لا يكرر حرفاً ولا يطمس مخارج الحروف",
    )

    def clean(self):
        data = super().clean()
        if data.get("preset") == "room" and not data.get("confirm_room"):
            raise ValidationError("أكّد أنك ستراجع الأثر على الحروف قبل اختيار الصدى.")
        start, end = data.get("trim_start"), data.get("trim_end")
        if start is not None and end is not None and end <= start:
            raise ValidationError("نهاية المقطع يجب أن تكون بعد بدايته.")
        return data


class NarratorForm(forms.ModelForm):
    class Meta:
        model = Narrator
        fields = ["name", "full_name", "lifespan", "bio", "bio_source"]
        widgets = {"bio": forms.Textarea(attrs={"rows": 8})}


class HadithForm(forms.ModelForm):
    class Meta:
        model = Hadith
        fields = ["kind", "number", "title", "matn", "isnad", "narrator", "takhrij", "sharh", "sharh_source", "is_published"]
        widgets = {
            "matn": forms.Textarea(attrs={"rows": 6}),
            "isnad": forms.Textarea(attrs={"rows": 4}),
            "sharh": forms.Textarea(attrs={"rows": 10}),
        }
