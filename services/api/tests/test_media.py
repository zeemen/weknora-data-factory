"""音频与视频处理链路的单元测试。

刻意不加载真实 Whisper 模型、不真正解码视频：模型要下载几百 MB、推理几十秒，
放进单元测试只会让它变成「偶尔超时」。真实引擎由 `scripts/check_asr.py` 验证，
这里验证的是**接线与规则**：过滤对不对、时间轴有没有写进来源、缺依赖时是否如实报告。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services import asr, video
from app.services.extraction import EmptyDocumentError, UnsupportedFileError, extract_sections


def segment(text: str, start: float, end: float, confidence: float = 0.9) -> asr.AsrSegment:
    return asr.AsrSegment(text=text, start=start, end=end, confidence=confidence)


def transcript(*segments: asr.AsrSegment, model: str = "small") -> asr.Transcript:
    return asr.Transcript(segments=list(segments), language="zh", duration=60.0, model=model)


def _stub_audio(monkeypatch) -> None:
    """transcribe 前会先解码音频。测试不碰真实文件，换成一段静音数组。"""
    np = pytest.importorskip("numpy")
    monkeypatch.setattr(asr, "decode_audio", lambda *a, **k: np.zeros(16000, dtype=np.float32))


# ---------------------------------------------------------------- 置信度与过滤


def test_confidence_mapping_follows_listening_quality():
    """avg_logprob 越接近 0 越清楚，映射后要能拉开档次。"""
    assert asr._confidence(-0.1) > 0.85
    assert 0.35 < asr._confidence(-0.7) < 0.55
    assert asr._confidence(-3.0) < 0.1
    # 模型异常返回 None 时给中间值，不能抛异常
    assert asr._confidence(None) == 0.5


def test_hallucination_patterns_are_dropped():
    """片尾幻觉在原始录音里根本不存在，混进知识库会被当成原话引用。"""
    assert asr._is_hallucination("请不吝点赞 订阅 转发 打赏支持明镜与点点栏目")
    assert asr._is_hallucination("字幕由 Amara.org 社区提供")
    assert not asr._is_hallucination("展厅内请勿使用闪光灯。")


def test_repeated_sentences_are_detected_as_loops():
    assert asr._is_loop("好的好的好的好的好的", "")
    assert asr._is_loop("这件文物非常珍贵", "这件文物非常珍贵")
    assert not asr._is_loop("这件青花瓷是明代景德镇窑烧造的。", "这件文物非常珍贵")


def test_transcribe_drops_noise_and_keeps_timecodes(monkeypatch):
    """静音段（no_speech_prob 高）与低置信度句子直接丢弃，并计数。"""
    items = [
        SimpleNamespace(
            text="各位游客朋友，欢迎来到明代瓷器展厅。",
            start=0.0,
            end=3.2,
            avg_logprob=-0.12,
            no_speech_prob=0.02,
        ),
        SimpleNamespace(text="[音乐]", start=3.4, end=6.0, avg_logprob=-0.3, no_speech_prob=0.95),
        SimpleNamespace(text="这件瓶子是明代烧造的。", start=6.1, end=8.5, avg_logprob=-1.8, no_speech_prob=0.1),
        SimpleNamespace(text="请不吝点赞 订阅 转发", start=8.6, end=10.0, avg_logprob=-0.2, no_speech_prob=0.1),
        SimpleNamespace(text="瓶身以缠枝莲为主题纹饰。", start=10.1, end=13.0, avg_logprob=-0.2, no_speech_prob=0.03),
    ]
    fake = SimpleNamespace(
        transcribe=lambda *a, **k: (iter(items), SimpleNamespace(language="zh", duration=13.0))
    )
    monkeypatch.setattr(asr, "_build_model", lambda *a, **k: fake)
    _stub_audio(monkeypatch)

    result = asr.transcribe("fake.mp3", cache_dir=__import__("pathlib").Path("/tmp"), model="small")

    assert [item.text for item in result.segments] == [
        "各位游客朋友，欢迎来到明代瓷器展厅。",
        "瓶身以缠枝莲为主题纹饰。",
    ]
    assert result.dropped == 3
    assert result.segments[0].start == 0.0
    assert result.language == "zh"


def test_transcribe_stops_at_max_seconds(monkeypatch):
    """两小时的会议录音不能把队列钉死，超出部分明确截断。"""
    items = [
        SimpleNamespace(text=f"第 {index} 句。", start=float(index) * 10, end=float(index) * 10 + 5,
                        avg_logprob=-0.1, no_speech_prob=0.0)
        for index in range(10)
    ]
    fake = SimpleNamespace(
        transcribe=lambda *a, **k: (iter(items), SimpleNamespace(language="zh", duration=100.0))
    )
    monkeypatch.setattr(asr, "_build_model", lambda *a, **k: fake)
    _stub_audio(monkeypatch)

    result = asr.transcribe(
        "fake.mp3", cache_dir=__import__("pathlib").Path("/tmp"), max_seconds=25
    )

    assert len(result.segments) == 3


# ---------------------------------------------------------------- 分段与时间轴


def test_group_segments_splits_on_pause_and_length():
    blocks = [segment("第一句话。", 0, 3), segment("第二句话。", 3.2, 6), segment("停顿之后。", 20, 23)]
    groups = asr.group_segments(blocks)

    assert len(groups) == 2
    assert groups[1][0].text == "停顿之后。"

    long_text = "这是一句比较长的话，" * 20 + "。"
    packed = asr.group_segments(
        [segment(long_text, 0, 10), segment(long_text, 10, 20)], max_chars=100
    )
    assert len(packed) == 2


def test_paragraphs_never_emit_bare_short_lines():
    """转写短句如果没有句末标点，直接一句一段会被切分器当成篇名。"""
    blocks = [segment("现在看这里", 0, 1.5), segment("这是一件明代的青花瓷瓶。", 1.6, 5)]

    paragraphs = asr.paragraphs(blocks)

    assert len(paragraphs) == 1
    assert paragraphs[0] == "现在看这里这是一件明代的青花瓷瓶。"


def test_model_label_shortens_local_model_paths():
    """内网部署会把 ASR_MODEL 指到本地目录，界面里不能显示整串路径。"""
    assert asr.model_label("small") == "small"
    path = (
        "/Users/x/.cache/huggingface/hub/models--Systran--faster-whisper-large-v3"
        "/snapshots/edaa852ec7e145841d8ffdb056a99866b5f0a478"
    )
    assert asr.model_label(path) == "large-v3"


def test_frame_titles_become_transcription_hint(tmp_path, monkeypatch):
    """先读画面再听声音：画面上的展品名用来纠正录音里的同音字。"""
    clip = tmp_path / "guide.mp4"
    clip.write_bytes(b"fake")
    monkeypatch.setattr(video, "probe", lambda path: video.MediaInfo(
        duration=20.0, has_video=True, has_audio=True
    ))
    monkeypatch.setattr(video, "keyframes", lambda path, **k: [keyframe(2.0)])
    monkeypatch.setattr("app.services.ocr.available", lambda: True)
    monkeypatch.setattr(
        "app.services.ocr.recognize", lambda *a, **k: ocr_result("青花缠枝莲纹瓶")
    )
    captured: dict[str, str] = {}

    def fake_transcribe(*_args, **kwargs):
        captured["prompt"] = kwargs.get("initial_prompt") or ""
        return transcript(segment("这件青花蝉之联纹瓶是明代烧造的。", 0, 6, 0.9))

    monkeypatch.setattr(asr, "available", lambda: True)
    monkeypatch.setattr(asr, "transcribe", fake_transcribe)

    sections = extract_sections(clip, hint="苏州博物馆")

    assert "苏州博物馆" in captured["prompt"]
    assert "青花缠枝莲纹瓶" in captured["prompt"]
    # 交付顺序仍是先讲解词、后画面补充
    assert sections[0].asr is not None
    assert sections[1].ocr is True


def test_timestamp_formats_hours():
    assert asr.timestamp(12) == "00:12"
    assert asr.timestamp(95) == "01:35"
    assert asr.timestamp(3725) == "1:02:05"


def test_chinese_transcript_gets_fullwidth_punctuation():
    """半角逗号混在全角标点里，看起来就像抓取来的脏数据。"""
    assert asr._normalize_punctuation("各位游客朋友,欢迎来到展厅?", True) == "各位游客朋友，欢迎来到展厅？"
    # 英文转写保持原样，否则会把句子之间的空格也吃掉
    assert asr._normalize_punctuation("Hello, welcome.", False) == "Hello, welcome."


# ---------------------------------------------------------------- 音频接入


def test_audio_needs_dependency_and_says_what_to_install(tmp_path, monkeypatch):
    audio = tmp_path / "lecture.mp3"
    audio.write_bytes(b"fake")
    monkeypatch.setattr(asr, "available", lambda: False)

    with pytest.raises(UnsupportedFileError) as excinfo:
        extract_sections(audio)

    assert "语音转写" in str(excinfo.value)
    assert "pip install" in str(excinfo.value)


def test_audio_sections_carry_timecodes(tmp_path, monkeypatch):
    audio = tmp_path / "导览录音.mp3"
    audio.write_bytes(b"fake")
    monkeypatch.setattr(asr, "available", lambda: True)
    monkeypatch.setattr(
        asr,
        "transcribe",
        lambda *a, **k: transcript(
            segment("各位游客朋友，欢迎来到明代瓷器展厅。", 0, 4, 0.88),
            segment("您眼前这件青花缠枝莲纹瓶，是明代景德镇窑烧造的。", 4, 12, 0.9),
        ),
    )

    sections = extract_sections(audio)

    assert len(sections) == 1
    section = sections[0]
    assert section.asr is not None
    assert section.asr["engine"] == "faster-whisper"
    assert section.asr["start_seconds"] == 0
    assert section.asr["end_seconds"] == 12
    assert "语音转写" in section.locator
    assert section.locator.startswith("音频 00:00–00:12")
    # 转写内容不可能比原生文字层（92）更可信
    assert section.confidence < 92
    assert section.text.startswith("各位游客朋友")


def test_empty_transcript_asks_for_manual_notes(tmp_path, monkeypatch):
    audio = tmp_path / "music.mp3"
    audio.write_bytes(b"fake")
    monkeypatch.setattr(asr, "available", lambda: True)
    monkeypatch.setattr(asr, "transcribe", lambda *a, **k: transcript())

    with pytest.raises(EmptyDocumentError) as excinfo:
        extract_sections(audio)

    assert "人工补充" in str(excinfo.value)


# ---------------------------------------------------------------- 视频接入


def keyframe(seconds: float):
    np = pytest.importorskip("numpy")
    return video.Keyframe(seconds=seconds, image=np.zeros((8, 8, 3), dtype=np.uint8))


def ocr_result(*paragraphs: str, confidence: float = 0.93):
    from app.services import ocr

    lines = [
        ocr.OcrLine(text=text if text[-1] in "。！？" else f"{text}。", confidence=confidence)
        for text in paragraphs
    ]
    return ocr.OcrResult(lines=lines)


def test_video_uses_both_speech_and_frames(tmp_path, monkeypatch):
    clip = tmp_path / "guide.mp4"
    clip.write_bytes(b"fake")
    monkeypatch.setattr(video, "probe", lambda path: video.MediaInfo(
        duration=30.0, has_video=True, has_audio=True, width=1280, height=720
    ))
    monkeypatch.setattr(
        video,
        "keyframes",
        lambda path, **k: [keyframe(0.0), keyframe(12.0)],
    )
    monkeypatch.setattr(asr, "available", lambda: True)
    monkeypatch.setattr(
        asr,
        "transcribe",
        lambda *a, **k: transcript(segment("欢迎来到瓷器展厅。", 0, 4, 0.9)),
    )
    texts = iter(["青花缠枝莲纹瓶。", "参观提示：请勿使用闪光灯。"])
    monkeypatch.setattr("app.services.ocr.available", lambda: True)
    monkeypatch.setattr(
        "app.services.ocr.recognize", lambda *a, **k: ocr_result(next(texts))
    )

    sections = extract_sections(clip)

    assert [item.asr is not None for item in sections] == [True, False, False]
    assert sections[0].locator.startswith("视频语音 00:00–00:04")
    assert sections[1].locator == "视频画面 00:00（图片识别）"
    assert sections[2].locator == "视频画面 00:12（图片识别）"
    assert sections[2].asr is None
    assert sections[1].ocr is True


def test_cross_frame_watermark_is_dropped(tmp_path, monkeypatch):
    """台标、固定页脚每帧都有，重复建成单元会把知识库刷满。"""
    clip = tmp_path / "guide.mp4"
    clip.write_bytes(b"fake")
    monkeypatch.setattr(video, "probe", lambda path: video.MediaInfo(
        duration=30.0, has_video=True, has_audio=False
    ))
    monkeypatch.setattr(
        video, "keyframes", lambda path, **k: [keyframe(1.0), keyframe(9.0), keyframe(15.0)]
    )
    monkeypatch.setattr(asr, "available", lambda: False)
    monkeypatch.setattr("app.services.ocr.available", lambda: True)
    frames = iter(
        [
            ocr_result("知识加工台", "青花缠枝莲纹瓶，明代景德镇窑烧造"),
            ocr_result("知识加工台", "缠枝莲纹以莲花为中心，枝叶连绵不断"),
            ocr_result("知识加工台", "参观提示：展厅内请勿使用闪光灯"),
        ]
    )
    monkeypatch.setattr("app.services.ocr.recognize", lambda *a, **k: next(frames))

    sections = extract_sections(clip)

    assert len(sections) == 3
    assert all("知识加工台" not in section.text for section in sections)
    assert sections[0].title.startswith("青花缠枝莲纹瓶")
    assert sections[2].title.startswith("参观提示")


def test_static_screen_is_not_mistaken_for_watermark(tmp_path, monkeypatch):
    """整段视频只有同一屏内容时，那屏内容就是唯一的知识，不能当水印删掉。"""
    clip = tmp_path / "static.mp4"
    clip.write_bytes(b"fake")
    monkeypatch.setattr(video, "probe", lambda path: video.MediaInfo(
        duration=10.0, has_video=True, has_audio=False
    ))
    monkeypatch.setattr(video, "keyframes", lambda path, **k: [keyframe(1.0), keyframe(6.0)])
    monkeypatch.setattr(asr, "available", lambda: False)
    monkeypatch.setattr("app.services.ocr.available", lambda: True)
    monkeypatch.setattr(
        "app.services.ocr.recognize", lambda *a, **k: ocr_result("展厅内请勿使用闪光灯")
    )

    sections = extract_sections(clip)

    assert len(sections) == 1
    assert "视频画面 00:01" in sections[0].locator
    assert "闪光灯" in sections[0].text


def test_video_without_any_text_explains_the_gap(tmp_path, monkeypatch):
    clip = tmp_path / "silent.mp4"
    clip.write_bytes(b"fake")
    monkeypatch.setattr(video, "probe", lambda path: video.MediaInfo(
        duration=20.0, has_video=True, has_audio=True
    ))
    monkeypatch.setattr(asr, "available", lambda: False)
    monkeypatch.setattr("app.services.ocr.available", lambda: False)

    with pytest.raises(EmptyDocumentError) as excinfo:
        extract_sections(clip)

    message = str(excinfo.value)
    assert "语音转写" in message
    assert "OCR" in message


def test_video_parsing_needs_media_dependency(tmp_path, monkeypatch):
    clip = tmp_path / "guide.mp4"
    clip.write_bytes(b"fake")
    monkeypatch.setattr(video, "available", lambda: False)

    with pytest.raises(UnsupportedFileError) as excinfo:
        extract_sections(clip)

    assert "PyAV" in str(excinfo.value)


def test_describe_reports_missing_asr(monkeypatch):
    monkeypatch.setattr(asr, "available", lambda: False)
    info = asr.describe()

    assert info["available"] is False
    assert "未安装" in info["label"]
    assert "pip install" in info["hint"]


# ---------------------------------------------------------------- 接口接入


def test_capabilities_expose_media_support(client, monkeypatch):
    monkeypatch.setattr(asr, "available", lambda: False)

    data = client.get("/api/v1/meta/capabilities").json()

    assert data["asr"]["available"] is False
    assert data["asr"]["engine"] == "faster-whisper"
    assert "video" in data
    assert set(data["asr"]) >= {"available", "engine", "label", "hint", "model", "language"}


def test_video_asset_becomes_units_with_asr_metadata(client, monkeypatch):
    """上传到接口层，确认转写证据真的写进了知识单元的 metadata。"""
    created = client.post(
        "/api/v1/batches",
        json={
            "name": "景区讲解视频",
            "scope_type": "industry",
            "industry_code": "tourism",
            "chain_code": "scenic-guide",
            "enterprise_id": None,
            "purpose": "tourism_guide",
            "attributes": {"venue_type": "博物馆", "venue_name": "苏州博物馆", "region": "苏州"},
        },
    )
    assert created.status_code == 201, created.text
    batch_id = created.json()["id"]

    uploaded = client.post(
        f"/api/v1/batches/{batch_id}/assets",
        files=[("files", ("讲解片段.mp4", b"fake-video-bytes", "video/mp4"))],
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["accepted"], uploaded.text

    monkeypatch.setattr(video, "probe", lambda path: video.MediaInfo(
        duration=42.0, has_video=True, has_audio=True
    ))
    # 画面里没有可读文字：抽帧结果为空，只看语音这一路。
    monkeypatch.setattr(video, "keyframes", lambda path, **k: [])
    monkeypatch.setattr(asr, "available", lambda: True)
    monkeypatch.setattr(
        asr,
        "transcribe",
        lambda *a, **k: transcript(
            segment("这座塔始建于北宋年间，历经多次修缮依然保存完好。", 0, 8, 0.91),
            segment("塔身上的砖雕是研究宋代建筑的重要实物资料。", 8, 16, 0.9),
        ),
    )

    processed = client.post(f"/api/v1/batches/{batch_id}/process")
    assert processed.status_code == 202, processed.text

    detail = client.get(f"/api/v1/batches/{batch_id}").json()
    assert detail["units"], detail
    metadata = detail["units"][0]["metadata_json"]
    assert metadata["asr"]["engine"] == "faster-whisper"
    assert metadata["asr"]["language"] == "zh"
    assert "语音转写" in detail["units"][0]["source_locator"]


def test_low_confidence_transcript_opens_review_issue(client, monkeypatch):
    """听不清的录音必须进待确认，而不是当成正常内容交付。"""
    created = client.post(
        "/api/v1/batches",
        json={
            "name": "噪声录音",
            "scope_type": "industry",
            "industry_code": "education",
            "chain_code": "basic-content",
            "enterprise_id": None,
            "purpose": "education_tutoring",
            "attributes": {
                "province": "江苏",
                "grade": "初二",
                "subject": "数学",
                "publisher": "江苏凤凰教育出版社",
                "edition": "2025 版",
                "semester": "上册",
            },
        },
    )
    batch_id = created.json()["id"]
    client.post(
        f"/api/v1/batches/{batch_id}/assets",
        files=[("files", ("课堂录音.mp3", b"fake-audio", "audio/mpeg"))],
    )
    monkeypatch.setattr(asr, "available", lambda: True)
    monkeypatch.setattr(
        asr,
        "transcribe",
        lambda *a, **k: transcript(
            segment("这道题我们先看直角边和斜边的关系。", 0, 5, 0.42),
        ),
    )

    client.post(f"/api/v1/batches/{batch_id}/process")

    detail = client.get(f"/api/v1/batches/{batch_id}").json()
    codes = {issue["code"] for issue in detail["issues"]}
    assert "low_asr_confidence" in codes
    assert detail["status"] == "pending_review"


def test_short_caption_is_not_flagged_as_stub(client, monkeypatch):
    """识别出来的短句（「展厅内请勿使用闪光灯」）是正常内容，不是解析残留。"""
    created = client.post(
        "/api/v1/batches",
        json={
            "name": "短句讲解",
            "scope_type": "industry",
            "industry_code": "tourism",
            "chain_code": "scenic-guide",
            "enterprise_id": None,
            "purpose": "tourism_guide",
            "attributes": {"venue_type": "博物馆", "venue_name": "苏州博物馆", "region": "苏州"},
        },
    )
    batch_id = created.json()["id"]
    client.post(
        f"/api/v1/batches/{batch_id}/assets",
        files=[("files", ("提示.mp3", b"fake-audio", "audio/mpeg"))],
    )
    monkeypatch.setattr(asr, "available", lambda: True)
    monkeypatch.setattr(
        asr,
        "transcribe",
        lambda *a, **k: transcript(segment("展厅内请勿使用闪光灯。", 0, 3, 0.92)),
    )

    client.post(f"/api/v1/batches/{batch_id}/process")

    detail = client.get(f"/api/v1/batches/{batch_id}").json()
    assert detail["units"]
    assert "short_content" not in {issue["code"] for issue in detail["issues"]}
