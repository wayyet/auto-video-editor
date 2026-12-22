"""第18期(2026-12-22):编译器源范围钳制回归测试。

事故 console-5be26404f525:上游媒体时长用容器 format duration(28633ms),
SDK VideoMaterial.duration 取视频流时长(28561ms),source_out 超出 72ms 时
SDK 抛 ValueError 导致整次编译失败(字幕/转场/特效全部丢失)。编译器须把
源范围钳进素材真实时长并记录 degradation,同时保持目标时长不变。
"""
from __future__ import annotations

from pathlib import Path

from jianying_sdk._sdk_loader import ensure_sdk_on_path
from jianying_sdk.compiler import TRACK_VIDEO_MAIN, compile_spec
from jianying_sdk.spec import (
    AudioClipSpec,
    DraftBuildSpec,
    TimelineClipSpec,
    TimelineSection,
)

ensure_sdk_on_path()
from pyJianYingDraft.local_materials import (  # noqa: E402
    AudioMaterial,
    CropSettings,
    VideoMaterial,
)


class _ShortVideoMaterial(VideoMaterial):
    def __init__(self, path: str, crop_settings: CropSettings | None = None):
        self.material_name = Path(path).name
        self.material_id = "shortvid-1"
        self.path = path
        self.crop_settings = crop_settings or CropSettings()
        self.local_material_id = ""
        self.material_type = "video"
        self.duration = 10_000_000  # 素材真实时长 10s
        self.width = 1080
        self.height = 1920

    def export_json(self) -> dict:
        return {
            "audio_fade": None,
            "category_id": "",
            "category_name": "local",
            "check_flag": 63487,
            "crop": self.crop_settings.export_json(),
            "crop_ratio": "free",
            "crop_scale": 1.0,
            "duration": self.duration,
            "height": self.height,
            "id": self.material_id,
            "local_material_id": self.local_material_id,
            "material_id": self.material_id,
            "material_name": self.material_name,
            "media_path": "",
            "path": self.path,
            "type": self.material_type,
            "width": self.width,
        }


class _ShortAudioMaterial(AudioMaterial):
    def __init__(self, path: str, material_name: str | None = None):
        self.material_name = material_name or Path(path).name
        self.material_id = "shortaud-1"
        self.path = path
        self.duration = 4_000_000  # 音频真实时长 4s

    def export_json(self) -> dict:
        return {
            "category_id": "",
            "category_name": "local",
            "duration": self.duration,
            "id": self.material_id,
            "material_id": self.material_id,
            "material_name": self.material_name,
            "path": self.path,
            "type": "extract_music",
        }


def _spec(source_duration_us: int) -> DraftBuildSpec:
    return DraftBuildSpec(
        job_id="clamp-test",
        language="zh",
        timeline=TimelineSection(
            clips=[
                TimelineClipSpec(
                    clip_id="clip_0001",
                    source_path="inputs/0004.mp4",
                    source_in_us=0,
                    source_duration_us=source_duration_us,
                    target_start_us=0,
                    target_duration_us=5_000_000,
                    order=0,
                )
            ],
            audio_clips=[
                AudioClipSpec(
                    audio_id="audio_0001",
                    source_path="voice.wav",
                    source_start_us=0,
                    source_duration_us=4_500_000,
                    target_start_us=0,
                    target_duration_us=4_000_000,
                    role="voiceover_zh",
                )
            ],
        ),
    )


def test_video_source_range_over_material_is_clamped_and_recorded() -> None:
    result = compile_spec(
        _spec(10_500_000),
        force=True,
        video_material_factory=lambda path, crop: _ShortVideoMaterial(path, crop),
        audio_material_factory=lambda path: _ShortAudioMaterial(path),
    )
    video_track = next(t for t in result.payload["tracks"] if t["name"] == TRACK_VIDEO_MAIN)
    seg = video_track["segments"][0]
    assert seg["source_timerange"]["duration"] == 10_000_000
    assert seg["target_timerange"]["duration"] == 5_000_000
    assert seg["speed"] == 2.0
    kinds = [d["kind"] for d in result.summary["degradations"]]
    assert "video_source_range_clamped" in kinds
    assert "audio_source_range_clamped" in kinds


def test_source_range_within_material_is_untouched() -> None:
    result = compile_spec(
        _spec(9_500_000),
        force=True,
        video_material_factory=lambda path, crop: _ShortVideoMaterial(path, crop),
        audio_material_factory=lambda path: _ShortAudioMaterial(path),
    )
    video_track = next(t for t in result.payload["tracks"] if t["name"] == TRACK_VIDEO_MAIN)
    seg = video_track["segments"][0]
    assert seg["source_timerange"]["duration"] == 9_500_000
    kinds = [d["kind"] for d in result.summary["degradations"]]
    assert "video_source_range_clamped" not in kinds
