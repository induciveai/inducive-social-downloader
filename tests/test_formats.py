import pytest

from app.extractors import _normalize_ytdlp_info


def normalize(**fmt):
    fmt.setdefault("url", "https://cdn.example/file")
    return _normalize_ytdlp_info({"formats": [fmt]}, "x", "https://x.com/a/status/1")["media"]


@pytest.mark.parametrize(
    "fmt, has_video, has_audio",
    [
        ({"format_id": "http-832", "video_ext": "mp4", "audio_ext": "none"}, True, True),
        ({"format_id": "hd", "vcodec": None, "acodec": None, "video_ext": "mp4"}, True, True),
        ({"vcodec": "none", "video_ext": "none", "audio_ext": "mp4"}, False, True),
        ({"vcodec": "vp9", "acodec": "none", "video_ext": "mp4", "audio_ext": "none"}, True, False),
        ({"vcodec": "none", "acodec": "opus", "audio_ext": "webm"}, False, True),
        ({"vcodec": "avc1", "acodec": "mp4a", "video_ext": "mp4"}, True, True),
        ({"url": "https://video.twimg.com/tweet_video/a.mp4", "video_ext": "mp4"}, True, False),
    ],
)
def test_streams_are_kept_and_labelled(fmt, has_video, has_audio):
    [entry] = normalize(**fmt)
    assert (entry["has_video"], entry["has_audio"]) == (has_video, has_audio)


@pytest.mark.parametrize(
    "fmt",
    [
        {"ext": "mhtml", "vcodec": "none", "acodec": "none"},
        {"vcodec": "none", "acodec": "none"},
        {"video_ext": "none", "audio_ext": "none"},
    ],
)
def test_non_media_formats_are_skipped(fmt):
    assert normalize(**fmt) == []
