"""Glue between a VideoProject row and the renderer."""
from pathlib import Path

from .. import audiofx
from . import render, timing


def audio_file(project):
    """The stored audio the project is timed against; a deleted version is an error, never a silent switch."""
    if project.audio_source == "original":
        return project.recording.audio
    version = project.recording.versions.filter(pk=int(project.audio_source[1:])).first()
    if not version:
        raise audiofx.AudioFxError("النسخة الصوتية المختارة حُذفت. اختر الصوت من جديد وأعد التوقيت.")
    return version.audio


def copy_local(fieldfile, target):
    """Copy a stored file (local disk or R2) to a local path."""
    with fieldfile.open("rb") as src, open(target, "wb") as dst:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            dst.write(chunk)
    return Path(target)


def style_for(project, background=""):
    """Every setting that affects layout, so the preview, timing and export always agree."""
    return render.Style(
        theme=project.theme, orientation=project.orientation, font_scale=project.font_scale, align=project.align,
        position=project.position, color=project.color, scrim=project.scrim,
        show_reference=project.show_reference, motion=project.motion, background_path=background,
        translation=project.translation or None)


def style_of(project, workdir):
    """`workdir` receives a local copy of an uploaded background."""
    path = ""
    if project.background_id:
        path = str(copy_local(project.background.image, Path(workdir, "background.jpg")))
    return style_for(project, path)


def segments_of(project, style):
    return render.build_segments(project.recording.surah, project.start_ayah, project.end_ayah,
                                 project.basmala, style)


def approximate_timings(project, segments):
    return timing.approximate(project.duration_seconds, [s.weight for s in segments])
