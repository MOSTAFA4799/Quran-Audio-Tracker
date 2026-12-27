from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("login/", views.ThrottledLoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("surahs/", views.surah_list, name="surah_list"),
    path("surahs/<int:number>/", views.surah_detail, name="surah_detail"),
    path("ajza/", views.units, {"kind": "juz"}, name="units_juz"),
    path("ahzab/", views.units, {"kind": "hizb"}, name="units_hizb"),
    path("ajza/<int:number>/", views.unit_detail, {"kind": "juz"}, name="unit_juz"),
    path("ahzab/<int:number>/", views.unit_detail, {"kind": "hizb"}, name="unit_hizb"),
    path("upload/", views.upload, name="upload"),
    path("recordings/<int:pk>/edit/", views.recording_edit, name="recording_edit"),
    path("recordings/<int:pk>/delete/", views.recording_delete, name="recording_delete"),
    path("recordings/<int:pk>/enhance/", views.recording_enhance, name="recording_enhance"),
    path("recordings/<int:pk>/version/", views.recording_version, name="recording_version"),
    path("studio/hadith/", views.studio_hadith_list, name="studio_hadith_list"),
    path("studio/hadith/new/", views.studio_hadith_edit, name="studio_hadith_new"),
    path("studio/hadith/<int:pk>/edit/", views.studio_hadith_edit, name="studio_hadith_edit"),
    path("studio/hadith/<int:pk>/delete/", views.studio_hadith_delete, name="studio_hadith_delete"),
    path("studio/narrators/new/", views.studio_narrator_edit, name="studio_narrator_new"),
    path("studio/narrators/<int:pk>/edit/", views.studio_narrator_edit, name="studio_narrator_edit"),
    path("studio/narrators/<int:pk>/delete/", views.studio_narrator_delete, name="studio_narrator_delete"),
    path("hadith/", views.hadith_today, name="hadith_today"),
    path("hadith/narrators/", views.narrator_list, name="narrator_list"),
    path("hadith/narrators/<int:pk>/", views.narrator_detail, name="narrator_detail"),
    path("hadith/<str:kind>/", views.hadith_list, name="hadith_list"),
    path("hadith/<str:kind>/<int:number>/", views.hadith_detail, name="hadith_detail"),
    path("listen/", views.listen_home, name="listen_home"),
    path("listen/surah/<int:number>/", views.listen_surah, name="listen_surah"),
    path("listen/audio/<int:pk>/", views.listen_audio, name="listen_audio"),
    path("audio/<str:token>/", views.stream_audio, name="audio"),
]
