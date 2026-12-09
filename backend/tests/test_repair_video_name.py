"""A repair re-render must not overwrite the original video's name: stored
videos carry a one-year cache header, so viewers kept the defective one."""

import rendering


async def test_video_name_overrides_the_storage_name(monkeypatch):
    saved = []

    async def fake_render(code, scene_name, quality="low_quality"):
        return b"mp4"

    async def fake_save(video_bytes, filename):
        saved.append(filename)
        return f"/api/video/{filename.removesuffix('.mp4')}"

    monkeypatch.setattr(rendering, "render_manim", fake_render)
    monkeypatch.setattr(rendering, "save_video", fake_save)
    monkeypatch.delenv("ENABLE_VISUAL_QA", raising=False)

    code = "class S(Scene):\n    pass\n"
    assert await rendering.process_visualization("viz_1", code) == "/api/video/viz_1"
    assert await rendering.process_visualization("viz_1", code, video_name="viz_1_r1") == "/api/video/viz_1_r1"
    assert saved == ["viz_1.mp4", "viz_1_r1.mp4"]
