import hashlib
import io

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from PIL import Image, ImageOps, UnidentifiedImageError

from . import audiofx, quran
from datetime import date

from .models import Background, Goal, Hadith, Narrator, Recording, VideoProject
from .video import render, translation


def _looks_like_mp3(head: bytes) -> bool:
    if head[:3] == b"ID3":
        return True
    return len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0


class RecordingFields(forms.ModelForm):
    surah = forms.TypedChoiceField(coerce=int, label="السورة")

    class Meta:
        model = Recording
        fields = ["surah", "start_ayah", "end_ayah", "title", "recorded_on", "notes", "status"]
        labels = {"start_ayah": "من الآية", "end_ayah": "إلى الآية", "title": "عنوان (اختياري)",
                  "recorded_on": "تاريخ التسجيل (اختياري)", "notes": "ملاحظات (اختياري)",
                  "status": "الحالة"}
        widgets = {
            "recorded_on": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
            "start_ayah": forms.NumberInput(attrs={"min": 1, "inputmode": "numeric"}),
            "end_ayah": forms.NumberInput(attrs={"min": 1, "inputmode": "numeric"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["surah"].choices = [(s.number, f"{s.number}. {s.name_ar} ({s.count})") for s in quran.surahs()]
        self.fields["status"].required = False  # omitted -> draft (new) or unchanged (edit); never counts by accident

    def clean_status(self):
        return self.cleaned_data.get("status") or (self.instance.status if self.instance.pk else "draft")

    def clean(self):
        data = super().clean()
        surah, start, end = data.get("surah"), data.get("start_ayah"), data.get("end_ayah")
        if (start is None) != (end is None):
            raise ValidationError("حدّد آية البداية والنهاية معاً أو اتركهما فارغتين (التسجيل بدون آيات محددة لا يُحتسب في التقدم).")
        if surah and start and end:
            count = quran.get_surah(surah).count
            if end < start:
                raise ValidationError("آية النهاية يجب ألا تسبق آية البداية.")
            if end > count:
                raise ValidationError(f"عدد آيات هذه السورة {count} فقط.")
        return data


class UploadForm(RecordingFields):
    audio = forms.FileField(label="ملف الصوت (MP3)")

    field_order = ["audio", "surah", "start_ayah", "end_ayah", "title", "recorded_on", "notes", "status"]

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
        playable = audiofx.is_mp3_audio(f)  # the header alone can be faked
        f.seek(0)
        if playable is False:
            raise ValidationError("تعذّرت قراءة الصوت داخل الملف. تأكد أنه MP3 سليم.")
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
        rec.audio_format = "mp3"
        rec.duration_seconds = audiofx.duration_of(f)
        f.seek(0)
        if commit:
            rec.save()
        return rec


class EditForm(RecordingFields):
    pass


class ProcessForm(forms.Form):
    """Studio settings. Conservative by default: only loudness levelling is on."""

    noise = forms.ChoiceField(label="إزالة الضوضاء (عند الحاجة فقط)", required=False,
                              choices=[("off", "بدون"), ("light", "خفيفة"), ("medium", "متوسطة")])
    highpass = forms.BooleanField(label="إزالة الهدير المنخفض (أقل من 70 هرتز)", required=False)
    bass = forms.IntegerField(label="المنخفضة", required=False, min_value=-audiofx.EQ_LIMIT, max_value=audiofx.EQ_LIMIT)
    mid = forms.IntegerField(label="الوسطى (وضوح الحروف)", required=False, min_value=-audiofx.EQ_LIMIT, max_value=audiofx.EQ_LIMIT)
    treble = forms.IntegerField(label="العالية", required=False, min_value=-audiofx.EQ_LIMIT, max_value=audiofx.EQ_LIMIT)
    compression = forms.ChoiceField(label="ضغط المدى الصوتي", required=False,
                                    choices=[("off", "بدون"), ("gentle", "لطيف")])
    loudness = forms.ChoiceField(label="ضبط مستوى الصوت", required=False,
                                 choices=[("off", "بدون"), ("-18", "هادئ (-18 LUFS)"), ("-16", "معتاد (-16 LUFS)")])
    reverb = forms.ChoiceField(label="الصدى (اختياري)", required=False,
                               choices=[("off", "بدون"), ("very_light", "خفيف جداً"), ("light", "خفيف")])
    trim_start = forms.FloatField(required=False, min_value=0, max_value=3600, label="بداية المقطع (ثانية)")
    trim_end = forms.FloatField(required=False, min_value=0, max_value=3600, label="نهاية المقطع (ثانية)")
    fade_in = forms.FloatField(required=False, min_value=0, max_value=30, label="تلاشي الدخول (ثانية)")
    fade_out = forms.FloatField(required=False, min_value=0, max_value=30, label="تلاشي الخروج (ثانية)")
    preview_start = forms.FloatField(required=False, min_value=0, max_value=3600, label="ابدأ المعاينة من (ثانية)")
    confirm_reverb = forms.BooleanField(
        required=False,
        label="سمعتُ المعاينة وتأكدتُ أن الصدى لا يكرر حرفاً ولا يطمس مخارج الحروف",
    )
    action = forms.ChoiceField(choices=[("preview", "معاينة"), ("save", "حفظ")], widget=forms.HiddenInput)

    def clean(self):
        data = super().clean()
        start, end = data.get("trim_start"), data.get("trim_end")
        if start is not None and end is not None and end <= start:
            raise ValidationError("نهاية المقطع يجب أن تكون بعد بدايته.")
        if self.errors:
            return data
        options = self.options()
        if data.get("action") == "save":
            if options["reverb"] != "off" and not data.get("confirm_reverb"):
                raise ValidationError("اسمع المعاينة أولاً ثم أكّد أن الصدى لا يؤثر على الحروف.")
            if not audiofx.changes_something(options):
                raise ValidationError("لم تختر أي تعديل. الأصل محفوظ كما هو.")
        return data

    def options(self):
        picked = {k: self.cleaned_data.get(k) for k in audiofx.DEFAULTS}
        return audiofx.normalise(picked)


class NarratorForm(forms.ModelForm):
    class Meta:
        model = Narrator
        fields = ["name", "full_name", "born", "died", "lifespan", "bio", "bio_source", "battles", "battles_note",
                  "hadith_count", "hadith_count_note", "sources", "is_published"]
        widgets = {"bio": forms.Textarea(attrs={"rows": 8}), "sources": forms.Textarea(attrs={"rows": 5}),
                   **{n: forms.Textarea(attrs={"rows": 3}) for n in ("battles", "battles_note", "hadith_count_note")}}


class HadithForm(forms.ModelForm):
    class Meta:
        model = Hadith
        fields = ["kind", "number", "title", "matn", "isnad", "narrator", "takhrij", "sharh", "sharh_source", "is_published"]
        widgets = {
            "matn": forms.Textarea(attrs={"rows": 6}),
            "isnad": forms.Textarea(attrs={"rows": 4}),
            "sharh": forms.Textarea(attrs={"rows": 10}),
        }


class LibraryFilterForm(forms.Form):
    q = forms.CharField(required=False, label="بحث", widget=forms.TextInput(attrs={"placeholder": "عنوان، ملاحظات، أو اسم سورة"}))
    surah = forms.ChoiceField(required=False, label="السورة")
    status = forms.ChoiceField(required=False, label="الحالة")
    versions = forms.ChoiceField(required=False, label="النسخ المحرَّرة",
                                 choices=[("", "الكل"), ("with", "لها نسخ محرَّرة"), ("without", "بدون نسخ")])
    range = forms.ChoiceField(required=False, label="الآيات",
                              choices=[("", "الكل"), ("with", "بآيات محددة"), ("without", "بدون آيات محددة")])
    date_from = forms.DateField(required=False, label="من تاريخ", widget=forms.DateInput(attrs={"type": "date"}))
    date_to = forms.DateField(required=False, label="إلى تاريخ", widget=forms.DateInput(attrs={"type": "date"}))
    sort = forms.ChoiceField(required=False, label="الترتيب",
                             choices=[("new", "الأحدث"), ("old", "الأقدم"), ("surah", "ترتيب المصحف"), ("long", "الأطول")])

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["surah"].choices = [("", "كل السور")] + [(str(s.number), f"{s.number}. {s.name_ar}") for s in quran.surahs()]
        self.fields["status"].choices = [("", "كل الحالات")] + list(Recording._meta.get_field("status").choices)


class GoalForm(forms.ModelForm):
    surah = forms.TypedChoiceField(required=False, coerce=int, empty_value=None, label="السورة")

    class Meta:
        model = Goal
        fields = ["title", "kind", "surah", "target", "start_date", "deadline"]
        labels = {"title": "عنوان الهدف", "kind": "نوع الهدف", "target": "العدد المستهدف", "start_date": "تاريخ البداية",
                  "deadline": "المهلة (اختياري)"}
        widgets = {"start_date": forms.DateInput(attrs={"type": "date"}), "deadline": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["surah"].choices = [("", "—")] + [(s.number, f"{s.number}. {s.name_ar}") for s in quran.surahs()]
        self.fields["surah"].help_text = "لهدف تغطية سورة كاملة فقط"
        self.fields["target"].help_text = "لهدف الآيات أو التسجيلات فقط"
        if not self.instance.pk:
            self.fields["start_date"].initial = date.today()


class VideoForm(forms.ModelForm):
    audio_source = forms.ChoiceField(label="الصوت المستخدم")
    translation_key = forms.ChoiceField(label="ترجمة المعاني (اختياري)", required=False,
                                        choices=[("", "بدون ترجمة"), *translation.CHOICES.items()])
    theme = forms.ChoiceField(label="المظهر", choices=[(k, v[0]) for k, v in render.THEMES.items()])
    orientation = forms.ChoiceField(label="المقاس", choices=[("landscape", "أفقي 1920×1080"), ("portrait", "رأسي 1080×1920")])
    align = forms.ChoiceField(label="المحاذاة", choices=[("center", "وسط"), ("right", "يمين"), ("left", "يسار")])
    position = forms.ChoiceField(label="موضع النص", choices=[("top", "أعلى"), ("center", "وسط"), ("bottom", "أسفل")])
    font_scale = forms.IntegerField(label="حجم الخط (%)", min_value=60, max_value=150)
    scrim = forms.IntegerField(label="تعتيم الخلفية لوضوح النص (%)", min_value=0, max_value=70)
    color = forms.RegexField(label="لون النص", regex=r"^#[0-9a-fA-F]{6}$", widget=forms.TextInput(attrs={"type": "color"}))

    class Meta:
        model = VideoProject
        fields = ["audio_source", "translation_key", "start_ayah", "end_ayah", "basmala", "theme", "background", "orientation",
                  "font_scale", "align", "position", "color", "scrim", "show_reference", "motion"]
        labels = {"start_ayah": "من الآية", "end_ayah": "إلى الآية", "basmala": "اعرض البسملة في البداية (إن قُرئت)",
                  "background": "خلفية من صورك (بدلاً من رسم المظهر)", "show_reference": "اكتب اسم السورة ورقم الآية",
                  "motion": "حركة هادئة للخلفية"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        rec = self.instance.recording
        self.fields["audio_source"].choices = [("original", "التسجيل الأصلي")] + [
            (f"v{v.pk}", f"{v.preset_label} · {timezone.localtime(v.created_at):%m-%d %H:%M}") for v in rec.versions.all()]
        self.fields["background"].queryset = Background.objects.filter(owner=self.instance.owner)
        self.fields["background"].empty_label = "بدون، استخدم رسم المظهر"

    def clean(self):
        data = super().clean()
        rec = self.instance.recording
        start, end = data.get("start_ayah"), data.get("end_ayah")
        if start and end and not (rec.start_ayah <= start <= end <= rec.end_ayah):
            raise ValidationError(f"الآيات يجب أن تكون ضمن التسجيل ({rec.start_ayah}–{rec.end_ayah}).")
        if data.get("basmala") and rec.surah in (1, 9):
            self.add_error("basmala", "الفاتحة تبدأ بالبسملة كآية، والتوبة لا بسملة لها.")
        return data


class BackgroundForm(forms.Form):
    name = forms.CharField(label="اسم الصورة", max_length=80)
    credit = forms.CharField(label="المصدر والترخيص", max_length=200,
                             help_text="مثال: تصويري، أو رابط الصورة واسم ترخيصها.")
    image = forms.FileField(label="الصورة (JPG أو PNG أو WebP، حتى 10 ميجا)",
                            widget=forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}))
    approved = forms.BooleanField(label="أملك حق استخدام هذه الصورة، وهي مناسبة لأن تُعرض خلف القرآن الكريم "
                                        "(بلا أشخاص أو ما لا يليق)")

    def clean_image(self):
        f = self.cleaned_data["image"]
        if f.size > 10 * 1024 * 1024:
            raise ValidationError("حجم الصورة أكبر من 10 ميجابايت.")
        try:
            with Image.open(f) as img:
                if img.format not in ("JPEG", "PNG", "WEBP"):
                    raise ValidationError("الصيغة المسموحة: JPG أو PNG أو WebP.")
                if img.width * img.height > 40_000_000:
                    raise ValidationError("أبعاد الصورة كبيرة جداً.")
                if max(img.size) < 1280:
                    raise ValidationError("الصورة صغيرة؛ أقل عرض أو ارتفاع مقبول 1280 بكسل.")
                clean = ImageOps.exif_transpose(img).convert("RGB")
                clean.thumbnail((2600, 2600), Image.LANCZOS)
                out = io.BytesIO()
                clean.save(out, "JPEG", quality=90)  # re-encoded: no location or camera data is kept
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            raise ValidationError("الملف ليس صورة صالحة.")
        return out.getvalue()
